"""Tests for the tiered resource/asset classifier architecture & Strata profile routing."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from zhengli.ai.client import LocalAIClient, start_local_strata
from zhengli.ai.prompts import ClassificationOutput, build_messages
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine.coordinator import ZhengliEngine
from zhengli.engine.rules import match_builtin_asset_rule
from zhengli.extractors.pipeline import ExtractedContent, extract_unit
from zhengli.main import create_app
from zhengli.scanner.walker import ScannedUnit
from zhengli.taxonomy import asset_library_taxonomy, default_taxonomy, render_destination_path


def _make_rich_image(path: Path, size: tuple[int, int] = (1200, 900)) -> None:
    img = Image.new("RGB", size, (30, 110, 220))
    draw = ImageDraw.Draw(img)
    w, h = size
    draw.rectangle([w // 8, h // 6, w // 2, h // 2], fill=(245, 195, 50))
    draw.ellipse([w // 2, h // 3, int(w * 0.88), int(h * 0.85)], fill=(220, 60, 80))
    draw.polygon([(w // 5, int(h * 0.85)), (w // 3, h // 2), (w // 2, int(h * 0.85))], fill=(35, 180, 115))
    img.save(path, format="JPEG", quality=92)


def test_visual_asset_facets_alpha_orientation_color(tmp_path: Path) -> None:
    thumbs = tmp_path / "thumbs"
    settings = AppSettings(analysis_profile="fast", fast_image_dim=640, max_image_dim=1024)

    # Transparent square icon PNG
    icon_path = tmp_path / "badge_icon.png"
    rgba = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(rgba).ellipse([30, 30, 170, 170], fill=(220, 40, 40, 255))
    rgba.save(icon_path, format="PNG")
    icon_unit = ScannedUnit(path=icon_path, original_name=icon_path.name, ext=".png", media_kind="photo", size_bytes=icon_path.stat().st_size, mtime_ns=1)
    icon_ext = extract_unit(icon_unit, settings, thumbs)
    assert icon_ext.metadata["has_alpha"] is True
    assert icon_ext.metadata["alpha_ratio"] > 0.2
    assert icon_ext.metadata["orientation"] == "square"
    assert icon_ext.metadata["resolution_tier"] == "icon"
    assert icon_ext.metadata["dominant_color"] == "red"

    # Opaque HD landscape blue photo -> resized to compact fast_image_dim (640)
    bg_path = tmp_path / "ocean_bg.jpg"
    Image.new("RGB", (1920, 1080), (20, 95, 225)).save(bg_path, format="JPEG")
    bg_unit = ScannedUnit(path=bg_path, original_name=bg_path.name, ext=".jpg", media_kind="photo", size_bytes=bg_path.stat().st_size, mtime_ns=1)
    bg_ext = extract_unit(bg_unit, settings, thumbs)
    assert bg_ext.metadata["has_alpha"] is False
    assert bg_ext.metadata["orientation"] == "landscape"
    assert bg_ext.metadata["resolution_tier"] == "HD"
    assert bg_ext.metadata["dominant_color"] == "blue"
    assert bg_ext.used_image_dim == 640

    # Orientation & Resolution template tokens
    tax = asset_library_taxonomy()
    tax.categories[0].path_template = "{Category}/{Subcategory}/{Orientation}/{Resolution}"
    dst = render_destination_path(
        tmp_path / "out",
        tax,
        "images",
        "backgrounds",
        bg_path.name,
        ".jpg",
        lang="zh-CN",
        metadata=bg_ext.metadata,
    )
    assert "横屏" in str(dst)
    assert "HD" in str(dst)


def test_l0_builtin_asset_router(tmp_path: Path) -> None:
    asset_tax = asset_library_taxonomy()
    general_tax = default_taxonomy()

    font = ScannedUnit(path=tmp_path / "Inter.woff2", original_name="Inter.woff2", ext=".woff2", media_kind="design", size_bytes=1200, mtime_ns=1)
    hit_a = match_builtin_asset_rule(font, ExtractedContent(), asset_tax)
    hit_g = match_builtin_asset_rule(font, ExtractedContent(), general_tax)
    assert hit_a is not None and (hit_a["category_id"], hit_a["subcategory_id"]) == ("design_resources", "fonts")
    assert hit_g is not None and (hit_g["category_id"], hit_g["subcategory_id"]) == ("design", "fonts")

    lut = ScannedUnit(path=tmp_path / "cinema.cube", original_name="cinema.cube", ext=".cube", media_kind="design", size_bytes=500, mtime_ns=1)
    assert match_builtin_asset_rule(lut, ExtractedContent(), asset_tax)["subcategory_id"] == "luts"

    sfx = ScannedUnit(path=tmp_path / "whoosh.wav", original_name="whoosh.wav", ext=".wav", media_kind="audio", size_bytes=5000, mtime_ns=1)
    assert match_builtin_asset_rule(sfx, ExtractedContent(duration_sec=1.8), asset_tax)["subcategory_id"] == "sfx"
    assert match_builtin_asset_rule(sfx, ExtractedContent(duration_sec=120.0), asset_tax) is None

    photo = ScannedUnit(path=tmp_path / "hero.png", original_name="hero.png", ext=".png", media_kind="photo", size_bytes=5000, mtime_ns=1)
    assert match_builtin_asset_rule(photo, ExtractedContent(), asset_tax) is None


def test_static_system_prompt_prefix_identical(tmp_path: Path) -> None:
    tax = asset_library_taxonomy()
    u1 = ScannedUnit(path=tmp_path / "a.jpg", original_name="a.jpg", ext=".jpg", media_kind="photo", size_bytes=100, mtime_ns=1)
    u2 = ScannedUnit(path=tmp_path / "b.png", original_name="b.png", ext=".png", media_kind="photo", size_bytes=9999, mtime_ns=2)
    s1, _ = build_messages(u1, ExtractedContent(), tax, output_lang="zh-CN", analysis_profile="fast")
    s2, _ = build_messages(u2, ExtractedContent(metadata={"has_alpha": True}), tax, output_lang="zh-CN", analysis_profile="fast")
    assert s1 == s2


def test_pipeline_near_dup_reuse_and_l0_and_text_batch(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    orig = src / "scene_01.jpg"
    _make_rich_image(orig, (900, 675))
    # Resized near-duplicate copy (different SHA-256, near-identical pHash)
    resized = src / "scene_02_small.jpg"
    with Image.open(orig) as im:
        im.resize((600, 450)).save(resized, format="JPEG", quality=85)
    # Static L0 asset
    (src / "Display.ttf").write_bytes(b"fake-font-bytes")
    # Three text-only assets for batching (mock omits item "2" to verify fallback to single classify)
    (src / "prompt_notes.txt").write_text("Midjourney cyberpunk alley lighting prompt", encoding="utf-8")
    (src / "contract_nda.txt").write_text("Non-disclosure agreement between Party A and Party B", encoding="utf-8")
    (src / "shot_script.md").write_text("# Camera Shot List\nScene 1 opening drone shot", encoding="utf-8")

    store = ConfigStore(tmp_path / "data")
    store.apply_taxonomy_preset("asset_library")
    store.save_settings(
        AppSettings(
            analysis_profile="fast",
            fast_image_dim=640,
            asset_fast_rules=True,
            reuse_near_dup_classification=True,
            near_dup_reuse_distance=4,
            auto_escalate_low_conf=False,
            text_batch_size=6,
            prefetch_workers=2,
        )
    )
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db)

    single_calls: list[str] = []
    batch_calls: list[int] = []

    def fake_classify(self, unit, extracted, taxonomy, *, analysis_profile=None):
        single_calls.append(unit.original_name)
        if unit.media_kind == "photo":
            return (
                ClassificationOutput(
                    category_id="images",
                    subcategory_id="scene_refs",
                    confidence=0.92,
                    caption="几何色彩构图参考图",
                    tags=["参考图", "几何"],
                ),
                "mock-qwen4",
                "vlm",
            )
        return (
            ClassificationOutput(
                category_id="docs_copy",
                subcategory_id="notes_prompts",
                confidence=0.88,
                caption="分镜脚本文案",
                tags=["脚本", "文案"],
            ),
            "mock-qwen4",
            "llm",
        )

    def fake_batch(self, entries, taxonomy):
        batch_calls.append(len(entries))
        out = {}
        for key, unit, _ext in entries[:2]:
            sub = "contracts_quotes" if "contract" in unit.original_name else "notes_prompts"
            out[key] = ClassificationOutput(
                category_id="docs_copy",
                subcategory_id=sub,
                confidence=0.91,
                caption=f"批量归类 {unit.original_name}",
                tags=["文案"],
            )
        return out, "mock-qwen4"

    with (
        patch.object(LocalAIClient, "health_check", return_value={"reachable": True}),
        patch.object(LocalAIClient, "classify", fake_classify),
        patch.object(LocalAIClient, "classify_text_batch", fake_batch),
    ):
        job = engine.start_scan_job(str(src), dest_root=str(tmp_path / "dst"), sync=True, use_ai=True)

    assert job["status"] == "completed"
    assert job["total_files"] == 6
    assert batch_calls == [3]
    # Only ONE photo hits VLM (the second reuses pHash); 1 omitted text item falls back to single classify; font stays L0
    photo_calls = [n for n in single_calls if n.endswith(".jpg")]
    assert len(photo_calls) == 1
    assert "Display.ttf" not in single_calls

    items, _ = db.query_file_items(limit=20)
    by_name = {it["original_name"]: it for it in items}
    assert by_name["Display.ttf"]["classified_by"] == "rule"
    assert by_name["Display.ttf"]["subcategory_id"] == "fonts"
    assert {by_name["scene_01.jpg"]["classified_by"], by_name["scene_02_small.jpg"]["classified_by"]} == {"vlm", "vlm_cache"}


def test_l2_low_confidence_escalation(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    img_path = src / "ambiguous_asset.jpg"
    _make_rich_image(img_path, (1280, 960))

    store = ConfigStore(tmp_path / "data")
    store.apply_taxonomy_preset("asset_library")
    store.save_settings(
        AppSettings(
            analysis_profile="fast",
            fast_image_dim=512,
            max_image_dim=1024,
            auto_escalate_low_conf=True,
        )
    )
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db)
    seen_profiles: list[tuple[str | None, int]] = []

    def fake_classify(self, unit, extracted, taxonomy, *, analysis_profile=None):
        seen_profiles.append((analysis_profile or self.settings.analysis_profile, extracted.used_image_dim))
        if len(seen_profiles) == 1:
            return ClassificationOutput(category_id="images", subcategory_id="backgrounds", confidence=0.52, caption="blurry"), "mock-qwen4", "vlm"
        return ClassificationOutput(category_id="images", subcategory_id="posters_graphics", confidence=0.93, caption="clear poster"), "mock-qwen4", "vlm"

    unit = ScannedUnit(path=img_path, original_name=img_path.name, ext=".jpg", media_kind="photo", size_bytes=img_path.stat().st_size, mtime_ns=1)
    with patch.object(LocalAIClient, "classify", fake_classify):
        item, _ = engine.analyze_unit(unit, tmp_path / "dst", use_ai=True, ai_reachable_hint=True)

    assert seen_profiles == [("fast", 512), ("deep", 1024)]
    assert item["subcategory_id"] == "posters_graphics"
    assert "[L2 1024px]" in item["reasoning"]

    # Already-full-resolution image (680x920 <= 1024) must NOT trigger spurious L2 escalation
    small_path = src / "receipt_920.jpg"
    _make_rich_image(small_path, (680, 920))
    small_unit = ScannedUnit(path=small_path, original_name=small_path.name, ext=".jpg", media_kind="photo", size_bytes=small_path.stat().st_size, mtime_ns=1)
    small_calls: list[str] = []

    def fake_small(self, unit, extracted, taxonomy, *, analysis_profile=None):
        small_calls.append(analysis_profile or "fast")
        return ClassificationOutput(category_id="images", subcategory_id="receipts_ids", confidence=0.97, sensitive=True), "mock-qwen4", "vlm"

    with patch.object(LocalAIClient, "classify", fake_small):
        engine.analyze_unit(small_unit, tmp_path / "dst", use_ai=True, ai_reachable_hint=True)
    assert small_calls == ["fast"]


def test_taxonomy_resolve_rescues_sub_in_category_and_slash() -> None:
    tax = asset_library_taxonomy()
    c1, s1 = tax.resolve("contracts_quotes", "")
    assert (c1.id, s1.id) == ("docs_copy", "contracts_quotes")
    c2, s2 = tax.resolve("docs_copy/notes_prompts", "")
    assert (c2.id, s2.id) == ("docs_copy", "notes_prompts")


def test_api_taxonomy_preset_and_asset_filters(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        r = client.post("/api/taxonomy/preset/asset_library")
        assert r.status_code == 200
        assert r.json()["preset"] == "asset_library"
        assert any(c["id"] == "images" for c in r.json()["categories"])

        bad = client.post("/api/taxonomy/preset/nonexistent")
        assert bad.status_code == 400

        db: Database = app.state.db
        db.upsert_file_item(
            {
                "source_path": str(tmp_path / "icon.png"),
                "original_name": "icon.png",
                "ext": ".png",
                "media_kind": "photo",
                "metadata": {"orientation": "square", "has_alpha": True, "resolution_tier": "icon"},
                "category_id": "images",
                "subcategory_id": "cutouts_icons",
                "status": "needs_review",
            }
        )
        db.upsert_file_item(
            {
                "source_path": str(tmp_path / "wide.jpg"),
                "original_name": "wide.jpg",
                "ext": ".jpg",
                "media_kind": "photo",
                "metadata": {"orientation": "landscape", "has_alpha": False, "resolution_tier": "4K+"},
                "category_id": "images",
                "subcategory_id": "wallpapers",
                "status": "needs_review",
            }
        )

        alpha_res = client.get("/api/items?has_alpha=true").json()
        assert [it["original_name"] for it in alpha_res["items"]] == ["icon.png"]
        land_res = client.get("/api/items?orientation=landscape").json()
        assert [it["original_name"] for it in land_res["items"]] == ["wide.jpg"]


def test_explicit_strata_profile_path_precedence(tmp_path: Path) -> None:
    custom = tmp_path / "custom-strata.json"
    custom.write_text(json.dumps({"model_name": "qwen4-custom", "args": []}), encoding="utf-8")
    settings = AppSettings(ai_provider="strata", strata_profile_path=str(custom), strata_offline=True)

    captured: list[list[str]] = []

    def fake_popen(argv, **kwargs):
        captured.append(list(argv))
        m = MagicMock()
        m.pid = 4321
        m.poll.return_value = None
        return m

    with (
        patch.object(
            LocalAIClient,
            "health_check",
            side_effect=[{"reachable": False}, {"reachable": True, "models": ["qwen4-custom"]}],
        ),
        patch("zhengli.ai.client.find_strata_executable", return_value="C:\\strata\\strata.cmd"),
        patch("zhengli.ai.client.subprocess.Popen", side_effect=fake_popen),
        patch("zhengli.ai.client.time.sleep", return_value=None),
    ):
        res = start_local_strata(settings, wait_sec=2.0)

    assert res["ok"] is True
    assert str(custom) in captured[0]
    assert "--offline" in captured[0]


def test_stage0_rule_v2_overrides_and_priority_over_pre_extract(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    store.save_settings(AppSettings(enable_local_ocr=False, lazy_full_hash=True, prefetch_workers=2))
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db)

    src = tmp_path / "src"
    src.mkdir()
    (src / "Acme_2026_contract.txt").write_text("Standard NDA contract", encoding="utf-8")
    (src / "special_invoice.txt").write_text("电子发票 金额 500 元", encoding="utf-8")
    (src / "ignore_me.log").write_text("debug line", encoding="utf-8")

    # Priority 5 (needs extraction): matches doc_snippet containing "电子发票"
    db.create_rule(
        {
            "name": "High-priority content invoice",
            "priority": 5,
            "category_id": "documents",
            "subcategory_id": "finance_invoices",
            "spec": {
                "when": {
                    "op": "all",
                    "conditions": [{"field": "doc_snippet", "op": "contains", "value": "电子发票"}],
                }
            },
            "actions": {"add_tags": ["财税"], "conflict_policy": "keep_newer"},
            "conflict_policy": "keep_newer",
        }
    )
    # Priority 10 (pre-extract with regex named capture + custom dest_template + conflict_policy)
    db.create_rule(
        {
            "name": "Client regex route",
            "priority": 10,
            "category_id": "documents",
            "subcategory_id": "contracts",
            "spec": {
                "when": {
                    "op": "all",
                    "conditions": [
                        {"field": "name", "op": "regex", "value": r"^(?P<client>[A-Za-z]+)_(?P<yr>\d{4})_"}
                    ],
                }
            },
            "actions": {
                "add_tags": ["VIP"],
                "dest_template": "{Category}/{Regex.client}/{Regex.yr}",
                "rename_template": "RULE_{Regex.client}_{Stem}",
                "conflict_policy": "keep_larger",
            },
            "conflict_policy": "keep_larger",
        }
    )
    # Priority 20 (pre-extract skip action)
    db.create_rule(
        {
            "name": "Skip logs",
            "priority": 20,
            "ext_pattern": ".log",
            "category_id": "other",
            "subcategory_id": "misc",
            "actions": {"action_mode": "skip"},
        }
    )

    job = engine.start_scan_job(str(src), dest_root=str(tmp_path / "dst"), use_ai=False, sync=True)
    assert job["status"] == "completed"
    # Metrics persisted into SQLite jobs.metrics_json even without in-memory attach!
    fresh_job = db.get_job(job["id"])
    assert fresh_job is not None and "metrics" in fresh_job
    assert fresh_job["metrics"]["stage_counts"]["rule_v2"] == 3

    items, _ = db.query_file_items(limit=20)
    by_name = {it["original_name"]: it for it in items}

    assert by_name["special_invoice.txt"]["subcategory_id"] == "finance_invoices"
    assert by_name["special_invoice.txt"]["metadata"].get("conflict_policy") == "keep_newer"
    assert "财税" in by_name["special_invoice.txt"]["tags"]

    acme = by_name["Acme_2026_contract.txt"]
    assert acme["subcategory_id"] == "contracts"
    assert "Acme" in Path(acme["destination_path"]).parent.parts
    assert "2026" in Path(acme["destination_path"]).parent.parts
    assert Path(acme["destination_path"]).name.startswith("RULE_Acme_")
    assert acme["metadata"].get("conflict_policy") == "keep_larger"
    assert "VIP" in acme["tags"]

    # Manual reassignment must drop old rule dest/rename template overrides (both recompute & cached re-scan)
    db.update_file_item(
        acme["id"],
        category_id="documents",
        subcategory_id="study_notes",
        classified_by="manual",
    )
    manual_item = db.get_file_item(acme["id"])
    assert manual_item is not None
    recomputed = engine.recompute_item_destination(manual_item)
    assert "Acme" not in Path(recomputed).parent.parts
    assert Path(recomputed).name == "Acme_2026_contract.txt"
    assert "学习资料" in recomputed

    # Cached re-scan of the unchanged manually reassigned file must also ignore stale rule templates
    db.update_file_item(acme["id"], destination_path=recomputed)
    job_rescan = engine.start_scan_job(str(src), dest_root=str(tmp_path / "dst"), use_ai=False, sync=True)
    assert job_rescan["cached_files"] == 3
    after_rescan = db.get_file_item(acme["id"])
    assert after_rescan is not None
    assert "Acme" not in Path(after_rescan["destination_path"]).parent.parts
    assert Path(after_rescan["destination_path"]).name == "Acme_2026_contract.txt"
    assert "学习资料" in after_rescan["destination_path"]

    assert by_name["ignore_me.log"]["status"] == "skipped"
    assert by_name["ignore_me.log"]["planned_action"] == "skip"

    # Bulk approve_high_confidence approves non-skipped high-conf/rule items in one transaction
    appr = engine.approve_high_confidence()
    assert appr["approved"] == 2
    db.close()


def test_stage2_ocr_fast_route_and_low_conf_vlm_escalation_and_persistent_metrics(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    inv_a = src / "receipt_a.png"
    inv_b = src / "receipt_b.png"
    _make_rich_image(inv_a, (800, 1000))
    _make_rich_image(inv_b, (820, 1020))  # Distinct dimensions & bytes (different SHA-256)

    store = ConfigStore(tmp_path / "data")
    store.save_settings(
        AppSettings(
            analysis_profile="fast",
            enable_local_ocr=True,
            ocr_fast_route=True,
            auto_escalate_low_conf=True,
            reuse_near_dup_classification=False,
            text_batch_size=6,
            prefetch_workers=2,
        )
    )
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db)

    vlm_calls: list[str] = []
    batch_payloads: list[tuple[str, bool, str]] = []

    def fake_ocr(_img, *, timeout_sec=5.0):
        return "增值税电子普通发票 购买方星辰科技有限公司 合计金额 298.00元 开票日期 2026-03-15"

    def fake_batch(self, entries, taxonomy):
        out = {}
        for key, unit, ext in entries:
            batch_payloads.append((unit.original_name, bool(ext.vlm_images_b64), ext.doc_snippet))
            if unit.original_name == "receipt_a.png":
                out[key] = ClassificationOutput(
                    category_id="documents",
                    subcategory_id="finance_invoices",
                    confidence=0.93,
                    caption="星辰科技电子发票",
                    tags=["发票", "报销"],
                )
            else:
                # Low confidence -> must escalate to Stage 3 VLM with pixels!
                out[key] = ClassificationOutput(
                    category_id="other",
                    subcategory_id="misc",
                    confidence=0.45,
                    caption="模糊票据",
                )
        return out, "mock-text-llm"

    def fake_classify(self, unit, extracted, taxonomy, *, analysis_profile=None):
        vlm_calls.append(unit.original_name)
        assert extracted.vlm_images_b64  # Escalated VLM call MUST receive pixels
        return (
            ClassificationOutput(
                category_id="documents",
                subcategory_id="finance_invoices",
                confidence=0.95,
                caption="VLM 复核电子发票",
                tags=["发票"],
            ),
            "mock-qwen4-vlm",
            "vlm",
        )

    with (
        patch("zhengli.extractors.pipeline.run_local_ocr", side_effect=fake_ocr),
        patch.object(LocalAIClient, "health_check", return_value={"reachable": True}),
        patch.object(LocalAIClient, "classify_text_batch", fake_batch),
        patch.object(LocalAIClient, "classify", fake_classify),
    ):
        job = engine.start_scan_job(str(src), dest_root=str(tmp_path / "dst"), use_ai=True, sync=True)

    assert job["status"] == "completed"
    # Both receipts went into Stage 2 text batch with NO VLM pixels and WITH [Local OCR Text]!
    assert len(batch_payloads) == 2
    assert all(has_imgs is False and "[Local OCR Text]" in snip for _, has_imgs, snip in batch_payloads)
    # Only low-confidence receipt_b escalated to Stage 3 VLM!
    assert vlm_calls == ["receipt_b.png"]

    items, _ = db.query_file_items(limit=10)
    by_name = {it["original_name"]: it for it in items}
    assert by_name["receipt_a.png"]["classified_by"] == "ocr_llm"
    assert "星辰科技" in by_name["receipt_a.png"]["ocr_text"]
    assert by_name["receipt_b.png"]["classified_by"] == "vlm"
    assert "星辰科技" in by_name["receipt_b.png"]["ocr_text"]

    fresh_job = db.get_job(job["id"])
    assert fresh_job is not None
    sc = fresh_job["metrics"]["stage_counts"]
    assert sc["ocr_routed"] == 1
    assert sc["vlm"] == 1
    db.close()
