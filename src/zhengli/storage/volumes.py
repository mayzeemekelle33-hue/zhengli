"""Physical Windows/POSIX volume detection, drive-letter remapping, and relpath helpers."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import posixpath
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from zhengli.utils import utc_now_iso

if TYPE_CHECKING:
    from zhengli.db.database import Database

# Win32 GetDriveTypeW constants
DRIVE_UNKNOWN = 0
DRIVE_NO_ROOT_DIR = 1
DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
DRIVE_CDROM = 5
DRIVE_RAMDISK = 6

SEM_FAILCRITICALERRORS = 0x0001

_GUID_RE = re.compile(r"\{([0-9a-fA-F-]+)\}")
_HEX_RE = re.compile(r"[0-9a-fA-F]+")
_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/]*$")


class VolumeInfo(TypedDict):
    volume_id: str
    volume_guid: str
    serial_number: str
    label: str
    fs_type: str
    total_bytes: int
    free_bytes: int
    mount_letter: str
    is_online: bool


def normalize_mount_letter(mount_letter: str) -> str:
    """Normalize a mount root (e.g. 'e:', 'e:/' -> 'E:\\', '/mnt/usb/' -> '/mnt/usb')."""
    raw = (mount_letter or "").strip()
    if not raw:
        return ""
    m = _WIN_DRIVE_RE.match(raw)
    if m:
        return f"{m.group(1).upper()}:\\"
    if raw == "/":
        return "/"
    return raw.rstrip("\\/")


def _mount_compare_key(mount: str) -> str:
    norm = normalize_mount_letter(mount)
    if not norm:
        return ""
    if _WIN_DRIVE_RE.match(norm) or os.name == "nt":
        return norm.replace("/", "\\").lower()
    return norm


def normalize_volume_id(
    volume_guid: str = "",
    serial_number: str = "",
    *,
    fallback_key: str = "",
) -> str:
    """Build a stable, filesystem-safe volume ID: `vol_<hex>` (GUID) or `serial_<hex>`."""
    guid_raw = (volume_guid or "").strip()
    if guid_raw:
        m = _GUID_RE.search(guid_raw)
        guid_body = m.group(1) if m else guid_raw
        hex_only = "".join(_HEX_RE.findall(guid_body)).lower()
        if hex_only:
            return f"vol_{hex_only}"

    serial_raw = (serial_number or "").strip()
    if serial_raw:
        serial_hex = "".join(_HEX_RE.findall(serial_raw)).lower()
        if serial_hex:
            return f"serial_{serial_hex}"

    if fallback_key:
        digest = hashlib.blake2b(fallback_key.encode("utf-8"), digest_size=8).hexdigest()
        return f"vol_{digest}"
    return ""


def _clean_posix_relpath(rel: str) -> str:
    cleaned = (rel or "").replace("\\", "/").strip()
    cleaned = cleaned.lstrip("/")
    if not cleaned or cleaned == ".":
        return ""
    norm = posixpath.normpath(cleaned)
    if norm in (".", "/"):
        return ""
    return norm.lstrip("/")


def split_volume_relpath(path: Path, mount_letter: str) -> str:
    """Split `path` into a POSIX-style relative path under `mount_letter` (no leading slash)."""
    mount_norm = normalize_mount_letter(mount_letter)
    p_str = str(path)
    if p_str.startswith("\\\\?\\UNC\\"):
        p_str = "\\\\" + p_str[8:]
    elif p_str.startswith("\\\\?\\"):
        p_str = p_str[4:]

    # Case 1: Windows drive mount root like "E:\"
    m_drive = _WIN_DRIVE_RE.match(mount_norm)
    if m_drive:
        target_drive = m_drive.group(1).upper()
        if len(p_str) >= 2 and p_str[1] == ":" and p_str[0].isalpha():
            if p_str[0].upper() != target_drive:
                raise ValueError(f"Path '{path}' is not on volume '{mount_norm}'")
            rest = p_str[2:]
            return _clean_posix_relpath(rest)
        if not p_str.startswith(("/", "\\")):
            return _clean_posix_relpath(p_str)
        raise ValueError(f"Path '{path}' is not on volume '{mount_norm}'")

    # Case 2: POSIX root "/"
    if mount_norm == "/":
        if p_str.startswith("/"):
            return _clean_posix_relpath(p_str)
        return _clean_posix_relpath(p_str)

    # Case 3: Directory mount root (e.g. "/mnt/usb" or test mock "C:\\tmp\\disk_e")
    if mount_norm:
        mount_posix = mount_norm.replace("\\", "/").rstrip("/")
        path_posix = p_str.replace("\\", "/")
        case_insensitive = os.name == "nt" or ":" in mount_posix or "\\" in mount_letter
        m_cmp = mount_posix.lower() if case_insensitive else mount_posix
        p_cmp = path_posix.lower() if case_insensitive else path_posix
        if p_cmp == m_cmp:
            return ""
        if p_cmp.startswith(m_cmp + "/"):
            return _clean_posix_relpath(path_posix[len(mount_posix) + 1 :])
        if not (path_posix.startswith("/") or (len(path_posix) >= 2 and path_posix[1] == ":")):
            return _clean_posix_relpath(path_posix)
        raise ValueError(f"Path '{path}' is not under mount '{mount_norm}'")

    return _clean_posix_relpath(p_str)


def join_volume_path(mount_letter: str, rel_path: str) -> Path:
    """Join a normalized `mount_letter` and POSIX `rel_path` back into an OS Path."""
    mount_norm = normalize_mount_letter(mount_letter)
    rel_clean = _clean_posix_relpath(rel_path)
    if not mount_norm:
        return Path(rel_clean) if rel_clean else Path(".")
    base = Path(mount_norm)
    if not rel_clean:
        return base
    parts = [part for part in rel_clean.split("/") if part and part != "."]
    return base.joinpath(*parts)


def _inspect_windows_mount(mount_root: str) -> VolumeInfo | None:
    """Inspect a single Windows mount root (e.g. 'D:\\') via kernel32 Win32 APIs."""
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    if kernel32 is None:
        return None

    mount = normalize_mount_letter(mount_root)
    if not mount:
        return None
    if not mount.endswith("\\"):
        mount = mount + "\\"

    drive_type = int(kernel32.GetDriveTypeW(ctypes.c_wchar_p(mount)))
    if drive_type in (DRIVE_UNKNOWN, DRIVE_NO_ROOT_DIR):
        return None

    # Suppress Windows modal "Insert disk" popups on empty card readers / optical drives
    old_mode = ctypes.c_uint32(0)
    set_err_mode = getattr(kernel32, "SetThreadErrorMode", None)
    changed_mode = False
    if set_err_mode is not None:
        try:
            changed_mode = bool(set_err_mode(ctypes.c_uint32(SEM_FAILCRITICALERRORS), ctypes.byref(old_mode)))
        except Exception:
            changed_mode = False

    try:
        guid_buf = ctypes.create_unicode_buffer(256)
        volume_guid = ""
        try:
            ok_guid = kernel32.GetVolumeNameForVolumeMountPointW(
                ctypes.c_wchar_p(mount),
                guid_buf,
                ctypes.c_uint32(len(guid_buf)),
            )
            if ok_guid:
                volume_guid = guid_buf.value.strip()
        except Exception:
            volume_guid = ""

        vol_name_buf = ctypes.create_unicode_buffer(256)
        fs_name_buf = ctypes.create_unicode_buffer(256)
        serial_num = ctypes.c_uint32(0)
        max_comp_len = ctypes.c_uint32(0)
        fs_flags = ctypes.c_uint32(0)
        ok_info = kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(mount),
            vol_name_buf,
            ctypes.c_uint32(len(vol_name_buf)),
            ctypes.byref(serial_num),
            ctypes.byref(max_comp_len),
            ctypes.byref(fs_flags),
            fs_name_buf,
            ctypes.c_uint32(len(fs_name_buf)),
        )
        if not ok_info and not volume_guid:
            return None

        label = vol_name_buf.value.strip() if ok_info else ""
        fs_type = fs_name_buf.value.strip() if ok_info else ""
        serial_hex = f"{serial_num.value:08X}" if ok_info and serial_num.value else ""

        free_avail = ctypes.c_uint64(0)
        total_bytes_val = ctypes.c_uint64(0)
        total_free_val = ctypes.c_uint64(0)
        ok_space = kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(mount),
            ctypes.byref(free_avail),
            ctypes.byref(total_bytes_val),
            ctypes.byref(total_free_val),
        )
        if ok_space:
            total_bytes = int(total_bytes_val.value)
            free_bytes = int(free_avail.value)
        else:
            try:
                usage = shutil.disk_usage(mount)
                total_bytes = int(usage.total)
                free_bytes = int(usage.free)
            except OSError:
                total_bytes = 0
                free_bytes = 0

        if drive_type == DRIVE_CDROM and total_bytes == 0 and not ok_info:
            return None

        volume_id = normalize_volume_id(
            volume_guid,
            serial_hex,
            fallback_key=f"{mount}:{label}:{fs_type}",
        )
        if not volume_id:
            return None

        return VolumeInfo(
            volume_id=volume_id,
            volume_guid=volume_guid,
            serial_number=serial_hex,
            label=label,
            fs_type=fs_type,
            total_bytes=total_bytes,
            free_bytes=free_bytes,
            mount_letter=mount,
            is_online=True,
        )
    finally:
        if changed_mode and set_err_mode is not None:
            try:
                set_err_mode(old_mode, None)
            except Exception:
                pass


def _list_windows_volumes() -> list[dict[str, Any]]:
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    if kernel32 is None:
        return _list_posix_volumes()

    buf = ctypes.create_unicode_buffer(1024)
    length = int(kernel32.GetLogicalDriveStringsW(ctypes.c_uint32(len(buf)), buf))
    if length <= 0:
        return []
    if length > len(buf):
        buf = ctypes.create_unicode_buffer(length + 2)
        length = int(kernel32.GetLogicalDriveStringsW(ctypes.c_uint32(len(buf)), buf))
        if length <= 0:
            return []

    raw_str = buf[:length]
    drives = [d for d in raw_str.split("\x00") if d]
    volumes: list[dict[str, Any]] = []
    for mount in drives:
        info = _inspect_windows_mount(mount)
        if info is not None:
            volumes.append(dict(info))
    return volumes


def _list_posix_volumes() -> list[dict[str, Any]]:
    root = Path("/")
    try:
        st = os.stat(root)
        usage = shutil.disk_usage(root)
        serial_hex = f"{int(st.st_dev):08X}"
        vol_id = normalize_volume_id("", serial_hex, fallback_key="posix_root")
        return [
            dict(
                VolumeInfo(
                    volume_id=vol_id,
                    volume_guid="",
                    serial_number=serial_hex,
                    label="root",
                    fs_type="posix",
                    total_bytes=int(usage.total),
                    free_bytes=int(usage.free),
                    mount_letter="/",
                    is_online=True,
                )
            )
        ]
    except OSError:
        return []


def list_mounted_volumes() -> list[dict[str, Any]]:
    """Return metadata for every currently mounted physical/logical volume."""
    if os.name == "nt":
        return _list_windows_volumes()
    return _list_posix_volumes()


def _path_matches_mount(path_abs: str, mount_letter: str) -> bool:
    mount_norm = normalize_mount_letter(mount_letter)
    if not mount_norm:
        return False
    m_drive = _WIN_DRIVE_RE.match(mount_norm)
    if m_drive:
        return len(path_abs) >= 2 and path_abs[1] == ":" and path_abs[0].upper() == m_drive.group(1).upper()
    if mount_norm == "/":
        return path_abs.startswith("/")
    mount_posix = mount_norm.replace("\\", "/").rstrip("/")
    path_posix = path_abs.replace("\\", "/")
    if os.name == "nt" or ":" in mount_posix:
        m_cmp = mount_posix.lower()
        p_cmp = path_posix.lower()
    else:
        m_cmp = mount_posix
        p_cmp = path_posix
    return p_cmp == m_cmp or p_cmp.startswith(m_cmp + "/")


def identify_volume_for_path(path: Path) -> dict[str, Any] | None:
    """Identify the physical volume for `path` and return its VolumeInfo fields plus `rel_path`."""
    p = Path(path)
    abs_str = os.path.abspath(str(p))
    abs_path = Path(abs_str)

    mounted = list_mounted_volumes()
    best: dict[str, Any] | None = None
    best_len = -1
    for vol in mounted:
        ml = str(vol.get("mount_letter") or "")
        if _path_matches_mount(abs_str, ml):
            norm_len = len(normalize_mount_letter(ml))
            if norm_len > best_len:
                best = vol
                best_len = norm_len

    if best is None and os.name == "nt":
        drive = os.path.splitdrive(abs_str)[0]
        if drive and len(drive) == 2 and drive[1] == ":":
            inspected = _inspect_windows_mount(f"{drive}\\")
            if inspected is not None:
                best = dict(inspected)

    if best is None:
        return None

    try:
        rel_path = split_volume_relpath(abs_path, str(best.get("mount_letter") or ""))
    except ValueError:
        return None
    return {**best, "rel_path": rel_path}


def _read_manifest_meta(cp_dir: Path) -> dict[str, Any] | None:
    manifest_path = cp_dir / "disk_manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def refresh_and_remap_volumes(
    db: Database,
    *,
    sync_checkpoints: bool = True,
) -> dict[str, Any]:
    """Detect mounted volumes, remap changed drive letters, mark offline disks, and import newer checkpoints."""
    from zhengli.storage.checkpoint import (
        CHECKPOINT_DIR_NAME,
        MANIFEST_FILENAME,
        import_volume_checkpoint,
    )

    mounted = list_mounted_volumes()
    existing_by_id = {v["volume_id"]: v for v in db.list_volumes()}
    online_ids: set[str] = set()
    remapped_items = 0
    imported_checkpoints = 0
    now = utc_now_iso()

    for vol in mounted:
        vid = str(vol.get("volume_id") or "").strip()
        if not vid:
            continue
        online_ids.add(vid)
        new_mount = normalize_mount_letter(str(vol.get("mount_letter") or ""))
        prev = existing_by_id.get(vid)

        old_mount = ""
        if prev is not None:
            old_mount = normalize_mount_letter(str(prev.get("last_mount_letter") or ""))
            if old_mount and new_mount and _mount_compare_key(old_mount) != _mount_compare_key(new_mount):
                remapped_items += db.remap_volume_mount_letter(vid, old_mount, new_mount)

        upsert_payload: dict[str, Any] = {
            "volume_id": vid,
            "volume_guid": str(vol.get("volume_guid") or ""),
            "serial_number": str(vol.get("serial_number") or ""),
            "fs_type": str(vol.get("fs_type") or ""),
            "total_bytes": int(vol.get("total_bytes") or 0),
            "free_bytes": int(vol.get("free_bytes") or 0),
            "last_mount_letter": new_mount,
            "is_online": True,
            "last_seen_at": now,
        }
        os_label = str(vol.get("label") or "").strip()
        if os_label or not (prev and prev.get("label")):
            upsert_payload["label"] = os_label
        db.upsert_volume(upsert_payload)

        if sync_checkpoints and new_mount:
            candidate_dirs: list[Path] = [Path(new_mount) / CHECKPOINT_DIR_NAME]
            if prev and prev.get("checkpoint_path"):
                prev_cp = str(prev["checkpoint_path"])
                if old_mount and _mount_compare_key(old_mount) != _mount_compare_key(new_mount):
                    try:
                        rel_cp = split_volume_relpath(Path(prev_cp), old_mount)
                        remapped_cp = join_volume_path(new_mount, rel_cp)
                        if remapped_cp not in candidate_dirs:
                            candidate_dirs.append(remapped_cp)
                    except ValueError:
                        pass
                prev_cp_path = Path(prev_cp)
                if prev_cp_path not in candidate_dirs:
                    candidate_dirs.append(prev_cp_path)

            for cp_dir in candidate_dirs:
                try:
                    if not (cp_dir / MANIFEST_FILENAME).is_file():
                        continue
                    manifest = _read_manifest_meta(cp_dir)
                    if not manifest:
                        continue
                    manifest_vid = str(manifest.get("volume_id") or "").strip()
                    if manifest_vid and manifest_vid != vid:
                        continue
                    manifest_ts = str(manifest.get("synced_at") or manifest.get("updated_at") or "")
                    db_synced = str((prev or {}).get("checkpoint_synced_at") or "")
                    db_files = int((prev or {}).get("files_indexed") or 0)
                    manifest_items = int(manifest.get("exported_items") or 0)

                    should_import = (
                        prev is None
                        or not db_synced
                        or (bool(manifest_ts) and manifest_ts > db_synced)
                        or (db_files == 0 and manifest_items > 0)
                    )
                    if should_import:
                        imp = import_volume_checkpoint(db, cp_dir, current_mount_letter=new_mount)
                        if imp.get("ok"):
                            imported_checkpoints += 1
                    break
                except OSError:
                    continue

    db.mark_offline_volumes(online_ids)
    return {
        "volumes": db.list_volumes(),
        "remapped_items": remapped_items,
        "imported_checkpoints": imported_checkpoints,
    }
