"""Transactional file move/copy executor with cross-drive checksum verify and 1-click Undo."""

from __future__ import annotations

import ctypes
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from send2trash import send2trash

from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.storage.checkpoint import export_volume_checkpoint
from zhengli.storage.volumes import identify_volume_for_path, split_volume_relpath
from zhengli.taxonomy import render_destination_path
from zhengli.utils import (
    compute_sha256,
    is_same_volume,
    is_subpath,
    to_long_path,
    unique_destination_path,
)

VALID_CONFLICT_POLICIES = frozenset({"rename_new", "skip", "keep_newer", "keep_larger"})

_WINDOWS_EPOCH_DIFF_100NS = 116_444_736_000_000_000
_FILE_WRITE_ATTRIBUTES = 0x00000100
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_MTIME_TOLERANCE_NS = 2_000_000  # 2 ms tolerance across NTFS/exFAT/FAT32


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", ctypes.c_uint32),
        ("dwHighDateTime", ctypes.c_uint32),
    ]


def _ns_to_filetime(ns: int) -> _FILETIME:
    ticks = (int(ns) // 100) + _WINDOWS_EPOCH_DIFF_100NS
    if ticks < 0:
        ticks = 0
    return _FILETIME(ticks & 0xFFFFFFFF, (ticks >> 32) & 0xFFFFFFFF)


def _stat_ctime_ns(st: os.stat_result) -> int:
    birthtime_ns = getattr(st, "st_birthtime_ns", None)
    if birthtime_ns is not None:
        return int(birthtime_ns)
    return int(st.st_ctime_ns)


def _set_windows_file_times(
    dst_lp: str,
    *,
    ctime_ns: int | None,
    atime_ns: int | None,
    mtime_ns: int | None,
) -> bool:
    if os.name != "nt":
        return False
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    if kernel32 is None:
        return False

    create_file_w = kernel32.CreateFileW
    set_file_time = kernel32.SetFileTime
    close_handle = kernel32.CloseHandle

    cfunc_type = getattr(ctypes, "_CFuncPtr", ())
    if cfunc_type and isinstance(create_file_w, cfunc_type):
        create_file_w.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        create_file_w.restype = ctypes.c_void_p
    if cfunc_type and isinstance(set_file_time, cfunc_type):
        set_file_time.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        set_file_time.restype = ctypes.c_int
    if cfunc_type and isinstance(close_handle, cfunc_type):
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int

    invalid_handle = ctypes.c_void_p(-1).value
    handle = create_file_w(
        dst_lp,
        _FILE_WRITE_ATTRIBUTES,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if not handle or handle == invalid_handle:
        return False
    try:
        ft_c = _ns_to_filetime(ctime_ns) if ctime_ns is not None else None
        ft_a = _ns_to_filetime(atime_ns) if atime_ns is not None else None
        ft_m = _ns_to_filetime(mtime_ns) if mtime_ns is not None else None
        ok = set_file_time(
            handle,
            ctypes.byref(ft_c) if ft_c is not None else None,
            ctypes.byref(ft_a) if ft_a is not None else None,
            ctypes.byref(ft_m) if ft_m is not None else None,
        )
        return bool(ok)
    finally:
        close_handle(handle)


def preserve_file_timestamps(
    src_stat: os.stat_result,
    dst: Path,
    *,
    preserve_mtime: bool = True,
    preserve_ctime: bool = True,
) -> dict[str, bool]:
    """Restore atime/mtime via os.utime and Windows ctime/mtime via Win32 CreateFileW + SetFileTime."""
    dst_lp = to_long_path(dst)
    mtime_ok = False
    ctime_ok = False

    if preserve_mtime:
        try:
            os.utime(dst_lp, ns=(src_stat.st_atime_ns, src_stat.st_mtime_ns))
            mtime_ok = True
        except OSError:
            mtime_ok = False

    if os.name == "nt" and (preserve_ctime or preserve_mtime):
        src_ctime_ns = _stat_ctime_ns(src_stat)
        win_ok = _set_windows_file_times(
            dst_lp,
            ctime_ns=src_ctime_ns if preserve_ctime else None,
            atime_ns=src_stat.st_atime_ns if preserve_mtime else None,
            mtime_ns=src_stat.st_mtime_ns if preserve_mtime else None,
        )
        if win_ok:
            if preserve_mtime:
                mtime_ok = True
            if preserve_ctime:
                ctime_ok = True

    try:
        dst_stat = os.stat(dst_lp)
        if preserve_mtime:
            mtime_ok = abs(dst_stat.st_mtime_ns - src_stat.st_mtime_ns) <= _MTIME_TOLERANCE_NS
        if preserve_ctime and os.name == "nt":
            ctime_ok = abs(_stat_ctime_ns(dst_stat) - _stat_ctime_ns(src_stat)) <= _MTIME_TOLERANCE_NS
    except OSError:
        pass

    return {"mtime": mtime_ok, "ctime": ctime_ok}


def _resolve_volume_binding(
    db: Database,
    target_path: Path,
    existing_volume_id: str = "",
    existing_rel_path: str = "",
) -> tuple[str, str]:
    """Compute (volume_id, rel_path) for `target_path`, preferring known DB volume mount roots."""
    if existing_volume_id:
        vol = db.get_volume(existing_volume_id)
        if vol and vol.get("last_mount_letter"):
            try:
                rel = split_volume_relpath(target_path, str(vol["last_mount_letter"]))
                return existing_volume_id, rel
            except ValueError:
                pass
    try:
        ident = identify_volume_for_path(target_path)
        if ident and ident.get("volume_id"):
            return str(ident["volume_id"]), str(ident.get("rel_path") or "")
    except Exception:
        pass
    return existing_volume_id, existing_rel_path


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(to_long_path(path)):
        for fname in files:
            try:
                total += os.path.getsize(os.path.join(root, fname))
            except OSError:
                pass
    return total


def _check_free_space(src: Path, dst: Path, *, required_bytes: int | None = None) -> None:
    """Verify destination volume has enough free space before copying bytes across/within volumes."""
    if required_bytes is None:
        src_lp = to_long_path(src)
        if os.path.isdir(src_lp):
            required_bytes = _dir_size_bytes(src)
        else:
            required_bytes = os.path.getsize(src_lp)
    if required_bytes <= 0:
        return

    probe = dst.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.exists():
        return
    usage = shutil.disk_usage(str(probe))
    if usage.free < required_bytes:
        raise OSError(
            f"Insufficient free disk space on destination volume "
            f"({usage.free} bytes free < {required_bytes} bytes required)"
        )


def _resolve_conflict_policy(item: dict[str, Any], override: str | None = None) -> str:
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    raw = str(override or item.get("conflict_policy") or meta.get("conflict_policy") or "rename_new").strip().lower()
    return raw if raw in VALID_CONFLICT_POLICIES else "rename_new"


def _resolve_destination_with_policy(
    src: Path,
    planned_dst: Path,
    policy: str,
    reserved: set[str],
    *,
    is_project_dir: bool = False,
) -> tuple[Path | None, str]:
    """Apply conflict policy when planned_dst already exists or is reserved in this batch."""
    norm_key = os.path.normcase(os.path.abspath(str(planned_dst)))
    dst_lp = to_long_path(planned_dst)
    exists_on_disk = os.path.exists(dst_lp)
    is_taken = norm_key in reserved or exists_on_disk

    if not is_taken:
        reserved.add(norm_key)
        return planned_dst, ""

    if policy == "rename_new":
        return unique_destination_path(planned_dst, reserved=reserved), ""

    if policy == "skip":
        return None, "Destination already exists (conflict_policy=skip)"

    if not exists_on_disk:
        return unique_destination_path(planned_dst, reserved=reserved), ""

    src_lp = to_long_path(src)
    dst_is_dir = os.path.isdir(dst_lp)

    if policy == "keep_newer":
        src_mtime = os.stat(src_lp).st_mtime_ns
        dst_mtime = os.stat(dst_lp).st_mtime_ns
        if src_mtime > dst_mtime:
            if is_project_dir or dst_is_dir:
                return unique_destination_path(planned_dst, reserved=reserved), ""
            reserved.add(norm_key)
            return planned_dst, ""
        return None, "Existing destination is newer or equal (conflict_policy=keep_newer)"

    if policy == "keep_larger":
        src_size = _dir_size_bytes(src) if is_project_dir else os.path.getsize(src_lp)
        dst_size = _dir_size_bytes(planned_dst) if dst_is_dir else os.path.getsize(dst_lp)
        if src_size > dst_size:
            if is_project_dir or dst_is_dir:
                return unique_destination_path(planned_dst, reserved=reserved), ""
            reserved.add(norm_key)
            return planned_dst, ""
        return None, "Existing destination is larger or equal (conflict_policy=keep_larger)"

    return unique_destination_path(planned_dst, reserved=reserved), ""


def _copy_file_verified(src: Path, dst: Path, expected_sha256: str | None = None) -> str:
    """Copy src -> temp sibling -> verify SHA-256 -> atomic rename to dst."""
    src_lp = to_long_path(src)
    _check_free_space(src, dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_hash = expected_sha256 or compute_sha256(src)
    tmp_path = dst.parent / f".{dst.name}.{uuid.uuid4().hex[:8]}.zhengli_tmp"
    tmp_lp = to_long_path(tmp_path)
    try:
        shutil.copy2(src_lp, tmp_lp)
        dst_hash = compute_sha256(tmp_path)
        if dst_hash != src_hash:
            raise OSError(f"Checksum mismatch after copy ({dst_hash[:12]} != {src_hash[:12]})")
        os.replace(tmp_lp, to_long_path(dst))
        return src_hash
    except Exception:
        if os.path.exists(tmp_lp):
            try:
                os.unlink(tmp_lp)
            except OSError:
                pass
        raise


def _move_file_safe(src: Path, dst: Path, expected_sha256: str | None = None) -> str:
    """Atomic rename on same volume; checksum-verified copy+delete across volumes."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if is_same_volume(src, dst):
        os.replace(to_long_path(src), to_long_path(dst))
        return expected_sha256 or ""
    verified_hash = _copy_file_verified(src, dst, expected_sha256=expected_sha256)
    os.unlink(to_long_path(src))
    return verified_hash


def _move_dir_safe(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if is_same_volume(src, dst):
        os.replace(to_long_path(src), to_long_path(dst))
    else:
        _check_free_space(src, dst)
        shutil.copytree(to_long_path(src), to_long_path(dst), symlinks=True)
        shutil.rmtree(to_long_path(src))


def _compute_sidecar_dst(sidecar_src: Path, primary_src: Path, primary_dst: Path, reserved: set[str]) -> Path:
    """Keep paired sidecars adjacent to primary_dst, renaming stem if primary was renamed."""
    old_stem = primary_src.stem
    new_stem = primary_dst.stem
    sc_name = sidecar_src.name
    if old_stem != new_stem and sc_name.lower().startswith(old_stem.lower()):
        remainder = sc_name[len(old_stem) :]
        # Handle double-extension like IMG_001.CR3.xmp -> new_stem.CR3.xmp
        target_name = f"{new_stem}{remainder}"
    else:
        target_name = sc_name
    return unique_destination_path(primary_dst.parent / target_name, reserved=reserved)


def _cleanup_empty_parents(start_dir: Path, stop_roots: list[Path]) -> list[str]:
    """Remove empty parent directories strictly inside stop_roots; return removed paths."""
    removed: list[str] = []
    cur = start_dir.resolve()
    stops = [r.resolve() for r in stop_roots if r]
    while True:
        if cur == cur.parent:
            break
        if any(os.path.normcase(str(cur)) == os.path.normcase(str(s)) for s in stops):
            break
        # Never climb above all configured stop roots if stop roots were provided
        if stops and not any(is_subpath(cur, s) for s in stops):
            break
        try:
            with os.scandir(to_long_path(cur)) as it:
                if any(True for _ in it):
                    break
            os.rmdir(to_long_path(cur))
            removed.append(str(cur))
            cur = cur.parent
        except OSError:
            break
    return removed


def _resolve_stop_roots(db: Database, item: dict[str, Any]) -> list[Path]:
    roots: list[Path] = []
    job_id = item.get("job_id")
    if job_id:
        job = db.get_job(job_id)
        if job and job.get("source_dir"):
            roots.append(Path(job["source_dir"]))
    for wf in db.list_watched_folders():
        roots.append(Path(wf["source_dir"]))
    return roots


def execute_items(
    db: Database,
    config_store: ConfigStore,
    item_ids: list[str],
    *,
    source: str = "manual",
    action_override: str | None = None,
    job_id: str | None = None,
    conflict_policy_override: str | None = None,
    preserve_mtime: bool = True,
    preserve_ctime: bool = True,
    archive_mode: str | None = None,
    sync_disk_memory: bool = True,
) -> dict[str, Any]:
    """Execute move/copy/tag_only operations for selected file items with timestamp preservation and Undo ledger."""
    settings: AppSettings = config_store.load_settings()
    taxonomy = config_store.load_taxonomy()
    items = db.list_items_by_ids(item_ids)
    if not items:
        return {
            "batch_id": "",
            "total": 0,
            "succeeded": 0,
            "failed": 0,
            "skipped": 0,
            "timestamps_preserved": 0,
            "checkpoint_synced": None,
            "transactions": [],
        }

    batch_id = db.create_batch(len(items), source=source, job_id=job_id)
    reserved: set[str] = set()
    succeeded = 0
    failed = 0
    skipped = 0
    timestamps_preserved = 0
    touched_volumes: dict[str, Path] = {}
    txs: list[dict[str, Any]] = []

    mode_action_map = {
        "in_place": "move",
        "move_new": "move",
        "copy_new": "copy",
        "tag_only": "tag_only",
    }
    mode_action = mode_action_map.get((archive_mode or "").strip().lower())

    job_source_cache: dict[str, Path | None] = {}

    def _preferred_fallback_dir(item_obj: dict[str, Any], default_dir: Path) -> Path:
        item_job_id = str(item_obj.get("job_id") or job_id or "").strip()
        if item_job_id:
            if item_job_id not in job_source_cache:
                job_row = db.get_job(item_job_id)
                src_dir_str = str((job_row or {}).get("source_dir") or "").strip()
                cand = Path(src_dir_str) if src_dir_str else None
                job_source_cache[item_job_id] = cand if (cand is not None and cand.is_dir()) else None
            cached = job_source_cache[item_job_id]
            if cached is not None and is_same_volume(cached, default_dir):
                return cached
        return default_dir

    def _record_touched_volume(vid: str, fallback_dir: Path) -> None:
        if vid and vid not in touched_volumes:
            touched_volumes[vid] = fallback_dir

    for item in items:
        src = Path(item["current_path"])
        raw_action = (
            action_override
            or mode_action
            or item.get("planned_action")
            or settings.default_action
            or "move"
        ).strip().lower()
        action = (
            raw_action
            if raw_action in ("move", "copy", "skip", "quarantine", "trash", "tag_only")
            else "move"
        )
        item_vol_id = str(item.get("volume_id") or "")
        item_rel_path = str(item.get("rel_path") or "")

        if action == "skip":
            skipped += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                item.get("destination_path", ""),
                "skip",
                sha256=item.get("sha256", ""),
                original_name=item["original_name"],
                status="skipped",
                error_message="Skipped by rule action_mode=skip",
            )
            db.update_file_item(item["id"], status="skipped", error_message="")
            txs.append(tx)
            continue

        if action == "tag_only":
            succeeded += 1
            timestamps_preserved += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                str(src),
                "tag_only",
                sha256=item.get("sha256", ""),
                original_name=item["original_name"],
                status="applied",
            )
            db.update_file_item(
                item["id"],
                destination_path=str(src),
                planned_action="tag_only",
                status="executed",
                error_message="",
            )
            _record_touched_volume(item_vol_id, _preferred_fallback_dir(item, src.parent))
            txs.append(tx)
            continue

        if not os.path.exists(to_long_path(src)):
            failed += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                item.get("destination_path", ""),
                action,
                sha256=item.get("sha256", ""),
                original_name=item["original_name"],
                status="failed",
                error_message="Source file no longer exists on disk",
            )
            db.update_file_item(item["id"], status="error", error_message="Source file missing")
            txs.append(tx)
            continue

        if action == "trash":
            sidecars_trashed: list[dict[str, str]] = []
            try:
                send2trash(str(src))
                for sc_str in item.get("sidecars", []):
                    if os.path.exists(sc_str):
                        send2trash(sc_str)
                        sidecars_trashed.append({"src": sc_str, "dst": "<RECYCLE_BIN>"})
                succeeded += 1
                tx = db.record_transaction(
                    batch_id,
                    item["id"],
                    str(src),
                    "<RECYCLE_BIN>",
                    "trash",
                    sha256=item.get("sha256", ""),
                    original_name=item["original_name"],
                    sidecars_moved=sidecars_trashed,
                    status="applied",
                )
                db.update_file_item(item["id"], status="trashed", error_message="")
                txs.append(tx)
            except Exception as exc:
                failed += 1
                tx = db.record_transaction(
                    batch_id,
                    item["id"],
                    str(src),
                    "<RECYCLE_BIN>",
                    "trash",
                    sha256=item.get("sha256", ""),
                    original_name=item["original_name"],
                    sidecars_moved=sidecars_trashed,
                    status="failed",
                    error_message=str(exc),
                )
                db.update_file_item(item["id"], status="error", error_message=str(exc))
                txs.append(tx)
            continue

        if action == "quarantine":
            dup_folder_name = taxonomy.special.duplicates(settings.output_language)
            base = Path(settings.destination_root) if settings.destination_root else src.parent
            planned_dst = base / dup_folder_name / src.name
        else:
            raw_dst_str = (item.get("destination_path") or "").strip()
            if raw_dst_str:
                planned_dst = Path(raw_dst_str)
            else:
                dest_root = (
                    Path(settings.destination_root)
                    if settings.destination_root
                    else src.parent / "_Organized"
                )
                meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
                planned_dst = render_destination_path(
                    dest_root,
                    taxonomy,
                    item.get("category_id"),
                    item.get("subcategory_id"),
                    item["original_name"],
                    item.get("ext", ""),
                    lang=settings.output_language,
                    captured_at=item.get("captured_at"),
                    mtime_ns=item.get("mtime_ns"),
                    suggested_filename=item.get("suggested_filename"),
                    force_rename=item.get("rename_enabled"),
                    metadata=meta,
                    is_project_dir=bool(item.get("is_project_dir")),
                    tags=item.get("tags") if isinstance(item.get("tags"), list) else None,
                    source_path=item.get("source_path") or str(src),
                    size_bytes=item.get("size_bytes"),
                    duration_sec=item.get("duration_sec"),
                    media_kind=item.get("media_kind"),
                    captures=meta.get("rule_captures") if isinstance(meta.get("rule_captures"), dict) else None,
                    template_override=meta.get("rule_dest_template") or None,
                    rename_template_override=meta.get("rule_rename_template") or None,
                )

        # Already at exact destination path? Skip gracefully.
        if os.path.normcase(os.path.abspath(str(src))) == os.path.normcase(
            os.path.abspath(str(planned_dst))
        ):
            succeeded += 1
            timestamps_preserved += 1
            db.update_file_item(
                item["id"],
                destination_path=str(planned_dst),
                status="executed",
                error_message="",
            )
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                str(planned_dst),
                action,
                sha256=item.get("sha256", ""),
                original_name=item["original_name"],
                status="applied",
            )
            _record_touched_volume(item_vol_id, _preferred_fallback_dir(item, src.parent))
            txs.append(tx)
            continue

        conflict_policy = _resolve_conflict_policy(item, override=conflict_policy_override)
        final_dst, skip_reason = _resolve_destination_with_policy(
            src,
            planned_dst,
            conflict_policy,
            reserved,
            is_project_dir=bool(item.get("is_project_dir")),
        )
        if final_dst is None:
            skipped += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                str(planned_dst),
                action,
                sha256=item.get("sha256", ""),
                original_name=item["original_name"],
                status="skipped",
                error_message=skip_reason,
            )
            db.update_file_item(item["id"], status="skipped", error_message=skip_reason)
            txs.append(tx)
            continue

        sidecars_moved: list[dict[str, str]] = []
        cleaned_dirs: list[str] = []

        try:
            # Capture source stat BEFORE move/copy for exact mtime & Win32 ctime preservation.
            src_stat = os.stat(to_long_path(src))

            # Pre-flight cross-volume / copy free-space check covering primary + sidecars.
            needs_copy_bytes = action == "copy" or not is_same_volume(src, final_dst)
            if needs_copy_bytes:
                total_needed = (
                    _dir_size_bytes(src)
                    if item.get("is_project_dir")
                    else os.path.getsize(to_long_path(src))
                )
                for sc_str in item.get("sidecars", []):
                    sc_lp = to_long_path(Path(sc_str))
                    if os.path.exists(sc_lp) and os.path.isfile(sc_lp):
                        total_needed += os.path.getsize(sc_lp)
                _check_free_space(src, final_dst, required_bytes=total_needed)

            sha = item.get("sha256", "")
            if item.get("is_project_dir"):
                if action == "copy":
                    final_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(to_long_path(src), to_long_path(final_dst), symlinks=True)
                else:
                    _move_dir_safe(src, final_dst)
                ts_res = preserve_file_timestamps(
                    src_stat,
                    final_dst,
                    preserve_mtime=preserve_mtime,
                    preserve_ctime=preserve_ctime,
                )
                new_dst_stat = os.stat(to_long_path(final_dst))
                mtime_verified = (
                    (not preserve_mtime)
                    or abs(new_dst_stat.st_mtime_ns - src_stat.st_mtime_ns) <= _MTIME_TOLERANCE_NS
                )
                ctime_verified = (not preserve_ctime) or os.name != "nt" or ts_res.get("ctime", False)
                if mtime_verified and ctime_verified:
                    timestamps_preserved += 1
            else:
                if action == "copy":
                    sha = _copy_file_verified(src, final_dst, expected_sha256=sha or None)
                else:
                    sha = _move_file_safe(src, final_dst, expected_sha256=sha or None)

                ts_res = preserve_file_timestamps(
                    src_stat,
                    final_dst,
                    preserve_mtime=preserve_mtime,
                    preserve_ctime=preserve_ctime,
                )
                new_dst_stat = os.stat(to_long_path(final_dst))
                mtime_verified = (
                    (not preserve_mtime)
                    or abs(new_dst_stat.st_mtime_ns - src_stat.st_mtime_ns) <= _MTIME_TOLERANCE_NS
                )
                if not mtime_verified:
                    ts_res = preserve_file_timestamps(
                        src_stat,
                        final_dst,
                        preserve_mtime=preserve_mtime,
                        preserve_ctime=preserve_ctime,
                    )
                    new_dst_stat = os.stat(to_long_path(final_dst))
                    mtime_verified = (
                        abs(new_dst_stat.st_mtime_ns - src_stat.st_mtime_ns) <= _MTIME_TOLERANCE_NS
                    )
                ctime_verified = (not preserve_ctime) or os.name != "nt" or ts_res.get("ctime", False)
                if mtime_verified and ctime_verified:
                    timestamps_preserved += 1

                # Move/copy paired sidecars together (preserving each sidecar's timestamps)
                new_sidecars: list[str] = []
                for sc_str in item.get("sidecars", []):
                    sc_src = Path(sc_str)
                    if not os.path.exists(to_long_path(sc_src)):
                        continue
                    sc_stat = os.stat(to_long_path(sc_src))
                    sc_dst = _compute_sidecar_dst(sc_src, src, final_dst, reserved)
                    if action == "copy":
                        _copy_file_verified(sc_src, sc_dst)
                        new_sidecars.append(str(sc_src))
                    else:
                        _move_file_safe(sc_src, sc_dst)
                        new_sidecars.append(str(sc_dst))
                    preserve_file_timestamps(
                        sc_stat,
                        sc_dst,
                        preserve_mtime=preserve_mtime,
                        preserve_ctime=preserve_ctime,
                    )
                    sidecars_moved.append({"src": str(sc_src), "dst": str(sc_dst)})

                if action in ("move", "quarantine") and settings.cleanup_empty_dirs:
                    cleaned_dirs = _cleanup_empty_parents(src.parent, _resolve_stop_roots(db, item))

                if sidecars_moved:
                    db.update_file_item(item["id"], sidecars=new_sidecars)

            succeeded += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                str(final_dst),
                action,
                sha256=sha,
                original_name=item["original_name"],
                sidecars_moved=sidecars_moved,
                cleaned_dirs=cleaned_dirs,
                status="applied",
            )
            new_status = "quarantined" if action == "quarantine" else "executed"
            update_payload: dict[str, Any] = {
                "current_path": str(final_dst) if action in ("move", "quarantine") else str(src),
                "destination_path": str(final_dst),
                "sha256": sha or item.get("sha256", ""),
                "status": new_status,
                "error_message": "",
            }
            if action in ("move", "quarantine"):
                new_vid, new_rel = _resolve_volume_binding(
                    db,
                    final_dst,
                    existing_volume_id=item_vol_id,
                    existing_rel_path=item_rel_path,
                )
                if new_vid:
                    update_payload["volume_id"] = new_vid
                    _record_touched_volume(new_vid, _preferred_fallback_dir(item, final_dst.parent))
                if new_rel:
                    update_payload["rel_path"] = new_rel
                if item_vol_id and item_vol_id != new_vid:
                    _record_touched_volume(item_vol_id, _preferred_fallback_dir(item, src.parent))
            else:
                _record_touched_volume(item_vol_id, _preferred_fallback_dir(item, src.parent))

            db.update_file_item(item["id"], **update_payload)
            txs.append(tx)
        except Exception as exc:
            failed += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                str(final_dst),
                action,
                sha256=item.get("sha256", ""),
                original_name=item["original_name"],
                sidecars_moved=sidecars_moved,
                status="failed",
                error_message=str(exc),
            )
            db.update_file_item(item["id"], status="error", error_message=str(exc))
            txs.append(tx)

    db.finalize_batch(batch_id, succeeded, failed)

    checkpoint_synced: dict[str, Any] | None = None
    if sync_disk_memory and settings.disk_checkpoint_enabled and touched_volumes:
        synced_vols: dict[str, Any] = {}
        for vid, fb_dir in touched_volumes.items():
            if db.get_volume(vid) is None:
                continue
            try:
                synced_vols[vid] = export_volume_checkpoint(db, vid, fallback_dir=fb_dir)
            except Exception as exc:
                synced_vols[vid] = {
                    "ok": False,
                    "checkpoint_dir": "",
                    "exported_items": 0,
                    "synced_at": "",
                    "error": str(exc),
                }
        if synced_vols:
            checkpoint_synced = {
                "ok": all(bool(r.get("ok")) for r in synced_vols.values()),
                "exported_items": sum(int(r.get("exported_items") or 0) for r in synced_vols.values()),
                "volumes": synced_vols,
            }
            if len(synced_vols) == 1:
                only = next(iter(synced_vols.values()))
                checkpoint_synced["checkpoint_dir"] = only.get("checkpoint_dir", "")
                checkpoint_synced["synced_at"] = only.get("synced_at", "")
                checkpoint_synced["error"] = only.get("error", "")

    return {
        "batch_id": batch_id,
        "total": len(items),
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
        "timestamps_preserved": timestamps_preserved,
        "checkpoint_synced": checkpoint_synced,
        "transactions": txs,
    }


def resolve_same_volume_quarantine_dir(
    src: Path,
    fallback_root: Path,
    batch_id: str,
    *,
    quarantine_root_override: Path | None = None,
) -> Path:
    """Resolve a writable same-volume quarantine directory for `batch_id`, falling back on error."""
    override_root: Path | None = None
    if quarantine_root_override is not None:
        override_root = Path(quarantine_root_override)
    elif env_q := os.environ.get("ZHENGLI_QUARANTINE_DIR", "").strip():
        override_root = Path(env_q)

    candidate: Path | None = None
    if override_root is not None:
        candidate = override_root / batch_id
    elif src.anchor:
        candidate = Path(src.anchor) / ".zhengli-quarantine" / batch_id

    if candidate is not None:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except (PermissionError, OSError):
            pass

    fallback = Path(fallback_root) / "quarantine" / batch_id
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _norm_exec_path(raw: str | Path) -> str:
    resolved = os.path.realpath(os.path.abspath(str(raw)))
    if os.name == "nt":
        drive, tail = os.path.splitdrive(resolved)
        if drive and tail in ("", "\\", "/"):
            return f"{drive}\\"
        return resolved.rstrip("\\/")
    if resolved == "/":
        return "/"
    return resolved.rstrip("/")


def _is_under_dir(path_str: str, norm_dir_key: str) -> bool:
    key = os.path.normcase(_norm_exec_path(path_str))
    if key == norm_dir_key:
        return True
    sep = "\\" if os.name == "nt" else "/"
    prefix = norm_dir_key if norm_dir_key.endswith(sep) else norm_dir_key + sep
    return key.startswith(prefix)


def quarantine_batch(
    db: Database,
    config_store: ConfigStore,
    item_ids: list[str],
    *,
    dest_root: Path | None = None,
    source: str = "dedup_batch",
    same_volume: bool = True,
    preserve_timestamps: bool = True,
    quarantine_root_override: Path | None = None,
) -> dict[str, Any]:
    """Reversibly move multiple duplicate files into same-volume quarantine (or legacy folder) as one undoable batch."""
    items = db.list_items_by_ids(item_ids)
    if not items:
        return {
            "batch_id": "",
            "total": 0,
            "succeeded": 0,
            "failed": 0,
            "quarantine_paths": [],
            "transactions": [],
        }

    settings = config_store.load_settings()
    taxonomy = config_store.load_taxonomy()
    dup_folder_name = taxonomy.special.duplicates(settings.output_language)
    fallback_root = Path(settings.destination_root) if settings.destination_root else config_store.data_dir
    use_same_volume = same_volume and (dest_root is None or quarantine_root_override is not None)
    batch_id = db.create_batch(len(items), source=source, mode="quarantine")
    reserved: set[str] = set()
    qdir_cache: dict[str, Path] = {}
    quarantine_paths: list[str] = []
    succeeded = 0
    failed = 0
    txs: list[dict[str, Any]] = []

    for item in items:
        src = Path(item["current_path"])
        if item.get("status") in ("quarantined", "trashed") or not os.path.exists(to_long_path(src)):
            failed += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                "",
                "quarantine",
                sha256=item.get("sha256", ""),
                original_name=item["original_name"],
                status="failed",
                error_message="File missing or already quarantined/trashed",
            )
            txs.append(tx)
            continue

        if use_same_volume:
            anchor_key = os.path.normcase(src.anchor or str(fallback_root))
            qdir = qdir_cache.get(anchor_key)
            if qdir is None:
                qdir = resolve_same_volume_quarantine_dir(
                    src,
                    fallback_root,
                    batch_id,
                    quarantine_root_override=quarantine_root_override,
                )
                qdir_cache[anchor_key] = qdir
                if str(qdir) not in quarantine_paths:
                    quarantine_paths.append(str(qdir))
            dst = unique_destination_path(qdir / src.name, reserved=reserved)
        else:
            base = dest_root or (
                Path(settings.destination_root) if settings.destination_root else src.parent
            )
            q_folder = base / dup_folder_name
            if str(q_folder) not in quarantine_paths:
                quarantine_paths.append(str(q_folder))
            dst = unique_destination_path(q_folder / src.name, reserved=reserved)

        sidecars_moved: list[dict[str, str]] = []
        try:
            src_stat = os.stat(to_long_path(src))
            sha = _move_file_safe(src, dst, expected_sha256=item.get("sha256") or None)
            if preserve_timestamps:
                preserve_file_timestamps(src_stat, dst, preserve_mtime=True, preserve_ctime=True)
            new_sidecars: list[str] = []
            for sc_str in item.get("sidecars", []):
                sc_src = Path(sc_str)
                if os.path.exists(to_long_path(sc_src)):
                    sc_stat = os.stat(to_long_path(sc_src))
                    sc_dst = _compute_sidecar_dst(sc_src, src, dst, reserved)
                    _move_file_safe(sc_src, sc_dst)
                    if preserve_timestamps:
                        preserve_file_timestamps(sc_stat, sc_dst, preserve_mtime=True, preserve_ctime=True)
                    sidecars_moved.append({"src": str(sc_src), "dst": str(sc_dst)})
                    new_sidecars.append(str(sc_dst))
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                str(dst),
                "quarantine",
                sha256=sha or item.get("sha256", ""),
                original_name=item["original_name"],
                sidecars_moved=sidecars_moved,
                status="applied",
                meta={
                    "size_bytes": int(item.get("size_bytes") or src_stat.st_size),
                    "orig_mtime_ns": int(src_stat.st_mtime_ns),
                    "orig_atime_ns": int(src_stat.st_atime_ns),
                    "orig_ctime_ns": _stat_ctime_ns(src_stat),
                },
            )
            db.update_file_item(
                item["id"],
                current_path=str(dst),
                destination_path=str(dst),
                sidecars=new_sidecars if sidecars_moved else item.get("sidecars", []),
                status="quarantined",
                error_message="",
            )
            succeeded += 1
            txs.append(tx)
        except Exception as exc:
            failed += 1
            tx = db.record_transaction(
                batch_id,
                item["id"],
                str(src),
                str(dst),
                "quarantine",
                status="failed",
                error_message=str(exc),
            )
            txs.append(tx)

    db.finalize_batch(batch_id, succeeded, failed)
    return {
        "batch_id": batch_id,
        "total": len(items),
        "succeeded": succeeded,
        "failed": failed,
        "quarantine_paths": quarantine_paths,
        "transactions": txs,
    }


def quarantine_folder_batch(
    db: Database,
    config_store: ConfigStore,
    dir_paths: list[str],
    *,
    same_volume: bool = True,
    quarantine_root_override: Path | None = None,
) -> dict[str, Any]:
    """Atomically quarantine duplicate directories and update all descendant DB file_items."""
    seen_keys: set[str] = set()
    clean_dirs: list[Path] = []
    for raw in dir_paths:
        s = str(raw or "").strip()
        if not s:
            continue
        norm_p = _norm_exec_path(s)
        key = os.path.normcase(norm_p)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        clean_dirs.append(Path(norm_p))

    if not clean_dirs:
        return {
            "batch_id": "",
            "moved": 0,
            "moved_files": 0,
            "reclaimed_bytes": 0,
            "quarantine_paths": [],
            "errors": [],
        }

    settings = config_store.load_settings()
    taxonomy = config_store.load_taxonomy()
    dup_folder_name = taxonomy.special.duplicates(settings.output_language)
    fallback_root = Path(settings.destination_root) if settings.destination_root else config_store.data_dir
    batch_id = db.create_batch(len(clean_dirs), source="dedup_folder_batch", mode="quarantine_dir")
    reserved: set[str] = set()
    qdir_cache: dict[str, Path] = {}
    quarantine_paths: list[str] = []
    errors: list[str] = []
    moved = 0
    moved_files = 0
    reclaimed_bytes = 0

    with db.session() as conn:
        active_rows = conn.execute(
            """
            SELECT id, current_path, size_bytes
            FROM file_items
            WHERE status NOT IN ('trashed', 'quarantined')
            """
        ).fetchall()
    active_items = [dict(r) for r in active_rows]

    for src_dir in clean_dirs:
        src_lp = to_long_path(src_dir)
        if not os.path.isdir(src_lp):
            msg = f"Directory not found: {src_dir}"
            errors.append(msg)
            db.record_transaction(
                batch_id,
                "",
                str(src_dir),
                "",
                "quarantine_dir",
                original_name=src_dir.name,
                status="failed",
                error_message=msg,
            )
            continue

        if same_volume:
            anchor_key = os.path.normcase(src_dir.anchor or str(fallback_root))
            qdir = qdir_cache.get(anchor_key)
            if qdir is None:
                qdir = resolve_same_volume_quarantine_dir(
                    src_dir,
                    fallback_root,
                    batch_id,
                    quarantine_root_override=quarantine_root_override,
                )
                qdir_cache[anchor_key] = qdir
                if str(qdir) not in quarantine_paths:
                    quarantine_paths.append(str(qdir))
        else:
            qdir = fallback_root / dup_folder_name / batch_id
            qdir.mkdir(parents=True, exist_ok=True)
            if str(qdir) not in quarantine_paths:
                quarantine_paths.append(str(qdir))

        safe_name = src_dir.name or "folder"
        dst_dir = unique_destination_path(qdir / safe_name, reserved=reserved)
        src_key = os.path.normcase(_norm_exec_path(src_dir))
        src_norm_str = _norm_exec_path(src_dir)
        child_items = [it for it in active_items if _is_under_dir(str(it["current_path"]), src_key)]

        try:
            src_stat = os.stat(src_lp)
            dst_dir.parent.mkdir(parents=True, exist_ok=True)
            if is_same_volume(src_dir, dst_dir):
                try:
                    os.replace(src_lp, to_long_path(dst_dir))
                except OSError:
                    _check_free_space(src_dir, dst_dir)
                    shutil.move(src_lp, to_long_path(dst_dir))
            else:
                _check_free_space(src_dir, dst_dir)
                shutil.move(src_lp, to_long_path(dst_dir))

            preserve_file_timestamps(src_stat, dst_dir, preserve_mtime=True, preserve_ctime=True)

            orig_paths: dict[str, str] = {}
            dest_paths: dict[str, str] = {}
            patches: list[tuple[str, dict[str, Any]]] = []
            for it in child_items:
                old_p = _norm_exec_path(str(it["current_path"]))
                rel = os.path.relpath(old_p, src_norm_str)
                new_p = str(dst_dir / rel)
                orig_paths[it["id"]] = str(it["current_path"])
                dest_paths[it["id"]] = new_p
                patches.append(
                    (
                        it["id"],
                        {
                            "current_path": new_p,
                            "destination_path": new_p,
                            "status": "quarantined",
                            "error_message": "",
                        },
                    )
                )
            if patches:
                db.update_file_items_bulk(patches)
                moved_ids = set(orig_paths.keys())
                active_items = [it for it in active_items if it["id"] not in moved_ids]

            dir_bytes = (
                sum(int(it.get("size_bytes") or 0) for it in child_items)
                if child_items
                else _dir_size_bytes(dst_dir)
            )
            db.record_transaction(
                batch_id,
                "",
                str(src_dir),
                str(dst_dir),
                "quarantine_dir",
                original_name=safe_name,
                status="applied",
                meta={
                    "item_ids": [it["id"] for it in child_items],
                    "orig_paths": orig_paths,
                    "dest_paths": dest_paths,
                    "file_count": len(child_items),
                    "total_bytes": dir_bytes,
                    "orig_mtime_ns": int(src_stat.st_mtime_ns),
                    "orig_atime_ns": int(src_stat.st_atime_ns),
                    "orig_ctime_ns": _stat_ctime_ns(src_stat),
                },
            )
            moved += 1
            moved_files += len(child_items)
            reclaimed_bytes += dir_bytes
        except Exception as exc:
            msg = f"{src_dir}: {exc}"
            errors.append(msg)
            db.record_transaction(
                batch_id,
                "",
                str(src_dir),
                str(dst_dir),
                "quarantine_dir",
                original_name=safe_name,
                status="failed",
                error_message=str(exc),
            )

    db.finalize_batch(batch_id, moved, len(errors))
    return {
        "batch_id": batch_id,
        "moved": moved,
        "moved_files": moved_files,
        "reclaimed_bytes": reclaimed_bytes,
        "quarantine_paths": quarantine_paths,
        "errors": errors,
    }


def trash_quarantined_batch(
    db: Database,
    config_store: ConfigStore,
    batch_id: str,
) -> dict[str, Any]:
    """Send all quarantined files/folders in `batch_id` to Windows Recycle Bin via send2trash."""
    _ = config_store
    txs = db.get_batch_transactions(batch_id)
    if not txs:
        raise FileNotFoundError(f"Batch not found or empty: {batch_id}")

    trashed = 0
    reclaimed_bytes = 0
    errors: list[str] = []
    batch_parents: set[Path] = set()

    for tx in txs:
        if tx["status"] != "applied":
            continue
        action = tx["action"]
        if action not in ("quarantine", "quarantine_dir"):
            continue
        target_str = str(tx.get("dst_path") or "").strip()
        if not target_str:
            continue
        target = Path(target_str)
        target_lp = to_long_path(target)
        meta = tx.get("meta") if isinstance(tx.get("meta"), dict) else {}

        if not os.path.exists(target_lp):
            errors.append(f"Quarantined path missing: {target}")
            continue

        try:
            send2trash(str(target))
            batch_parents.add(target.parent)
            if action == "quarantine_dir":
                item_ids = list(meta.get("item_ids") or [])
                if item_ids:
                    db.update_file_items_bulk(
                        [(iid, {"status": "trashed", "error_message": ""}) for iid in item_ids]
                    )
                trashed += int(meta.get("file_count") or len(item_ids) or 1)
                reclaimed_bytes += int(meta.get("total_bytes") or 0)
            else:
                for sc in tx.get("sidecars_moved", []):
                    sc_dst = str(sc.get("dst") or "").strip()
                    if sc_dst and os.path.exists(to_long_path(Path(sc_dst))):
                        send2trash(sc_dst)
                item_bytes = int(meta.get("size_bytes") or 0)
                if tx.get("file_item_id"):
                    existing = db.get_file_item(tx["file_item_id"])
                    if existing and not item_bytes:
                        item_bytes = int(existing.get("size_bytes") or 0)
                    db.update_file_item(tx["file_item_id"], status="trashed", error_message="")
                trashed += 1
                reclaimed_bytes += item_bytes
            db.mark_transaction_status(tx["id"], "trashed")
        except Exception as exc:
            errors.append(f"{target}: {exc}")

    if not errors:
        db.update_batch_status(batch_id, "trashed")

    for parent in batch_parents:
        if parent.name == batch_id:
            try:
                os.rmdir(to_long_path(parent))
            except OSError:
                pass

    return {
        "batch_id": batch_id,
        "trashed": trashed,
        "reclaimed_bytes": reclaimed_bytes,
        "errors": errors,
    }


def quarantine_item(
    db: Database,
    config_store: ConfigStore,
    item_id: str,
    dest_root: Path | None = None,
) -> dict[str, Any]:
    """Reversibly move a duplicate file (and sidecars) into _重复文件 / _Duplicates."""
    item = db.get_file_item(item_id)
    if not item:
        raise FileNotFoundError(f"Item not found: {item_id}")
    src = Path(item["current_path"])
    if not os.path.exists(to_long_path(src)):
        raise FileNotFoundError(f"File does not exist on disk: {src}")

    settings = config_store.load_settings()
    taxonomy = config_store.load_taxonomy()
    dup_folder_name = taxonomy.special.duplicates(settings.output_language)
    base = dest_root or (
        Path(settings.destination_root) if settings.destination_root else src.parent
    )
    reserved: set[str] = set()
    dst = unique_destination_path(base / dup_folder_name / src.name, reserved=reserved)

    batch_id = db.create_batch(1, source="quarantine", mode="quarantine")
    sidecars_moved: list[dict[str, str]] = []
    try:
        sha = _move_file_safe(src, dst, expected_sha256=item.get("sha256") or None)
        new_sidecars: list[str] = []
        for sc_str in item.get("sidecars", []):
            sc_src = Path(sc_str)
            if os.path.exists(to_long_path(sc_src)):
                sc_dst = _compute_sidecar_dst(sc_src, src, dst, reserved)
                _move_file_safe(sc_src, sc_dst)
                sidecars_moved.append({"src": str(sc_src), "dst": str(sc_dst)})
                new_sidecars.append(str(sc_dst))
        tx = db.record_transaction(
            batch_id,
            item["id"],
            str(src),
            str(dst),
            "quarantine",
            sha256=sha or item.get("sha256", ""),
            original_name=item["original_name"],
            sidecars_moved=sidecars_moved,
            status="applied",
        )
        db.finalize_batch(batch_id, 1, 0)
        db.update_file_item(
            item["id"],
            current_path=str(dst),
            destination_path=str(dst),
            sidecars=new_sidecars if sidecars_moved else item.get("sidecars", []),
            status="quarantined",
            error_message="",
        )
        return tx
    except Exception as exc:
        db.record_transaction(
            batch_id,
            item["id"],
            str(src),
            str(dst),
            "quarantine",
            status="failed",
            error_message=str(exc),
        )
        db.finalize_batch(batch_id, 0, 1)
        raise


def trash_item(db: Database, item_id: str) -> dict[str, Any]:
    """Send a file (and sidecars) safely to the Windows Recycle Bin (never permanent unlink)."""
    item = db.get_file_item(item_id)
    if not item:
        raise FileNotFoundError(f"Item not found: {item_id}")
    src = Path(item["current_path"])
    if not os.path.exists(to_long_path(src)):
        raise FileNotFoundError(f"File does not exist on disk: {src}")

    batch_id = db.create_batch(1, source="recycle_bin")
    sidecars_trashed: list[dict[str, str]] = []
    try:
        send2trash(str(src))
        for sc_str in item.get("sidecars", []):
            if os.path.exists(sc_str):
                send2trash(sc_str)
                sidecars_trashed.append({"src": sc_str, "dst": "<RECYCLE_BIN>"})
        tx = db.record_transaction(
            batch_id,
            item["id"],
            str(src),
            "<RECYCLE_BIN>",
            "trash",
            sha256=item.get("sha256", ""),
            original_name=item["original_name"],
            sidecars_moved=sidecars_trashed,
            status="applied",
        )
        db.finalize_batch(batch_id, 1, 0)
        db.update_file_item(item["id"], status="trashed", error_message="")
        return tx
    except Exception as exc:
        db.record_transaction(
            batch_id,
            item["id"],
            str(src),
            "<RECYCLE_BIN>",
            "trash",
            status="failed",
            error_message=str(exc),
        )
        db.finalize_batch(batch_id, 0, 1)
        raise


def undo_transaction(db: Database, tx_id: str) -> dict[str, Any]:
    """Roll back a single applied transaction (file op, mkdir, report, text edit, metadata, or rule)."""
    tx = db.get_transaction(tx_id)
    if not tx:
        raise FileNotFoundError(f"Transaction not found: {tx_id}")
    if tx["status"] != "applied":
        return {"tx_id": tx_id, "ok": False, "reason": f"Transaction status is '{tx['status']}'"}

    action = tx["action"]
    src = Path(tx["src_path"]) if tx["src_path"] else Path()
    dst = Path(tx["dst_path"]) if tx["dst_path"] else Path()
    meta = tx.get("meta") if isinstance(tx.get("meta"), dict) else {}

    if action == "trash":
        return {
            "tx_id": tx_id,
            "ok": False,
            "reason": "Items sent to Windows Recycle Bin must be restored from Recycle Bin.",
        }

    if action == "mcp_call":
        return {
            "tx_id": tx_id,
            "ok": False,
            "reason": "External MCP tool side effects cannot be automatically rolled back by Zhengli.",
        }

    if action == "mkdir":
        dirs = list(meta.get("created_dirs") or ([str(dst)] if str(dst) else []))
        for d in sorted(dirs, key=len, reverse=True):
            dp = to_long_path(Path(d))
            if os.path.isdir(dp):
                try:
                    os.rmdir(dp)
                except OSError:
                    pass
        db.mark_transaction_reverted(tx_id)
        return {"tx_id": tx_id, "ok": True, "restored_path": str(dst)}

    if action == "create_file":
        if dst and os.path.exists(to_long_path(dst)):
            recorded_sha = tx.get("sha256") or ""
            if recorded_sha and compute_sha256(dst) != recorded_sha:
                return {
                    "tx_id": tx_id,
                    "ok": False,
                    "reason": "Created report/file was modified externally after execution; refusing to remove.",
                }
            backup_dir_raw = str(meta.get("backup_dir") or "").strip()
            if backup_dir_raw:
                rev_dir = Path(backup_dir_raw) / "reverted"
                rev_dir.mkdir(parents=True, exist_ok=True)
                target = unique_destination_path(rev_dir / f"{tx_id}_{dst.name}")
                _move_file_safe(dst, target)
            else:
                os.unlink(to_long_path(dst))
        db.mark_transaction_reverted(tx_id)
        return {"tx_id": tx_id, "ok": True, "restored_path": str(dst)}

    if action == "edit_text":
        backup_raw = str(meta.get("backup_path") or "").strip()
        if not backup_raw or not os.path.isfile(to_long_path(Path(backup_raw))):
            return {
                "tx_id": tx_id,
                "ok": False,
                "reason": f"Backup file missing: {backup_raw}",
            }
        target_path = dst if str(dst) else src
        target_path.parent.mkdir(parents=True, exist_ok=True)
        raw_bytes = Path(to_long_path(Path(backup_raw))).read_bytes()
        tmp_path = target_path.with_name(f".zhengli_restore_{tx_id}.tmp")
        with open(to_long_path(tmp_path), "wb") as f:
            f.write(raw_bytes)
        os.replace(to_long_path(tmp_path), to_long_path(target_path))
        orig_mtime_ns = meta.get("orig_mtime_ns")
        orig_atime_ns = meta.get("orig_atime_ns")
        orig_ctime_ns = meta.get("orig_ctime_ns")
        if orig_mtime_ns is not None:
            try:
                os.utime(
                    to_long_path(target_path),
                    ns=(int(orig_atime_ns or orig_mtime_ns), int(orig_mtime_ns)),
                )
            except OSError:
                pass
            if os.name == "nt":
                _set_windows_file_times(
                    to_long_path(target_path),
                    ctime_ns=int(orig_ctime_ns) if orig_ctime_ns is not None else None,
                    atime_ns=int(orig_atime_ns or orig_mtime_ns),
                    mtime_ns=int(orig_mtime_ns),
                )
        db.mark_transaction_reverted(tx_id)
        return {"tx_id": tx_id, "ok": True, "restored_path": str(target_path)}

    if action == "metadata_update":
        before = meta.get("before") if isinstance(meta.get("before"), dict) else {}
        if tx.get("file_item_id") and before:
            db.update_file_item(tx["file_item_id"], **before)
        db.mark_transaction_reverted(tx_id)
        return {"tx_id": tx_id, "ok": True, "restored_path": str(src)}

    if action == "create_rule":
        rule_id = str(meta.get("rule_id") or "").strip()
        if rule_id:
            db.delete_rule(rule_id)
        db.mark_transaction_reverted(tx_id)
        return {"tx_id": tx_id, "ok": True, "restored_path": rule_id}

    if os.path.normcase(os.path.abspath(str(src))) == os.path.normcase(os.path.abspath(str(dst))):
        db.mark_transaction_reverted(tx_id)
        if tx.get("file_item_id"):
            db.update_file_item(tx["file_item_id"], status="needs_review")
        return {"tx_id": tx_id, "ok": True, "restored_path": str(src)}

    if action == "copy":
        if os.path.exists(to_long_path(dst)):
            if os.path.isdir(to_long_path(dst)):
                shutil.rmtree(to_long_path(dst))
            else:
                recorded_sha = tx.get("sha256") or ""
                if recorded_sha and compute_sha256(dst) != recorded_sha:
                    return {
                        "tx_id": tx_id,
                        "ok": False,
                        "reason": "Copied file was modified after execution; refusing to delete.",
                    }
                os.unlink(to_long_path(dst))
        for sc in tx.get("sidecars_moved", []):
            sc_dst = Path(sc["dst"])
            if os.path.exists(to_long_path(sc_dst)):
                os.unlink(to_long_path(sc_dst))
        db.mark_transaction_reverted(tx_id)
        if tx.get("file_item_id"):
            db.update_file_item(tx["file_item_id"], status="needs_review")
        return {"tx_id": tx_id, "ok": True, "restored_path": str(src)}

    if action == "quarantine_dir":
        if not os.path.isdir(to_long_path(dst)):
            return {
                "tx_id": tx_id,
                "ok": False,
                "reason": f"Quarantined folder no longer exists: {dst}",
            }
        src.parent.mkdir(parents=True, exist_ok=True)
        restore_target = unique_destination_path(src) if os.path.exists(to_long_path(src)) else src
        dst_stat = os.stat(to_long_path(dst))
        _move_dir_safe(dst, restore_target)
        orig_mtime_ns = meta.get("orig_mtime_ns")
        orig_atime_ns = meta.get("orig_atime_ns")
        orig_ctime_ns = meta.get("orig_ctime_ns")
        if orig_mtime_ns is not None:
            try:
                os.utime(
                    to_long_path(restore_target),
                    ns=(int(orig_atime_ns or orig_mtime_ns), int(orig_mtime_ns)),
                )
            except OSError:
                pass
            if os.name == "nt":
                _set_windows_file_times(
                    to_long_path(restore_target),
                    ctime_ns=int(orig_ctime_ns) if orig_ctime_ns is not None else None,
                    atime_ns=int(orig_atime_ns or orig_mtime_ns),
                    mtime_ns=int(orig_mtime_ns),
                )
        else:
            preserve_file_timestamps(dst_stat, restore_target, preserve_mtime=True, preserve_ctime=True)

        item_ids = list(meta.get("item_ids") or [])
        orig_paths = meta.get("orig_paths") if isinstance(meta.get("orig_paths"), dict) else {}
        dest_paths = meta.get("dest_paths") if isinstance(meta.get("dest_paths"), dict) else {}
        dst_norm = _norm_exec_path(dst)
        patches: list[tuple[str, dict[str, Any]]] = []
        for iid in item_ids:
            mapped_dst = str(dest_paths.get(iid) or "").strip()
            orig_p = str(orig_paths.get(iid) or "").strip()
            if mapped_dst:
                try:
                    rel = os.path.relpath(_norm_exec_path(mapped_dst), dst_norm)
                    restored_child = str(restore_target / rel)
                except ValueError:
                    restored_child = orig_p or mapped_dst
            else:
                restored_child = orig_p
            patches.append(
                (
                    iid,
                    {
                        "current_path": restored_child,
                        "destination_path": "",
                        "status": "needs_review",
                        "error_message": "",
                    },
                )
            )
        if patches:
            db.update_file_items_bulk(patches)

        if dst.parent.name == tx.get("batch_id"):
            try:
                os.rmdir(to_long_path(dst.parent))
            except OSError:
                pass

        db.mark_transaction_reverted(tx_id)
        return {"tx_id": tx_id, "ok": True, "restored_path": str(restore_target)}

    # Move or quarantine rollback
    if not os.path.exists(to_long_path(dst)):
        return {
            "tx_id": tx_id,
            "ok": False,
            "reason": f"Destination no longer exists: {dst}",
        }

    # Recreate cleaned empty folders in reverse order (top-down).
    for d in reversed(tx.get("cleaned_dirs", [])):
        Path(d).mkdir(parents=True, exist_ok=True)
    src.parent.mkdir(parents=True, exist_ok=True)

    restore_target = unique_destination_path(src) if os.path.exists(to_long_path(src)) else src
    dst_stat = os.stat(to_long_path(dst))
    if os.path.isdir(to_long_path(dst)):
        _move_dir_safe(dst, restore_target)
    else:
        _move_file_safe(dst, restore_target, expected_sha256=tx.get("sha256") or None)
    preserve_file_timestamps(dst_stat, restore_target, preserve_mtime=True, preserve_ctime=True)

    restored_sidecars: list[str] = []
    for sc in tx.get("sidecars_moved", []):
        sc_src = Path(sc["src"])
        sc_dst = Path(sc["dst"])
        if os.path.exists(to_long_path(sc_dst)):
            sc_stat = os.stat(to_long_path(sc_dst))
            sc_src.parent.mkdir(parents=True, exist_ok=True)
            sc_target = unique_destination_path(sc_src) if os.path.exists(to_long_path(sc_src)) else sc_src
            _move_file_safe(sc_dst, sc_target)
            preserve_file_timestamps(sc_stat, sc_target, preserve_mtime=True, preserve_ctime=True)
            restored_sidecars.append(str(sc_target))

    if action == "quarantine":
        orig_mtime_ns = meta.get("orig_mtime_ns")
        orig_atime_ns = meta.get("orig_atime_ns")
        orig_ctime_ns = meta.get("orig_ctime_ns")
        if orig_mtime_ns is not None:
            try:
                os.utime(
                    to_long_path(restore_target),
                    ns=(int(orig_atime_ns or orig_mtime_ns), int(orig_mtime_ns)),
                )
            except OSError:
                pass
            if os.name == "nt":
                _set_windows_file_times(
                    to_long_path(restore_target),
                    ctime_ns=int(orig_ctime_ns) if orig_ctime_ns is not None else None,
                    atime_ns=int(orig_atime_ns or orig_mtime_ns),
                    mtime_ns=int(orig_mtime_ns),
                )
        if dst.parent.name == tx.get("batch_id"):
            try:
                os.rmdir(to_long_path(dst.parent))
            except OSError:
                pass

    db.mark_transaction_reverted(tx_id)
    if tx.get("file_item_id"):
        existing_item = db.get_file_item(tx["file_item_id"]) or {}
        update_fields: dict[str, Any] = {
            "current_path": str(restore_target),
            "original_name": restore_target.name,
            "status": "needs_review",
            "error_message": "",
        }
        if action == "quarantine":
            update_fields["destination_path"] = ""
        restored_vid, restored_rel = _resolve_volume_binding(
            db,
            restore_target,
            existing_volume_id=str(existing_item.get("volume_id") or ""),
            existing_rel_path=str(existing_item.get("rel_path") or ""),
        )
        if restored_vid:
            update_fields["volume_id"] = restored_vid
        if restored_rel:
            update_fields["rel_path"] = restored_rel
        if restored_sidecars:
            update_fields["sidecars"] = restored_sidecars
        db.update_file_item(tx["file_item_id"], **update_fields)
    return {"tx_id": tx_id, "ok": True, "restored_path": str(restore_target)}


def undo_batch(db: Database, batch_id: str) -> dict[str, Any]:
    """Roll back every applied transaction in an execution batch."""
    txs = db.get_batch_transactions(batch_id)
    if not txs:
        raise FileNotFoundError(f"Batch not found or empty: {batch_id}")

    reverted = 0
    failed = 0
    details: list[dict[str, Any]] = []
    for tx in txs:
        if tx["status"] != "applied":
            continue
        res = undo_transaction(db, tx["id"])
        details.append(res)
        if res["ok"]:
            reverted += 1
        else:
            failed += 1

    if failed == 0:
        db.mark_batch_rolled_back(batch_id)
        db.mark_proposals_reverted_by_batch(batch_id)

    return {
        "batch_id": batch_id,
        "reverted": reverted,
        "failed": failed,
        "details": details,
    }
