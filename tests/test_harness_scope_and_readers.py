"""Tests for Harness ScopeGuard privacy boundaries and zero-VRAM file readers."""

from __future__ import annotations

import zipfile
from pathlib import Path

import docx
import openpyxl
from pypdf import PdfWriter

from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.harness.readers import (
    compare_two_documents,
    query_spreadsheet_file,
    read_document_file,
    search_inside_candidate_files,
)
from zhengli.harness.scope import ScopeGuard


def _make_scope_env(tmp_path: Path):
    data_dir = tmp_path / ".zhengli"
    cfg = ConfigStore(data_dir=data_dir)
    db = Database(cfg.db_path)
    allowed_dir = tmp_path / "workspace_docs"
    allowed_dir.mkdir(parents=True)
    other_dir = tmp_path / "unregistered_dir"
    other_dir.mkdir(parents=True)

    doc_path = allowed_dir / "notes.md"
    doc_path.write_text("# 项目说明\n第一行\n第二行\n", encoding="utf-8")

    sens_path = allowed_dir / "身份证正反面_张三.txt"
    sens_path.write_text("秘密号码: 1234567890", encoding="utf-8")

    db.upsert_watched_folder({"source_dir": str(allowed_dir), "enabled": True})
    normal_item = db.upsert_file_item(
        {
            "source_path": str(doc_path),
            "current_path": str(doc_path),
            "original_name": doc_path.name,
            "ext": ".md",
            "media_kind": "document",
            "size_bytes": doc_path.stat().st_size,
            "sensitive": False,
            "status": "needs_review",
        }
    )
    sens_item = db.upsert_file_item(
        {
            "source_path": str(sens_path),
            "current_path": str(sens_path),
            "original_name": sens_path.name,
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": sens_path.stat().st_size,
            "sensitive": True,
            "sensitive_reason": "身份证扫描件",
            "caption": "张三的身份证件照片",
            "ocr_text": "公民身份号码 110101...",
            "doc_snippet": "秘密号码: 1234567890",
            "status": "needs_review",
        }
    )
    sess = db.create_agent_session(title="test", mode="fast", scope={})
    return cfg, db, sess, allowed_dir, other_dir, normal_item, sens_item, sens_path


def test_scope_guard_blocks_system_and_unregistered_and_isolates_sensitive(tmp_path: Path) -> None:
    cfg, db, sess, allowed_dir, other_dir, normal_item, sens_item, sens_path = _make_scope_env(
        tmp_path
    )
    try:
        guard = ScopeGuard(db, cfg, sess)

        # System & internal paths blocked
        assert guard.is_blocked_system_path(Path("C:/Windows/System32/drivers/etc/hosts"))
        assert guard.is_blocked_system_path(cfg.db_path)

        ok_other, _ = guard.is_path_allowed(other_dir / "secret.txt")
        assert not ok_other

        ok_allowed, _ = guard.is_path_allowed(allowed_dir / "notes.md")
        assert ok_allowed

        # Attach other_dir explicitly -> becomes allowed
        sess_attached = db.update_agent_session(
            sess["id"],
            scope={"attached_paths": [str(other_dir)]},
        )
        assert sess_attached is not None
        guard_attached = ScopeGuard(db, cfg, sess_attached)
        ok_attached, _ = guard_attached.is_path_allowed(other_dir / "secret.txt")
        assert ok_attached

        # Default (harness_mask_sensitive=False): sensitive items remain unmasked and readable
        assert guard.scrub_item_if_sensitive(sens_item)["doc_snippet"] == "秘密号码: 1234567890"
        assert guard.check_sensitive_block(item=sens_item, path=sens_path) is None

        # Opt-in privacy mode (harness_mask_sensitive=True): scrubbed & blocked from deep read
        cfg.save_settings(AppSettings(harness_mask_sensitive=True))
        guard_masked = ScopeGuard(db, cfg, sess)
        scrubbed = guard_masked.scrub_item_if_sensitive(sens_item)
        assert scrubbed["sensitive_masked"] is True
        assert scrubbed["ocr_text"] == ""
        assert scrubbed["doc_snippet"] == ""
        assert scrubbed["caption"] == ""

        blk = guard_masked.check_sensitive_block(item=sens_item, path=sens_path)
        assert blk is not None and blk["reason"] == "sensitive_locked"

        # Unlock sensitive for session -> allowed even when harness_mask_sensitive=True
        sess_unlocked = db.update_agent_session(
            sess["id"],
            unlocked_sensitive=[{"item_id": sens_item["id"], "path": str(sens_path)}],
        )
        assert sess_unlocked is not None
        guard_unlocked = ScopeGuard(db, cfg, sess_unlocked)
        assert guard_unlocked.check_sensitive_block(item=sens_item, path=sens_path) is None
        unscrubbed = guard_unlocked.scrub_item_if_sensitive(sens_item)
        assert "1234567890" in unscrubbed["doc_snippet"]
        assert normal_item["id"]
    finally:
        db.close()


def test_read_document_formats_txt_docx_pdf_zip(tmp_path: Path) -> None:
    # 1. Line-numbered text
    md = tmp_path / "readme.md"
    md.write_text("\n".join(f"Line {i}" for i in range(1, 21)), encoding="utf-8")
    res_md = read_document_file(md, line_start=5, line_end=10)
    assert res_md["ok"] is True
    assert res_md["total_lines"] == 20
    assert "5: Line 5" in res_md["content"]
    assert "10: Line 10" in res_md["content"]
    assert "11: Line 11" not in res_md["content"]

    # 2. DOCX paragraphs + Markdown table
    docx_p = tmp_path / "contract.docx"
    d = docx.Document()
    d.add_heading("服务协议", level=1)
    d.add_paragraph("甲方与乙方达成如下合作条款。")
    tbl = d.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "项目"
    tbl.cell(0, 1).text = "金额"
    tbl.cell(1, 0).text = "设计费"
    tbl.cell(1, 1).text = "12000"
    d.save(str(docx_p))
    res_docx = read_document_file(docx_p)
    assert res_docx["ok"] is True
    assert "服务协议" in res_docx["content"]
    assert "| 项目 | 金额 |" in res_docx["content"]

    # 3. Blank PDF hints visual OCR fallback
    pdf_p = tmp_path / "scanned.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with open(pdf_p, "wb") as f:
        writer.write(f)
    res_pdf = read_document_file(pdf_p, page_start=1, page_end=1)
    assert res_pdf["ok"] is True
    assert res_pdf["total_pages"] == 1
    assert res_pdf["needs_visual_ocr"] is True

    # 4. ZIP entries
    zip_p = tmp_path / "pack.zip"
    with zipfile.ZipFile(zip_p, "w") as zf:
        zf.writestr("assets/logo.png", b"PNGDATA")
        zf.writestr("docs/spec.txt", b"hello")
    res_zip = read_document_file(zip_p)
    assert res_zip["ok"] is True
    assert res_zip["total_entries"] == 2
    assert any(e["name"] == "assets/logo.png" for e in res_zip["entries"])


def test_query_spreadsheet_xlsx_and_csv_deterministic_math(tmp_path: Path) -> None:
    xlsx_p = tmp_path / "invoices_2026.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "报销明细"
    ws.append(["类别", "商家", "金额", "月份"])
    ws.append(["差旅", "高铁", "¥520.50", "2026-01"])
    ws.append(["差旅", "酒店", "¥1,200.00", "2026-01"])
    ws.append(["餐饮", "星巴克", "¥48.50", "2026-01"])
    ws.append(["办公", "京东", "300", "2026-02"])
    wb.save(str(xlsx_p))

    res_all = query_spreadsheet_file(
        xlsx_p,
        group_by="类别",
        agg_col="金额",
        agg_fn="sum",
    )
    assert res_all["ok"] is True
    assert res_all["sheet"] == "报销明细"
    assert res_all["total_rows"] == 4
    groups = {g["group"]: g for g in res_all["aggregation"]["groups"]}
    assert abs(groups["差旅"]["sum"] - 1720.5) < 1e-6
    assert abs(groups["餐饮"]["sum"] - 48.5) < 1e-6
    assert abs(groups["办公"]["sum"] - 300.0) < 1e-6

    # Filtered CSV check
    csv_p = tmp_path / "ledger.csv"
    csv_p.write_text("item,dept,amount\nA,RD,100\nB,Ops,250\nC,RD,400\n", encoding="utf-8")
    res_csv = query_spreadsheet_file(
        csv_p,
        filters={"dept": {"eq": "RD"}},
        agg_col="amount",
        agg_fn="sum",
    )
    assert res_csv["ok"] is True
    assert res_csv["matched_rows"] == 2
    assert res_csv["aggregation"]["sum"] == 500


def test_search_inside_and_compare_two_documents(tmp_path: Path) -> None:
    f_a = tmp_path / "v1.md"
    f_b = tmp_path / "v2.md"
    f_a.write_text("第一条：交付周期为 15 个工作日。\n第二条：总价 10000 元。\n", encoding="utf-8")
    f_b.write_text("第一条：交付周期为 10 个工作日。\n第二条：总价 10000 元。\n第三条：附带质保一年。\n", encoding="utf-8")

    hits = search_inside_candidate_files("质保", [("v1", f_a), ("v2", f_b)])
    assert hits["ok"] is True
    assert len(hits["matches"]) == 1
    assert hits["matches"][0]["ref"] == "v2"

    diff_res = compare_two_documents(f_a, f_b)
    assert diff_res["ok"] is True
    assert diff_res["identical"] is False
    assert diff_res["removed_lines"] == 1
    assert diff_res["added_lines"] == 2
    assert "质保一年" in diff_res["diff"]
