"""Comprehensive tests for physical volume detection, drive-letter remapping, .zhengli-disk sync, Win32 timestamps, and tag_only."""

from __future__ import annotations

import ctypes
import gzip
import json
import os
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from zhengli.config import DEFAULT_IGNORE_DIRS, AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine.executor import (
    _set_windows_file_times,
    _stat_ctime_ns,
    execute_items,
    preserve_file_timestamps,
    undo_batch,
)
from zhengli.main import create_app
from zhengli.storage import (
    CATALOG_FILENAME,
    CHECKPOINT_DIR_NAME,
    MANIFEST_FILENAME,
    export_volume_checkpoint,
    identify_volume_for_path,
    import_volume_checkpoint,
    join_volume_path,
    list_mounted_volumes,
    normalize_mount_letter,
    normalize_volume_id,
    refresh_and_remap_volumes,
    resolve_checkpoint_dir,
    split_volume_relpath,
    sync_volume_checkpoint,
)
from zhengli.utils import compute_sha256


def test_config_defaults_and_legacy_settings_migration(tmp_path: Path) -> None:
    assert ".zhengli-disk" in DEFAULT_IGNORE_DIRS
    cfg = AppSettings()
    assert ".zhengli-disk" in cfg.ignore_dir_names
    assert cfg.preserve_mtime is True
    assert cfg.preserve_ctime is True
    assert cfg.disk_checkpoint_enabled is True

    # Legacy settings.json without .zhengli-disk gets migrated cleanly
    store = ConfigStore(tmp_path / "data")
    store.settings_path.write_text(
        json.dumps({"ignore_dir_names": [".git", ".zhengli", "node_modules"]}),
        encoding="utf-8",
    )
    loaded = store.load_settings()
    assert ".zhengli-disk" in loaded.ignore_dir_names
    assert loaded.preserve_mtime is True
    assert loaded.preserve_ctime is True
    assert loaded.disk_checkpoint_enabled is True


def test_database_legacy_v04_migration_and_job_strategy(tmp_path: Path) -> None:
    legacy_db = tmp_path / "legacy_v04.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, source_dir TEXT NOT NULL, dest_root TEXT NOT NULL,
            in_place INTEGER NOT NULL DEFAULT 0, recursive INTEGER NOT NULL DEFAULT 1,
            action_mode TEXT NOT NULL DEFAULT 'move', use_ai INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'queued', total_files INTEGER NOT NULL DEFAULT 0,
            processed_files INTEGER NOT NULL DEFAULT 0, classified_files INTEGER NOT NULL DEFAULT 0,
            cached_files INTEGER NOT NULL DEFAULT 0, skipped_projects INTEGER NOT NULL DEFAULT 0,
            skipped_projects_json TEXT NOT NULL DEFAULT '[]',
            failed_files INTEGER NOT NULL DEFAULT 0, current_file TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '', metrics_json TEXT NOT NULL DEFAULT '{}',
            started_at TEXT, finished_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE file_items (
            id TEXT PRIMARY KEY, source_path TEXT NOT NULL UNIQUE, current_path TEXT NOT NULL,
            original_name TEXT NOT NULL, ext TEXT NOT NULL DEFAULT '', media_kind TEXT NOT NULL DEFAULT 'other',
            is_project_dir INTEGER NOT NULL DEFAULT 0, size_bytes INTEGER NOT NULL DEFAULT 0,
            mtime_ns INTEGER NOT NULL DEFAULT 0, partial_hash TEXT NOT NULL DEFAULT '',
            sha256 TEXT NOT NULL DEFAULT '', phash TEXT NOT NULL DEFAULT '', dhash TEXT NOT NULL DEFAULT '',
            width INTEGER, height INTEGER, duration_sec REAL, captured_at TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}', sidecars_json TEXT NOT NULL DEFAULT '[]',
            thumb_relpath TEXT NOT NULL DEFAULT '', category_id TEXT NOT NULL DEFAULT 'other',
            subcategory_id TEXT NOT NULL DEFAULT 'misc', proposed_subcategory TEXT NOT NULL DEFAULT '',
            confidence REAL NOT NULL DEFAULT 0.0, caption TEXT NOT NULL DEFAULT '',
            ocr_text TEXT NOT NULL DEFAULT '', doc_snippet TEXT NOT NULL DEFAULT '',
            tags_text TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]',
            suggested_filename TEXT NOT NULL DEFAULT '', rename_enabled INTEGER,
            sensitive INTEGER NOT NULL DEFAULT 0, sensitive_reason TEXT NOT NULL DEFAULT '',
            reasoning TEXT NOT NULL DEFAULT '', classified_by TEXT NOT NULL DEFAULT 'pending',
            model_used TEXT NOT NULL DEFAULT '', destination_path TEXT NOT NULL DEFAULT '',
            planned_action TEXT NOT NULL DEFAULT 'move', status TEXT NOT NULL DEFAULT 'pending',
            error_message TEXT NOT NULL DEFAULT '', job_id TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    db = Database(legacy_db)
    with db.session() as c:
        fi_cols = {r["name"] for r in c.execute("PRAGMA table_info(file_items)").fetchall()}
        job_cols = {r["name"] for r in c.execute("PRAGMA table_info(jobs)").fetchall()}
        indexes = {r["name"] for r in c.execute("PRAGMA index_list(file_items)").fetchall()}
    assert {"volume_id", "rel_path"}.issubset(fi_cols)
    assert {"volume_id", "strategy_json"}.issubset(job_cols)
    assert "idx_file_items_vol_rel" in indexes
    assert "idx_file_items_vol_partial" in indexes

    # Job volume_id and strategy round-trip
    job = db.create_job(
        str(tmp_path),
        str(tmp_path / "out"),
        volume_id="vol_deadbeef",
        strategy={"title": "按内容与日期分", "rules": []},
    )
    assert job["volume_id"] == "vol_deadbeef"
    assert job["strategy"]["title"] == "按内容与日期分"

    updated_job = db.update_job(job["id"], strategy={"title": "改按大小分", "rules": [{"id": "r1"}]})
    assert updated_job is not None
    assert updated_job["strategy"]["title"] == "改按大小分"
    db.close()


def test_real_volume_detection_and_relpath_helpers(tmp_path: Path) -> None:
    vols = list_mounted_volumes()
    assert len(vols) >= 1
    first = vols[0]
    assert first["volume_id"].startswith(("vol_", "serial_"))
    assert first["mount_letter"]
    assert first["is_online"] is True

    sample = tmp_path / "素材" / "clip_01.mp4"
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_bytes(b"video-data")

    ident = identify_volume_for_path(sample)
    assert ident is not None
    assert ident["volume_id"].startswith(("vol_", "serial_"))
    assert ident["rel_path"].endswith("clip_01.mp4")
    assert "\\" not in ident["rel_path"]
    rejoined = join_volume_path(ident["mount_letter"], ident["rel_path"])
    assert os.path.normcase(os.path.abspath(str(rejoined))) == os.path.normcase(os.path.abspath(str(sample)))

    # Pure Windows drive letter path round-trip (works even for unmounted drive letters E:/G:)
    assert normalize_mount_letter("e:") == "E:\\"
    assert normalize_mount_letter("e:/") == "E:\\"
    assert split_volume_relpath(Path(r"E:\01_航拍\DJI_0012.MP4"), "E:\\") == "01_航拍/DJI_0012.MP4"
    assert split_volume_relpath(Path("e:/01_航拍/DJI_0012.MP4"), "E:") == "01_航拍/DJI_0012.MP4"
    assert split_volume_relpath(Path("E:\\"), "E:\\") == ""
    assert join_volume_path("G:", "01_航拍/DJI_0012.MP4") == Path("G:\\01_航拍\\DJI_0012.MP4")

    with pytest.raises(ValueError):
        split_volume_relpath(Path(r"C:\Windows\notepad.exe"), "E:\\")

    assert normalize_volume_id(r"\\?\Volume{9F4A1234-5678-9ABC-DEF0-123456789ABC}\\") == (
        "vol_9f4a123456789abcdef0123456789abc"
    )
    assert normalize_volume_id("", "A1B2-C3D4") == "serial_a1b2c3d4"


def test_drive_letter_remap_e_to_g_and_offline_catalog_browsing(tmp_path: Path) -> None:
    db = Database(tmp_path / "memory.db")
    vid = "vol_9f4a123456789abcdef0123456789abc"
    db.upsert_volume(
        {
            "volume_id": vid,
            "volume_guid": r"\\?\Volume{9f4a1234-5678-9abc-def0-123456789abc}\\",
            "serial_number": "A1B2C3D4",
            "label": "素材盘-2T",
            "fs_type": "NTFS",
            "total_bytes": 2_000_000_000_000,
            "free_bytes": 800_000_000_000,
            "last_mount_letter": "E:\\",
            "is_online": True,
            "active_strategy": {"title": "航拍素材策略", "rules": []},
        }
    )

    it1 = db.upsert_file_item(
        {
            "source_path": r"E:\01_航拍\DJI_0012.MP4",
            "current_path": r"E:\01_航拍\DJI_0012.MP4",
            "destination_path": r"E:\视频素材\2026\DJI_0012.MP4",
            "original_name": "DJI_0012.MP4",
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 500_000,
            "partial_hash": "ph_dji_0012",
            "caption": "海边日落航拍视频",
            "tags": ["航拍", "4K"],
            "sidecars": [r"E:\01_航拍\DJI_0012.SRT"],
            "category_id": "videos",
            "subcategory_id": "footage",
            "classified_by": "vlm",
            "status": "needs_review",
            "volume_id": vid,
            "rel_path": "01_航拍/DJI_0012.MP4",
        }
    )
    it2 = db.upsert_file_item(
        {
            "source_path": r"E:\02_图片\banner.png",
            "current_path": r"E:\02_图片\banner.png",
            "destination_path": r"D:\跨盘归档\banner.png",  # Different drive: must NOT be rewritten to G:
            "original_name": "banner.png",
            "ext": ".png",
            "media_kind": "image",
            "size_bytes": 120_000,
            "partial_hash": "ph_banner",
            "caption": "透明底活动海报",
            "tags": ["海报", "透明底"],
            "category_id": "photos",
            "subcategory_id": "design",
            "classified_by": "manual",
            "status": "approved",
            "volume_id": vid,
            "rel_path": "02_图片/banner.png",
        }
    )

    # Simulate drive unplugged and plugged back in under drive letter G:\
    mocked_g = [
        {
            "volume_id": vid,
            "volume_guid": r"\\?\Volume{9f4a1234-5678-9abc-def0-123456789abc}\\",
            "serial_number": "A1B2C3D4",
            "label": "素材盘-2T",
            "fs_type": "NTFS",
            "total_bytes": 2_000_000_000_000,
            "free_bytes": 750_000_000_000,
            "mount_letter": "G:\\",
            "is_online": True,
        }
    ]
    with patch("zhengli.storage.volumes.list_mounted_volumes", return_value=mocked_g):
        res = refresh_and_remap_volumes(db, sync_checkpoints=False)

    assert res["remapped_items"] == 2
    assert res["imported_checkpoints"] == 0
    assert len(res["volumes"]) == 1
    vol_g = res["volumes"][0]
    assert vol_g["is_online"] is True
    assert vol_g["last_mount_letter"] == "G:\\"
    assert vol_g["files_indexed"] == 2
    assert vol_g["online_items"] == 2
    assert vol_g["indexed_bytes"] == 620_000
    assert vol_g["active_strategy"]["title"] == "航拍素材策略"  # Preserved across refresh!

    remapped_1 = db.get_file_item(it1["id"])
    remapped_2 = db.get_file_item(it2["id"])
    assert remapped_1 is not None and remapped_2 is not None
    assert remapped_1["source_path"] == r"G:\01_航拍\DJI_0012.MP4"
    assert remapped_1["current_path"] == r"G:\01_航拍\DJI_0012.MP4"
    assert remapped_1["destination_path"] == r"G:\视频素材\2026\DJI_0012.MP4"
    assert remapped_1["sidecars"] == [r"G:\01_航拍\DJI_0012.SRT"]
    assert remapped_2["source_path"] == r"G:\02_图片\banner.png"
    assert remapped_2["destination_path"] == r"D:\跨盘归档\banner.png"

    # Simulate drive unplugged -> marked offline, yet fully searchable & browsable by volume_id!
    with patch("zhengli.storage.volumes.list_mounted_volumes", return_value=[]):
        res_off = refresh_and_remap_volumes(db, sync_checkpoints=False)

    vol_off = res_off["volumes"][0]
    assert vol_off["is_online"] is False
    assert vol_off["files_indexed"] == 2
    assert vol_off["online_items"] == 0

    all_vol_items, total = db.query_file_items(volume_id=vid)
    assert total == 2 and len(all_vol_items) == 2

    search_hits, search_total = db.query_file_items(volume_id=vid, q="航拍")
    assert search_total == 1 and search_hits[0]["original_name"] == "DJI_0012.MP4"

    # Lookup by (volume_id, rel_path) and by (volume_id, size_bytes, partial_hash) for in-disk move reuse
    by_rel = db.find_item_by_volume_relpath(vid, "01_航拍/DJI_0012.MP4")
    assert by_rel is not None and by_rel["id"] == it1["id"]

    by_partial = db.find_item_by_volume_partial(
        vid, 500_000, "ph_dji_0012", exclude_source=r"G:\新位置\DJI_0012.MP4"
    )
    assert by_partial is not None and by_partial["id"] == it1["id"]
    db.close()


def test_checkpoint_export_import_hidden_attr_fallback_and_manual_wins_merge(tmp_path: Path) -> None:
    fake_disk = tmp_path / "disk_e"
    fake_disk.mkdir()
    fallback_dir = tmp_path / "fallback_root"
    fallback_dir.mkdir()

    # 1. Writable root prefers <mount>/.zhengli-disk and marks hidden on Windows
    cp_resolved = resolve_checkpoint_dir(str(fake_disk), fallback_dir=fallback_dir)
    assert cp_resolved == fake_disk / CHECKPOINT_DIR_NAME
    assert cp_resolved.is_dir()
    if os.name == "nt":
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(cp_resolved))
        assert attrs & 0x02, "Expected FILE_ATTRIBUTE_HIDDEN on .zhengli-disk"

    # 2. Unwritable/read-only mount falls back cleanly to fallback_dir/.zhengli-disk
    with patch("zhengli.storage.checkpoint._ensure_writable_checkpoint_dir") as mock_ensure:
        mock_ensure.side_effect = [None, fallback_dir / CHECKPOINT_DIR_NAME]
        fb_resolved = resolve_checkpoint_dir("R:\\", fallback_dir=fallback_dir)
        assert fb_resolved == fallback_dir / CHECKPOINT_DIR_NAME

    # 3. Export from PC-1 database
    vid = "vol_1122334455667788"
    db1 = Database(tmp_path / "pc1.db")
    db1.upsert_volume(
        {
            "volume_id": vid,
            "serial_number": "11223344",
            "label": "剪辑素材盘",
            "fs_type": "exFAT",
            "total_bytes": 1_000_000_000,
            "free_bytes": 500_000_000,
            "last_mount_letter": str(fake_disk),
            "is_online": True,
            "active_strategy": {
                "id": "strat_1",
                "title": "视频按分辨率+日期分",
                "source": "qwen4",
                "rules": [{"id": "r_vid", "target_folder_template": "视频/{YYYY-MM}"}],
            },
            "disk_rules": [{"id": "dr_1", "name": "发票归入财务"}],
            "default_archive_mode": "in_place",
            "default_rename_enabled": True,
            "preserve_ctime": True,
        }
    )

    base_items = [
        # Item A: newer auto in checkpoint (2026-06-01) -> should beat older auto in DB2 (2026-01-01)
        {
            "source_path": str(fake_disk / "clips" / "a.mp4"),
            "current_path": str(fake_disk / "clips" / "a.mp4"),
            "original_name": "a.mp4",
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 1000,
            "partial_hash": "ph_a",
            "category_id": "videos",
            "subcategory_id": "footage_new",
            "caption": "新版自动识别",
            "tags": ["新标签"],
            "classified_by": "vlm",
            "volume_id": vid,
            "rel_path": "clips/a.mp4",
            "updated_at": "2026-06-01T12:00:00+00:00",
        },
        # Item B: older auto in checkpoint (2026-03-01) -> must NOT beat newer auto in DB2 (2026-09-01)
        {
            "source_path": str(fake_disk / "clips" / "b.mp4"),
            "current_path": str(fake_disk / "clips" / "b.mp4"),
            "original_name": "b.mp4",
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 2000,
            "partial_hash": "ph_b",
            "category_id": "videos",
            "subcategory_id": "old_auto",
            "caption": "旧版自动识别",
            "classified_by": "vlm",
            "volume_id": vid,
            "rel_path": "clips/b.mp4",
            "updated_at": "2026-03-01T12:00:00+00:00",
        },
        # Item C: OLDER manual in checkpoint (2026-02-01) -> MUST override NEWER auto in DB2 (2026-12-01)!
        {
            "source_path": str(fake_disk / "docs" / "c.pdf"),
            "current_path": str(fake_disk / "docs" / "c.pdf"),
            "original_name": "c.pdf",
            "ext": ".pdf",
            "media_kind": "document",
            "size_bytes": 3000,
            "partial_hash": "ph_c",
            "category_id": "documents",
            "subcategory_id": "contracts_manual",
            "caption": "人工核对合同",
            "tags": ["重要合同"],
            "classified_by": "manual",
            "volume_id": vid,
            "rel_path": "docs/c.pdf",
            "updated_at": "2026-02-01T12:00:00+00:00",
        },
        # Item D: NEWER auto in checkpoint (2026-12-01) -> must NOT clobber OLDER manual in DB2 (2026-02-01)!
        {
            "source_path": str(fake_disk / "docs" / "d.pdf"),
            "current_path": str(fake_disk / "docs" / "d.pdf"),
            "original_name": "d.pdf",
            "ext": ".pdf",
            "media_kind": "document",
            "size_bytes": 4000,
            "partial_hash": "ph_d",
            "category_id": "documents",
            "subcategory_id": "auto_wrong",
            "caption": "自动误判",
            "classified_by": "vlm",
            "volume_id": vid,
            "rel_path": "docs/d.pdf",
            "updated_at": "2026-12-01T12:00:00+00:00",
        },
        # Item E: brand new item only on disk -> imported into DB2
        {
            "source_path": str(fake_disk / "imgs" / "e.png"),
            "current_path": str(fake_disk / "imgs" / "e.png"),
            "original_name": "e.png",
            "ext": ".png",
            "media_kind": "image",
            "size_bytes": 5000,
            "partial_hash": "ph_e",
            "category_id": "photos",
            "subcategory_id": "transparent",
            "caption": "透明素材图标",
            "tags": ["PNG", "图标"],
            "classified_by": "vlm",
            "volume_id": vid,
            "rel_path": "imgs/e.png",
            "updated_at": "2026-05-01T12:00:00+00:00",
        },
    ]
    db1.upsert_file_items_batch(base_items)

    exp = export_volume_checkpoint(db1, vid)
    assert exp["ok"] is True
    assert exp["exported_items"] == 5
    cp_dir = Path(exp["checkpoint_dir"])
    assert (cp_dir / MANIFEST_FILENAME).is_file()
    assert (cp_dir / CATALOG_FILENAME).is_file()
    with gzip.open(cp_dir / CATALOG_FILENAME, "rt", encoding="utf-8") as gz:
        lines = [json.loads(line) for line in gz if line.strip()]
    assert len(lines) == 5

    # 4. Import into PC-2 database with conflicting existing entries under a different mount H:\
    db2 = Database(tmp_path / "pc2.db")
    db2.upsert_volume(
        {
            "volume_id": vid,
            "label": "剪辑素材盘",
            "last_mount_letter": "H:\\",
            "disk_rules": [{"id": "dr_local", "name": "本机旧规则"}],
        }
    )
    db2.upsert_file_items_batch(
        [
            {
                "source_path": r"H:\clips\a.mp4",
                "original_name": "a.mp4",
                "subcategory_id": "footage_old",
                "caption": "旧版自动识别",
                "classified_by": "vlm",
                "volume_id": vid,
                "rel_path": "clips/a.mp4",
                "updated_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "source_path": r"H:\clips\b.mp4",
                "original_name": "b.mp4",
                "subcategory_id": "newer_auto_db2",
                "caption": "DB2更新识别",
                "classified_by": "vlm",
                "volume_id": vid,
                "rel_path": "clips/b.mp4",
                "updated_at": "2026-09-01T00:00:00+00:00",
            },
            {
                "source_path": r"H:\docs\c.pdf",
                "original_name": "c.pdf",
                "subcategory_id": "auto_newer_but_loses",
                "caption": "自动新记录",
                "classified_by": "vlm",
                "volume_id": vid,
                "rel_path": "docs/c.pdf",
                "updated_at": "2026-12-01T00:00:00+00:00",
            },
            {
                "source_path": r"H:\docs\d.pdf",
                "original_name": "d.pdf",
                "subcategory_id": "manual_protected",
                "caption": "DB2人工确认",
                "classified_by": "manual",
                "volume_id": vid,
                "rel_path": "docs/d.pdf",
                "updated_at": "2026-02-01T00:00:00+00:00",
            },
        ]
    )

    imp = import_volume_checkpoint(db2, cp_dir, current_mount_letter="H:\\")
    assert imp["ok"] is True
    assert imp["volume_id"] == vid
    assert imp["imported_items"] == 1  # Item E
    assert imp["updated_items"] == 2  # Item A (newer) + Item C (manual wins)
    assert imp["skipped_items"] == 2  # Item B (older auto) + Item D (DB2 manual wins)
    assert imp["strategy_imported"] is True

    vol2 = db2.get_volume(vid)
    assert vol2 is not None
    assert vol2["active_strategy"]["title"] == "视频按分辨率+日期分"
    rule_ids = {r["id"] for r in vol2["disk_rules"]}
    assert {"dr_1", "dr_local"}.issubset(rule_ids)

    assert db2.find_item_by_volume_relpath(vid, "clips/a.mp4")["subcategory_id"] == "footage_new"
    assert db2.find_item_by_volume_relpath(vid, "clips/b.mp4")["subcategory_id"] == "newer_auto_db2"
    c_item = db2.find_item_by_volume_relpath(vid, "docs/c.pdf")
    assert c_item["subcategory_id"] == "contracts_manual" and c_item["classified_by"] == "manual"
    d_item = db2.find_item_by_volume_relpath(vid, "docs/d.pdf")
    assert d_item["subcategory_id"] == "manual_protected" and d_item["classified_by"] == "manual"
    e_item = db2.find_item_by_volume_relpath(vid, "imgs/e.png")
    assert e_item is not None and e_item["source_path"] == r"H:\imgs\e.png"

    # 5. Bidirectional sync + refresh_and_remap_volumes auto-import on a fresh DB3
    db3 = Database(tmp_path / "pc3.db")
    mock_mount = [
        {
            "volume_id": vid,
            "volume_guid": "",
            "serial_number": "11223344",
            "label": "剪辑素材盘",
            "fs_type": "exFAT",
            "total_bytes": 1_000_000_000,
            "free_bytes": 500_000_000,
            "mount_letter": str(fake_disk),
            "is_online": True,
        }
    ]
    with patch("zhengli.storage.volumes.list_mounted_volumes", return_value=mock_mount):
        ref = refresh_and_remap_volumes(db3, sync_checkpoints=True)
    assert ref["imported_checkpoints"] == 1
    assert db3.get_volume(vid)["files_indexed"] == 5

    sync_res = sync_volume_checkpoint(db3, vid, direction="both")
    assert sync_res["ok"] is True
    assert sync_res["exported"]["ok"] is True
    assert sync_res["exported"]["exported_items"] == 5

    db1.close()
    db2.close()
    db3.close()


def test_win32_mtime_and_ctime_exact_preservation_and_checkpoint_sync(tmp_path: Path) -> None:
    fake_disk = tmp_path / "portable_drive"
    src_dir = fake_disk / "raw_shoot"
    dest_dir = fake_disk / "organized"
    src_dir.mkdir(parents=True)

    primary = src_dir / "IMG_2022.CR3"
    sidecar = src_dir / "IMG_2022.xmp"
    primary_bytes = b"RAW_CAMERA_SENSOR_PAYLOAD_00123456789"
    sidecar_bytes = b"<x:xmpmeta>color_grade</x:xmpmeta>"
    primary.write_bytes(primary_bytes)
    sidecar.write_bytes(sidecar_bytes)

    # Backdate BOTH creation time (2021-04-10) and modification time (2022-08-15)
    target_ctime_ns = 1_618_051_200_000_000_000  # 2021-04-10T10:40:00Z
    target_mtime_ns = 1_660_560_000_000_000_000  # 2022-08-15T10:40:00Z
    sc_ctime_ns = 1_618_137_600_000_000_000
    sc_mtime_ns = 1_660_646_400_000_000_000

    os.utime(primary, ns=(target_mtime_ns, target_mtime_ns))
    os.utime(sidecar, ns=(sc_mtime_ns, sc_mtime_ns))
    if os.name == "nt":
        assert _set_windows_file_times(
            str(primary), ctime_ns=target_ctime_ns, atime_ns=target_mtime_ns, mtime_ns=target_mtime_ns
        )
        assert _set_windows_file_times(
            str(sidecar), ctime_ns=sc_ctime_ns, atime_ns=sc_mtime_ns, mtime_ns=sc_mtime_ns
        )

    orig_primary_stat = os.stat(primary)
    orig_sidecar_stat = os.stat(sidecar)
    orig_sha = compute_sha256(primary)

    # Direct unit test of preserve_file_timestamps on a freshly written copy
    direct_copy = tmp_path / "direct_copy.bin"
    direct_copy.write_bytes(primary_bytes)
    ts_res = preserve_file_timestamps(orig_primary_stat, direct_copy, preserve_mtime=True, preserve_ctime=True)
    assert ts_res["mtime"] is True
    copy_stat = os.stat(direct_copy)
    assert abs(copy_stat.st_mtime_ns - orig_primary_stat.st_mtime_ns) <= 2_000_000
    if os.name == "nt":
        assert ts_res["ctime"] is True
        assert abs(_stat_ctime_ns(copy_stat) - _stat_ctime_ns(orig_primary_stat)) <= 2_000_000

    # End-to-end execute_items: COPY then cross-volume MOVE with sidecars & disk memory sync
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)
    vid = "vol_ts_test_001"
    db.upsert_volume(
        {
            "volume_id": vid,
            "label": "测试素材盘",
            "last_mount_letter": str(fake_disk),
            "is_online": True,
        }
    )
    item = db.upsert_file_item(
        {
            "source_path": str(primary),
            "current_path": str(primary),
            "destination_path": str(dest_dir / "IMG_2022.CR3"),
            "original_name": "IMG_2022.CR3",
            "ext": ".cr3",
            "media_kind": "image",
            "size_bytes": len(primary_bytes),
            "mtime_ns": orig_primary_stat.st_mtime_ns,
            "sha256": orig_sha,
            "sidecars": [str(sidecar)],
            "category_id": "photos",
            "subcategory_id": "raw",
            "status": "approved",
            "volume_id": vid,
            "rel_path": "raw_shoot/IMG_2022.CR3",
        }
    )

    # 1) Copy mode via archive_mode="copy_new"
    copy_res = execute_items(
        db,
        store,
        [item["id"]],
        archive_mode="copy_new",
        preserve_mtime=True,
        preserve_ctime=True,
        sync_disk_memory=True,
    )
    assert copy_res["succeeded"] == 1
    assert copy_res["failed"] == 0
    assert copy_res["timestamps_preserved"] == 1
    assert copy_res["checkpoint_synced"] is not None
    assert copy_res["checkpoint_synced"]["ok"] is True

    copied_primary = Path(copy_res["transactions"][0]["dst_path"])
    copied_sidecar = copied_primary.parent / "IMG_2022.xmp"
    assert copied_primary.exists() and copied_sidecar.exists()
    assert compute_sha256(copied_primary) == orig_sha
    assert abs(os.stat(copied_primary).st_mtime_ns - orig_primary_stat.st_mtime_ns) <= 2_000_000
    assert abs(os.stat(copied_sidecar).st_mtime_ns - orig_sidecar_stat.st_mtime_ns) <= 2_000_000
    if os.name == "nt":
        assert abs(_stat_ctime_ns(os.stat(copied_primary)) - _stat_ctime_ns(orig_primary_stat)) <= 2_000_000
        assert abs(_stat_ctime_ns(os.stat(copied_sidecar)) - _stat_ctime_ns(orig_sidecar_stat)) <= 2_000_000

    # Undo copy cleanly, then test forced cross-volume move!
    undo_copy = undo_batch(db, copy_res["batch_id"])
    assert undo_copy["reverted"] == 1
    assert not copied_primary.exists()

    with patch("zhengli.engine.executor.is_same_volume", return_value=False):
        move_res = execute_items(
            db,
            store,
            [item["id"]],
            archive_mode="move_new",
            preserve_mtime=True,
            preserve_ctime=True,
            sync_disk_memory=True,
        )
    assert move_res["succeeded"] == 1
    assert move_res["timestamps_preserved"] == 1
    moved_primary = Path(move_res["transactions"][0]["dst_path"])
    moved_sidecar = moved_primary.parent / "IMG_2022.xmp"
    assert moved_primary.exists() and not primary.exists()
    assert moved_sidecar.exists() and not sidecar.exists()
    assert compute_sha256(moved_primary) == orig_sha
    assert abs(os.stat(moved_primary).st_mtime_ns - orig_primary_stat.st_mtime_ns) <= 2_000_000
    if os.name == "nt":
        assert abs(_stat_ctime_ns(os.stat(moved_primary)) - _stat_ctime_ns(orig_primary_stat)) <= 2_000_000
        assert abs(_stat_ctime_ns(os.stat(moved_sidecar)) - _stat_ctime_ns(orig_sidecar_stat)) <= 2_000_000

    # rel_path updated to destination & .zhengli-disk manifest written on fake_disk
    updated_item = db.get_file_item(item["id"])
    assert updated_item is not None
    assert updated_item["rel_path"] == "organized/IMG_2022.CR3"
    assert (fake_disk / CHECKPOINT_DIR_NAME / MANIFEST_FILENAME).is_file()
    db.close()


def test_tag_only_execution_and_readonly_checkpoint_safety(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)

    src_dir = tmp_path / "photos"
    src_dir.mkdir()
    sample = src_dir / "keep_in_place.txt"
    sample.write_text("DO_NOT_MOVE_OR_RENAME", encoding="utf-8")
    before_stat = os.stat(sample)
    before_sha = compute_sha256(sample)

    vid = "vol_tag_only_01"
    db.upsert_volume(
        {
            "volume_id": vid,
            "label": "只读测试盘",
            "last_mount_letter": str(tmp_path),
            "is_online": True,
        }
    )
    item = db.upsert_file_item(
        {
            "source_path": str(sample),
            "current_path": str(sample),
            "destination_path": str(tmp_path / "should_not_move" / "renamed.txt"),
            "original_name": "keep_in_place.txt",
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": before_stat.st_size,
            "sha256": before_sha,
            "caption": "财务说明文档",
            "tags": ["财务", "留存"],
            "status": "approved",
            "volume_id": vid,
            "rel_path": "photos/keep_in_place.txt",
        }
    )

    # Simulate read-only checkpoint directory — execution MUST STILL SUCCEED!
    with patch(
        "zhengli.engine.executor.export_volume_checkpoint",
        return_value={
            "ok": False,
            "checkpoint_dir": "",
            "exported_items": 0,
            "synced_at": "",
            "error": "Read-only filesystem",
        },
    ):
        res = execute_items(
            db,
            store,
            [item["id"]],
            archive_mode="tag_only",
            sync_disk_memory=True,
        )

    assert res["succeeded"] == 1
    assert res["failed"] == 0
    assert res["timestamps_preserved"] == 1
    assert res["transactions"][0]["action"] == "tag_only"
    assert res["checkpoint_synced"] is not None
    assert res["checkpoint_synced"]["ok"] is False
    assert res["checkpoint_synced"]["error"] == "Read-only filesystem"

    # Original file is completely untouched on disk
    assert sample.exists()
    assert not (tmp_path / "should_not_move").exists()
    assert compute_sha256(sample) == before_sha
    assert os.stat(sample).st_mtime_ns == before_stat.st_mtime_ns

    refreshed = db.get_file_item(item["id"])
    assert refreshed is not None
    assert refreshed["status"] == "executed"
    assert refreshed["planned_action"] == "tag_only"
    assert refreshed["current_path"] == str(sample)

    # Undo tag_only reverts DB status cleanly without removing the file
    undo_res = undo_batch(db, res["batch_id"])
    assert undo_res["reverted"] == 1 and undo_res["failed"] == 0
    assert sample.exists()
    assert db.get_file_item(item["id"])["status"] == "needs_review"
    db.close()


def test_system_drive_checkpoint_reuses_source_root_not_leaf_subdir(tmp_path: Path) -> None:
    """Regression: on Windows SystemDrive (C:), execute_items must reuse existing source/.zhengli-disk
    and prefer job.source_dir over leaf destination folders."""
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)

    source_root = tmp_path / "source"
    source_root.mkdir()
    invoice = source_root / "invoice_2026.txt"
    invoice.write_text("电子发票 #2026001", encoding="utf-8")
    leaf_dir = source_root / "财务归档" / "发票合同"
    leaf_dst = leaf_dir / "invoice_2026.txt"

    sys_drive = normalize_mount_letter(os.environ.get("SystemDrive", "C:")) if os.name == "nt" else "C:\\"
    vid = "vol_sysdrive_reg_01"
    db.upsert_volume(
        {
            "volume_id": vid,
            "label": "System",
            "last_mount_letter": sys_drive,
            "is_online": True,
        }
    )
    job = db.create_job(str(source_root), str(source_root), in_place=True, volume_id=vid)

    item = db.upsert_file_item(
        {
            "source_path": str(invoice),
            "current_path": str(invoice),
            "destination_path": str(leaf_dst),
            "original_name": "invoice_2026.txt",
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": invoice.stat().st_size,
            "sha256": compute_sha256(invoice),
            "status": "approved",
            "job_id": job["id"],
            "volume_id": vid,
            "rel_path": "source/invoice_2026.txt",
        }
    )

    # 1. Simulate Step 2 scan writing source/.zhengli-disk first
    exp1 = export_volume_checkpoint(db, vid, fallback_dir=source_root)
    assert exp1["ok"] is True
    expected_cp_dir = source_root / CHECKPOINT_DIR_NAME
    assert Path(exp1["checkpoint_dir"]) == expected_cp_dir

    # 2. Step 5 execute_items moves invoice into nested leaf folder: MUST NOT create leaf/.zhengli-disk!
    res = execute_items(db, store, [item["id"]], archive_mode="in_place", sync_disk_memory=True)
    assert res["succeeded"] == 1 and res["failed"] == 0
    assert leaf_dst.is_file()
    assert res["checkpoint_synced"] is not None
    assert res["checkpoint_synced"]["ok"] is True
    assert Path(res["checkpoint_synced"]["checkpoint_dir"]) == expected_cp_dir
    assert not (leaf_dir / CHECKPOINT_DIR_NAME).exists()
    assert Path(db.get_volume(vid)["checkpoint_path"]) == expected_cp_dir

    # 3. Also verify when checkpoint_path starts empty, execute_items prefers job.source_dir over leaf_dir
    invoice2 = source_root / "receipt_2026.txt"
    invoice2.write_text("小票 #002", encoding="utf-8")
    leaf_dir2 = source_root / "报销单据" / "交通"
    item2 = db.upsert_file_item(
        {
            "source_path": str(invoice2),
            "current_path": str(invoice2),
            "destination_path": str(leaf_dir2 / "receipt_2026.txt"),
            "original_name": "receipt_2026.txt",
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": invoice2.stat().st_size,
            "sha256": compute_sha256(invoice2),
            "status": "approved",
            "job_id": job["id"],
            "volume_id": vid,
            "rel_path": "source/receipt_2026.txt",
        }
    )
    db.update_volume(vid, checkpoint_path="")
    res2 = execute_items(db, store, [item2["id"]], archive_mode="in_place", sync_disk_memory=True)
    assert res2["succeeded"] == 1 and res2["failed"] == 0
    assert res2["checkpoint_synced"] is not None
    assert Path(res2["checkpoint_synced"]["checkpoint_dir"]) == expected_cp_dir
    assert not (leaf_dir2 / CHECKPOINT_DIR_NAME).exists()
    db.close()


def test_app_startup_lifespan_volume_refresh_is_nonfatal(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "app_data", auto_start_watcher=False)
    with patch(
        "zhengli.main.refresh_and_remap_volumes",
        side_effect=RuntimeError("Simulated volume API error"),
    ):
        with TestClient(app) as client:
            resp = client.get("/api/stats")
            assert resp.status_code == 200
    app.state.db.close()
