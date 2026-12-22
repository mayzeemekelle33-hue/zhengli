"""Unit and integration tests for Qwen4 dynamic classification strategy engine and coordinator disk-memory reuse."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from PIL import Image, ImageDraw

from zhengli.ai.client import LocalAIClient
from zhengli.ai.prompts import ClassificationOutput
from zhengli.ai.strategy import (
    ClassificationStrategy,
    MediaGroupSummary,
    StrategyRule,
    apply_strategy_to_items,
    build_folder_profile,
    build_heuristic_strategy,
    parse_strategy_json,
    propose_strategy,
    refine_strategy,
)
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine.coordinator import ZhengliEngine
from zhengli.taxonomy import default_taxonomy


def _ts_ns(year: int, month: int, day: int = 15) -> int:
    return int(datetime(year, month, day, 12, 0, 0).timestamp() * 1e9)


def _sample_catalog_items(root: Path) -> list[dict[str, Any]]:
    """Build a realistic multi-media set of catalog items."""
    return [
        {
            "id": "it_vid_big",
            "source_path": str(root / "A_Cam" / "DJI_0001.MP4"),
            "current_path": str(root / "A_Cam" / "DJI_0001.MP4"),
            "original_name": "DJI_0001.MP4",
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 750 * 1024 * 1024,
            "mtime_ns": _ts_ns(2025, 8, 12),
            "captured_at": "2025-08-12T10:00:00",
            "width": 3840,
            "height": 2160,
            "duration_sec": 185.0,
            "metadata": {"orientation": "landscape", "resolution_tier": "4K+"},
            "category_id": "videos",
            "subcategory_id": "travel",
            "caption": "4K 航拍海岸日落大原片",
            "ocr_text": "",
            "tags": ["航拍", "4K", "风景"],
            "suggested_filename": "2025-08-12_航拍海岸日落",
        },
        {
            "id": "it_vid_short",
            "source_path": str(root / "Reels" / "reel_09.mp4"),
            "current_path": str(root / "Reels" / "reel_09.mp4"),
            "original_name": "reel_09.mp4",
            "ext": ".mp4",
            "media_kind": "video",
            "size_bytes": 45 * 1024 * 1024,
            "mtime_ns": _ts_ns(2026, 2, 18),
            "captured_at": "2026-02-18T14:20:00",
            "width": 1080,
            "height": 1920,
            "duration_sec": 22.0,
            "metadata": {"orientation": "portrait", "resolution_tier": "HD"},
            "category_id": "videos",
            "subcategory_id": "short_videos",
            "caption": "竖屏探店短视频片段",
            "ocr_text": "",
            "tags": ["竖屏", "短视频", "探店"],
            "suggested_filename": "2026-02-18_竖屏探店片段",
        },
        {
            "id": "it_img_alpha",
            "source_path": str(root / "UI" / "logo_cutout.png"),
            "current_path": str(root / "UI" / "logo_cutout.png"),
            "original_name": "logo_cutout.png",
            "ext": ".png",
            "media_kind": "photo",
            "size_bytes": 1_200_000,
            "mtime_ns": _ts_ns(2026, 3, 5),
            "captured_at": "2026-03-05T09:00:00",
            "width": 1024,
            "height": 1024,
            "metadata": {"has_alpha": True, "orientation": "square", "resolution_tier": "SD"},
            "category_id": "photos",
            "subcategory_id": "textures_stock",
            "caption": "透明底品牌标志图标",
            "ocr_text": "",
            "tags": ["透明背景", "标志", "免扣"],
            "suggested_filename": "品牌标志透明免扣",
        },
        {
            "id": "it_img_photo",
            "source_path": str(root / "Trip" / "IMG_2048.jpg"),
            "current_path": str(root / "Trip" / "IMG_2048.jpg"),
            "original_name": "IMG_2048.jpg",
            "ext": ".jpg",
            "media_kind": "photo",
            "size_bytes": 4_500_000,
            "mtime_ns": _ts_ns(2025, 11, 2),
            "captured_at": "2025-11-02T16:30:00",
            "width": 4000,
            "height": 3000,
            "metadata": {"has_alpha": False, "orientation": "landscape", "resolution_tier": "4K+"},
            "category_id": "photos",
            "subcategory_id": "travel_landscapes",
            "caption": "雪山湖泊风景摄影",
            "ocr_text": "",
            "tags": ["雪山", "风景", "摄影"],
            "suggested_filename": "",
        },
        {
            "id": "it_doc_invoice",
            "source_path": str(root / "Office" / "2026_云服务发票.pdf"),
            "current_path": str(root / "Office" / "2026_云服务发票.pdf"),
            "original_name": "2026_云服务发票.pdf",
            "ext": ".pdf",
            "media_kind": "document",
            "size_bytes": 320_000,
            "mtime_ns": _ts_ns(2026, 1, 20),
            "captured_at": "2026-01-20T08:00:00",
            "metadata": {},
            "category_id": "documents",
            "subcategory_id": "finance_invoices",
            "caption": "2026年1月云服务电子增值税发票",
            "ocr_text": "电子发票 税额 合计金额 1280.00元",
            "tags": ["发票", "财务", "报销"],
            "suggested_filename": "2026-01-20_云服务电子发票",
        },
        {
            "id": "it_doc_contract",
            "source_path": str(root / "Office" / "供应商合作合同.docx"),
            "current_path": str(root / "Office" / "供应商合作合同.docx"),
            "original_name": "供应商合作合同.docx",
            "ext": ".docx",
            "media_kind": "document",
            "size_bytes": 180_000,
            "mtime_ns": _ts_ns(2026, 4, 1),
            "captured_at": "2026-04-01T11:00:00",
            "metadata": {},
            "category_id": "documents",
            "subcategory_id": "contracts",
            "caption": "年度视频拍摄合作协议",
            "ocr_text": "",
            "tags": ["合同", "协议"],
            "suggested_filename": "2026-04-01_供应商合作协议",
        },
        {
            "id": "it_design_font",
            "source_path": str(root / "Fonts" / "SourceHanSans.otf"),
            "current_path": str(root / "Fonts" / "SourceHanSans.otf"),
            "original_name": "SourceHanSans.otf",
            "ext": ".otf",
            "media_kind": "design",
            "size_bytes": 8_400_000,
            "mtime_ns": _ts_ns(2024, 6, 10),
            "metadata": {},
            "category_id": "design",
            "subcategory_id": "fonts",
            "caption": "思源黑体字体文件",
            "ocr_text": "",
            "tags": ["字体", "design"],
            "suggested_filename": "",
        },
        {
            "id": "it_audio_sfx",
            "source_path": str(root / "Audio" / "whoosh_01.wav"),
            "current_path": str(root / "Audio" / "whoosh_01.wav"),
            "original_name": "whoosh_01.wav",
            "ext": ".wav",
            "media_kind": "audio",
            "size_bytes": 900_000,
            "mtime_ns": _ts_ns(2025, 5, 1),
            "duration_sec": 1.8,
            "metadata": {},
            "category_id": "audio",
            "subcategory_id": "sfx",
            "caption": "转场呼啸音效",
            "ocr_text": "",
            "tags": ["音效", "转场"],
            "suggested_filename": "",
        },
    ]


def test_build_folder_profile_aggregates_and_stratifies(tmp_path: Path) -> None:
    items = _sample_catalog_items(tmp_path)
    # Add 50 extra small photos to ensure stratified sampling caps at 30 while preserving minority groups
    for idx in range(50):
        items.append(
            {
                "id": f"extra_photo_{idx}",
                "source_path": str(tmp_path / "Burst" / f"DSC_{idx:04d}.jpg"),
                "current_path": str(tmp_path / "Burst" / f"DSC_{idx:04d}.jpg"),
                "original_name": f"DSC_{idx:04d}.jpg",
                "ext": ".jpg",
                "media_kind": "photo",
                "size_bytes": 2 * 1024 * 1024,
                "mtime_ns": _ts_ns(2026, 2, (idx % 28) + 1),
                "metadata": {"orientation": "landscape", "resolution_tier": "HD"},
                "category_id": "photos",
                "subcategory_id": "travel_landscapes",
                "tags": ["风景"],
            }
        )

    profile = build_folder_profile(
        items,
        volume={"volume_id": "vol_demo", "label": "素材盘-2T", "fs_type": "NTFS", "last_mount_letter": "E:\\"},
    )
    assert profile["total_items"] == 58
    assert profile["size_distribution"][">500MB"] == 1
    assert profile["size_distribution"]["10-100MB"] == 1
    assert profile["size_distribution"]["<10MB"] == 56
    assert profile["traits"]["alpha_count"] == 1
    assert profile["traits"]["orientations"]["portrait"] == 1
    assert profile["traits"]["resolutions"]["4K+"] == 2
    assert "2025" in profile["date_range"]["years"]
    assert "2026" in profile["date_range"]["years"]
    assert profile["volume"]["label"] == "素材盘-2T"

    # Stratified sampling stays <= 30 and keeps minority kinds represented
    samples = profile["samples"]
    assert len(samples) == 30
    sample_kinds = {s["kind"] for s in samples}
    assert {"video", "photo", "document", "design", "audio"}.issubset(sample_kinds)


def test_parse_strategy_json_strips_think_and_code_fences() -> None:
    raw_output = """<think>
    Inspecting folder: 2 videos (one >500MB, one portrait), 2 images (one alpha), 2 finance docs.
    </think>
    ```json
    {
      "title": "Qwen4 影视素材与财务分流方案",
      "summary": "视频按体积拆分，图片区分免扣透明，文档归并财务发票",
      "rationale": "大原片超过 500MB 单独存储利于剪辑，透明 PNG 独立给设计复用。",
      "recommend_rename": false,
      "recommend_archive_mode": "in_place",
      "fallback_folder": "其他未归类",
      "groups": [
        {
          "media_group": "video",
          "label_zh": "视频素材",
          "label_en": "Videos",
          "count": 0,
          "total_bytes": 0,
          "dimension_label": "按体积大小",
          "folder_pattern": "视频素材/大原片(500MB以上)/{YYYY}",
          "rationale": "超过 500MB 大视频单独分流"
        }
      ],
      "rules": [
        {
          "id": "r_vid_big",
          "name": "大体积视频原片",
          "media_kinds": ["video"],
          "dimension": "size",
          "min_size_mb": 500,
          "target_folder_template": "视频素材/大原片(500MB以上)/{YYYY}",
          "reason": "大原片冷备"
        },
        {
          "id": "r_vid_small",
          "name": "常规短视频",
          "media_kinds": ["video"],
          "dimension": "time",
          "max_size_mb": 500,
          "target_folder_template": "视频素材/日常片段/{YYYY-MM}",
          "reason": "小片段按年月"
        }
      ]
    }
    ```"""

    parsed = parse_strategy_json(raw_output)
    assert parsed.source == "qwen4"
    assert parsed.title == "Qwen4 影视素材与财务分流方案"
    assert len(parsed.rules) == 2
    assert parsed.rules[0].min_size_mb == 500.0
    assert parsed.rules[1].max_size_mb == 500.0


def test_propose_strategy_qwen4_memory_and_offline_fallback(tmp_path: Path) -> None:
    items = _sample_catalog_items(tmp_path)
    settings = AppSettings(output_language="zh-CN", ai_model="Qwen4-35B-A3B")
    tax = default_taxonomy()

    qwen_json = json.dumps(
        {
            "title": "Qwen4 定制方案",
            "summary": "按媒体大类与体积混合归档",
            "rationale": "针对航拍大视频、免扣图与发票定制。",
            "recommend_rename": False,
            "recommend_archive_mode": "in_place",
            "fallback_folder": "其他未归类",
            "groups": [
                {
                    "media_group": "video",
                    "label_zh": "视频素材",
                    "label_en": "Videos",
                    "dimension_label": "按体积分层",
                    "folder_pattern": "视频素材/大原片/{YYYY}",
                    "rationale": "航拍大原片隔离",
                }
            ],
            "rules": [
                {
                    "id": "r_big_v",
                    "name": "航拍大原片",
                    "media_kinds": ["video"],
                    "dimension": "size",
                    "min_size_mb": 500,
                    "target_folder_template": "视频素材/大原片/{YYYY}",
                    "reason": "500MB以上视频",
                },
                {
                    "id": "r_other_v",
                    "name": "其他视频",
                    "media_kinds": ["video"],
                    "dimension": "orientation",
                    "target_folder_template": "视频素材/{Orientation}/{YYYY-MM}",
                    "reason": "常规视频按画幅",
                },
            ],
        },
        ensure_ascii=False,
    )

    # 1) Mocked Qwen4 returns parsed strategy + hydrates real group counts & missing present groups
    with patch.object(LocalAIClient, "_call_raw", return_value=f"<think>ok</think>\n{qwen_json}") as mock_raw:
        strat = propose_strategy(items, settings, tax, use_ai=True)
    assert mock_raw.call_count == 1
    assert strat.source == "qwen4"
    assert strat.model_used == "Qwen4-35B-A3B"
    assert strat.title == "Qwen4 定制方案"
    video_grp = next(g for g in strat.groups if g.media_group == "video")
    assert video_grp.count == 2
    assert video_grp.total_bytes == (750 + 45) * 1024 * 1024
    # Present groups (image, document, design, audio) are hydrated automatically
    assert {g.media_group for g in strat.groups} == {"video", "image", "document", "design", "audio"}

    # 2) Volume memory reuse skips Qwen4 when force_new=False
    saved_vol = {
        "volume_id": "vol_mem",
        "label": "素材盘",
        "active_strategy": strat.model_dump(mode="json"),
    }
    with patch.object(LocalAIClient, "_call_raw", side_effect=AssertionError("Should not call LLM")) as mock_skip:
        mem_strat = propose_strategy(items, settings, tax, volume=saved_vol, use_ai=True, force_new=False)
    assert mock_skip.call_count == 0
    assert mem_strat.source == "memory"
    assert mem_strat.title == "Qwen4 定制方案"

    # 3) force_new=True bypasses saved memory and regenerates
    forced = propose_strategy(items, settings, tax, volume=saved_vol, use_ai=False, force_new=True)
    assert forced.source == "heuristic"

    # 4) Strata offline / exception gracefully falls back to heuristic strategy
    with patch.object(LocalAIClient, "_call_raw", side_effect=ConnectionError("Strata offline")):
        offline_strat = propose_strategy(items, settings, tax, use_ai=True)
    assert offline_strat.source == "heuristic"
    assert len(offline_strat.rules) >= 5
    assert any(r.has_alpha is True for r in offline_strat.rules)
    assert any(r.min_size_mb == 500.0 for r in offline_strat.rules)

    # 5) Invalid JSON from LLM gracefully falls back to heuristic strategy
    with patch.object(LocalAIClient, "_call_raw", return_value="not valid json at all"):
        bad_json_strat = propose_strategy(items, settings, tax, use_ai=True)
    assert bad_json_strat.source == "heuristic"
    assert len(bad_json_strat.rules) >= 5


def test_build_heuristic_strategy_bilingual_and_empty(tmp_path: Path) -> None:
    items = _sample_catalog_items(tmp_path)
    zh_strat = build_heuristic_strategy(items, output_lang="zh-CN")
    en_strat = build_heuristic_strategy(items, output_lang="en")
    empty_strat = build_heuristic_strategy([], output_lang="zh-CN")

    assert zh_strat.source == "heuristic"
    assert "启发式" in zh_strat.title
    assert en_strat.source == "heuristic"
    assert "Heuristic" in en_strat.title
    assert empty_strat.source == "heuristic"
    assert len(empty_strat.rules) >= 3


def test_refine_strategy_mocked_qwen4_and_offline_nl_directives(tmp_path: Path) -> None:
    items = _sample_catalog_items(tmp_path)
    settings = AppSettings(output_language="zh-CN", ai_model="Qwen4-35B-A3B")
    tax = default_taxonomy()
    base = build_heuristic_strategy(items, output_lang="zh-CN")

    # 1) Mocked Qwen4 NL refinement
    updated_payload = base.model_dump(mode="json")
    updated_payload["title"] = "Qwen4 微调后方案"
    updated_payload["rules"][0]["target_folder_template"] = "2026财务归档/发票合同"
    with patch.object(LocalAIClient, "_call_raw", return_value=json.dumps(updated_payload, ensure_ascii=False)) as mock_raw:
        refined_ai = refine_strategy(
            base,
            "把所有发票和合同合并到 2026财务归档",
            items,
            settings,
            tax,
            use_ai=True,
        )
    assert mock_raw.call_count == 1
    assert refined_ai.source == "qwen4"
    assert refined_ai.title == "Qwen4 微调后方案"
    assert "把所有发票和合同合并到 2026财务归档" in refined_ai.user_instructions

    # 2) Offline heuristic NL refinement: size split with GB/MB threshold
    r_size = refine_strategy(
        base,
        "视频改按 200MB 以上/以下分成大素材和小片段",
        items,
        settings,
        tax,
        use_ai=False,
    )
    assert r_size.source == "heuristic"
    assert "视频改按 200MB 以上/以下分成大素材和小片段" in r_size.user_instructions
    vid_rules = [r for r in r_size.rules if "video" in r.media_kinds]
    assert any(r.min_size_mb == 200.0 for r in vid_rules)
    assert any(r.max_size_mb == 200.0 for r in vid_rules)

    # 3) Offline heuristic NL refinement: flatten / remove year
    r_flat = refine_strategy(
        r_size,
        "不要按年份，按内容扁平分类",
        items,
        settings,
        tax,
        use_ai=False,
    )
    assert all("{YYYY}" not in r.target_folder_template and "{YYYY-MM}" not in r.target_folder_template for r in r_flat.rules)

    # 4) Offline heuristic NL refinement: merge invoices & contracts into custom folder
    r_fin = refine_strategy(
        r_flat,
        "把所有发票和合同合并到 2026财务夹",
        items,
        settings,
        tax,
        use_ai=False,
    )
    assert r_fin.rules[0].target_folder_template == "2026财务夹"
    assert r_fin.rules[0].media_kinds == []  # catches both PDF and image receipts

    # 5) Offline heuristic NL refinement: orientation + enable rename + time grouping
    r_orient = refine_strategy(
        r_fin,
        "视频按横竖屏分，并开启智能重命名",
        items,
        settings,
        tax,
        use_ai=False,
    )
    assert r_orient.recommend_rename is True
    assert any("{Orientation}" in r.target_folder_template for r in r_orient.rules if "video" in r.media_kinds)

    # 6) Offline heuristic NL refinement: disable rename + date grouping + 4K resolution + error fallback
    with patch.object(LocalAIClient, "_call_raw", side_effect=RuntimeError("timeout")):
        r_time = refine_strategy(
            r_orient,
            "图片按年月分并按清晰度分，关闭重命名",
            items,
            settings,
            tax,
            use_ai=True,
        )
    assert r_time.source == "heuristic"
    assert r_time.recommend_rename is False
    img_rules = [r for r in r_time.rules if any(k in r.media_kinds for k in ("photo", "raw"))]
    assert any("{YYYY-MM}" in r.target_folder_template and "{Resolution}" in r.target_folder_template for r in img_rules)


def test_apply_strategy_to_items_all_archive_modes_tokens_and_renames(tmp_path: Path) -> None:
    src_dir = tmp_path / "disk_root"
    dest_dir = tmp_path / "organized_new"
    items = _sample_catalog_items(src_dir)
    tax = default_taxonomy()

    strategy = ClassificationStrategy(
        id="strat_test",
        title="多维度综合策略",
        source="qwen4",
        # Explicitly opt out of v0.10 anti-scatter / depth-2 / content-first defaults
        # to verify legacy deep token expansion and date-first rename templates.
        max_depth=4,
        merge_scatter_threshold=1,
        media_content_first_naming=False,
        groups=[MediaGroupSummary(media_group="video", count=2, total_bytes=100)],
        rules=[
            StrategyRule(
                id="r_invoice",
                name="财务发票合同",
                media_kinds=[],
                dimension="content_kind",
                match_keywords=["发票", "合同"],
                target_folder_template="财务与资料/发票合同/{YYYY}/{Quarter}",
                rename_template="{YYYY-MM}_{Subcategory}_{Stem}",
            ),
            StrategyRule(
                id="r_vid_big",
                name="大体积视频",
                media_kinds=["video"],
                dimension="size",
                min_size_mb=500.0,
                # Intentionally includes illegal Windows chars '>' to test NTFS sanitization!
                target_folder_template="视频素材/大原片(>500MB)/{Resolution}/{SizeTier}/{YYYY}",
            ),
            StrategyRule(
                id="r_vid_portrait",
                name="竖屏视频",
                media_kinds=["video"],
                dimension="orientation",
                orientation="portrait",
                target_folder_template="视频素材/{Orientation}/{YYYY-MM}/{Parent}",
            ),
            StrategyRule(
                id="r_img_alpha",
                name="透明免扣",
                media_kinds=["photo", "raw"],
                dimension="alpha",
                has_alpha=True,
                target_folder_template="图片素材/免扣透明/{Ext}",
            ),
            StrategyRule(
                id="r_img_rest",
                name="普通图片",
                media_kinds=["photo", "raw"],
                dimension="content_kind",
                target_folder_template="图片素材/{Category}/{Subcategory}/{YYYY-MM}",
            ),
        ],
        fallback_folder="其他整理/{Ext}",
    )

    # 1) in_place, rename_enabled=False (safe default)
    patches_ip, previews_ip = apply_strategy_to_items(
        strategy,
        items,
        tax,
        dest_dir,
        output_lang="zh-CN",
        rename_enabled=False,
        archive_mode="in_place",
        source_dir=str(src_dir),
    )
    by_id = dict(patches_ip)
    assert len(patches_ip) == len(items)
    assert previews_ip == []
    assert all(p["planned_action"] == "move" for p in by_id.values())
    assert all(p["rename_enabled"] is False for p in by_id.values())

    big_dst = by_id["it_vid_big"]["destination_path"]
    assert str(src_dir) in big_dst
    assert ">" not in Path(big_dst).relative_to(src_dir).as_posix()
    assert "4K+" in big_dst and "2025" in big_dst
    assert Path(big_dst).name == "DJI_0001.MP4"

    portrait_dst = by_id["it_vid_short"]["destination_path"]
    assert "竖屏" in portrait_dst and "2026-02" in portrait_dst and "Reels" in portrait_dst

    alpha_dst = by_id["it_img_alpha"]["destination_path"]
    assert "免扣透明" in alpha_dst and "PNG" in alpha_dst

    inv_dst = by_id["it_doc_invoice"]["destination_path"]
    assert "财务与资料" in inv_dst and "2026" in inv_dst and "Q1" in inv_dst
    assert Path(inv_dst).name == "2026_云服务发票.pdf"  # rename disabled keeps original name

    audio_dst = by_id["it_audio_sfx"]["destination_path"]
    assert "其他整理" in audio_dst and "WAV" in audio_dst  # fell through to fallback_folder

    # 2) move_new + rename_enabled=True -> produces rename previews & destinations under dest_dir
    patches_mn, previews_mn = apply_strategy_to_items(
        strategy,
        items,
        tax,
        dest_dir,
        output_lang="zh-CN",
        rename_enabled=True,
        archive_mode="move_new",
        source_dir=str(src_dir),
    )
    mn_by_id = dict(patches_mn)
    assert all(str(dest_dir) in p["destination_path"] for p in mn_by_id.values())
    assert all(p["planned_action"] == "move" for p in mn_by_id.values())
    assert all(p["rename_enabled"] is True for p in mn_by_id.values())
    assert len(previews_mn) >= 5
    preview_map = {pv["id"]: pv for pv in previews_mn}
    # Invoice used rule.rename_template
    assert preview_map["it_doc_invoice"]["new_name"].startswith("2026-01_财务发票_")
    assert preview_map["it_doc_invoice"]["original_name"] == "2026_云服务发票.pdf"
    # Video used item.suggested_filename
    assert preview_map["it_vid_big"]["new_name"] == "2025-08-12_航拍海岸日落.mp4"
    # Plain photo with empty suggested_filename synthesized date-prefixed stem
    assert preview_map["it_img_photo"]["new_name"] == "2025-11-02_IMG_2048.jpg"
    assert set(preview_map["it_vid_big"].keys()) == {
        "id",
        "original_name",
        "new_name",
        "source_path",
        "destination_path",
    }

    # 3) copy_new
    patches_cn, _ = apply_strategy_to_items(
        strategy,
        items,
        tax,
        dest_dir,
        output_lang="zh-CN",
        rename_enabled=False,
        archive_mode="copy_new",
        source_dir=str(src_dir),
    )
    assert all(p["planned_action"] == "copy" and str(dest_dir) in p["destination_path"] for _, p in patches_cn)

    # 4) tag_only -> never moves or renames even if rename_enabled=True is passed
    patches_to, previews_to = apply_strategy_to_items(
        strategy,
        items,
        tax,
        dest_dir,
        output_lang="zh-CN",
        rename_enabled=True,
        archive_mode="tag_only",
        source_dir=str(src_dir),
    )
    assert previews_to == []
    to_by_id = dict(patches_to)
    for it in items:
        assert to_by_id[it["id"]]["destination_path"] == it["current_path"]
        assert to_by_id[it["id"]]["planned_action"] == "tag_only"
        assert to_by_id[it["id"]]["rename_enabled"] is False


def _make_sample_jpg(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 480), (40, 120, 210))
    draw = ImageDraw.Draw(img)
    draw.rectangle([80, 60, 320, 240], fill=(240, 180, 40))
    draw.ellipse([300, 180, 560, 420], fill=(220, 70, 90))
    img.save(path, format="JPEG", quality=92)


def test_coordinator_disk_memory_in_disk_move_and_apply_strategy(tmp_path: Path) -> None:
    fake_drive = tmp_path / "fake_drive"
    dir_a = fake_drive / "folder_a"
    dir_b = fake_drive / "folder_b"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)

    photo_a = dir_a / "sunset_beach.jpg"
    _make_sample_jpg(photo_a)

    store = ConfigStore(tmp_path / "data")
    store.save_settings(
        AppSettings(
            analysis_profile="fast",
            asset_fast_rules=False,
            reuse_near_dup_classification=False,
            prefetch_workers=1,
            text_batch_size=1,
            disk_checkpoint_enabled=True,
        )
    )
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db)

    fake_vol_id = "vol_test_memory_001"

    def fake_identify(path: Path) -> dict[str, Any]:
        try:
            rel = path.resolve().relative_to(fake_drive.resolve()).as_posix()
        except ValueError:
            rel = path.name
        return {
            "volume_id": fake_vol_id,
            "volume_guid": "{TEST-GUID-001}",
            "serial_number": "AABBCCDD",
            "label": "外接测试盘",
            "fs_type": "NTFS",
            "total_bytes": 100 * 1024 * 1024 * 1024,
            "free_bytes": 50 * 1024 * 1024 * 1024,
            "mount_letter": str(fake_drive.resolve()),
            "is_online": True,
            "rel_path": rel,
        }

    def fake_split(path: Path, mount_letter: str) -> str:
        try:
            return path.resolve().relative_to(Path(mount_letter).resolve()).as_posix()
        except ValueError:
            return path.name

    vlm_calls: list[str] = []

    def fake_classify(self, unit, extracted, taxonomy, *, analysis_profile=None):
        vlm_calls.append(unit.original_name)
        return (
            ClassificationOutput(
                category_id="photos",
                subcategory_id="travel_landscapes",
                confidence=0.95,
                caption="海边日落晚霞航拍",
                ocr_text="SUNSET-2026",
                tags=["海边", "日落", "晚霞"],
                suggested_filename="2026-03-10_海边日落晚霞",
            ),
            "mock-qwen4",
            "vlm",
        )

    export_calls: list[str] = []

    def fake_export(db_arg, volume_id: str, *, fallback_dir: Path | None = None) -> dict[str, Any]:
        export_calls.append(volume_id)
        return {
            "ok": True,
            "checkpoint_dir": str(fake_drive / ".zhengli-disk"),
            "exported_items": 1,
            "synced_at": "2026-03-10T10:00:00+00:00",
            "error": "",
        }

    with (
        patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=fake_identify),
        patch("zhengli.storage.volumes.split_volume_relpath", side_effect=fake_split),
        patch("zhengli.storage.checkpoint.export_volume_checkpoint", side_effect=fake_export),
        patch.object(LocalAIClient, "health_check", return_value={"reachable": True}),
        patch.object(LocalAIClient, "classify", fake_classify),
    ):
        # Scan #1: photo_a classified by VLM, volume_id + rel_path recorded, checkpoint exported
        job1 = engine.start_scan_job(str(dir_a), in_place=True, sync=True, use_ai=True)
        assert job1["status"] == "completed"
        assert job1["volume_id"] == fake_vol_id
        assert len(vlm_calls) == 1
        assert export_calls == [fake_vol_id]

        item1 = db.get_file_item_by_source(str(photo_a.resolve()))
        assert item1 is not None
        assert item1["volume_id"] == fake_vol_id
        assert item1["rel_path"] == "folder_a/sunset_beach.jpg"
        assert item1["caption"] == "海边日落晚霞航拍"

        # Simulate manual in-disk move in Explorer to folder_b with a different filename!
        photo_b = dir_b / "moved_manually.jpg"
        shutil.move(str(photo_a), str(photo_b))

        # Scan #2 on folder_b: MUST reuse recognition/tags via (volume_id, size_bytes, partial_hash) with ZERO VLM calls!
        job2 = engine.start_scan_job(str(dir_b), in_place=True, sync=True, use_ai=True)
        assert job2["status"] == "completed"
        assert len(vlm_calls) == 1  # ZERO additional VLM calls!
        assert job2["cached_files"] == 1
        assert job2["metrics"]["stage_counts"]["disk_memory"] == 1

        item2 = db.get_file_item_by_source(str(photo_b.resolve()))
        assert item2 is not None
        assert item2["volume_id"] == fake_vol_id
        assert item2["rel_path"] == "folder_b/moved_manually.jpg"
        assert item2["caption"] == "海边日落晚霞航拍"
        assert item2["ocr_text"] == "SUNSET-2026"
        assert "日落" in item2["tags"]
        assert item2["classified_by"] == "vlm"

        # Apply strategy through coordinator -> updates DB item, persists volume active_strategy + defaults, exports checkpoint
        strat = build_heuristic_strategy([item2], output_lang="zh-CN")
        res = engine.apply_strategy(
            strat,
            [item2["id"]],
            job_id=job2["id"],
            volume_id=fake_vol_id,
            source_dir=str(dir_b),
            archive_mode="in_place",
            rename_enabled=True,
            preserve_mtime=True,
            preserve_ctime=True,
            save_to_volume=True,
        )
        assert res["updated"] == 1
        assert len(res["rename_previews"]) == 1
        # v0.10 default media_content_first_naming=True places content tag first and YYYYMMDD last.
        new_name = res["rename_previews"][0]["new_name"]
        assert re.match(r"^海边_.+_\d{8}\.jpg$", new_name), f"Unexpected content-first name: {new_name}"
        assert res["checkpoint_synced"]["ok"] is True

        saved_vol = db.get_volume(fake_vol_id)
        assert saved_vol is not None
        assert saved_vol["active_strategy"]["id"] == strat.id
        assert saved_vol["default_archive_mode"] == "in_place"
        assert saved_vol["default_rename_enabled"] is True
        assert saved_vol["preserve_ctime"] is True

        updated_job = db.get_job(job2["id"])
        assert updated_job is not None
        assert updated_job.get("strategy", {}).get("id") == strat.id or json.loads(
            updated_job.get("strategy_json", "{}")
        ).get("id") == strat.id


def test_coordinator_drive_letter_change_relpath_memory_hit(tmp_path: Path) -> None:
    """When drive letter changes (e.g. Z:\\ -> tmp_path), (volume_id, rel_path) matches in 0 ms."""
    fake_drive = tmp_path / "remounted_g"
    sub_dir = fake_drive / "Docs"
    sub_dir.mkdir(parents=True)
    doc_path = sub_dir / "annual_report.txt"
    doc_path.write_text("Annual financial summary 2026", encoding="utf-8")
    st = doc_path.stat()

    store = ConfigStore(tmp_path / "data")
    store.save_settings(AppSettings(prefetch_workers=1, text_batch_size=1, disk_checkpoint_enabled=False))
    db = Database(store.db_path)
    engine = ZhengliEngine(store, db)

    vol_id = "vol_remount_777"
    db.upsert_volume({"volume_id": vol_id, "label": "办公盘", "last_mount_letter": "Z:\\"})
    # Seed item as if previously scanned under old drive letter Z:\Docs\annual_report.txt
    db.upsert_file_item(
        {
            "source_path": "Z:\\Docs\\annual_report.txt",
            "current_path": "Z:\\Docs\\annual_report.txt",
            "original_name": "annual_report.txt",
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "volume_id": vol_id,
            "rel_path": "Docs/annual_report.txt",
            "category_id": "documents",
            "subcategory_id": "work_reports",
            "confidence": 0.94,
            "caption": "2026年度财务工作汇报",
            "tags": ["年度汇报", "财务"],
            "classified_by": "llm",
            "status": "needs_review",
        }
    )

    def fake_identify(path: Path) -> dict[str, Any]:
        return {
            "volume_id": vol_id,
            "label": "办公盘",
            "mount_letter": str(fake_drive.resolve()),
            "is_online": True,
            "rel_path": "Docs/annual_report.txt",
        }

    def fake_split(path: Path, mount_letter: str) -> str:
        return path.resolve().relative_to(Path(mount_letter).resolve()).as_posix()

    with (
        patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=fake_identify),
        patch("zhengli.storage.volumes.split_volume_relpath", side_effect=fake_split),
        patch.object(LocalAIClient, "health_check", return_value={"reachable": True}),
        patch.object(LocalAIClient, "classify", side_effect=AssertionError("Should reuse disk memory!")),
    ):
        job = engine.start_scan_job(str(sub_dir), in_place=True, sync=True, use_ai=True)

    assert job["status"] == "completed"
    assert job["cached_files"] == 1
    assert job["metrics"]["stage_counts"]["disk_memory"] == 1
    hit = db.get_file_item_by_source(str(doc_path.resolve()))
    assert hit is not None
    assert hit["caption"] == "2026年度财务工作汇报"
    assert hit["subcategory_id"] == "work_reports"
    assert "年度汇报" in hit["tags"]


def test_coordinator_real_checkpoint_roundtrip_and_readonly_resilience(tmp_path: Path) -> None:
    """Real `.zhengli-disk` export -> fresh DB auto-import -> memory strategy & 0-AI skip + read-only resilience."""
    fake_drive = tmp_path / "portable_ssd"
    work_dir = fake_drive / "Assets"
    work_dir.mkdir(parents=True)
    img_path = work_dir / "hero_banner.jpg"
    _make_sample_jpg(img_path)

    vol_id = "vol_portable_ssd_999"

    def fake_identify(path: Path) -> dict[str, Any]:
        try:
            rel = path.resolve().relative_to(fake_drive.resolve()).as_posix()
        except ValueError:
            rel = path.name
        return {
            "volume_id": vol_id,
            "volume_guid": "{PORTABLE-999}",
            "serial_number": "99887766",
            "label": "便携素材SSD",
            "fs_type": "exFAT",
            "total_bytes": 500 * 1024 * 1024 * 1024,
            "free_bytes": 200 * 1024 * 1024 * 1024,
            "mount_letter": str(fake_drive.resolve()),
            "is_online": True,
            "rel_path": rel,
        }

    def fake_split(path: Path, mount_letter: str) -> str:
        return path.resolve().relative_to(Path(mount_letter).resolve()).as_posix()

    # Machine A: scan + classify + apply strategy -> writes REAL `.zhengli-disk/`
    store_a = ConfigStore(tmp_path / "pc_a_data")
    store_a.save_settings(
        AppSettings(
            prefetch_workers=1,
            text_batch_size=1,
            asset_fast_rules=False,
            reuse_near_dup_classification=False,
            disk_checkpoint_enabled=True,
        )
    )
    db_a = Database(store_a.db_path)
    engine_a = ZhengliEngine(store_a, db_a)

    def fake_classify(self, unit, extracted, taxonomy, *, analysis_profile=None):
        return (
            ClassificationOutput(
                category_id="photos",
                subcategory_id="design_inspiration",
                confidence=0.93,
                caption="主视觉横幅海报图",
                tags=["海报", "主视觉"],
                suggested_filename="2026_主视觉横幅",
            ),
            "mock-qwen4",
            "vlm",
        )

    with (
        patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=fake_identify),
        patch("zhengli.storage.volumes.split_volume_relpath", side_effect=fake_split),
        patch.object(LocalAIClient, "health_check", return_value={"reachable": True}),
        patch.object(LocalAIClient, "classify", fake_classify),
    ):
        job_a = engine_a.start_scan_job(str(work_dir), in_place=True, sync=True, use_ai=True)
        assert job_a["status"] == "completed"

        item_a = db_a.get_file_item_by_source(str(img_path.resolve()))
        assert item_a is not None
        strat_a = build_heuristic_strategy([item_a], output_lang="zh-CN")
        strat_a.title = "便携盘记忆策略-A"
        apply_res = engine_a.apply_strategy(
            strat_a,
            [item_a["id"]],
            job_id=job_a["id"],
            volume_id=vol_id,
            source_dir=str(work_dir),
            archive_mode="in_place",
            rename_enabled=False,
            save_to_volume=True,
        )
        assert apply_res["updated"] == 1
        assert apply_res["checkpoint_synced"] and apply_res["checkpoint_synced"]["ok"] is True

    ckpt_dir = fake_drive / ".zhengli-disk"
    assert (ckpt_dir / "disk_manifest.json").is_file()
    assert (ckpt_dir / "catalog.jsonl.gz").is_file()

    # Machine B: brand-new empty DB -> scans same portable drive -> imports `.zhengli-disk`, skips AI, reuses strategy!
    store_b = ConfigStore(tmp_path / "pc_b_data")
    store_b.save_settings(
        AppSettings(
            prefetch_workers=1,
            text_batch_size=1,
            asset_fast_rules=False,
            reuse_near_dup_classification=False,
            disk_checkpoint_enabled=True,
        )
    )
    db_b = Database(store_b.db_path)
    engine_b = ZhengliEngine(store_b, db_b)

    with (
        patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=fake_identify),
        patch("zhengli.storage.volumes.split_volume_relpath", side_effect=fake_split),
        patch.object(LocalAIClient, "health_check", return_value={"reachable": True}),
        patch.object(LocalAIClient, "classify", side_effect=AssertionError("PC B must reuse .zhengli-disk memory!")),
    ):
        job_b = engine_b.start_scan_job(str(work_dir), in_place=True, sync=True, use_ai=True)

    assert job_b["status"] == "completed"
    assert job_b["cached_files"] == 1
    item_b = db_b.get_file_item_by_source(str(img_path.resolve()))
    assert item_b is not None
    assert item_b["caption"] == "主视觉横幅海报图"

    vol_b = db_b.get_volume(vol_id)
    assert vol_b is not None
    reused_strat = propose_strategy([item_b], store_b.load_settings(), default_taxonomy(), volume=vol_b, use_ai=False)
    assert reused_strat.source == "memory"
    assert reused_strat.title == "便携盘记忆策略-A"

    # Read-only checkpoint failure must never fail scan or apply_strategy
    with (
        patch("zhengli.storage.volumes.identify_volume_for_path", side_effect=fake_identify),
        patch("zhengli.storage.volumes.split_volume_relpath", side_effect=fake_split),
        patch("zhengli.storage.checkpoint.export_volume_checkpoint", side_effect=PermissionError("Read-only FS")),
    ):
        safe_job = engine_b.start_scan_job(str(work_dir), in_place=True, sync=True, use_ai=False)
        assert safe_job["status"] == "completed"
        safe_apply = engine_b.apply_strategy(
            reused_strat,
            [item_b["id"]],
            volume_id=vol_id,
            source_dir=str(work_dir),
            archive_mode="tag_only",
        )
        assert safe_apply["updated"] == 1
        assert safe_apply["checkpoint_synced"] is None

