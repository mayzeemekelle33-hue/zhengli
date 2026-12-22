"""Tests for Rulebook Engine v2, YAML/JSON import/export, starter packs, tree diff, and executor policies."""

from __future__ import annotations

import os
import time
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

import pytest

from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine.executor import execute_items
from zhengli.engine.rulebook import (
    export_rulebook,
    get_rule_pack,
    import_rulebook,
    list_rule_packs,
)
from zhengli.engine.rules import (
    evaluate_rules,
    find_matching_rule,
    match_builtin_asset_rule,
    match_rule,
    preset_static_rules,
    rule_needs_extraction,
    simulate_rule,
)
from zhengli.engine.tree_diff import build_plan_tree
from zhengli.extractors.pipeline import ExtractedContent
from zhengli.scanner.walker import ScannedUnit
from zhengli.taxonomy import (
    get_taxonomy_preset,
    render_destination_path,
)

_DiskUsage = namedtuple("_DiskUsage", ["total", "used", "free"])


def _unit(
    path: Path,
    *,
    ext: str | None = None,
    media_kind: str = "photo",
    size_bytes: int = 1024,
    age_days: float = 0.0,
    is_project_dir: bool = False,
) -> ScannedUnit:
    eff_ext = ext if ext is not None else path.suffix.lower()
    mtime_ns = int((time.time() - age_days * 86400.0) * 1e9)
    return ScannedUnit(
        path=path,
        original_name=path.name,
        ext=eff_ext,
        media_kind=media_kind,  # type: ignore[arg-type]
        size_bytes=size_bytes,
        mtime_ns=mtime_ns,
        is_project_dir=is_project_dir,
    )


def test_rule_needs_extraction_fast_vs_deep_fields() -> None:
    fast_rule = {
        "name": "Fast ext + age + size",
        "spec": {
            "when": {
                "op": "all",
                "conditions": [
                    {"field": "ext", "op": "in", "value": [".exe", ".msi"]},
                    {"field": "age_days", "op": "gte", "value": 30},
                    {"field": "size_bytes", "op": "gt", "value": 1000},
                    {"field": "path", "op": "glob", "value": "*/downloads/*"},
                ],
            }
        },
    }
    assert rule_needs_extraction(fast_rule) is False

    legacy_fast = {"name": "Legacy ext", "ext_pattern": ".ttf,.otf", "min_size_bytes": 100}
    assert rule_needs_extraction(legacy_fast) is False

    legacy_kw = {"name": "Legacy keyword", "keyword": "发票"}
    assert rule_needs_extraction(legacy_kw) is True

    for ext_field in (
        "ocr_text",
        "doc_snippet",
        "keyword",
        "width",
        "height",
        "orientation",
        "has_alpha",
        "dominant_color",
        "duration_sec",
        "exif_make",
        "exif_model",
        "has_gps",
        "archive_member_exts",
        "pages",
        "is_raw",
        "animated",
    ):
        rule = {
            "name": f"Deep {ext_field}",
            "spec": {"when": {"op": "any", "conditions": [{"field": ext_field, "op": "exists"}]}},
        }
        assert rule_needs_extraction(rule) is True, f"Expected extraction needed for {ext_field}"


def test_evaluate_rules_nested_groups_all_operators_and_captures(tmp_path: Path) -> None:
    pdf_path = tmp_path / "Downloads" / "2026-08_ACME_电子发票_001.pdf"
    u = _unit(pdf_path, media_kind="document", size_bytes=250_000, age_days=12.0)
    ext = ExtractedContent(
        width=1240,
        height=1754,
        doc_snippet="电子发票 增值税专用发票 税额 128.00",
        metadata={
            "pages": 2,
            "orientation": "portrait",
            "has_alpha": False,
            "dominant_color": "white",
            "make": "Apple",
            "model": "iPhone 15 Pro",
            "has_gps": True,
            "top_extensions": {".psd": 3, ".png": 12},
            "is_raw": False,
            "animated": False,
        },
    )

    rules = [
        {
            "id": "r1",
            "name": "Invoice nested rule",
            "priority": 10,
            "enabled": True,
            "category_id": "areas",
            "subcategory_id": "invoices_receipts",
            "spec": {
                "when": {
                    "op": "all",
                    "conditions": [
                        {"field": "ext", "op": "in", "value": ["pdf", "jpg"]},
                        {"field": "ext", "op": "not_in", "value": [".exe", ".zip"]},
                        {"field": "name", "op": "startswith", "value": "2026"},
                        {"field": "name", "op": "endswith", "value": ".pdf"},
                        {"field": "name", "op": "regex", "value": r"(?P<ym>20\d{2}-\d{2})_(?P<vendor>[A-Z]+)_"},
                        {"field": "path", "op": "glob", "value": "*/downloads/*"},
                        {"field": "size_bytes", "op": "gt", "value": 1000},
                        {"field": "size_bytes", "op": "lte", "value": 1_000_000},
                        {"field": "age_days", "op": "gte", "value": 10},
                        {"field": "age_days", "op": "lt", "value": 30},
                        {"field": "pages", "op": "eq", "value": 2},
                        {"field": "orientation", "op": "ne", "value": "landscape"},
                        {"field": "exif_model", "op": "exists"},
                        {"field": "duration_sec", "op": "not_exists"},
                        {"field": "archive_member_exts", "op": "contains", "value": ".psd"},
                        {"field": "archive_member_exts", "op": "not_contains", "value": ".exe"},
                        {
                            "op": "any",
                            "conditions": [
                                {"field": "ocr_text", "op": "any_words", "value": ["价税合计", "收据"]},
                                {"field": "doc_snippet", "op": "all_words", "value": ["电子发票", "税额"]},
                            ],
                        },
                        {
                            "op": "none",
                            "conditions": [
                                {"field": "name", "op": "contains", "value": "draft"},
                                {"field": "is_raw", "op": "eq", "value": True},
                            ],
                        },
                    ],
                }
            },
            "actions": {
                "add_tags": ["发票", "财务"],
                "dest_template": "{Category}/{Subpath}/{Regex.ym}/{Regex.vendor}",
                "rename_template": "{Regex.ym}_{Regex.vendor}_{Stem}",
                "action_mode": "move",
            },
            "stop_on_match": True,
            "conflict_policy": "keep_newer",
        }
    ]

    ev = evaluate_rules(rules, u, extracted=ext, ocr_text="增值税 价税合计")
    assert ev is not None
    assert ev.category_id == "areas"
    assert ev.subcategory_id == "invoices_receipts"
    assert ev.captures == {"ym": "2026-08", "vendor": "ACME"}
    assert ev.tags == ["发票", "财务"]
    assert ev.conflict_policy == "keep_newer"
    assert ev.action_mode == "move"
    assert ev.requires_extraction is True

    # Verify rendered destination uses captured regex tokens
    para = get_taxonomy_preset("para_jd")
    dst = render_destination_path(
        tmp_path / "Out",
        para,
        ev.category_id,
        ev.subcategory_id,
        u.original_name,
        u.ext,
        captures=ev.captures,
        template_override=ev.dest_template,
        rename_template_override=ev.rename_template,
    )
    assert dst == tmp_path / "Out" / "20_领域" / "21_财务与票据" / "21.01_发票与小票" / "2026-08" / "ACME" / "2026-08_ACME_2026-08_ACME_电子发票_001.pdf"


def test_stop_on_match_fallthrough_and_pre_extract_priority_guard(tmp_path: Path) -> None:
    u = _unit(tmp_path / "receipt_2026.jpg", media_kind="photo", size_bytes=50_000)

    # Rule 1 tags & continues; Rule 2 classifies & stops; Rule 3 should not run
    chain = [
        {
            "name": "Tag receipt",
            "priority": 10,
            "enabled": True,
            "category_id": "",
            "subcategory_id": "",
            "spec": {"when": {"field": "name", "op": "contains", "value": "receipt"}},
            "actions": {"add_tags": ["receipt", "finance"]},
            "stop_on_match": False,
        },
        {
            "name": "Classify JPG",
            "priority": 20,
            "enabled": True,
            "category_id": "photos",
            "subcategory_id": "receipts_invoices",
            "sensitive": True,
            "spec": {"when": {"field": "ext", "op": "eq", "value": ".jpg"}},
            "actions": {"add_tags": ["finance", "jpg"], "dest_template": "{Category}/{Subcategory}/{YYYY}"},
            "stop_on_match": True,
            "conflict_policy": "skip",
        },
        {
            "name": "Should not run",
            "priority": 30,
            "enabled": True,
            "category_id": "other",
            "subcategory_id": "misc",
            "spec": {"when": {"field": "ext", "op": "eq", "value": ".jpg"}},
            "actions": {"add_tags": ["never"]},
        },
    ]
    ev = evaluate_rules(chain, u, pre_extract_only=True)
    assert ev is not None
    assert len(ev.matched_rules) == 2
    assert ev.category_id == "photos" and ev.subcategory_id == "receipts_invoices"
    assert ev.tags == ["receipt", "finance", "jpg"]
    assert ev.sensitive is True
    assert ev.conflict_policy == "skip"
    assert ev.dest_template == "{Category}/{Subcategory}/{YYYY}"

    # Priority guard: high-priority OCR rule BEFORE low-priority fast rule MUST defer when pre_extract_only=True
    guarded = [
        {
            "name": "High-prio OCR invoice",
            "priority": 5,
            "enabled": True,
            "category_id": "photos",
            "subcategory_id": "receipts_invoices",
            "spec": {"when": {"field": "ocr_text", "op": "contains", "value": "发票"}},
        },
        {
            "name": "Low-prio catch-all JPG",
            "priority": 50,
            "enabled": True,
            "category_id": "photos",
            "subcategory_id": "portraits",
            "spec": {"when": {"field": "ext", "op": "eq", "value": ".jpg"}},
        },
    ]
    assert evaluate_rules(guarded, u, pre_extract_only=True) is None
    ev_stage1 = evaluate_rules(guarded, u, ocr_text="电子发票 税额 10元", pre_extract_only=False)
    assert ev_stage1 is not None and ev_stage1.subcategory_id == "receipts_invoices"


def test_legacy_rule_functions_and_l0_all_presets(tmp_path: Path) -> None:
    u = _unit(tmp_path / "work" / "report_2026.pdf", media_kind="document", size_bytes=4096)
    legacy = {
        "name": "Legacy PDF",
        "ext_pattern": ".pdf",
        "name_regex": r"report_\d{4}",
        "source_glob": "*/work/*",
        "keyword": "quarterly",
        "min_size_bytes": 1000,
        "max_size_bytes": 10000,
        "category_id": "documents",
        "subcategory_id": "work_reports",
    }
    assert match_rule(legacy, u, doc_snippet="Quarterly summary") is True
    assert match_rule(legacy, u, doc_snippet="unrelated") is False
    assert find_matching_rule([legacy], u, doc_snippet="Quarterly summary") == legacy

    # L0 builtin router & preset_static_rules resolve across all 4 presets
    font_unit = _unit(tmp_path / "Roboto.otf", media_kind="design")
    for preset_id in ("para_jd", "asset_library", "johnny_decimal", "general"):
        tax = get_taxonomy_preset(preset_id)
        hit = match_builtin_asset_rule(font_unit, ExtractedContent(), tax)
        assert hit is not None and hit["subcategory_id"] == "fonts"
        seeded = preset_static_rules(tax)
        assert len(seeded) >= 5
        for sr in seeded:
            cat = tax.get_category(sr["category_id"])
            assert cat is not None and cat.get_subcategory(sr["subcategory_id"]) is not None


def test_simulate_rule_dry_run_with_clause_trace(tmp_path: Path) -> None:
    tax = get_taxonomy_preset("para_jd")
    items = [
        {
            "id": "i1",
            "original_name": "2026-03_AWS_Invoice.pdf",
            "source_path": str(tmp_path / "Inbox" / "2026-03_AWS_Invoice.pdf"),
            "ext": ".pdf",
            "media_kind": "document",
            "size_bytes": 120_000,
            "mtime_ns": int(time.time() * 1e9),
            "ocr_text": "Tax Invoice AWS Cloud",
            "metadata": {"pages": 1},
        },
        {
            "id": "i2",
            "original_name": "cat.jpg",
            "source_path": str(tmp_path / "Inbox" / "cat.jpg"),
            "ext": ".jpg",
            "media_kind": "photo",
            "size_bytes": 80_000,
            "mtime_ns": int(time.time() * 1e9),
        },
    ]
    rule = {
        "name": "Simulate Invoice",
        "priority": 10,
        "enabled": True,
        "category_id": "areas",
        "subcategory_id": "invoices_receipts",
        "spec": {
            "when": {
                "op": "all",
                "conditions": [
                    {"field": "ext", "op": "eq", "value": ".pdf"},
                    {"field": "name", "op": "regex", "value": r"(?P<ym>20\d{2}-\d{2})_(?P<vendor>[A-Z]+)_"},
                    {"field": "ocr_text", "op": "any_words", "value": ["Invoice", "发票"]},
                ],
            }
        },
        "actions": {
            "add_tags": ["账单"],
            "dest_template": "{Category}/{Subpath}/{Regex.ym}",
        },
    }
    sim = simulate_rule(rule, items, tax, dest_root=tmp_path / "Organized", output_lang="zh-CN")
    assert sim["total_tested"] == 2
    assert sim["matched_count"] == 1
    m = sim["matches"][0]
    assert m["item_id"] == "i1"
    assert m["winning_rule"] == "Simulate Invoice"
    assert m["captures"] == {"ym": "2026-03", "vendor": "AWS"}
    assert m["tags"] == ["账单"]
    assert "2026-03" in m["destination_path"]
    assert len(m["clause_trace"]) == 3
    assert all(c["passed"] is True for c in m["clause_trace"])


def test_rulebook_yaml_json_roundtrip_validation_and_packs() -> None:
    sample_rules = [
        {
            "name": "发票归档",
            "priority": 10,
            "enabled": True,
            "category_id": "areas",
            "subcategory_id": "invoices_receipts",
            "spec": {
                "when": {
                    "op": "all",
                    "conditions": [
                        {"field": "ext", "op": "in", "value": [".pdf", ".jpg"]},
                        {"field": "ocr_text", "op": "any_words", "value": ["电子发票", "税额"]},
                    ],
                }
            },
            "actions": {"add_tags": ["发票"], "dest_template": "{Category}/{Subpath}/{YYYY}"},
            "stop_on_match": True,
            "conflict_policy": "keep_newer",
        }
    ]

    yaml_text = export_rulebook(sample_rules, fmt="yaml")
    assert "发票归档" in yaml_text
    parsed_yaml = import_rulebook(yaml_text, fmt="auto")
    assert len(parsed_yaml) == 1
    assert parsed_yaml[0]["name"] == "发票归档"
    assert parsed_yaml[0]["conflict_policy"] == "keep_newer"
    assert parsed_yaml[0]["spec"]["when"]["op"] == "all"

    json_text = export_rulebook(sample_rules, fmt="json")
    parsed_json = import_rulebook(json_text, fmt="json")
    assert parsed_json[0]["actions"]["add_tags"] == ["发票"]

    # Validation rejects bad operators, invalid regex, bad conflict policy, missing name
    with pytest.raises(ValueError):
        import_rulebook("rules:\n  - name: ''\n")
    with pytest.raises(ValueError):
        import_rulebook("rules:\n  - name: bad\n    spec:\n      when:\n        field: ext\n        op: bogus_op\n        value: .pdf\n")
    with pytest.raises(ValueError):
        import_rulebook("rules:\n  - name: bad_rx\n    spec:\n      when:\n        field: name\n        op: regex\n        value: '[unclosed'\n")
    with pytest.raises(ValueError):
        import_rulebook("rules:\n  - name: bad_cp\n    conflict_policy: nuke_disk\n")
    with pytest.raises(ValueError):
        import_rulebook("rules:\n  - name: bad_act\n    actions:\n      action_mode: upload_cloud\n")

    # Every starter pack maps cleanly into every taxonomy preset
    packs = list_rule_packs()
    assert {p["id"] for p in packs} == {
        "systematic_disk",
        "creative_assets",
        "documents_ocr",
        "downloads_cleanup",
    }
    for preset_id in ("para_jd", "asset_library", "johnny_decimal", "general"):
        tax = get_taxonomy_preset(preset_id)
        for pack in packs:
            pack_rules = get_rule_pack(pack["id"], tax)
            assert len(pack_rules) >= 5
            # Export + import roundtrip verifies every rule pack passes strict schema validation
            rt = import_rulebook(export_rulebook(pack_rules, fmt="yaml"))
            assert len(rt) == len(pack_rules)
            for pr in pack_rules:
                cat = tax.get_category(pr["category_id"])
                assert cat is not None and cat.get_subcategory(pr["subcategory_id"]) is not None


def test_build_plan_tree_aggregation_collisions_and_stages(tmp_path: Path) -> None:
    root = tmp_path / "Organized"
    existing_disk = root / "Photos" / "existing.jpg"
    existing_disk.parent.mkdir(parents=True)
    existing_disk.write_bytes(b"already-here")

    items = [
        {
            "id": "1",
            "original_name": "inv1.pdf",
            "source_path": str(tmp_path / "src" / "a" / "inv1.pdf"),
            "destination_path": str(root / "20_领域" / "21_财务" / "dup.pdf"),
            "size_bytes": 1000,
            "status": "approved",
            "classified_by": "rule_v2",
            "confidence": 1.0,
            "sensitive": False,
            "category_id": "areas",
            "subcategory_id": "invoices_receipts",
            "tags": ["发票"],
        },
        {
            "id": "2",
            "original_name": "inv2.pdf",
            "source_path": str(tmp_path / "src" / "b" / "inv2.pdf"),
            "destination_path": str(root / "20_领域" / "21_财务" / "dup.pdf"),
            "size_bytes": 2500,
            "status": "needs_review",
            "classified_by": "ocr_llm",
            "confidence": 0.91,
            "sensitive": True,
            "category_id": "areas",
            "subcategory_id": "invoices_receipts",
            "tags": ["发票", "敏感"],
        },
        {
            "id": "3",
            "original_name": "existing.jpg",
            "source_path": str(tmp_path / "src" / "existing.jpg"),
            "destination_path": str(existing_disk),
            "size_bytes": 500,
            "status": "approved",
            "classified_by": "vlm",
            "confidence": 0.88,
            "sensitive": False,
            "category_id": "photos",
            "subcategory_id": "portraits",
            "tags": [],
        },
    ]

    res = build_plan_tree(items, dest_root=str(root))
    assert res["total_files"] == 3
    assert res["total_bytes"] == 4000
    assert res["collision_count"] == 3  # 2 mutual collisions + 1 on-disk collision
    assert res["sensitive_count"] == 1
    assert res["stage_counts"] == {"ocr_llm": 1, "rule_v2": 1, "vlm": 1}

    tree = res["tree"]
    assert set(tree["item_ids"]) == {"1", "2", "3"}
    assert len(tree["children"]) == 2
    child_20 = next(c for c in tree["children"] if c["name"] == "20_领域")
    assert child_20["file_count"] == 2
    assert child_20["total_bytes"] == 3500
    assert child_20["collision_count"] == 2
    assert child_20["sensitive_count"] == 1
    assert set(child_20["item_ids"]) == {"1", "2"}

    # Empty plan tree works cleanly
    empty = build_plan_tree([], dest_root=str(root))
    assert empty["total_files"] == 0 and empty["tree"]["children"] == []


def test_executor_conflict_policies_and_cross_volume_space_check(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    store.save_settings(AppSettings(output_language="en", default_action="move"))
    db = Database(store.db_path)

    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()

    def _seed_item(src: Path, dst: Path, *, policy: str = "rename_new") -> dict:
        return db.upsert_file_item(
            {
                "source_path": str(src),
                "current_path": str(src),
                "original_name": src.name,
                "ext": src.suffix.lower(),
                "media_kind": "document",
                "size_bytes": src.stat().st_size,
                "mtime_ns": src.stat().st_mtime_ns,
                "category_id": "documents",
                "subcategory_id": "work_reports",
                "destination_path": str(dst),
                "metadata": {"conflict_policy": policy},
                "status": "approved",
            }
        )

    # 1. conflict_policy = skip
    existing_skip = dest_dir / "doc_skip.txt"
    existing_skip.write_text("existing-original", encoding="utf-8")
    src_skip = tmp_path / "src_skip.txt"
    src_skip.write_text("incoming-new", encoding="utf-8")
    item_skip = _seed_item(src_skip, existing_skip, policy="skip")
    res_skip = execute_items(db, store, [item_skip["id"]])
    assert res_skip["skipped"] == 1 and res_skip["succeeded"] == 0 and res_skip["failed"] == 0
    assert existing_skip.read_text(encoding="utf-8") == "existing-original"
    assert src_skip.exists()

    # 2. conflict_policy = keep_newer (older source skipped; newer source replaces)
    existing_newer = dest_dir / "doc_newer.txt"
    existing_newer.write_text("old-dest", encoding="utf-8")
    old_ts = time.time() - 3600
    new_ts = time.time()
    os.utime(existing_newer, (new_ts, new_ts))

    src_older = tmp_path / "src_older.txt"
    src_older.write_text("older-src", encoding="utf-8")
    os.utime(src_older, (old_ts, old_ts))
    item_older = _seed_item(src_older, existing_newer, policy="keep_newer")
    res_older = execute_items(db, store, [item_older["id"]])
    assert res_older["skipped"] == 1
    assert existing_newer.read_text(encoding="utf-8") == "old-dest"

    os.utime(existing_newer, (old_ts, old_ts))
    src_fresh = tmp_path / "src_fresh.txt"
    src_fresh.write_text("fresh-src", encoding="utf-8")
    os.utime(src_fresh, (new_ts, new_ts))
    item_fresh = _seed_item(src_fresh, existing_newer, policy="keep_newer")
    res_fresh = execute_items(db, store, [item_fresh["id"]])
    assert res_fresh["succeeded"] == 1 and res_fresh["skipped"] == 0
    assert existing_newer.read_text(encoding="utf-8") == "fresh-src"
    assert not src_fresh.exists()

    # 3. conflict_policy = keep_larger (smaller source skipped; larger source replaces)
    existing_large = dest_dir / "doc_large.txt"
    existing_large.write_bytes(b"X" * 100)
    src_small = tmp_path / "src_small.txt"
    src_small.write_bytes(b"Y" * 20)
    item_small = _seed_item(src_small, existing_large, policy="keep_larger")
    res_small = execute_items(db, store, [item_small["id"]])
    assert res_small["skipped"] == 1
    assert existing_large.read_bytes() == b"X" * 100

    src_big = tmp_path / "src_big.txt"
    src_big.write_bytes(b"Z" * 250)
    item_big = _seed_item(src_big, existing_large, policy="keep_larger")
    res_big = execute_items(db, store, [item_big["id"]])
    assert res_big["succeeded"] == 1
    assert existing_large.read_bytes() == b"Z" * 250
    assert not src_big.exists()

    # 4. conflict_policy = rename_new (default preserves both via _2 suffix)
    existing_rn = dest_dir / "doc_rn.txt"
    existing_rn.write_text("first", encoding="utf-8")
    src_rn = tmp_path / "src_rn.txt"
    src_rn.write_text("second", encoding="utf-8")
    item_rn = _seed_item(src_rn, existing_rn, policy="rename_new")
    res_rn = execute_items(db, store, [item_rn["id"]])
    assert res_rn["succeeded"] == 1
    assert existing_rn.read_text(encoding="utf-8") == "first"
    assert (dest_dir / "doc_rn_2.txt").read_text(encoding="utf-8") == "second"

    # 5. Cross-volume free-space check blocks copy cleanly when free space < size
    src_space = tmp_path / "big_payload.bin"
    src_space.write_bytes(b"A" * 4096)
    dst_space = dest_dir / "big_payload.bin"
    item_space = _seed_item(src_space, dst_space, policy="rename_new")

    with (
        patch("zhengli.engine.executor.is_same_volume", return_value=False),
        patch("zhengli.engine.executor.shutil.disk_usage", return_value=_DiskUsage(10_000, 9_500, 500)),
    ):
        res_fail = execute_items(db, store, [item_space["id"]])
    assert res_fail["failed"] == 1 and res_fail["succeeded"] == 0
    assert "Insufficient free disk space" in res_fail["transactions"][0]["error_message"]
    assert src_space.exists()
    assert not dst_space.exists()

    # Succeeds when destination volume has sufficient space
    with (
        patch("zhengli.engine.executor.is_same_volume", return_value=False),
        patch("zhengli.engine.executor.shutil.disk_usage", return_value=_DiskUsage(100_000, 10_000, 90_000)),
    ):
        res_ok = execute_items(db, store, [item_space["id"]])
    assert res_ok["succeeded"] == 1 and res_ok["failed"] == 0
    assert dst_space.exists() and not src_space.exists()
