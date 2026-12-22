"""Portable `.zhengli-disk/` hidden memory pack export, import, and bidirectional sync."""

from __future__ import annotations

import ctypes
import gzip
import json
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zhengli.storage.volumes import (
    join_volume_path,
    normalize_mount_letter,
    split_volume_relpath,
)
from zhengli.utils import utc_now_iso

if TYPE_CHECKING:
    from zhengli.db.database import Database

CHECKPOINT_DIR_NAME = ".zhengli-disk"
MANIFEST_FILENAME = "disk_manifest.json"
CATALOG_FILENAME = "catalog.jsonl.gz"
CHECKPOINT_SCHEMA_VERSION = 1

FILE_ATTRIBUTE_HIDDEN = 0x02
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def _set_hidden_windows(path: Path) -> bool:
    """Mark a directory or file with Windows FILE_ATTRIBUTE_HIDDEN safely."""
    if os.name != "nt":
        return False
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    if kernel32 is None:
        return False
    try:
        path_str = str(path)
        attrs = int(kernel32.GetFileAttributesW(ctypes.c_wchar_p(path_str)))
        if attrs == INVALID_FILE_ATTRIBUTES:
            attrs = 0
        if attrs & FILE_ATTRIBUTE_HIDDEN:
            return True
        return bool(kernel32.SetFileAttributesW(ctypes.c_wchar_p(path_str), ctypes.c_uint32(attrs | FILE_ATTRIBUTE_HIDDEN)))
    except Exception:
        return False


def _is_windows_system_drive(mount: str) -> bool:
    if os.name != "nt":
        return False
    sys_drive = normalize_mount_letter(os.environ.get("SystemDrive", "C:"))
    return bool(sys_drive) and normalize_mount_letter(mount).lower() == sys_drive.lower()


def _ensure_writable_checkpoint_dir(candidate: Path) -> Path | None:
    """Create `candidate` if needed, verify write permission with a probe file, and mark hidden on Windows."""
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / f".zhengli_probe_{uuid.uuid4().hex[:8]}.tmp"
        with open(probe, "wb") as fh:
            fh.write(b"ok")
        os.unlink(probe)
        _set_hidden_windows(candidate)
        return candidate
    except OSError:
        return None


def resolve_checkpoint_dir(
    mount_letter: str,
    fallback_dir: Path | None = None,
    *,
    preferred_existing: Path | None = None,
) -> Path | None:
    """Resolve a writable `.zhengli-disk` directory.

    Prefers `<mount_letter>\\.zhengli-disk` for non-system volumes; when the mount root is
    the Windows system drive or unwritable, reuses an already-existing writable
    `preferred_existing` directory before creating a new `.zhengli-disk` under `fallback_dir`.
    """
    mount_norm = normalize_mount_letter(mount_letter)
    is_sys_drive = bool(mount_norm) and _is_windows_system_drive(mount_norm)

    if mount_norm and not (is_sys_drive and (preferred_existing is not None or fallback_dir is not None)):
        primary = Path(mount_norm) / CHECKPOINT_DIR_NAME
        resolved = _ensure_writable_checkpoint_dir(primary)
        if resolved is not None:
            return resolved

    if preferred_existing is not None:
        existing_path = Path(preferred_existing)
        if existing_path.is_dir():
            resolved_existing = _ensure_writable_checkpoint_dir(existing_path)
            if resolved_existing is not None:
                return resolved_existing

    if fallback_dir is not None:
        fb_base = Path(fallback_dir)
        fb_candidate = fb_base if fb_base.name == CHECKPOINT_DIR_NAME else (fb_base / CHECKPOINT_DIR_NAME)
        resolved_fb = _ensure_writable_checkpoint_dir(fb_candidate)
        if resolved_fb is not None:
            return resolved_fb

    if preferred_existing is not None:
        resolved_existing = _ensure_writable_checkpoint_dir(Path(preferred_existing))
        if resolved_existing is not None:
            return resolved_existing

    if is_sys_drive:
        return _ensure_writable_checkpoint_dir(Path(mount_norm) / CHECKPOINT_DIR_NAME)
    return None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


def _atomic_write_jsonl_gz(path: Path, records: list[dict[str, Any]]) -> None:
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as gz:
            for rec in records:
                gz.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


def _item_to_checkpoint_record(item: dict[str, Any], mount_letter: str) -> dict[str, Any] | None:
    rel_path = str(item.get("rel_path") or "").strip().replace("\\", "/").lstrip("/")
    if not rel_path and mount_letter:
        for key in ("current_path", "source_path"):
            raw_path = str(item.get(key) or "").strip()
            if not raw_path:
                continue
            try:
                rel_path = split_volume_relpath(Path(raw_path), mount_letter)
                if rel_path:
                    break
            except ValueError:
                continue
    if not rel_path:
        return None
    return {
        "rel_path": rel_path,
        "original_name": item.get("original_name") or Path(rel_path).name,
        "ext": item.get("ext", ""),
        "media_kind": item.get("media_kind", "other"),
        "is_project_dir": bool(item.get("is_project_dir", False)),
        "size_bytes": int(item.get("size_bytes") or 0),
        "mtime_ns": int(item.get("mtime_ns") or 0),
        "partial_hash": item.get("partial_hash", ""),
        "sha256": item.get("sha256", ""),
        "phash": item.get("phash", ""),
        "dhash": item.get("dhash", ""),
        "width": item.get("width"),
        "height": item.get("height"),
        "duration_sec": item.get("duration_sec"),
        "captured_at": item.get("captured_at"),
        "metadata": item.get("metadata") if isinstance(item.get("metadata"), dict) else {},
        "category_id": item.get("category_id", "other"),
        "subcategory_id": item.get("subcategory_id", "misc"),
        "proposed_subcategory": item.get("proposed_subcategory", ""),
        "confidence": float(item.get("confidence") or 0.0),
        "caption": item.get("caption", ""),
        "ocr_text": item.get("ocr_text", ""),
        "doc_snippet": item.get("doc_snippet", ""),
        "tags": item.get("tags") if isinstance(item.get("tags"), list) else [],
        "suggested_filename": item.get("suggested_filename", ""),
        "rename_enabled": item.get("rename_enabled"),
        "sensitive": bool(item.get("sensitive", False)),
        "sensitive_reason": item.get("sensitive_reason", ""),
        "reasoning": item.get("reasoning", ""),
        "classified_by": item.get("classified_by", "pending"),
        "model_used": item.get("model_used", ""),
        "planned_action": item.get("planned_action", "move"),
        "status": item.get("status", "needs_review"),
        "updated_at": item.get("updated_at") or utc_now_iso(),
    }


def export_volume_checkpoint(
    db: Database,
    volume_id: str,
    *,
    fallback_dir: Path | None = None,
) -> dict[str, Any]:
    """Atomically write `disk_manifest.json` + `catalog.jsonl.gz` to `.zhengli-disk/` for `volume_id`."""
    vol = db.get_volume(volume_id)
    if vol is None:
        return {
            "ok": False,
            "checkpoint_dir": "",
            "exported_items": 0,
            "synced_at": "",
            "error": f"Volume not found: {volume_id}",
        }

    mount_letter = str(vol.get("last_mount_letter") or "")
    existing_cp_raw = str(vol.get("checkpoint_path") or "").strip()
    existing_cp = Path(existing_cp_raw) if existing_cp_raw else None
    cp_dir = resolve_checkpoint_dir(
        mount_letter,
        fallback_dir=fallback_dir,
        preferred_existing=existing_cp,
    )
    if cp_dir is None:
        return {
            "ok": False,
            "checkpoint_dir": "",
            "exported_items": 0,
            "synced_at": "",
            "error": "No writable .zhengli-disk directory available",
        }

    try:
        items = db.list_items_by_volume(volume_id)
        records: list[dict[str, Any]] = []
        for it in items:
            if it.get("status") == "trashed":
                continue
            rec = _item_to_checkpoint_record(it, mount_letter)
            if rec is not None:
                records.append(rec)

        synced_at = utc_now_iso()
        manifest: dict[str, Any] = {
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "volume_id": vol["volume_id"],
            "volume_guid": vol.get("volume_guid", ""),
            "serial_number": vol.get("serial_number", ""),
            "label": vol.get("label", ""),
            "fs_type": vol.get("fs_type", ""),
            "total_bytes": int(vol.get("total_bytes") or 0),
            "free_bytes": int(vol.get("free_bytes") or 0),
            "last_mount_letter": mount_letter,
            "synced_at": synced_at,
            "updated_at": synced_at,
            "exported_items": len(records),
            "active_strategy": vol.get("active_strategy") or {},
            "disk_rules": vol.get("disk_rules") or [],
            "default_archive_mode": vol.get("default_archive_mode", "in_place"),
            "default_dest_relpath": vol.get("default_dest_relpath", ""),
            "default_rename_enabled": bool(vol.get("default_rename_enabled", False)),
            "preserve_ctime": bool(vol.get("preserve_ctime", True)),
        }

        _atomic_write_jsonl_gz(cp_dir / CATALOG_FILENAME, records)
        _atomic_write_json(cp_dir / MANIFEST_FILENAME, manifest)
        db.update_volume(
            volume_id,
            checkpoint_path=str(cp_dir),
            checkpoint_synced_at=synced_at,
        )
        return {
            "ok": True,
            "checkpoint_dir": str(cp_dir),
            "exported_items": len(records),
            "synced_at": synced_at,
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "checkpoint_dir": str(cp_dir),
            "exported_items": 0,
            "synced_at": "",
            "error": str(exc),
        }


def _merge_disk_rules(existing_rules: list[Any], incoming_rules: list[Any], incoming_is_newer: bool) -> list[Any]:
    if not incoming_rules:
        return list(existing_rules)
    if not existing_rules:
        return list(incoming_rules)

    merged: list[Any] = []
    index_by_key: dict[str, int] = {}

    def _rule_key(rule: Any) -> str:
        if isinstance(rule, dict):
            if rule.get("id"):
                return f"id:{rule['id']}"
            if rule.get("name"):
                return f"name:{rule['name']}"
        return "raw:" + json.dumps(rule, ensure_ascii=False, sort_keys=True)

    primary = incoming_rules if incoming_is_newer else existing_rules
    secondary = existing_rules if incoming_is_newer else incoming_rules

    for r in primary:
        k = _rule_key(r)
        if k not in index_by_key:
            index_by_key[k] = len(merged)
            merged.append(r)
    for r in secondary:
        k = _rule_key(r)
        if k not in index_by_key:
            index_by_key[k] = len(merged)
            merged.append(r)
    return merged


def _should_incoming_win(existing: dict[str, Any], incoming: dict[str, Any]) -> bool:
    """Resolve catalog conflict: `manual` always beats auto; otherwise newer `updated_at` wins."""
    inc_manual = str(incoming.get("classified_by") or "") == "manual"
    ext_manual = str(existing.get("classified_by") or "") == "manual"
    if inc_manual and not ext_manual:
        return True
    if ext_manual and not inc_manual:
        return False
    inc_ts = str(incoming.get("updated_at") or "")
    ext_ts = str(existing.get("updated_at") or "")
    return bool(inc_ts) and inc_ts > ext_ts


def import_volume_checkpoint(
    db: Database,
    checkpoint_dir: Path,
    *,
    current_mount_letter: str = "",
) -> dict[str, Any]:
    """Read `.zhengli-disk` manifest + catalog and merge into SQLite (manual wins, else newer `updated_at`)."""
    cp_dir = Path(checkpoint_dir)
    manifest_path = cp_dir / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return {
            "ok": False,
            "volume_id": "",
            "imported_items": 0,
            "updated_items": 0,
            "skipped_items": 0,
            "strategy_imported": False,
            "error": f"Manifest not found: {manifest_path}",
        }

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("Manifest JSON must be an object")
    except Exception as exc:
        return {
            "ok": False,
            "volume_id": "",
            "imported_items": 0,
            "updated_items": 0,
            "skipped_items": 0,
            "strategy_imported": False,
            "error": f"Failed to parse manifest: {exc}",
        }

    volume_id = str(manifest.get("volume_id") or "").strip()
    if not volume_id:
        return {
            "ok": False,
            "volume_id": "",
            "imported_items": 0,
            "updated_items": 0,
            "skipped_items": 0,
            "strategy_imported": False,
            "error": "Manifest is missing volume_id",
        }

    mount = normalize_mount_letter(current_mount_letter or str(manifest.get("last_mount_letter") or ""))
    existing_vol = db.get_volume(volume_id)
    manifest_ts = str(manifest.get("synced_at") or manifest.get("updated_at") or "")
    db_ts = str(
        (existing_vol or {}).get("checkpoint_synced_at")
        or (existing_vol or {}).get("updated_at")
        or ""
    )
    incoming_vol_newer = (existing_vol is None) or (not db_ts) or (bool(manifest_ts) and manifest_ts >= db_ts)

    manifest_strategy = manifest.get("active_strategy")
    if not isinstance(manifest_strategy, dict):
        manifest_strategy = {}
    manifest_rules = manifest.get("disk_rules")
    if not isinstance(manifest_rules, list):
        manifest_rules = []

    existing_strategy = (existing_vol or {}).get("active_strategy") or {}
    existing_rules = (existing_vol or {}).get("disk_rules") or []

    strategy_imported = False
    vol_payload: dict[str, Any] = {
        "volume_id": volume_id,
        "checkpoint_path": str(cp_dir),
        "checkpoint_synced_at": manifest_ts or utc_now_iso(),
    }
    if existing_vol is None:
        vol_payload.update(
            {
                "volume_guid": str(manifest.get("volume_guid") or ""),
                "serial_number": str(manifest.get("serial_number") or ""),
                "label": str(manifest.get("label") or ""),
                "fs_type": str(manifest.get("fs_type") or ""),
                "total_bytes": int(manifest.get("total_bytes") or 0),
                "free_bytes": int(manifest.get("free_bytes") or 0),
                "last_mount_letter": mount,
                "is_online": bool(current_mount_letter),
                "last_seen_at": utc_now_iso() if current_mount_letter else None,
                "default_archive_mode": str(manifest.get("default_archive_mode") or "in_place"),
                "default_dest_relpath": str(manifest.get("default_dest_relpath") or ""),
                "default_rename_enabled": bool(manifest.get("default_rename_enabled", False)),
                "preserve_ctime": bool(manifest.get("preserve_ctime", True)),
            }
        )
    else:
        if mount and not existing_vol.get("last_mount_letter"):
            vol_payload["last_mount_letter"] = mount
        if not existing_vol.get("label") and manifest.get("label"):
            vol_payload["label"] = str(manifest["label"])
        if incoming_vol_newer:
            if manifest.get("default_archive_mode"):
                vol_payload["default_archive_mode"] = str(manifest["default_archive_mode"])
            if "default_dest_relpath" in manifest:
                vol_payload["default_dest_relpath"] = str(manifest.get("default_dest_relpath") or "")
            if "default_rename_enabled" in manifest:
                vol_payload["default_rename_enabled"] = bool(manifest["default_rename_enabled"])
            if "preserve_ctime" in manifest:
                vol_payload["preserve_ctime"] = bool(manifest["preserve_ctime"])

    if manifest_strategy and (not existing_strategy or incoming_vol_newer):
        vol_payload["active_strategy"] = manifest_strategy
        strategy_imported = True

    if manifest_rules:
        vol_payload["disk_rules"] = _merge_disk_rules(existing_rules, manifest_rules, incoming_vol_newer)

    db.upsert_volume(vol_payload)

    imported_items = 0
    updated_items = 0
    skipped_items = 0

    catalog_path = cp_dir / CATALOG_FILENAME
    if catalog_path.is_file():
        try:
            with gzip.open(catalog_path, "rt", encoding="utf-8") as gz:
                for raw_line in gz:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        skipped_items += 1
                        continue
                    if not isinstance(rec, dict):
                        skipped_items += 1
                        continue

                    rel_path = str(rec.get("rel_path") or "").strip().replace("\\", "/").lstrip("/")
                    if not rel_path:
                        skipped_items += 1
                        continue

                    full_path = str(join_volume_path(mount, rel_path)) if mount else rel_path
                    existing = db.find_item_by_volume_relpath(volume_id, rel_path)
                    if existing is None and mount:
                        existing = db.get_file_item_by_source(full_path)
                    if (
                        existing is None
                        and int(rec.get("size_bytes") or 0) > 0
                        and str(rec.get("partial_hash") or "")
                    ):
                        existing = db.find_item_by_volume_partial(
                            volume_id,
                            int(rec["size_bytes"]),
                            str(rec["partial_hash"]),
                        )

                    if existing is None:
                        item_data: dict[str, Any] = {
                            "source_path": full_path,
                            "current_path": full_path,
                            "original_name": rec.get("original_name") or Path(rel_path).name,
                            "ext": rec.get("ext", ""),
                            "media_kind": rec.get("media_kind", "other"),
                            "is_project_dir": bool(rec.get("is_project_dir", False)),
                            "size_bytes": int(rec.get("size_bytes") or 0),
                            "mtime_ns": int(rec.get("mtime_ns") or 0),
                            "partial_hash": rec.get("partial_hash", ""),
                            "sha256": rec.get("sha256", ""),
                            "phash": rec.get("phash", ""),
                            "dhash": rec.get("dhash", ""),
                            "width": rec.get("width"),
                            "height": rec.get("height"),
                            "duration_sec": rec.get("duration_sec"),
                            "captured_at": rec.get("captured_at"),
                            "metadata": rec.get("metadata") if isinstance(rec.get("metadata"), dict) else {},
                            "category_id": rec.get("category_id", "other"),
                            "subcategory_id": rec.get("subcategory_id", "misc"),
                            "proposed_subcategory": rec.get("proposed_subcategory", ""),
                            "confidence": float(rec.get("confidence") or 0.0),
                            "caption": rec.get("caption", ""),
                            "ocr_text": rec.get("ocr_text", ""),
                            "doc_snippet": rec.get("doc_snippet", ""),
                            "tags": rec.get("tags") if isinstance(rec.get("tags"), list) else [],
                            "suggested_filename": rec.get("suggested_filename", ""),
                            "rename_enabled": rec.get("rename_enabled"),
                            "sensitive": bool(rec.get("sensitive", False)),
                            "sensitive_reason": rec.get("sensitive_reason", ""),
                            "reasoning": rec.get("reasoning", ""),
                            "classified_by": rec.get("classified_by", "pending"),
                            "model_used": rec.get("model_used", ""),
                            "planned_action": rec.get("planned_action", "move"),
                            "status": rec.get("status", "needs_review"),
                            "volume_id": volume_id,
                            "rel_path": rel_path,
                        }
                        if rec.get("updated_at"):
                            item_data["updated_at"] = str(rec["updated_at"])
                        db.upsert_file_item(item_data)
                        imported_items += 1
                    else:
                        if not _should_incoming_win(existing, rec):
                            skipped_items += 1
                            continue
                        patch: dict[str, Any] = {
                            "volume_id": volume_id,
                            "rel_path": rel_path,
                            "category_id": rec.get("category_id", existing["category_id"]),
                            "subcategory_id": rec.get("subcategory_id", existing["subcategory_id"]),
                            "proposed_subcategory": rec.get("proposed_subcategory", existing.get("proposed_subcategory", "")),
                            "confidence": float(rec.get("confidence", existing.get("confidence", 0.0))),
                            "caption": rec.get("caption", existing.get("caption", "")),
                            "ocr_text": rec.get("ocr_text", existing.get("ocr_text", "")),
                            "doc_snippet": rec.get("doc_snippet", existing.get("doc_snippet", "")),
                            "tags": rec.get("tags") if isinstance(rec.get("tags"), list) else existing.get("tags", []),
                            "suggested_filename": rec.get("suggested_filename", existing.get("suggested_filename", "")),
                            "rename_enabled": rec.get("rename_enabled", existing.get("rename_enabled")),
                            "sensitive": bool(rec.get("sensitive", existing.get("sensitive", False))),
                            "sensitive_reason": rec.get("sensitive_reason", existing.get("sensitive_reason", "")),
                            "reasoning": rec.get("reasoning", existing.get("reasoning", "")),
                            "classified_by": rec.get("classified_by", existing.get("classified_by", "pending")),
                            "model_used": rec.get("model_used", existing.get("model_used", "")),
                        }
                        if isinstance(rec.get("metadata"), dict) and rec["metadata"]:
                            merged_meta = dict(existing.get("metadata") or {})
                            merged_meta.update(rec["metadata"])
                            patch["metadata"] = merged_meta
                        for fkey in ("size_bytes", "mtime_ns", "partial_hash", "sha256", "phash", "dhash", "width", "height", "duration_sec", "captured_at"):
                            if rec.get(fkey) not in (None, "", 0) and not existing.get(fkey):
                                patch[fkey] = rec[fkey]
                        if rec.get("updated_at"):
                            patch["updated_at"] = str(rec["updated_at"])
                        db.update_file_item(existing["id"], **patch)
                        updated_items += 1
        except Exception as exc:
            return {
                "ok": False,
                "volume_id": volume_id,
                "imported_items": imported_items,
                "updated_items": updated_items,
                "skipped_items": skipped_items,
                "strategy_imported": strategy_imported,
                "error": f"Failed reading catalog: {exc}",
            }

    return {
        "ok": True,
        "volume_id": volume_id,
        "imported_items": imported_items,
        "updated_items": updated_items,
        "skipped_items": skipped_items,
        "strategy_imported": strategy_imported,
        "error": "",
    }


def _find_existing_checkpoint_dir(vol: dict[str, Any], fallback_dir: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    mount = normalize_mount_letter(str(vol.get("last_mount_letter") or ""))
    if mount:
        candidates.append(Path(mount) / CHECKPOINT_DIR_NAME)
    if vol.get("checkpoint_path"):
        candidates.append(Path(str(vol["checkpoint_path"])))
    if fallback_dir is not None:
        fb = Path(fallback_dir)
        candidates.append(fb if fb.name == CHECKPOINT_DIR_NAME else (fb / CHECKPOINT_DIR_NAME))

    seen: set[str] = set()
    for cand in candidates:
        key = os.path.normcase(os.path.abspath(str(cand)))
        if key in seen:
            continue
        seen.add(key)
        if (cand / MANIFEST_FILENAME).is_file():
            return cand
    return None


def sync_volume_checkpoint(
    db: Database,
    volume_id: str,
    *,
    direction: str = "both",
    fallback_dir: Path | None = None,
) -> dict[str, Any]:
    """Synchronize `.zhengli-disk` for `volume_id`: direction in {'both', 'export', 'import'}."""
    mode = (direction or "both").strip().lower()
    if mode not in ("both", "export", "import"):
        return {
            "ok": False,
            "volume_id": volume_id,
            "direction": mode,
            "imported": None,
            "exported": None,
            "error": f"Invalid sync direction: {direction}",
        }

    vol = db.get_volume(volume_id)
    if vol is None:
        return {
            "ok": False,
            "volume_id": volume_id,
            "direction": mode,
            "imported": None,
            "exported": None,
            "error": f"Volume not found: {volume_id}",
        }

    mount = str(vol.get("last_mount_letter") or "")
    imported_res: dict[str, Any] | None = None
    exported_res: dict[str, Any] | None = None

    if mode in ("import", "both"):
        existing_cp = _find_existing_checkpoint_dir(vol, fallback_dir=fallback_dir)
        if existing_cp is not None:
            imported_res = import_volume_checkpoint(db, existing_cp, current_mount_letter=mount)
        elif mode == "import":
            return {
                "ok": False,
                "volume_id": volume_id,
                "direction": mode,
                "imported": None,
                "exported": None,
                "error": "No .zhengli-disk checkpoint found on disk",
            }

    if mode in ("export", "both"):
        exported_res = export_volume_checkpoint(db, volume_id, fallback_dir=fallback_dir)

    if mode == "import":
        ok = bool(imported_res and imported_res.get("ok"))
        err = (imported_res or {}).get("error", "")
    elif mode == "export":
        ok = bool(exported_res and exported_res.get("ok"))
        err = (exported_res or {}).get("error", "")
    else:
        ok = bool(exported_res and exported_res.get("ok")) and (imported_res is None or bool(imported_res.get("ok")))
        err = (exported_res or {}).get("error") or (imported_res or {}).get("error") or ""

    return {
        "ok": ok,
        "volume_id": volume_id,
        "direction": mode,
        "imported": imported_res,
        "exported": exported_res,
        "error": err,
    }
