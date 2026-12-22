"""Tests for Windows path sanitization, strict offline URL guardrail, and bilingual taxonomy."""

from __future__ import annotations

from pathlib import Path

import pytest

from zhengli.taxonomy import (
    TAXONOMY_PRESETS,
    TaxonomyConfig,
    default_taxonomy,
    get_taxonomy_preset,
    iter_all_subcategories,
    list_taxonomy_presets,
    render_destination_path,
)
from zhengli.utils import (
    sanitize_filename,
    sanitize_path_segment,
    unique_destination_path,
    validate_offline_url,
)


def test_windows_sanitization_and_reserved_names() -> None:
    assert sanitize_path_segment('foo:bar*baz?"<>|') == "foo_bar_baz_____"
    assert sanitize_path_segment("trailing...  ") == "trailing"
    assert sanitize_path_segment("CON") == "_CON"
    assert sanitize_path_segment("nul.txt").startswith("_")
    assert sanitize_path_segment("COM1") == "_COM1"
    assert sanitize_filename("2026-12-08 星巴克:发票", ".jpg") == "2026-12-08_星巴克_发票.jpg"
    assert sanitize_filename("PRN", ".pdf") == "_PRN.pdf"


def test_strict_offline_url_guardrail() -> None:
    assert validate_offline_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert validate_offline_url("http://localhost:1234/v1") == "http://localhost:1234/v1"
    assert validate_offline_url("http://[::1]:11434") == "http://[::1]:11434"

    with pytest.raises(ValueError):
        validate_offline_url("https://api.openai.com/v1")
    with pytest.raises(ValueError):
        validate_offline_url("http://8.8.8.8:11434")
    with pytest.raises(ValueError):
        validate_offline_url("http://192.168.1.50:11434", allow_lan=False)
    assert validate_offline_url("http://192.168.1.50:11434", allow_lan=True) == "http://192.168.1.50:11434"


def test_bilingual_path_templates_and_rename(tmp_path: Path) -> None:
    tax = default_taxonomy()
    dest = tmp_path / "Organized"

    # Photo uses EXIF date YYYY/YYYY-MM in Chinese by default
    p_zh = render_destination_path(
        dest,
        tax,
        "photos",
        "travel_landscapes",
        "IMG_001.JPG",
        ".jpg",
        lang="zh-CN",
        captured_at="2025:08:14 10:20:30",
        suggested_filename="2025-08-14_富士山日出",
    )
    assert p_zh == dest / "照片" / "风景旅行" / "2025" / "2025-08" / "IMG_001.JPG"

    # Optional AI rename toggled on
    p_rn = render_destination_path(
        dest,
        tax,
        "photos",
        "travel_landscapes",
        "IMG_001.JPG",
        ".jpg",
        lang="en",
        captured_at="2025:08:14 10:20:30",
        suggested_filename="2025-08-14_mt_fuji_sunrise",
        force_rename=True,
    )
    assert p_rn == dest / "Photos" / "Travel_Landscapes" / "2025" / "2025-08" / "2025-08-14_mt_fuji_sunrise.jpg"

    # Static asset (fonts) stays flat without date folder
    p_font = render_destination_path(
        dest, tax, "design", "fonts", "Inter.ttf", ".ttf", lang="en"
    )
    assert p_font == dest / "Design" / "Fonts" / "Inter.ttf"


def test_unique_destination_collision_suffix(tmp_path: Path) -> None:
    f = tmp_path / "report.pdf"
    f.write_bytes(b"a")
    reserved: set[str] = set()
    c1 = unique_destination_path(f, reserved=reserved)
    c2 = unique_destination_path(f, reserved=reserved)
    assert c1.name == "report_2.pdf"
    assert c2.name == "report_3.pdf"


def test_taxonomy_resolve_rescues_cross_category_subcategory_and_labels() -> None:
    tax = default_taxonomy()
    # VLM mixes documents + receipts_invoices -> rescued to photos/receipts_invoices (not work_reports!)
    cat, sub = tax.resolve("documents", "receipts_invoices")
    assert cat.id == "photos" and sub.id == "receipts_invoices"

    # Localized Chinese labels resolve cleanly too
    cat2, sub2 = tax.resolve("文档", "财务发票")
    assert cat2.id == "documents" and sub2.id == "finance_invoices"

    # Still falls back safely when subcategory is truly unknown
    cat3, sub3 = tax.resolve("documents", "totally_unknown")
    assert cat3.id == "documents" and sub3.id == "work_reports"


def test_legacy_2level_taxonomy_json_backward_compat() -> None:
    legacy_payload = {
        "version": 1,
        "categories": [
            {
                "id": "docs",
                "label_zh": "旧文档",
                "label_en": "Legacy_Docs",
                "path_template": "{Category}/{Subcategory}",
                "subcategories": [
                    {"id": "notes", "label_zh": "笔记", "label_en": "Notes"}
                ],
            }
        ],
    }
    tax = TaxonomyConfig.model_validate(legacy_payload)
    assert tax.preset == "general"
    assert tax.categories[0].code == ""
    assert tax.categories[0].domain == ""
    assert tax.categories[0].subcategories[0].children == []
    cat, sub = tax.resolve("docs", "notes")
    assert (cat.id, sub.id) == ("docs", "notes")


def test_taxonomy_presets_and_recursive_resolution(tmp_path: Path) -> None:
    presets = list_taxonomy_presets()
    preset_ids = [p["id"] for p in presets]
    assert set(preset_ids) == {"para_jd", "asset_library", "johnny_decimal", "general"}
    assert set(TAXONOMY_PRESETS.keys()) == {"para_jd", "asset_library", "johnny_decimal", "general"}
    assert default_taxonomy().preset == "general"

    para = get_taxonomy_preset("para_jd")
    assert para.preset == "para_jd"
    areas = para.get_category("areas")
    assert areas is not None and areas.code == "20" and areas.domain == "Areas"
    all_area_nodes = iter_all_subcategories(areas)
    assert any(n.id == "invoices_receipts" and n.code == "21.01" for n in all_area_nodes)
    assert len(para.iter_all_subcategories(areas)) == len(all_area_nodes)

    # Resolve 3rd-level node by id, by code, and by 3-part slash path
    cat1, sub1 = para.resolve("areas", "invoices_receipts")
    assert cat1.id == "areas" and sub1.id == "invoices_receipts" and sub1.code == "21.01"
    cat2, sub2 = para.resolve("20", "21.01")
    assert cat2.id == "areas" and sub2.id == "invoices_receipts"
    cat3, sub3 = para.resolve("areas/finance_billing/invoices_receipts", None)
    assert cat3.id == "areas" and sub3.id == "invoices_receipts"

    lineage = para.get_node_lineage("areas", "invoices_receipts")
    assert [n.id for n in lineage] == ["finance_billing", "invoices_receipts"]

    # 4th-level node resolution (Resources -> 31 Visual -> 31.02 Backgrounds -> 31.02.01 PBR)
    cat4, sub4 = para.resolve("resources", "pbr_textures")
    assert cat4.id == "resources" and sub4.code == "31.02.01"
    lineage4 = para.get_node_lineage("resources", "pbr_textures")
    assert [n.id for n in lineage4] == ["visual_assets", "backgrounds_textures", "pbr_textures"]

    # Sensitive flag check works recursively
    assert para.is_sensitive_pair("areas", "ids_certificates") is True
    assert para.is_sensitive_pair("areas", "invoices_receipts") is False

    # Prompt text renders nested nodes cleanly in normal & compact modes
    prompt_zh = para.to_prompt_text("zh-CN")
    prompt_compact = para.to_prompt_text("en", compact=True)
    assert "invoices_receipts" in prompt_zh and "product_shots" in prompt_zh
    assert "ids_certificates" in prompt_zh and "[SENSITIVE]" in prompt_zh
    assert "ids_certificates(22.01_IDs_Certificates)[S]" in prompt_compact

    # Asset library & Johnny.Decimal presets instantiate cleanly with 3rd-level nodes
    dam = get_taxonomy_preset("asset_library")
    c_dam, s_dam = dam.resolve("images", "png_cutouts")
    assert c_dam.id == "images" and s_dam.id == "png_cutouts"
    jd = get_taxonomy_preset("johnny_decimal")
    c_jd, s_jd = jd.resolve("jd_10_admin", "11.01")
    assert c_jd.id == "jd_10_admin" and s_jd.id == "finance_invoices"

    # {Subpath} renders multi-level folders for PARA x Johnny.Decimal
    rendered = render_destination_path(
        tmp_path / "Disk",
        para,
        "areas",
        "invoices_receipts",
        "invoice.pdf",
        ".pdf",
        lang="zh-CN",
        captured_at="2026-05-18T09:00:00",
    )
    assert rendered == tmp_path / "Disk" / "20_领域" / "21_财务与票据" / "21.01_发票与小票" / "2026" / "invoice.pdf"


def test_render_destination_path_all_v2_tokens_and_overrides(tmp_path: Path) -> None:
    para = get_taxonomy_preset("para_jd")
    dest = tmp_path / "Out"

    p = render_destination_path(
        dest,
        para,
        "areas",
        "invoices_receipts",
        "202608_Starbucks_Invoice.pdf",
        ".pdf",
        lang="en",
        captured_at="2026-08-19T14:30:00",
        metadata={
            "orientation": "portrait",
            "resolution_tier": "HD",
            "make": "Canon",
            "model": "Canon EOS R5",
        },
        captures={"vendor": "Starbucks", "ym": "2026-08", "evil": "../escape"},
        tags=["Finance", "Coffee"],
        source_path=str(tmp_path / "Downloads" / "202608_Starbucks_Invoice.pdf"),
        size_bytes=2 * 1024 * 1024,
        duration_sec=45.0,
        media_kind="document",
        template_override="{Domain}/{Code}/{Quarter}/{Ext}/{SizeTier}/{DurationTier}/{Camera}/{Parent}/{MediaKind}/{PrimaryTag}/{Regex.vendor}/{Regex.missing|YYYY}/{Regex.evil}",
        rename_template_override="{YYYY-MM}_{Regex.vendor}_{Stem}",
    )

    rel = p.relative_to(dest)
    parts = rel.parts
    assert parts[0] == "Areas"
    assert parts[1] == "21.01"
    assert parts[2] == "Q3"
    assert parts[3] == "PDF"
    assert parts[4] == "Small"
    assert parts[5] == "Short"
    assert parts[6] == "Canon EOS R5"
    assert parts[7] == "Downloads"
    assert parts[8] == "Document"
    assert parts[9] == "Finance"
    assert parts[10] == "Starbucks"
    assert parts[11] == "2026"
    # Traversal attempt sanitized safely inside dest_root
    assert ".." not in parts
    assert parts[-1] == "2026-08_Starbucks_202608_Starbucks_Invoice.pdf"
