"""Comprehensive offline verification tests for Zhengli v0.8 full-disk architecture."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from zhengli.ai.prompts import ClassificationOutput, parse_visual_grid_response
from zhengli.ai.visual_tagger import GridVlmVisualTagger, build_2x2_contact_sheet
from zhengli.config import DEFAULT_IGNORE_DIRS, AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine import (
    EventBus,
    ZhengliEngine,
    find_duplicate_folders,
    find_duplicate_groups,
    quarantine_batch,
    quarantine_folder_batch,
    resolve_same_volume_quarantine_dir,
    trash_quarantined_batch,
    undo_batch,
)
from zhengli.engine.dedup import _pick_keep_exact
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.tools import ToolContext, ToolRegistry
from zhengli.main import create_app
from zhengli.taxonomy import default_taxonomy
from zhengli.utils import compute_3point_partial_hash, compute_sha256


def _wait_for_job(db: Database, job_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = db.get_job(job_id)
        if last and last.get("status") in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.05)
    raise TimeoutError(f"Job {job_id} did not finish within {timeout}s (last={last})")


def _make_synthetic_image(
    path: Path,
    color: tuple[int, int, int] | tuple[int, int, int, int],
    *,
    mode: str = "RGB",
    size: tuple[int, int] = (200, 160),
) -> Path:
    img = Image.new(mode, size, color)
    draw = ImageDraw.Draw(img)
    fill_accent = (255, 255, 255, 255) if mode == "RGBA" else (255, 255, 255)
    draw.rectangle([20, 20, size[0] - 20, size[1] - 20], outline=fill_accent, width=4)
    img.save(path, format="PNG")
    return path


def _norm_cmp(p: str | Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(p))))


def test_pass1_space_tree_and_quarantine_ignore_rule(tmp_path: Path) -> None:
    assert ".zhengli-quarantine" in DEFAULT_IGNORE_DIRS

    data_dir = tmp_path / "data"
    store = ConfigStore(data_dir)
    # Legacy settings.json containing .zhengli gets migrated to ignore .zhengli-quarantine
    store.settings_path.write_text(
        json.dumps({"ignore_dir_names": [".git", ".zhengli", "node_modules"]}),
        encoding="utf-8",
    )
    loaded = store.load_settings()
    assert ".zhengli-quarantine" in loaded.ignore_dir_names

    db = Database(store.db_path)
    bus = EventBus()
    phase_events: list[str] = []
    orig_publish = bus.publish

    def _capture_publish(event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "job_phase_updated":
            phase_events.append(str(payload.get("phase") or ""))
        orig_publish(event_type, payload)

    bus.publish = _capture_publish  # type: ignore[method-assign]
    engine = ZhengliEngine(store, db, bus)

    try:
        disk_root = tmp_path / "disk_root"
        big_dir = disk_root / "big_videos"
        med_dir = disk_root / "med_docs"
        small_dir = disk_root / "small_notes"
        q_dir = disk_root / ".zhengli-quarantine" / "old_batch"
        for d in (big_dir, med_dir, small_dir, q_dir):
            d.mkdir(parents=True)

        (big_dir / "nested").mkdir()
        (big_dir / "nested" / "clip.mp4").write_bytes(b"V" * 100_000)
        (big_dir / "top.mp4").write_bytes(b"T" * 50_000)
        (med_dir / "report.pdf").write_bytes(b"P" * 40_000)
        (small_dir / "todo.txt").write_bytes(b"N" * 5_000)
        (disk_root / "root_file.bin").write_bytes(b"R" * 5_000)
        # Decoy inside .zhengli-quarantine MUST be completely skipped
        (q_dir / "should_ignore.bin").write_bytes(b"Q" * 500_000)

        job = engine.start_full_disk_scan(
            str(disk_root),
            recursive=True,
            run_pass3a_tags=True,
            run_pass3b_ai_visual=False,
        )
        assert job["job_mode"] == "full_disk"
        finished = _wait_for_job(db, job["id"])
        assert finished["status"] == "completed"
        assert finished["phase"] == "completed"

        assert "pass1_done" in phase_events
        assert "pass2_done" in phase_events
        assert "completed" in phase_events

        pm = finished["pass_metrics"]
        assert pm["pass1_files"] == 5
        assert pm["pass3a_tagged"] == 5
        assert pm["pass1_sec"] >= 0.0

        # Ensure decoy inside .zhengli-quarantine is completely absent from DB & space tree
        items, total = db.query_file_items(limit=50)
        assert total == 5
        assert not any(".zhengli-quarantine" in it["source_path"] for it in items)

        # Verify volume_dir_stats rows exist and query_dir_space_tree returns exact DESC totals & %
        with db.session() as conn:
            stat_rows = conn.execute("SELECT COUNT(*) FROM volume_dir_stats").fetchone()[0]
        assert stat_rows >= 4

        tree = db.query_dir_space_tree(root_path=str(disk_root), limit=20)
        assert tree["root_total_bytes"] == 200_000
        children = tree["children"]
        assert [c["name"] for c in children] == ["big_videos", "med_docs", "small_notes"]
        assert [c["total_bytes"] for c in children] == [150_000, 40_000, 5_000]
        assert [c["file_count"] for c in children] == [2, 1, 1]
        assert children[0]["percent"] == pytest.approx(75.0, abs=0.1)
        assert children[1]["percent"] == pytest.approx(20.0, abs=0.1)
        assert children[2]["percent"] == pytest.approx(2.5, abs=0.1)

        # Drill down into big_videos shows nested subfolder + direct top file
        sub_tree = db.query_dir_space_tree(parent_dir=str(big_dir), limit=20)
        assert sub_tree["children"][0]["name"] == "nested"
        assert sub_tree["children"][0]["total_bytes"] == 100_000
        assert len(sub_tree["direct_top_files"]) == 1
        assert sub_tree["direct_top_files"][0]["original_name"] == "top.mp4"
    finally:
        db.close()


def test_pass2_zero_waste_size_first_dedup(tmp_path: Path) -> None:
    # Direct unit test of compute_3point_partial_hash (small whole-file vs large 3-chunk middle sensitivity)
    small_p = tmp_path / "small.bin"
    small_p.write_bytes(b"hello-world")
    small_h = compute_3point_partial_hash(small_p)
    assert small_h.startswith("3p:")
    assert small_h == compute_3point_partial_hash(small_p, size_bytes=11)

    head = b"H" * 70_000
    tail = b"T" * 70_000
    mid_a = b"A" * 110_000
    mid_b = b"B" * 110_000
    same_sz_a_unit = tmp_path / "unit_a.bin"
    same_sz_b_unit = tmp_path / "unit_b.bin"
    same_sz_a_unit.write_bytes(head + mid_a + tail)
    same_sz_b_unit.write_bytes(head + mid_b + tail)
    ha = compute_3point_partial_hash(same_sz_a_unit)
    hb = compute_3point_partial_hash(same_sz_b_unit)
    assert ha.startswith("3p:") and hb.startswith("3p:")
    assert ha != hb

    # Full-disk Pass 2 zero-waste verification
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db, EventBus())
    try:
        src = tmp_path / "dedup_disk"
        src.mkdir()

        # 1) Unique size -> MUST have partial_hash == "" and sha256 == ""
        (src / "unique_size.bin").write_bytes(b"U" * 250_123)
        # 2) Same size, different middle chunk -> MUST get 3p partial_hash, sha256 == ""
        (src / "same_sz_a.bin").write_bytes(head + mid_a + tail)
        (src / "same_sz_b.bin").write_bytes(head + mid_b + tail)
        # 3) True exact duplicate pair -> MUST get matching 3p partial_hash AND matching full sha256
        dup_data = b"D" * 80_000 + b"M" * 100_000 + b"E" * 80_000
        (src / "dup_1.bin").write_bytes(dup_data)
        (src / "dup_2.bin").write_bytes(dup_data)

        job = engine.start_full_disk_scan(str(src), run_pass3a_tags=False, run_pass3b_ai_visual=False)
        finished = _wait_for_job(db, job["id"])
        assert finished["status"] == "completed"

        pm = finished["pass_metrics"]
        assert pm["pass2_skipped_unique"] == 1
        assert pm["pass2_hashed_partial"] == 4
        assert pm["pass2_hashed_full"] == 2

        items, _ = db.query_file_items(limit=20)
        by_name = {it["original_name"]: it for it in items}

        assert by_name["unique_size.bin"]["partial_hash"] == ""
        assert by_name["unique_size.bin"]["sha256"] == ""

        assert by_name["same_sz_a.bin"]["partial_hash"].startswith("3p:")
        assert by_name["same_sz_b.bin"]["partial_hash"].startswith("3p:")
        assert by_name["same_sz_a.bin"]["partial_hash"] != by_name["same_sz_b.bin"]["partial_hash"]
        assert by_name["same_sz_a.bin"]["sha256"] == ""
        assert by_name["same_sz_b.bin"]["sha256"] == ""

        assert by_name["dup_1.bin"]["partial_hash"].startswith("3p:")
        assert by_name["dup_1.bin"]["partial_hash"] == by_name["dup_2.bin"]["partial_hash"]
        assert by_name["dup_1.bin"]["sha256"] != ""
        assert by_name["dup_1.bin"]["sha256"] == by_name["dup_2.bin"]["sha256"]
    finally:
        db.close()


def test_merkle_duplicate_folders_nesting_collapse_and_smart_keep(tmp_path: Path) -> None:
    clean_root = tmp_path / "photos_2025"
    backup_root = tmp_path / "photos_2025_备份"
    for root in (clean_root, backup_root):
        (root / "sub_raw").mkdir(parents=True)
        (root / "sub_raw" / "shot1.raw").write_bytes(b"R1" * 300_000)
        (root / "sub_raw" / "shot2.raw").write_bytes(b"R2" * 300_000)
        (root / "index.txt").write_bytes(b"I" * 20_000)

    items: list[dict[str, Any]] = []
    idx = 0
    for root in (clean_root, backup_root):
        for rel in ("sub_raw/shot1.raw", "sub_raw/shot2.raw", "index.txt"):
            p = root / rel
            idx += 1
            items.append(
                {
                    "id": f"it_{idx}",
                    "source_path": str(p),
                    "current_path": str(p),
                    "original_name": p.name,
                    "size_bytes": p.stat().st_size,
                    "mtime_ns": 1_700_000_000_000_000_000,
                    "sha256": compute_sha256(p),
                    "status": "needs_review",
                }
            )

    single_tree_bytes = 600_000 + 600_000 + 20_000
    groups = find_duplicate_folders(items, min_files=2, min_bytes=1_000_000)
    # Nested sub_raw group MUST be collapsed into the single top-level duplicate folder group
    assert len(groups) == 1
    grp = groups[0]
    assert grp["file_count"] == 3
    assert grp["total_bytes"] == single_tree_bytes
    assert grp["reclaimable_bytes"] == single_tree_bytes
    assert _norm_cmp(grp["keep_dir"]) == _norm_cmp(clean_root)

    # Smart auto-keep on individual files prefers clean names over 副本/backup/(1)/copy
    file_candidates = [
        {"id": "f_bak", "current_path": str(tmp_path / "doc_备份.pdf"), "mtime_ns": 100},
        {"id": "f_copy", "current_path": str(tmp_path / "doc copy.pdf"), "mtime_ns": 100},
        {"id": "f_dup_cn", "current_path": str(tmp_path / "doc - 副本.pdf"), "mtime_ns": 100},
        {"id": "f_paren", "current_path": str(tmp_path / "doc(1).pdf"), "mtime_ns": 100},
        {"id": "f_clean", "current_path": str(tmp_path / "doc.pdf"), "mtime_ns": 200},
    ]
    assert _pick_keep_exact(file_candidates) == "f_clean"

    # Backward-compatible include_folders=True on find_duplicate_groups
    report = find_duplicate_groups(items, set(), include_folders=True)
    assert "folder_groups" in report
    assert report["folder_count"] == len(report["folder_groups"])


def test_same_volume_quarantine_undo_and_safe_recycle_bin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    q_override = tmp_path / "quarantine_root"
    fallback_root = tmp_path / "fallback_root"

    # resolve_same_volume_quarantine_dir honors override, env var, and PermissionError fallback
    sample_src = tmp_path / "src_file.bin"
    sample_src.write_bytes(b"hello")
    res_ov = resolve_same_volume_quarantine_dir(
        sample_src,
        fallback_root,
        "batch_ov",
        quarantine_root_override=q_override,
    )
    assert _norm_cmp(res_ov) == _norm_cmp(q_override / "batch_ov")

    monkeypatch.setenv("ZHENGLI_QUARANTINE_DIR", str(tmp_path / "env_q"))
    res_env = resolve_same_volume_quarantine_dir(sample_src, fallback_root, "batch_env")
    assert _norm_cmp(res_env) == _norm_cmp(tmp_path / "env_q" / "batch_env")
    monkeypatch.delenv("ZHENGLI_QUARANTINE_DIR", raising=False)

    orig_mkdir = Path.mkdir

    def _deny_override(self: Path, *args: Any, **kwargs: Any) -> None:
        if "denied_q" in str(self):
            raise PermissionError("access denied")
        return orig_mkdir(self, *args, **kwargs)

    with patch.object(Path, "mkdir", new=_deny_override):
        res_fb = resolve_same_volume_quarantine_dir(
            sample_src,
            fallback_root,
            "batch_fb",
            quarantine_root_override=tmp_path / "denied_q",
        )
    assert _norm_cmp(res_fb) == _norm_cmp(fallback_root / "quarantine" / "batch_fb")

    # End-to-end file & folder quarantine + Undo + mocked send2trash
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)
    try:
        work = tmp_path / "work"
        work.mkdir()
        single_file = work / "old_dup.bin"
        single_file.write_bytes(b"SINGLE" * 100)
        old_mtime_ns = 1_672_531_200_000_000_000  # 2023-01-01T00:00:00Z
        os.utime(single_file, ns=(old_mtime_ns, old_mtime_ns))

        dup_dir = work / "backup_tree"
        (dup_dir / "nested").mkdir(parents=True)
        df1 = dup_dir / "a.txt"
        df2 = dup_dir / "nested" / "b.txt"
        df1.write_text("alpha", encoding="utf-8")
        df2.write_text("beta", encoding="utf-8")
        os.utime(df1, ns=(old_mtime_ns, old_mtime_ns))
        os.utime(df2, ns=(old_mtime_ns, old_mtime_ns))

        it_single = db.upsert_file_item(
            {
                "source_path": str(single_file),
                "current_path": str(single_file),
                "original_name": single_file.name,
                "size_bytes": single_file.stat().st_size,
                "mtime_ns": old_mtime_ns,
                "sha256": compute_sha256(single_file),
                "status": "needs_review",
            }
        )
        it_d1 = db.upsert_file_item(
            {
                "source_path": str(df1),
                "current_path": str(df1),
                "original_name": df1.name,
                "size_bytes": df1.stat().st_size,
                "mtime_ns": old_mtime_ns,
                "sha256": compute_sha256(df1),
                "status": "needs_review",
            }
        )
        it_d2 = db.upsert_file_item(
            {
                "source_path": str(df2),
                "current_path": str(df2),
                "original_name": df2.name,
                "size_bytes": df2.stat().st_size,
                "mtime_ns": old_mtime_ns,
                "sha256": compute_sha256(df2),
                "status": "needs_review",
            }
        )

        # 1) File quarantine preserves mtime and undo restores exact original path & mtime
        qb = quarantine_batch(
            db,
            store,
            [it_single["id"]],
            same_volume=True,
            preserve_timestamps=True,
            quarantine_root_override=q_override,
        )
        assert qb["succeeded"] == 1 and qb["failed"] == 0
        q_file = Path(qb["transactions"][0]["dst_path"])
        assert q_file.exists() and not single_file.exists()
        assert _norm_cmp(q_override) in _norm_cmp(q_file)
        assert abs(os.stat(q_file).st_mtime_ns - old_mtime_ns) <= 2_000_000
        assert db.get_file_item(it_single["id"])["status"] == "quarantined"

        undo_f = undo_batch(db, qb["batch_id"])
        assert undo_f["reverted"] == 1 and undo_f["failed"] == 0
        assert single_file.exists() and not q_file.exists()
        assert abs(os.stat(single_file).st_mtime_ns - old_mtime_ns) <= 2_000_000
        assert db.get_file_item(it_single["id"])["status"] == "needs_review"

        # 2) Folder quarantine moves whole tree and undo restores exact folder tree & DB rows
        qfb = quarantine_folder_batch(
            db,
            store,
            [str(dup_dir)],
            same_volume=True,
            quarantine_root_override=q_override,
        )
        assert qfb["moved"] == 1 and qfb["moved_files"] == 2
        assert not dup_dir.exists()
        assert db.get_file_item(it_d1["id"])["status"] == "quarantined"
        assert db.get_file_item(it_d2["id"])["status"] == "quarantined"

        undo_d = undo_batch(db, qfb["batch_id"])
        assert undo_d["reverted"] == 1 and undo_d["failed"] == 0
        assert dup_dir.is_dir() and df1.exists() and df2.exists()
        assert df2.read_text(encoding="utf-8") == "beta"
        assert db.get_file_item(it_d1["id"])["status"] == "needs_review"
        assert db.get_file_item(it_d2["id"])["status"] == "needs_review"

        # 3) Re-quarantine both and trash via mocked send2trash (NEVER os.unlink / shutil.rmtree!)
        qb2 = quarantine_batch(
            db,
            store,
            [it_single["id"]],
            same_volume=True,
            quarantine_root_override=q_override,
        )
        qfb2 = quarantine_folder_batch(
            db,
            store,
            [str(dup_dir)],
            same_volume=True,
            quarantine_root_override=q_override,
        )
        batches = db.query_quarantined_batches()
        batch_ids = {b["batch_id"] for b in batches}
        assert {qb2["batch_id"], qfb2["batch_id"]}.issubset(batch_ids)

        mock_s2t = MagicMock()
        mock_unlink = MagicMock(side_effect=AssertionError("os.unlink must NEVER be called!"))
        mock_rmtree = MagicMock(side_effect=AssertionError("shutil.rmtree must NEVER be called!"))
        with (
            patch("zhengli.engine.executor.send2trash", new=mock_s2t),
            patch.object(os, "unlink", new=mock_unlink),
            patch.object(shutil, "rmtree", new=mock_rmtree),
        ):
            tr_file = trash_quarantined_batch(db, store, qb2["batch_id"])
            tr_dir = trash_quarantined_batch(db, store, qfb2["batch_id"])

        assert tr_file["trashed"] == 1 and tr_file["errors"] == []
        assert tr_dir["trashed"] == 2 and tr_dir["errors"] == []
        assert mock_s2t.call_count == 2
        assert mock_unlink.call_count == 0
        assert mock_rmtree.call_count == 0
        assert db.get_file_item(it_single["id"])["status"] == "trashed"
        assert db.get_file_item(it_d1["id"])["status"] == "trashed"
        assert db.get_file_item(it_d2["id"])["status"] == "trashed"
    finally:
        db.close()


def test_grid_vlm_visual_tagger_2x2_batching_and_selective_fallback(tmp_path: Path) -> None:
    imgs = [
        _make_synthetic_image(tmp_path / "img1.png", (220, 60, 60)),
        _make_synthetic_image(tmp_path / "img2.png", (60, 180, 90, 180), mode="RGBA"),
        _make_synthetic_image(tmp_path / "img3.png", (40, 100, 220)),
        _make_synthetic_image(tmp_path / "img4.png", (230, 190, 40)),
    ]

    # Contact sheet builds a 1024x1024 JPEG base64 cleanly (and tolerates missing path placeholder)
    sheet_b64 = build_2x2_contact_sheet([imgs[0], tmp_path / "missing.png", imgs[2], imgs[3]])
    with Image.open(io.BytesIO(base64.b64decode(sheet_b64))) as sheet_im:
        assert sheet_im.size == (1024, 1024)
        assert sheet_im.format == "JPEG"

    # parse_visual_grid_response tolerates <think>, fences, dict-wrap, and bare list
    parsed_wrapped = parse_visual_grid_response(
        '<think>4 tiles</think>\n```json\n{"items":[{"slot":1,"category_id":"photos","subcategory_id":"food","caption":"a","tags":["x"],"confidence":0.9}]}\n```',
        expected_count=1,
    )
    assert len(parsed_wrapped) == 1 and parsed_wrapped[0]["slot"] == 1
    parsed_list = parse_visual_grid_response(
        '[{"index":1,"category_id":"photos","subcategory_id":"pets","caption":"cat","tags":["cat"],"confidence":0.88}]',
        expected_count=1,
    )
    assert len(parsed_list) == 1 and parsed_list[0]["subcategory_id"] == "pets"

    tax = default_taxonomy()
    items = [
        {
            "id": f"item_{i + 1}",
            "current_path": str(p),
            "source_path": str(p),
            "original_name": p.name,
            "ext": ".png",
            "media_kind": "photo",
            "size_bytes": p.stat().st_size,
        }
        for i, p in enumerate(imgs)
    ]

    # Case A: All 4 slots confident (>= 0.65) -> 1 grid call, 0 single-item fallbacks
    client_ok = MagicMock()
    client_ok.settings = AppSettings()
    client_ok.classify_visual_grid = AsyncMock(
        return_value=[
            {"slot": 1, "category_id": "photos", "subcategory_id": "food", "caption": "red", "tags": ["a"], "confidence": 0.92},
            {"slot": 2, "category_id": "photos", "subcategory_id": "design", "caption": "green", "tags": ["b"], "confidence": 0.85},
            {"slot": 3, "category_id": "photos", "subcategory_id": "travel_landscapes", "caption": "blue", "tags": ["c"], "confidence": 0.78},
            {"slot": 4, "category_id": "photos", "subcategory_id": "products_objects", "caption": "yellow", "tags": ["d"], "confidence": 0.65},
        ]
    )
    client_ok.classify = MagicMock()
    tagger_ok = GridVlmVisualTagger(client_ok, settings=AppSettings())
    res_ok = asyncio.run(tagger_ok.tag_batch(items, taxonomy=tax))
    assert len(res_ok) == 4
    assert client_ok.classify_visual_grid.await_count == 1
    assert client_ok.classify.call_count == 0
    assert [r.item_id for r in res_ok] == ["item_1", "item_2", "item_3", "item_4"]

    # Case B: Only slot 2 returns low confidence (< 0.65) -> 1 grid call, EXACTLY 1 fallback for img2
    client_fb = MagicMock()
    client_fb.settings = AppSettings()
    client_fb.classify_visual_grid = AsyncMock(
        return_value=[
            {"slot": 1, "category_id": "photos", "subcategory_id": "food", "caption": "red", "tags": ["a"], "confidence": 0.91},
            {"slot": 2, "category_id": "photos", "subcategory_id": "misc", "caption": "blur", "tags": [], "confidence": 0.42},
            {"slot": 3, "category_id": "photos", "subcategory_id": "travel_landscapes", "caption": "blue", "tags": ["c"], "confidence": 0.88},
            {"slot": 4, "category_id": "photos", "subcategory_id": "products_objects", "caption": "yellow", "tags": ["d"], "confidence": 0.81},
        ]
    )
    fallback_calls: list[str] = []

    def _fake_single(unit: Any, extracted: Any, taxonomy: Any) -> tuple[ClassificationOutput, str, str]:
        fallback_calls.append(unit.original_name)
        return (
            ClassificationOutput(
                category_id="photos",
                subcategory_id="screenshots",
                confidence=0.96,
                caption="refined_single",
                tags=["refined"],
            ),
            "mock-vlm",
            "vlm",
        )

    client_fb.classify = MagicMock(side_effect=_fake_single)
    tagger_fb = GridVlmVisualTagger(client_fb, settings=AppSettings())
    res_fb = asyncio.run(tagger_fb.tag_batch(items, taxonomy=tax))
    assert len(res_fb) == 4
    assert client_fb.classify_visual_grid.await_count == 1
    assert fallback_calls == ["img2.png"]
    by_id = {r.item_id: r for r in res_fb}
    assert by_id["item_2"].caption == "refined_single"
    assert by_id["item_2"].confidence == 0.96


def test_disk_rest_api_and_harness_tools_with_scope_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    q_dir = tmp_path / "api_quarantine"
    monkeypatch.setenv("ZHENGLI_QUARANTINE_DIR", str(q_dir))

    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client = TestClient(app)
    db: Database = app.state.db
    try:
        # Build realistic test disk tree
        disk = tmp_path / "disk_api"
        b1 = disk / "bundle"
        b2 = disk / "bundle_备份"
        (b1 / "sub").mkdir(parents=True)
        (b2 / "sub").mkdir(parents=True)
        dup_bytes_a = b"A" * 600_000
        dup_bytes_b = b"B" * 600_000
        for root in (b1, b2):
            (root / "sub" / "asset_a.bin").write_bytes(dup_bytes_a)
            (root / "sub" / "asset_b.bin").write_bytes(dup_bytes_b)

        inst_dir = disk / "downloads"
        inst_dir.mkdir()
        (inst_dir / "setup.exe").write_bytes(b"I" * 200_000)
        _make_synthetic_image(inst_dir / "photo_1.png", (100, 150, 200))

        # 1) POST /api/disk/scan validation + execution
        assert client.post("/api/disk/scan", json={"source_dir": str(tmp_path / "nope")}).status_code == 400
        r_scan = client.post(
            "/api/disk/scan",
            json={
                "source_dir": str(disk),
                "recursive": True,
                "run_pass3a_tags": True,
                "run_pass3b_ai_visual": False,
            },
        )
        assert r_scan.status_code == 200
        scan_job = _wait_for_job(db, r_scan.json()["id"])
        assert scan_job["status"] == "completed"

        # 2) GET /api/disk/overview
        r_ov = client.get("/api/disk/overview", params={"path_prefix": str(disk)})
        assert r_ov.status_code == 200
        ov = r_ov.json()
        assert ov["job"]["id"] == scan_job["id"]
        assert ov["summary"]["total_files"] == 6
        assert ov["dup_folders_count"] == 1
        assert ov["dup_folders_reclaimable_bytes"] == 1_200_000

        # 3) GET /api/disk/space-tree (including lazy rebuild when volume_dir_stats cleared)
        with db.session() as conn:
            conn.execute("DELETE FROM volume_dir_stats")
            conn.commit()
        r_tree = client.get("/api/disk/space-tree", params={"root_path": str(disk)})
        assert r_tree.status_code == 200
        tree = r_tree.json()
        assert tree["root_total_bytes"] > 2_400_000
        assert len(tree["children"]) == 3

        # 4) GET /api/disk/large-files
        r_large = client.get(
            "/api/disk/large-files",
            params={"path_prefix": str(disk), "min_size_mb": 0.1, "installers_only": "true"},
        )
        assert r_large.status_code == 200
        large_json = r_large.json()
        assert large_json["total"] == 1
        assert large_json["items"][0]["original_name"] == "setup.exe"

        # 5) GET /api/disk/duplicates
        r_dup = client.get(
            "/api/disk/duplicates",
            params={"path_prefix": str(disk), "min_folder_files": 2, "min_folder_mb": 0.5},
        )
        assert r_dup.status_code == 200
        dup_json = r_dup.json()
        assert len(dup_json["duplicate_folders"]) == 1
        assert dup_json["folder_reclaimable_bytes"] == 1_200_000
        assert len(dup_json["exact_groups"]) == 2

        # 6) Harness tools respecting ScopeGuard (register disk as watched, leave outside dir unregistered)
        unreg_dir = tmp_path / "unregistered_outside"
        unreg_dir.mkdir()
        (unreg_dir / "secret.bin").write_bytes(b"S" * 100)
        db.upsert_watched_folder({"source_dir": str(disk), "enabled": True})
        sess = db.create_agent_session(title="v08_scope_test")
        guard = ScopeGuard(db, app.state.config_store, sess)
        assert guard.is_blocked_system_path(disk / ".zhengli-quarantine" / "batch_x") is True

        ctx = ToolContext(
            db=db,
            config_store=app.state.config_store,
            engine=app.state.engine,
            client=MagicMock(),
            session=sess,
            scope=guard,
        )
        reg = ToolRegistry()

        ok_tree = reg.execute("query_disk_space_tree", {"root_path": str(disk)}, ctx)
        assert ok_tree["ok"] is True and len(ok_tree["children"]) == 3
        assert len(ctx.citations) >= 1

        # System & .zhengli-quarantine paths are always blocked even on an indexed volume
        blocked_q_tree = reg.execute(
            "query_disk_space_tree",
            {"root_path": str(disk / ".zhengli-quarantine")},
            ctx,
        )
        assert blocked_q_tree["ok"] is False

        blocked_sys_tree = reg.execute(
            "query_disk_space_tree",
            {"root_path": "C:\\Windows\\System32"},
            ctx,
        )
        assert blocked_sys_tree["ok"] is False

        ok_dups = reg.execute("find_duplicate_folders", {"path_prefix": str(disk), "min_mb": 0.5}, ctx)
        assert ok_dups["ok"] is True and ok_dups["group_count"] == 1
        assert ok_dups["total_reclaimable_bytes"] == 1_200_000

        blocked_q_dups = reg.execute(
            "find_duplicate_folders",
            {"path_prefix": str(disk / ".zhengli-quarantine")},
            ctx,
        )
        assert blocked_q_dups["ok"] is False

        # Volume-scoped session denies access to volume_id outside session scope
        scoped_sess = db.create_agent_session(
            title="v08_vol_restricted",
            scope={"volume_ids": ["vol_other_only"]},
        )
        scoped_ctx = ToolContext(
            db=db,
            config_store=app.state.config_store,
            engine=app.state.engine,
            client=MagicMock(),
            session=scoped_sess,
            scope=ScopeGuard(db, app.state.config_store, scoped_sess),
        )
        disk_vol_id = str(ov["summary"].get("volume_id") or "") or str(scan_job.get("volume_id") or "")
        if disk_vol_id:
            assert (
                reg.execute("query_disk_space_tree", {"volume_id": disk_vol_id}, scoped_ctx)["ok"]
                is False
            )
            assert (
                reg.execute("find_duplicate_folders", {"volume_id": disk_vol_id}, scoped_ctx)["ok"]
                is False
            )

        # Fresh ScopeGuard without C:\ indexed blocks unregistered_outside directory
        iso_cfg = ConfigStore(tmp_path / "iso_data")
        iso_db = Database(iso_cfg.db_path)
        try:
            iso_sess = iso_db.create_agent_session(title="v08_iso_scope")
            iso_ctx = ToolContext(
                db=iso_db,
                config_store=iso_cfg,
                engine=MagicMock(),
                client=MagicMock(),
                session=iso_sess,
                scope=ScopeGuard(iso_db, iso_cfg, iso_sess),
            )
            assert reg.execute("query_disk_space_tree", {"root_path": str(unreg_dir)}, iso_ctx)["ok"] is False
            assert reg.execute("find_duplicate_folders", {"path_prefix": str(unreg_dir)}, iso_ctx)["ok"] is False
        finally:
            iso_db.close()

        # 7) POST /api/disk/tag-visual (mock grid VLM call so completely offline)
        with patch(
            "zhengli.ai.client.LocalAIClient.classify_visual_grid",
            new=AsyncMock(
                return_value=[
                    {
                        "slot": 1,
                        "category_id": "photos",
                        "subcategory_id": "screenshots",
                        "caption": "api_grid_test",
                        "tags": ["grid"],
                        "confidence": 0.95,
                    }
                ]
            ),
        ):
            r_vis = client.post(
                "/api/disk/tag-visual",
                json={"dir_path": str(inst_dir), "media_kind": "photo", "max_items": 10},
            )
            assert r_vis.status_code == 200
            vis_job = _wait_for_job(db, r_vis.json()["id"])
            assert vis_job["status"] == "completed"
            assert vis_job["job_mode"] == "visual_grid"

        # 8) POST /api/disk/quarantine + GET /api/disk/quarantine + POST .../trash
        assert client.post("/api/disk/quarantine", json={}).status_code == 400
        setup_id = large_json["items"][0]["id"]
        r_q = client.post(
            "/api/disk/quarantine",
            json={"item_ids": [setup_id], "dir_paths": [str(b2)], "same_volume": True},
        )
        assert r_q.status_code == 200
        q_res = r_q.json()
        assert q_res["moved"] == 2
        assert len(q_res["batch_ids"]) == 2
        assert q_res["batch_id"] == q_res["batch_ids"][0]
        assert not (inst_dir / "setup.exe").exists()
        assert not b2.exists()

        r_q_list = client.get("/api/disk/quarantine")
        assert r_q_list.status_code == 200
        listed_ids = {b["batch_id"] for b in r_q_list.json()["batches"]}
        assert set(q_res["batch_ids"]).issubset(listed_ids)

        assert client.post("/api/disk/quarantine/nonexistent_batch/trash").status_code == 404
        mock_s2t = MagicMock()
        with patch("zhengli.engine.executor.send2trash", new=mock_s2t):
            for bid in q_res["batch_ids"]:
                r_tr = client.post(f"/api/disk/quarantine/{bid}/trash")
                assert r_tr.status_code == 200
                assert r_tr.json()["errors"] == []
        assert mock_s2t.call_count == 2
    finally:
        db.close()
