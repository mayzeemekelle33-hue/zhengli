"""Comprehensive offline tests for Zhengli v0.10 polish, safety, strategy & built-in preview."""

from __future__ import annotations

import json
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any

import docx
import numpy as np
import openpyxl
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pptx import Presentation

from zhengli.ai.strategy import (
    ClassificationStrategy,
    StrategyRule,
    apply_strategy_to_items,
    build_preset_strategy,
)
from zhengli.ai.tag_normalizer import normalize_tags, pick_primary_content_tag
from zhengli.config import AppSettings
from zhengli.engine.dedup import find_duplicate_groups
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.tools import ToolContext, ToolRegistry
from zhengli.main import create_app
from zhengli.taxonomy import default_taxonomy


class _MiniSemanticEngine:
    """Minimal deterministic semantic stub for Harness sensitive unmask/mask checks."""

    def __init__(self) -> None:
        self.doc_vec = np.array([1.0] + [0.0] * 511, dtype=np.float32)

    def is_model_ready(self, model_id: str) -> bool:
        return model_id == "bge_zh"

    def encode_doc_texts(
        self,
        texts: list[str],
        *,
        is_query: bool = False,
        batch_size: int = 16,
    ) -> np.ndarray:
        return np.stack([self.doc_vec for _ in texts], axis=0).astype(np.float32)

    def get_status(self, db: Any = None) -> dict[str, Any]:
        return {
            "enabled": True,
            "all_ready": False,
            "any_ready": True,
            "models": {},
            "index": db.get_semantic_index_stats() if db is not None else {},
        }


def _make_sample_image(path: Path, color: tuple[int, int, int] = (30, 120, 210)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (320, 240), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 180, 180], fill=(235, 190, 50))
    img.save(str(path), format="JPEG", quality=88)


def _make_app_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, TestClient]:
    monkeypatch.setenv("ZHENGLI_QUARANTINE_DIR", str(tmp_path / "quarantine"))
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    return app, TestClient(app)


# ---------------------------------------------------------------------------
# 1. Tag Deduplication (tag_normalizer.py)
# ---------------------------------------------------------------------------


def test_tag_normalizer_dedup_limits_and_primary_selection() -> None:
    assert normalize_tags(["会议", "多人会议", "会场", "会议室", "4K", "other"]) == ["会议", "4K"]
    assert normalize_tags(["海边", "海滩", "大海", "beach"]) == ["海边"]

    # Sunset and sky remain distinct canonical families.
    assert normalize_tags(["日落", "晚霞", "天空", "云彩"]) == ["日落", "天空"]

    # max_tags limit is strictly respected.
    capped = normalize_tags(
        ["会议", "海边", "发票", "美食", "风景", "人像"],
        max_tags=3,
    )
    assert len(capped) == 3
    assert capped == ["会议", "海边", "发票"]

    # pick_primary_content_tag skips generic noise and tech-only tags.
    primary = pick_primary_content_tag(
        {
            "tags": ["other", "mp4", "4K", "横屏", "会场", "会议室"],
            "original_name": "DJI_0012.MP4",
            "caption": "",
        }
    )
    assert primary == "会议"

    pure_noise = pick_primary_content_tag(
        {
            "tags": ["other", "misc", "4K", "mp4"],
            "original_name": "VID_20261215.mp4",
            "caption": "",
        }
    )
    assert pure_noise == ""


# ---------------------------------------------------------------------------
# 2. Strategy Presets, Anti-Scatter & Content-First Naming
# ---------------------------------------------------------------------------


def test_strategy_presets_anti_scatter_content_first_and_preview_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client = _make_app_client(tmp_path, monkeypatch)
    tax = default_taxonomy()
    src = tmp_path / "media_root"
    src.mkdir(parents=True)

    # 1) All 5 presets returned and build valid strategies with max_depth <= 2.
    r_presets = client.get("/api/strategy/presets")
    assert r_presets.status_code == 200
    presets = r_presets.json()
    expected_ids = {
        "video_studio",
        "photo_story",
        "office_docs",
        "minimal_anti_scatter",
        "media_size_fast",
    }
    assert len(presets) == 5
    assert {p["id"] for p in presets} == expected_ids

    for p in presets:
        strat_direct = build_preset_strategy(p["id"], [], tax, lang="zh-CN")
        assert strat_direct.preset_id == p["id"]
        assert strat_direct.max_depth <= 2
        r_prop = client.post("/api/strategy/propose", json={"preset_id": p["id"], "use_ai": False})
        assert r_prop.status_code == 200
        built = r_prop.json()["strategy"]
        assert built["preset_id"] == p["id"]
        assert built["max_depth"] <= 2

    assert client.post("/api/strategy/propose", json={"preset_id": "nonexistent_preset"}).status_code == 400

    # 2) Anti-scatter folding merges leaf folders (<3 items, depth>=2) into parent media folder.
    #    3 meeting videos stay in 视频素材/会议; 1 lone beach video folds into 视频素材;
    #    1 lone sunset photo folds into 图片素材.
    items_for_strat = [
        {
            "id": f"v_meet_{i}",
            "source_path": str(src / f"meet_{i}.mp4"),
            "current_path": str(src / f"meet_{i}.mp4"),
            "original_name": f"启动会_{i}.mp4",
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 50 * 1024 * 1024,
            "captured_at": "2026-12-15T10:00:00",
            "category_id": "videos",
            "subcategory_id": "meetings_talks",
            "tags": ["多人会议", "会场", "4K"],
            "caption": "年度启动会",
            "suggested_filename": "",
        }
        for i in range(1, 4)
    ] + [
        {
            "id": "v_lone_beach",
            "source_path": str(src / "beach_clip.mp4"),
            "current_path": str(src / "beach_clip.mp4"),
            "original_name": "beach_clip.mp4",
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 40 * 1024 * 1024,
            "captured_at": "2026-08-09T17:30:00",
            "category_id": "videos",
            "subcategory_id": "travel",
            "tags": ["海滩", "大海"],
            "caption": "海边日落",
            "suggested_filename": "",
        },
        {
            "id": "p_lone_sunset",
            "source_path": str(src / "sunset.jpg"),
            "current_path": str(src / "sunset.jpg"),
            "original_name": "2026-08-09_IMG_0099.jpg",
            "ext": ".jpg",
            "media_kind": "photo",
            "size_bytes": 2 * 1024 * 1024,
            "captured_at": "2026-08-09T18:10:00",
            "category_id": "images",
            "subcategory_id": "photos",
            "tags": ["海滩", "日落"],
            "caption": "海边日落",
            "suggested_filename": "2026-08-09_海边日落",
        },
    ]

    strat = ClassificationStrategy(
        id="strat_v10",
        title="v10 防碎片测试",
        source="preset",
        max_depth=2,
        merge_scatter_threshold=3,
        media_content_first_naming=True,
        rules=[
            StrategyRule(
                id="r_meet",
                name="会议视频",
                media_kinds=["video"],
                dimension="content_kind",
                match_keywords=["会议"],
                target_folder_template="视频素材/会议",
            ),
            StrategyRule(
                id="r_beach_v",
                name="海边视频",
                media_kinds=["video"],
                dimension="content_kind",
                match_keywords=["海边"],
                target_folder_template="视频素材/海边",
            ),
            StrategyRule(
                id="r_photo",
                name="照片",
                media_kinds=["photo", "raw"],
                dimension="content_kind",
                target_folder_template="图片素材/海边",
            ),
        ],
        fallback_folder="其他整理",
    )

    stats: dict[str, int] = {}
    patches, previews = apply_strategy_to_items(
        strat,
        items_for_strat,
        tax,
        tmp_path / "dest",
        output_lang="zh-CN",
        rename_enabled=True,
        archive_mode="in_place",
        source_dir=str(src),
        stats_out=stats,
    )
    patch_map = dict(patches)
    assert stats["merged_scatter_folders"] == 2
    assert stats["merged_scatter_items"] == 2
    assert stats["max_depth"] <= 2

    # Dense folder (>=3 items) kept intact; scattered (<3) folders folded to parent.
    assert Path(patch_map["v_meet_1"]["destination_path"]).parent == src / "视频素材" / "会议"
    assert Path(patch_map["v_lone_beach"]["destination_path"]).parent == src / "视频素材"
    assert Path(patch_map["p_lone_sunset"]["destination_path"]).parent == src / "图片素材"

    # 3) Content-first, date-last naming (never date-first, never duplicate primary tag).
    pv_map = {pv["id"]: pv["new_name"] for pv in previews}
    assert re.match(r"^会议_.+_20261215\.mp4$", pv_map["v_meet_1"]), pv_map["v_meet_1"]
    assert "会议_会议_" not in pv_map["v_meet_1"]
    assert not re.match(r"^\d{4}[-_]?\d{2}[-_]?\d{2}", pv_map["v_meet_1"])
    assert re.match(r"^海边_.+_20260809\.jpg$", pv_map["p_lone_sunset"]), pv_map["p_lone_sunset"]
    assert "海边_海边_" not in pv_map["p_lone_sunset"]

    # 4) POST /api/strategy/apply with preview_only=True does NOT mutate DB items.
    db_item_ids: list[str] = []
    for it in items_for_strat:
        p_file = Path(it["source_path"])
        p_file.write_bytes(b"0" * 128)
        row = app.state.db.upsert_file_item(
            {
                **it,
                "status": "needs_review",
                "destination_path": "",
            }
        )
        db_item_ids.append(row["id"])

    r_apply = client.post(
        "/api/strategy/apply",
        json={
            "strategy": strat.model_dump(),
            "item_ids": db_item_ids,
            "source_dir": str(src),
            "archive_mode": "in_place",
            "rename_enabled": True,
            "preview_only": True,
        },
    )
    assert r_apply.status_code == 200
    body = r_apply.json()
    assert body["preview_only"] is True
    assert "plan_tree" in body and body["plan_tree"]["total_files"] == len(db_item_ids)
    assert len(body["rename_previews"]) == len(db_item_ids)
    assert body["folder_stats"]["merged_scatter_folders"] == 2
    assert body["folder_stats"]["max_depth"] <= 2

    # Confirm DB rows remain untouched (status='needs_review', destination_path='').
    for iid in db_item_ids:
        db_row = app.state.db.get_file_item(iid)
        assert db_row is not None
        assert db_row["status"] == "needs_review"
        assert db_row["destination_path"] == ""


# ---------------------------------------------------------------------------
# 3. Branch A atime_ns/Risk & Branch B Byte Verification
# ---------------------------------------------------------------------------


def test_branch_a_large_files_risk_and_filters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client = _make_app_client(tmp_path, monkeypatch)
    now_s = time.time()
    day_s = 86400.0
    old_45_ns = int((now_s - 45 * day_s) * 1e9)
    old_20_ns = int((now_s - 20 * day_s) * 1e9)
    recent_2_ns = int((now_s - 2 * day_s) * 1e9)

    folder = tmp_path / "big_files"
    folder.mkdir(parents=True)

    f_inst = folder / "setup_old.exe"
    f_vid = folder / "trip_4k.mp4"
    f_arch = folder / "backup_recent.zip"
    for fp, t_s in (
        (f_inst, now_s - 45 * day_s),
        (f_vid, now_s - 20 * day_s),
        (f_arch, now_s - 2 * day_s),
    ):
        fp.write_bytes(b"X" * 1024)
        os.utime(fp, (t_s, t_s))

    app.state.db.upsert_file_item(
        {
            "source_path": str(f_inst),
            "current_path": str(f_inst),
            "original_name": f_inst.name,
            "ext": ".exe",
            "media_kind": "archive_installer",
            "size_bytes": 600 * 1024 * 1024,
            "mtime_ns": old_45_ns,
            "atime_ns": old_45_ns,
            "status": "needs_review",
        }
    )
    app.state.db.upsert_file_item(
        {
            "source_path": str(f_vid),
            "current_path": str(f_vid),
            "original_name": f_vid.name,
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 900 * 1024 * 1024,
            "mtime_ns": old_20_ns,
            "atime_ns": old_20_ns,
            "status": "needs_review",
        }
    )
    app.state.db.upsert_file_item(
        {
            "source_path": str(f_arch),
            "current_path": str(f_arch),
            "original_name": f_arch.name,
            "ext": ".zip",
            "media_kind": "archive_installer",
            "size_bytes": 300 * 1024 * 1024,
            "mtime_ns": recent_2_ns,
            "atime_ns": recent_2_ns,
            "status": "needs_review",
        }
    )

    r_all = client.get("/api/disk/large-files", params={"min_size_mb": 100})
    assert r_all.status_code == 200
    all_data = r_all.json()
    assert all_data["total"] == 3
    by_name = {it["original_name"]: it for it in all_data["items"]}

    for it in all_data["items"]:
        assert isinstance(it["atime_ns"], int) and it["atime_ns"] > 0
        assert isinstance(it["last_used_iso"], str) and it["last_used_iso"]
        assert isinstance(it["days_since_used"], int)
        assert it["large_category"] in ("video", "archive", "installer")
        assert it["delete_risk"] in ("low", "medium", "high")

    assert by_name["setup_old.exe"]["large_category"] == "installer"
    assert by_name["setup_old.exe"]["delete_risk"] == "low"
    assert by_name["trip_4k.mp4"]["large_category"] == "video"
    assert by_name["trip_4k.mp4"]["delete_risk"] == "medium"
    assert by_name["backup_recent.zip"]["large_category"] == "archive"
    assert by_name["backup_recent.zip"]["delete_risk"] == "high"

    # Verify category filter
    r_vid = client.get("/api/disk/large-files", params={"min_size_mb": 100, "large_category": "video"})
    assert r_vid.status_code == 200
    assert r_vid.json()["total"] == 1
    assert r_vid.json()["items"][0]["original_name"] == "trip_4k.mp4"

    # Verify risk_level filter
    r_low = client.get("/api/disk/large-files", params={"min_size_mb": 100, "risk_level": "low"})
    assert r_low.status_code == 200
    assert r_low.json()["total"] == 1
    assert r_low.json()["items"][0]["original_name"] == "setup_old.exe"


def test_branch_b_verify_duplicates_and_group_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _app, client = _make_app_client(tmp_path, monkeypatch)
    d = tmp_path / "dups"
    d.mkdir(parents=True)

    payload = b"ABCD" * 1024
    f_a = d / "a.bin"
    f_b = d / "b.bin"
    f_diff = d / "diff.bin"
    f_a.write_bytes(payload)
    f_b.write_bytes(payload)
    # Single-byte difference at the very end, exact same byte length.
    f_diff.write_bytes(payload[:-1] + b"Z")

    r_empty = client.post("/api/disk/verify-duplicates", json={"item_ids": [], "paths": []})
    assert r_empty.status_code == 400

    r_ok = client.post("/api/disk/verify-duplicates", json={"paths": [str(f_a), str(f_b)]})
    assert r_ok.status_code == 200
    ok_res = r_ok.json()
    assert ok_res["verified_exact"] is True
    assert ok_res["checked_count"] == 2
    assert ok_res["mismatched_paths"] == []
    assert len(ok_res["sha256"]) == 64

    r_bad = client.post("/api/disk/verify-duplicates", json={"paths": [str(f_a), str(f_diff)]})
    assert r_bad.status_code == 200
    bad_res = r_bad.json()
    assert bad_res["verified_exact"] is False
    assert str(f_diff) in bad_res["mismatched_paths"]

    # find_duplicate_groups labels exact vs suspected-similar clearly.
    groups = find_duplicate_groups(
        [
            {
                "id": "ex1",
                "original_name": "img1.jpg",
                "current_path": str(d / "img1.jpg"),
                "sha256": "same_sha",
                "phash": "0000000000000000",
                "size_bytes": 5000,
                "media_kind": "photo",
            },
            {
                "id": "ex2",
                "original_name": "img1_copy.jpg",
                "current_path": str(d / "img1_copy.jpg"),
                "sha256": "same_sha",
                "phash": "0000000000000000",
                "size_bytes": 5000,
                "media_kind": "photo",
            },
            {
                "id": "nr1",
                "original_name": "burst1.jpg",
                "current_path": str(d / "burst1.jpg"),
                "sha256": "diff_sha_1",
                "phash": "ffff000000000000",
                "size_bytes": 6000,
                "media_kind": "photo",
            },
            {
                "id": "nr2",
                "original_name": "burst2.jpg",
                "current_path": str(d / "burst2.jpg"),
                "sha256": "diff_sha_2",
                "phash": "ffff000000000001",
                "size_bytes": 5800,
                "media_kind": "photo",
            },
        ],
        set(),
        phash_threshold=8,
    )
    assert len(groups["exact_groups"]) == 1
    assert groups["exact_groups"][0]["match_level"] == "exact_bytes"
    assert groups["exact_groups"][0]["verified_exact"] is True

    assert len(groups["near_groups"]) == 1
    assert groups["near_groups"][0]["match_level"] == "suspected_similar"
    assert groups["near_groups"][0]["verified_exact"] is False


# ---------------------------------------------------------------------------
# 4. Sensitive Preview Unblocked by Default
# ---------------------------------------------------------------------------


def test_sensitive_preview_unblocked_by_default_and_opt_in_mask(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defaults = AppSettings()
    assert defaults.blur_sensitive_thumbnails is False
    assert defaults.harness_mask_sensitive is False

    live_settings_path = Path(r"d:\zhengli\.zhengli\settings.json")
    assert live_settings_path.is_file()
    live_cfg = json.loads(live_settings_path.read_text(encoding="utf-8"))
    assert live_cfg["blur_sensitive_thumbnails"] is False

    app, _client = _make_app_client(tmp_path, monkeypatch)
    fake_sem = _MiniSemanticEngine()
    app.state.engine.semantic_engine = fake_sem

    src = tmp_path / "sens_docs"
    src.mkdir(parents=True)
    doc_file = src / "id_contract.txt"
    doc_file.write_text("秘密条款：押金三万元，甲乙双方签字。", encoding="utf-8")

    item = app.state.db.upsert_file_item(
        {
            "source_path": str(doc_file),
            "current_path": str(doc_file),
            "original_name": doc_file.name,
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": doc_file.stat().st_size,
            "sensitive": True,
            "tags": ["合同", "秘密"],
            "doc_snippet": "秘密条款：押金三万元",
            "status": "needs_review",
        }
    )
    app.state.db.upsert_doc_chunk_vectors(
        item["id"],
        "",
        [(0, "秘密条款：押金三万元，甲乙双方签字。", fake_sem.doc_vec.tobytes())],
        content_sig="1:1",
    )

    session = {"id": "sess_unmask", "scope": {"attached_paths": [str(src)]}, "unlocked_sensitive": []}
    reg = ToolRegistry()

    # Default: unmasked snippets and tags!
    scope_default = ScopeGuard(app.state.db, app.state.config_store, session)
    ctx_default = ToolContext(
        db=app.state.db,
        config_store=app.state.config_store,
        engine=app.state.engine,
        client=None,
        session=session,
        scope=scope_default,
    )
    out_open = reg.execute("semantic_search_files", {"query": "押金条款", "mode": "document"}, ctx_default)
    assert out_open["ok"] is True
    assert out_open["hits"][0]["masked"] is False
    assert "押金三万元" in out_open["hits"][0]["matched_snippet"]
    assert "合同" in out_open["hits"][0]["tags"]

    # Opt-in: masked snippets and empty tags!
    app.state.config_store.save_settings(AppSettings(harness_mask_sensitive=True))
    scope_masked = ScopeGuard(app.state.db, app.state.config_store, session)
    ctx_masked = ToolContext(
        db=app.state.db,
        config_store=app.state.config_store,
        engine=app.state.engine,
        client=None,
        session=session,
        scope=scope_masked,
    )
    out_masked = reg.execute("semantic_search_files", {"query": "押金条款", "mode": "document"}, ctx_masked)
    assert out_masked["ok"] is True
    assert out_masked["hits"][0]["masked"] is True
    assert "脱敏" in out_masked["hits"][0]["matched_snippet"]


# ---------------------------------------------------------------------------
# 5. Built-in Preview API (/api/items/{id}/media & /content-preview)
# ---------------------------------------------------------------------------


def test_builtin_preview_api_range_and_all_formats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client = _make_app_client(tmp_path, monkeypatch)
    d = tmp_path / "preview_samples"
    d.mkdir(parents=True)

    def _register(path: Path, media_kind: str) -> str:
        row = app.state.db.upsert_file_item(
            {
                "source_path": str(path),
                "current_path": str(path),
                "original_name": path.name,
                "ext": path.suffix.lower(),
                "media_kind": media_kind,
                "size_bytes": path.stat().st_size,
                "status": "needs_review",
            }
        )
        return str(row["id"])

    # 1) Media Range streaming (206 Partial Content + 200 + 416)
    bin_mp4 = d / "sample.mp4"
    raw_bytes = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    bin_mp4.write_bytes(raw_bytes)
    mp4_id = _register(bin_mp4, "video")

    r_range = client.get(f"/api/items/{mp4_id}/media", headers={"Range": "bytes=0-9"})
    assert r_range.status_code == 206
    assert r_range.headers["content-range"] == f"bytes 0-9/{len(raw_bytes)}"
    assert r_range.headers["accept-ranges"] == "bytes"
    assert r_range.content == b"0123456789"
    assert len(r_range.content) == 10

    r_full = client.get(f"/api/items/{mp4_id}/media")
    assert r_full.status_code == 200
    assert r_full.content == raw_bytes

    r_416 = client.get(f"/api/items/{mp4_id}/media", headers={"Range": "bytes=999-1005"})
    assert r_416.status_code == 416

    r_vid_pv = client.get(f"/api/items/{mp4_id}/content-preview")
    assert r_vid_pv.status_code == 200
    assert r_vid_pv.json()["kind"] == "video"
    assert r_vid_pv.json()["playable_native"] is True

    # 2) DOCX preview: headings, paragraphs, tables
    docx_p = d / "spec.docx"
    doc = docx.Document()
    doc.add_heading("项目需求说明书", level=1)
    doc.add_paragraph("本文件用于验证 Word 内置预览接口。")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "模块"
    tbl.cell(0, 1).text = "状态"
    tbl.cell(1, 0).text = "预览"
    tbl.cell(1, 1).text = "已完成"
    doc.save(str(docx_p))
    docx_id = _register(docx_p, "document")

    pv_docx = client.get(f"/api/items/{docx_id}/content-preview").json()
    assert pv_docx["kind"] == "docx"
    assert pv_docx["exists"] is True
    assert any(b["type"] == "heading" and b["text"] == "项目需求说明书" for b in pv_docx["blocks"])
    assert any(b["type"] == "paragraph" and "Word 内置预览" in b["text"] for b in pv_docx["blocks"])
    assert any(b["type"] == "table" and b["rows"][0] == ["模块", "状态"] for b in pv_docx["blocks"])

    # 3) XLSX preview: sheets, columns, rows
    xlsx_p = d / "budget.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "预算表"
    ws.append(["科目", "金额"])
    ws.append(["差旅", 1200])
    ws.append(["设备", 4500])
    wb.create_sheet("备注").append(["说明", "2026"])
    wb.save(str(xlsx_p))
    xlsx_id = _register(xlsx_p, "document")

    pv_xlsx = client.get(f"/api/items/{xlsx_id}/content-preview").json()
    assert pv_xlsx["kind"] == "spreadsheet"
    assert pv_xlsx["sheets"] == ["预算表", "备注"]
    assert pv_xlsx["active_sheet"] == "预算表"
    assert pv_xlsx["columns"] == ["科目", "金额"]
    assert pv_xlsx["rows"][0] == ["差旅", 1200]
    assert pv_xlsx["total_rows"] == 2

    # 4) PPTX preview: slide title & texts
    pptx_p = d / "deck.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "季度汇报"
    slide.placeholders[1].text = "关键指标达成 120%"
    slide.notes_slide.notes_text_frame.text = "开场强调增速"
    prs.save(str(pptx_p))
    pptx_id = _register(pptx_p, "document")

    pv_pptx = client.get(f"/api/items/{pptx_id}/content-preview").json()
    assert pv_pptx["kind"] == "pptx"
    assert pv_pptx["total_slides"] == 1
    assert pv_pptx["slides"][0]["title"] == "季度汇报"
    assert any("120%" in t for t in pv_pptx["slides"][0]["texts"])
    assert "增速" in pv_pptx["slides"][0]["notes"]

    # 5) TXT preview: content & line count
    txt_p = d / "notes.txt"
    txt_p.write_text("第一行\n第二行\n第三行\n", encoding="utf-8")
    txt_id = _register(txt_p, "document")

    pv_txt = client.get(f"/api/items/{txt_id}/content-preview").json()
    assert pv_txt["kind"] == "text"
    assert pv_txt["total_lines"] == 3
    assert "第二行" in pv_txt["content"]

    # 6) JPG preview: kind="image"
    jpg_p = d / "photo.jpg"
    _make_sample_image(jpg_p)
    jpg_id = _register(jpg_p, "photo")

    pv_jpg = client.get(f"/api/items/{jpg_id}/content-preview").json()
    assert pv_jpg["kind"] == "image"
    assert pv_jpg["media_url"] == f"/api/items/{jpg_id}/media"

    # 7) ZIP fallback & unavailable offline file
    zip_p = d / "bundle.zip"
    with zipfile.ZipFile(zip_p, "w") as zf:
        zf.writestr("a/hello.txt", b"hi")
    zip_id = _register(zip_p, "archive_installer")
    pv_zip = client.get(f"/api/items/{zip_id}/content-preview").json()
    assert pv_zip["kind"] == "unsupported"
    assert any("hello.txt" in str(e) for e in pv_zip["entries"])

    ghost_id = app.state.db.upsert_file_item(
        {
            "source_path": str(d / "missing.pdf"),
            "current_path": str(d / "missing.pdf"),
            "original_name": "missing.pdf",
            "ext": ".pdf",
            "media_kind": "document",
            "status": "needs_review",
        }
    )["id"]
    pv_ghost = client.get(f"/api/items/{ghost_id}/content-preview").json()
    assert pv_ghost["kind"] == "unavailable"
    assert pv_ghost["exists"] is False
