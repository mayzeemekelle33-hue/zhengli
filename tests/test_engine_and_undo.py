"""Tests for JSON VLM parsing, FTS5 ZH/EN search, dedup, proposals, transactions, Undo & watcher policy."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from zhengli.ai.prompts import ClassificationOutput, parse_classification_json
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine import (
    EventBus,
    ZhengliEngine,
    execute_items,
    find_duplicate_groups,
    quarantine_item,
    undo_batch,
)
from zhengli.taxonomy import default_taxonomy


def _draw_pattern(path: Path, seed: int, size: tuple[int, int] = (256, 256)) -> None:
    img = Image.new("RGB", size, (240, 240, 240))
    draw = ImageDraw.Draw(img)
    shift = seed * 35
    draw.rectangle([20, 20, size[0] // 2, size[1] - 30], fill=((40 + shift) % 240, 90, 180))
    draw.ellipse([size[0] // 3, 40, size[0] - 20, size[1] - 40], fill=(220, (130 + shift) % 240, 50))
    img.save(path, quality=92)


def test_parse_vlm_json_with_think_tags_and_fences() -> None:
    tax = default_taxonomy()
    raw = (
        "<think>Looks like a Chinese national ID card.</think>\n"
        "```json\n"
        '{"category_id": "photos", "subcategory_id": "ids_certificates", '
        '"confidence": 94, "caption": "身份证正面照片", "ocr_text": "公民身份号码", '
        '"tags": ["证件", "身份证", "证件"], "sensitive": false, '
        '"suggested_filename": "2026-12-08_身份证"}\n'
        "```"
    )
    out = parse_classification_json(raw, tax)
    assert out.category_id == "photos"
    assert out.subcategory_id == "ids_certificates"
    assert out.confidence == 0.94
    assert out.sensitive is True  # auto-flagged by sensitive taxonomy subcategory
    assert out.tags == ["证件", "身份证"]


def test_fts5_bilingual_and_short_cjk_search(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.upsert_file_item(
        {
            "source_path": str(tmp_path / "a.jpg"),
            "original_name": "WX_2026.jpg",
            "caption": "星巴克咖啡消费小票与电子发票",
            "ocr_text": "Starbucks Coffee Invoice #8842",
            "tags": ["发票", "咖啡"],
            "status": "needs_review",
        }
    )
    db.upsert_file_item(
        {
            "source_path": str(tmp_path / "b.jpg"),
            "original_name": "orange_cat.jpg",
            "caption": "一只晒太阳的橘猫",
            "tags": ["猫", "宠物"],
            "status": "needs_review",
        }
    )

    assert db.query_file_items(q="Starbucks")[1] == 1
    assert db.query_file_items(q="星巴克咖啡")[1] == 1
    assert db.query_file_items(q="发票")[1] == 1  # 2-char CJK
    assert db.query_file_items(q="猫")[1] == 1  # 1-char CJK
    assert db.query_file_items(q="nonexistent_xyz")[1] == 0


def test_scan_move_sidecars_empty_dir_cleanup_and_undo(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    cfg = AppSettings(cleanup_empty_dirs=True, output_language="zh-CN")
    store.save_settings(cfg)
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db, EventBus())

    src = tmp_path / "src"
    nested = src / "trip" / "day1"
    nested.mkdir(parents=True)
    dest = tmp_path / "dest"

    raw_file = nested / "IMG_0001.CR3"
    jpg_sidecar = nested / "IMG_0001.JPG"
    xmp_sidecar = nested / "IMG_0001.xmp"
    raw_file.write_bytes(b"RAWDATA_12345")
    _draw_pattern(jpg_sidecar, seed=0)
    xmp_sidecar.write_text("<xmp>edit</xmp>", encoding="utf-8")

    # Add deterministic rule with rename disabled first
    db.create_rule(
        {
            "name": "RAW rule",
            "priority": 1,
            "ext_pattern": ".cr3",
            "category_id": "photos",
            "subcategory_id": "travel_landscapes",
        }
    )

    job = engine.start_scan_job(str(src), dest_root=str(dest), use_ai=False, sync=True)
    assert job["status"] == "completed"
    assert job["total_files"] == 1

    # Second scan hits incremental cache!
    job2 = engine.start_scan_job(str(src), dest_root=str(dest), use_ai=False, sync=True)
    assert job2["cached_files"] == 1

    items, _ = db.query_file_items(job_id=job2["id"])
    item = items[0]
    # Enable reversible AI rename for this item
    db.update_file_item(
        item["id"],
        suggested_filename="2026-12-08_山间日落",
        rename_enabled=True,
    )
    item = db.get_file_item(item["id"])
    assert item is not None
    new_dst = engine.recompute_item_destination(item)
    db.update_file_item(item["id"], destination_path=new_dst)

    # Execute move (force cross-volume checksum-verified path!)
    with patch("zhengli.engine.executor.is_same_volume", return_value=False):
        res = execute_items(db, store, [item["id"]], source="test")
    assert res["succeeded"] == 1 and res["failed"] == 0

    moved_primary = Path(res["transactions"][0]["dst_path"])
    assert moved_primary.exists()
    assert moved_primary.name == "2026-12-08_山间日落.cr3"
    assert (moved_primary.parent / "2026-12-08_山间日落.JPG").exists()
    assert (moved_primary.parent / "2026-12-08_山间日落.xmp").exists()
    assert not raw_file.exists()
    # Nested empty folders removed, source root preserved
    assert not nested.exists()
    assert src.exists()

    # 1-click Undo restores primary, sidecars, and cleaned empty directories!
    undo_res = undo_batch(db, res["batch_id"])
    assert undo_res["reverted"] == 1 and undo_res["failed"] == 0
    assert raw_file.exists() and raw_file.read_bytes() == b"RAWDATA_12345"
    assert jpg_sidecar.exists()
    assert xmp_sidecar.exists()
    assert not moved_primary.exists()


def test_copy_undo_protects_modified_copy_and_quarantine(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db, EventBus())

    src = tmp_path / "src"
    src.mkdir()
    doc = src / "contract.txt"
    doc.write_text("重要合同协议", encoding="utf-8")

    job = engine.start_scan_job(str(src), dest_root=str(tmp_path / "dest"), action_mode="copy", use_ai=False, sync=True)
    items, _ = db.query_file_items(job_id=job["id"])
    item = items[0]

    res = execute_items(db, store, [item["id"]], action_override="copy")
    assert res["succeeded"] == 1
    copied = Path(res["transactions"][0]["dst_path"])
    assert doc.exists() and copied.exists()

    # Tamper with copied file — undo must refuse to delete modified copy
    copied.write_text("user edited copy", encoding="utf-8")
    undo_res = undo_batch(db, res["batch_id"])
    assert undo_res["failed"] == 1
    assert copied.exists()

    # Quarantine & undo
    qtx = quarantine_item(db, store, item["id"], dest_root=tmp_path / "dest")
    qdst = Path(qtx["dst_path"])
    assert "_重复文件" in str(qdst) and qdst.exists() and not doc.exists()
    undo_q = undo_batch(db, qtx["batch_id"])
    assert undo_q["reverted"] == 1 and doc.exists() and not qdst.exists()


def test_duplicates_exact_and_near_and_dismiss(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db, EventBus())

    src = tmp_path / "imgs"
    src.mkdir()
    _draw_pattern(src / "orig.jpg", seed=0, size=(400, 400))
    (src / "orig_copy.jpg").write_bytes((src / "orig.jpg").read_bytes())
    with Image.open(src / "orig.jpg") as orig_im:
        orig_im.resize((200, 200)).save(src / "resized.jpg", quality=75)

    engine.start_scan_job(str(src), dest_root=str(tmp_path / "out"), use_ai=False, sync=True)
    items = db.list_all_active_for_dedup()
    report = find_duplicate_groups(items, set(), phash_threshold=8)
    assert report["exact_count"] == 1
    assert report["near_count"] == 1

    # Dismiss exact group
    exact_ids = [x["id"] for x in report["exact_groups"][0]["items"]]
    db.dismiss_duplicate_pair(exact_ids[0], exact_ids[1])
    report2 = find_duplicate_groups(items, db.get_dismissed_pairs(), phash_threshold=8)
    assert report2["exact_count"] == 0


def test_watcher_policy_holds_sensitive_and_low_conf_and_approves_proposal(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db, EventBus())

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    dest = tmp_path / "lib"

    wf = db.upsert_watched_folder(
        {
            "source_dir": str(inbox),
            "dest_root": str(dest),
            "auto_move": True,
            "confidence_threshold": 0.85,
            "use_ai": True,
        }
    )

    f_high = inbox / "coffee.jpg"
    f_sens = inbox / "id_front.jpg"
    f_low = inbox / "mystery.jpg"
    _draw_pattern(f_high, seed=1)
    _draw_pattern(f_sens, seed=2)
    _draw_pattern(f_low, seed=3)

    def fake_classify(self, unit, extracted, tax):
        if unit.original_name == "coffee.jpg":
            return (
                ClassificationOutput(
                    category_id="photos",
                    subcategory_id="food",
                    proposed_subcategory="咖啡拉花",
                    confidence=0.95,
                    caption="一杯拿铁咖啡",
                ),
                "mock-vlm",
                "vlm",
            )
        if unit.original_name == "id_front.jpg":
            return (
                ClassificationOutput(
                    category_id="photos",
                    subcategory_id="ids_certificates",
                    confidence=0.99,
                    caption="身份证",
                    sensitive=True,
                    sensitive_reason="National ID",
                ),
                "mock-vlm",
                "vlm",
            )
        return (
            ClassificationOutput(
                category_id="photos",
                subcategory_id="products_objects",
                proposed_subcategory="咖啡拉花",
                confidence=0.55,
                caption="模糊照片",
            ),
            "mock-vlm",
            "vlm",
        )

    with (
        patch("zhengli.ai.client.LocalAIClient.health_check", return_value={"reachable": True}),
        patch("zhengli.ai.client.LocalAIClient.classify", new=fake_classify),
    ):
        r_high = engine.process_watched_file(f_high, wf)
        r_sens = engine.process_watched_file(f_sens, wf)
        r_low = engine.process_watched_file(f_low, wf)

    assert r_high is not None and r_high["status"] == "executed" and not f_high.exists()
    assert r_sens is not None and r_sens["status"] == "needs_review" and f_sens.exists()
    assert r_low is not None and r_low["status"] == "needs_review" and f_low.exists()

    # Proposed subcategory created & approvable
    props = db.list_proposed_subcategories("pending")
    assert len(props) == 1 and props[0]["sample_count"] == 2
    res_prop = engine.approve_proposal(props[0]["id"], label_zh="咖啡拉花", label_en="Latte_Art")
    assert res_prop["reassigned_items"] == 1  # f_low reassigned; f_high already executed
    assert store.load_taxonomy().get_category("photos").get_subcategory(props[0]["slug"]) is not None

    # Watcher must ignore an already-executed file at its destination path (prevents in-place move loops)
    moved_high = Path(r_high["current_path"])
    assert moved_high.exists()
    wf_inplace = db.upsert_watched_folder(
        {"source_dir": str(dest), "in_place": True, "auto_move": True, "use_ai": False}
    )
    assert engine.process_watched_file(moved_high, wf_inplace) is None


def test_database_persistent_conn_batch_bulk_migrations_and_vacuum(tmp_path: Path) -> None:
    # 1. Verify idempotent migration from a pre-v0.4 database lacking v2 rule/job columns
    legacy_db_path = tmp_path / "legacy.db"
    raw_conn = sqlite3.connect(str(legacy_db_path))
    raw_conn.executescript(
        """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY, source_dir TEXT NOT NULL, dest_root TEXT NOT NULL,
            in_place INTEGER NOT NULL DEFAULT 0, recursive INTEGER NOT NULL DEFAULT 1,
            action_mode TEXT NOT NULL DEFAULT 'move', use_ai INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'queued', total_files INTEGER NOT NULL DEFAULT 0,
            processed_files INTEGER NOT NULL DEFAULT 0, classified_files INTEGER NOT NULL DEFAULT 0,
            cached_files INTEGER NOT NULL DEFAULT 0, skipped_projects INTEGER NOT NULL DEFAULT 0,
            failed_files INTEGER NOT NULL DEFAULT 0, current_file TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '', started_at TEXT, finished_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE rules (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 100,
            enabled INTEGER NOT NULL DEFAULT 1, ext_pattern TEXT NOT NULL DEFAULT '',
            name_regex TEXT NOT NULL DEFAULT '', source_glob TEXT NOT NULL DEFAULT '',
            keyword TEXT NOT NULL DEFAULT '', min_size_bytes INTEGER, max_size_bytes INTEGER,
            category_id TEXT NOT NULL, subcategory_id TEXT NOT NULL,
            sensitive INTEGER NOT NULL DEFAULT 0, rename_enabled INTEGER, created_at TEXT NOT NULL
        );
        """
    )
    raw_conn.commit()
    raw_conn.close()

    db = Database(legacy_db_path)

    # 2. V2 rule persistence + update
    rule = db.create_rule(
        {
            "name": "Invoices OCR",
            "priority": 10,
            "category_id": "documents",
            "subcategory_id": "finance_tax",
            "spec": {"when": {"op": "all", "conditions": [{"field": "ocr_text", "op": "contains", "value": "发票"}]}},
            "actions": {"add_tags": ["财税"], "dest_template": "{Category}/{YYYY}"},
            "stop_on_match": False,
            "conflict_policy": "keep_newer",
        }
    )
    assert rule["stop_on_match"] is False
    assert rule["conflict_policy"] == "keep_newer"
    assert rule["actions"]["add_tags"] == ["财税"]
    rule_u = db.update_rule(rule["id"], {"conflict_policy": "skip", "stop_on_match": True})
    assert rule_u is not None and rule_u["conflict_policy"] == "skip" and rule_u["stop_on_match"] is True

    # 3. Job metrics_json encode/decode
    job = db.create_job(str(tmp_path), str(tmp_path / "out"))
    assert "metrics" not in job
    job_m = db.update_job(job["id"], metrics={"rate_per_min": 600.0, "stage_counts": {"rule_l0": 3}})
    assert job_m is not None and job_m["metrics"]["stage_counts"]["rule_l0"] == 3

    # 4. Batch upsert + partial-update conflict preservation + bulk update + find_by_size_and_partial
    batch_in = [
        {
            "source_path": str(tmp_path / f"f_{i}.txt"),
            "original_name": f"f_{i}.txt",
            "ext": ".txt",
            "size_bytes": 2048,
            "partial_hash": "same_ph" if i < 2 else f"ph_{i}",
            "caption": f"测试合同 文档编号 DOC-{i:03d}",
            "tags": ["合同"],
            "status": "needs_review",
        }
        for i in range(10)
    ]
    inserted = db.upsert_file_items_batch(batch_in)
    assert len(inserted) == 10
    # Conflict upsert touching only status must preserve caption & tags
    re_up = db.upsert_file_item({"source_path": str(tmp_path / "f_0.txt"), "status": "approved"})
    assert re_up["id"] == inserted[0]["id"]
    assert re_up["caption"] == "测试合同 文档编号 DOC-000"
    assert re_up["tags"] == ["合同"]
    assert re_up["status"] == "approved"

    # Lazy hash collision query
    hits = db.find_by_size_and_partial(2048, "same_ph", exclude_source=str(tmp_path / "f_0.txt"))
    assert len(hits) == 1 and hits[0]["original_name"] == "f_1.txt"

    # Bulk update in one transaction
    n_upd = db.update_file_items_bulk([(it["id"], {"status": "approved", "tags": ["批量"]}) for it in inserted[1:5]])
    assert n_upd == 4
    assert db.get_file_item(inserted[2]["id"])["tags"] == ["批量"]

    # FTS5 + VACUUM on persistent connection + close & safe reopen
    assert db.query_file_items(q="DOC-007")[1] == 1
    opt = db.optimize_database()
    assert opt["bytes_after"] > 0
    db.close()
    assert db.get_job(job["id"])["metrics"]["rate_per_min"] == 600.0
    db.close()


def test_lazy_full_hash_skips_unique_large_and_backfills_collisions(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    store.save_settings(AppSettings(lazy_full_hash=True, prefetch_workers=2))
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db, EventBus())

    src = tmp_path / "big_src"
    src.mkdir()
    # Unique 2.2 MiB file -> must NOT compute full SHA-256
    uniq_file = src / "unique_blob.dat"
    uniq_file.write_bytes(b"U" * (2_300_000))
    # Duplicate 2.2 MiB pair -> collision on size+partial MUST compute full SHA-256 on BOTH!
    dup_payload = b"D" * 100_000 + b"M" * 2_100_000 + b"E" * 100_000
    (src / "dup_1.dat").write_bytes(dup_payload)
    (src / "dup_2.dat").write_bytes(dup_payload)

    job = engine.start_scan_job(str(src), dest_root=str(tmp_path / "out"), use_ai=False, sync=True)
    assert job["status"] == "completed"
    items, _ = db.query_file_items(limit=20)
    by_name = {it["original_name"]: it for it in items}

    assert by_name["unique_blob.dat"]["partial_hash"] != ""
    assert by_name["unique_blob.dat"]["sha256"] == ""
    assert by_name["dup_1.dat"]["sha256"] != ""
    assert by_name["dup_1.dat"]["sha256"] == by_name["dup_2.dat"]["sha256"]

    report = find_duplicate_groups(db.list_all_active_for_dedup(), set())
    assert report["exact_count"] == 1
    db.close()
