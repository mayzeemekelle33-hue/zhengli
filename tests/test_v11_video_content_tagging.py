"""Comprehensive offline tests for Zhengli v0.11 multi-frame video content tagging."""

from __future__ import annotations

import asyncio
import io
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from zhengli.ai.strategy import apply_strategy_to_items, build_preset_strategy
from zhengli.ai.tag_normalizer import is_generic_camera_stem, normalize_tags
from zhengli.ai.visual_tagger import (
    GridVlmVisualTagger,
    SiglipOnnxVisualTagger,
    VideoStoryboardVlmTagger,
)
from zhengli.extractors.pipeline import extract_video_content_bundle, render_preview_jpeg
from zhengli.main import create_app
from zhengli.taxonomy import default_taxonomy

HAS_FFMPEG = bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))


def _make_sample_mp4(path: Path, *, duration_sec: float = 3.0, size: str = "640x360", color: str = "0x1E64A0") -> None:
    """Create a real non-blank multi-color test MP4 clip via ffmpeg lavfi."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Use testsrc2 + drawbox tint so frames are sharp and non-uniform (not blank).
    cmd = [
        shutil.which("ffmpeg") or "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={size}:rate=24:duration={duration_sec}",
        "-vf",
        f"drawbox=x=0:y=0:w=iw:h=ih/3:color={color}@0.65:t=fill",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"ffmpeg failed: {res.stderr}"


class _FakeVideoSemanticEngine:
    """Deterministic SigLIP2-compatible stub for multi-frame video classification tests."""

    def __init__(self, *, tags: list[str] | None = None, caption: str = "", suggested: str = "") -> None:
        self.calls: list[int] = []
        self._tags = tags or ["航拍", "海边", "日落", "横屏", "短视频"]
        self._caption = caption or "航拍 · 海边、日落"
        self._suggested = suggested or "航拍_海边日落_20260809"

    def is_model_ready(self, model_id: str) -> bool:
        return model_id == "siglip2"

    def get_status(self, db: Any = None) -> dict[str, Any]:
        return {
            "enabled": True,
            "all_ready": False,
            "any_ready": True,
            "active_providers": {"vision": "CPUExecutionProvider", "text": "CPUExecutionProvider", "doc": ""},
            "models": {},
            "index": db.get_semantic_index_stats() if db is not None else {},
        }

    def encode_images(self, sources: list[Any], *, batch_size: int = 16) -> np.ndarray:
        out = np.zeros((len(sources), 768), dtype=np.float32)
        out[:, 0] = 1.0
        return out

    def zero_shot_classify_embeddings(self, vecs: np.ndarray, taxonomy: Any, *, lang: str = "zh-CN") -> list[dict[str, Any]]:
        return [
            {
                "category_id": "photos",
                "subcategory_id": "misc",
                "confidence": 0.82,
                "tags": ["海边", "日落"],
                "caption": "海边 · 日落",
                "sensitive": False,
                "sensitive_reason": "",
            }
            for _ in range(vecs.shape[0])
        ]

    def classify_video_frames(
        self,
        frames: list[Image.Image],
        taxonomy: Any,
        *,
        lang: str = "zh-CN",
        spec_tags: list[str] | None = None,
        captured_at: str | None = None,
        mtime_ns: int = 0,
        original_name: str = "",
    ) -> dict[str, Any]:
        self.calls.append(len(frames))
        vec = np.zeros(768, dtype=np.float32)
        vec[0] = 0.8
        vec[1] = 0.6
        return {
            "embedding": vec,
            "category_id": "videos",
            "subcategory_id": "personal_clips",
            "confidence": 0.88,
            "raw_cosine": 0.14,
            "content_tags": list(self._tags[:3]),
            "tags": [*self._tags[:3], *(spec_tags or [])[:2]][:5],
            "caption": self._caption,
            "suggested_filename": self._suggested,
            "sensitive": False,
            "sensitive_reason": "",
        }


class _FakeStoryboardClient:
    """Stub LocalAIClient supporting health_check and classify_video_storyboard."""

    def __init__(self, *, reachable: bool = True) -> None:
        self.reachable = reachable
        self.storyboard_calls: list[dict[str, Any]] = []
        self.grid_calls: int = 0

    def health_check(self, timeout_sec: float = 3.0) -> dict[str, Any]:
        return {"reachable": self.reachable, "active_model": "fake-qwen4-35b"}

    def close(self) -> None:
        return None

    async def classify_video_storyboard(
        self,
        storyboard_b64: str,
        item_meta: dict[str, Any],
        *,
        taxonomy: Any,
        lang: str = "zh-CN",
    ) -> dict[str, Any]:
        self.storyboard_calls.append({"b64_len": len(storyboard_b64), "meta": dict(item_meta)})
        return {
            "category_id": "videos",
            "subcategory_id": "b_roll_footage",
            "caption": "航拍海岸日落延时空镜",
            "tags": ["航拍", "海边", "日落", "延时", "mp4"],
            "suggested_filename": "航拍_海岸日落延时_20260809",
            "confidence": 0.93,
            "sensitive": False,
            "sensitive_reason": "",
        }

    async def classify_visual_grid(
        self,
        grid_b64: str,
        slots: list[dict[str, Any]],
        *,
        taxonomy: Any,
        lang: str = "zh-CN",
    ) -> list[dict[str, Any]]:
        self.grid_calls += 1
        return []


def _wait_job_terminal(client: TestClient, job_id: str, timeout_sec: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/jobs/{job_id}")
        assert r.status_code == 200
        last = r.json()
        if last.get("status") in ("completed", "failed", "cancelled"):
            return last
        time.sleep(0.1)
    raise AssertionError(f"Job {job_id} did not finish in time; last={last}")


def test_tag_normalizer_video_families_and_camera_stems() -> None:
    assert normalize_tags(["屏幕录制", "screencast", "录屏"]) == ["录屏"]
    assert normalize_tags(["实况", "gameplay", "游戏画面"]) == ["游戏"]
    assert normalize_tags(["人物专访", "访谈", "会议", "多人会议"]) == ["访谈", "会议"]
    assert normalize_tags(["主题演讲", "演讲", "延时摄影", "开箱"]) == ["演讲", "延时", "开箱"]

    for stem in (
        "DJI_0188",
        "VID_20260809_143022",
        "IMG_0042",
        "DSC_1234",
        "DSCF0099",
        "C0012",
        "GX010123",
        "RPReplay_Final1700000000",
        "ScreenRecording_01-12-2026",
        "20260809_143022",
    ):
        assert is_generic_camera_stem(stem), f"Expected generic camera stem: {stem}"

    for meaningful in ("产品发布会开场", "Q4复盘会议", "三亚海边航拍"):
        assert not is_generic_camera_stem(meaningful), f"Unexpected generic match: {meaningful}"


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for real MP4 test")
def test_render_preview_jpeg_and_video_bundle_real_mp4(tmp_path: Path) -> None:
    vid = tmp_path / "DJI_0188.MP4"
    _make_sample_mp4(vid, duration_sec=3.5, size="640x360", color="0xFF7A18")

    # 1. render_preview_jpeg now renders real video frames instead of returning None.
    jpeg = render_preview_jpeg(vid, "video", ".mp4", max_dim=480)
    assert jpeg is not None and len(jpeg) > 1000
    with Image.open(io.BytesIO(jpeg)) as im:
        assert im.format == "JPEG"
        assert im.width >= 100 and im.height >= 60

    # 2. extract_video_content_bundle extracts un-annotated multi-frame tiles, metadata, thumb & storyboard.
    thumbs_dir = tmp_path / "thumbs"
    bundle = extract_video_content_bundle(
        vid,
        thumbs_dir=thumbs_dir,
        cache_key="vid-bundle-test",
        max_frames=4,
        thumb_dim=384,
        build_storyboard=True,
        storyboard_dim=960,
    )
    assert bundle["ok"] is True
    assert len(bundle["frames"]) >= 2
    assert bundle["rep_image"] is not None
    assert bundle["thumb_relpath"] and (thumbs_dir / bundle["thumb_relpath"]).is_file()
    assert bundle["storyboard_b64"] and len(bundle["storyboard_b64"]) > 500
    assert bundle["width"] == 640 and bundle["height"] == 360
    assert (bundle["duration_sec"] or 0) >= 3.0
    assert "横屏" in bundle["spec_tags"]
    assert "短视频" in bundle["spec_tags"]
    assert "静音素材" in bundle["spec_tags"]


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for real MP4 test")
def test_multiframe_siglip_video_tagger_and_content_first_rename(tmp_path: Path) -> None:
    vid = tmp_path / "DJI_0188.MP4"
    _make_sample_mp4(vid, duration_sec=3.0, size="640x360", color="0x1188CC")

    tax = default_taxonomy()
    fake_engine = _FakeVideoSemanticEngine(
        tags=["航拍", "海边", "日落"],
        caption="航拍 · 海边、日落",
        suggested="",
    )
    tagger = SiglipOnnxVisualTagger(fake_engine, data_dir=tmp_path / "data")
    item = {
        "id": "vid-1",
        "original_name": "DJI_0188.MP4",
        "source_path": str(vid),
        "current_path": str(vid),
        "ext": ".mp4",
        "media_kind": "video",
        "size_bytes": vid.stat().st_size,
        "mtime_ns": vid.stat().st_mtime_ns,
    }
    results, embs = asyncio.run(tagger.tag_batch_with_embeddings([item], taxonomy=tax, lang="zh-CN"))
    assert len(results) == 1
    res = results[0]
    assert res.provider == "siglip_onnx"
    assert fake_engine.calls and fake_engine.calls[0] >= 2
    assert res.tags[:3] == ["航拍", "海边", "日落"]
    assert res.thumb_relpath and (tmp_path / "data" / "thumbnails" / res.thumb_relpath).is_file()
    assert res.width == 640 and res.height == 360
    assert res.duration_sec is not None and res.duration_sec >= 2.5
    assert "vid-1" in embs and len(embs["vid-1"]) == 768 * 4

    # Verify video_studio strategy uses canonical theme folder (when scatter threshold disabled) and content-first rename without DJI_0188.
    strat = build_preset_strategy(
        "video_studio", [], tax, lang="zh-CN", max_depth=2, merge_scatter_threshold=1
    )
    item_enriched = {
        **item,
        "category_id": res.category_id,
        "subcategory_id": res.subcategory_id,
        "tags": res.tags,
        "caption": res.caption,
        "suggested_filename": "",  # Force fallback builder to strip DJI_0188 using tags/caption!
        "width": res.width,
        "height": res.height,
        "duration_sec": res.duration_sec,
        "metadata": res.metadata_patch,
    }
    patches, rename_previews = apply_strategy_to_items(
        strat,
        [item_enriched],
        tax,
        tmp_path / "dest",
        output_lang="zh-CN",
        rename_enabled=True,
        archive_mode="move_new",
    )
    assert len(patches) == 1
    dst = Path(patches[0][1]["destination_path"])
    assert "风景与航拍" in str(dst.parent)
    assert dst.name.startswith("航拍_")
    assert "DJI_0188" not in dst.name
    assert dst.suffix.lower() == ".mp4"
    assert rename_previews and rename_previews[0]["new_name"] == dst.name


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for real MP4 test")
def test_video_storyboard_vlm_tagger_and_api_tag_videos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vid = tmp_path / "VID_20260809_143022.mp4"
    _make_sample_mp4(vid, duration_sec=3.0, size="640x360", color="0xDD5533")

    tax = default_taxonomy()
    fake_client = _FakeStoryboardClient(reachable=True)

    # 1. Direct VideoStoryboardVlmTagger & GridVlmVisualTagger routing
    sb_tagger = VideoStoryboardVlmTagger(fake_client, data_dir=tmp_path / "sb_data")
    item = {
        "id": "v-sb-1",
        "original_name": vid.name,
        "source_path": str(vid),
        "current_path": str(vid),
        "ext": ".mp4",
        "media_kind": "video",
        "size_bytes": vid.stat().st_size,
        "mtime_ns": vid.stat().st_mtime_ns,
    }
    res_list = asyncio.run(sb_tagger.tag_batch([item], taxonomy=tax, lang="zh-CN"))
    assert len(res_list) == 1
    vres = res_list[0]
    assert vres.provider == "video_storyboard_vlm"
    assert fake_client.storyboard_calls and fake_client.storyboard_calls[0]["b64_len"] > 500
    assert "mp4" not in vres.tags
    assert vres.tags[:4] == ["航拍", "海边", "日落", "延时"]
    assert vres.suggested_filename == "航拍_海岸日落延时_20260809"

    grid_tagger = GridVlmVisualTagger(fake_client, data_dir=tmp_path / "grid_data")
    grid_res = asyncio.run(grid_tagger.tag_batch([item], taxonomy=tax, lang="zh-CN"))
    assert len(grid_res) == 1 and grid_res[0].provider == "video_storyboard_vlm"
    assert fake_client.grid_calls == 0

    # 2. REST API POST /api/disk/tag-videos (fast_onnx) with fake SemanticEngine
    monkeypatch.setenv("ZHENGLI_QUARANTINE_DIR", str(tmp_path / "quarantine"))
    app = create_app(data_dir=tmp_path / "api_data", auto_start_watcher=False)
    app.state.engine.semantic_engine = _FakeVideoSemanticEngine(
        tags=["海边", "日落", "航拍"],
        caption="海边 · 日落、航拍",
        suggested="海边_日落航拍_20260809",
    )
    client = TestClient(app)

    src_dir = tmp_path / "videos_src"
    src_vid = src_dir / "C0012.MP4"
    _make_sample_mp4(src_vid, duration_sec=3.0, size="640x360", color="0x2277AA")

    r_scan = client.post("/api/disk/scan", json={"source_dir": str(src_dir), "run_pass3a_tags": True, "run_pass3s_semantic": False})
    assert r_scan.status_code == 200
    _wait_job_terminal(client, r_scan.json()["id"])

    r_vid = client.post(
        "/api/disk/tag-videos",
        json={"dir_path": str(src_dir), "mode": "fast_onnx", "force": True},
    )
    assert r_vid.status_code == 200
    job = r_vid.json()
    assert job["job_mode"] == "video_tag"
    assert job["phase"] == "pass3v_video"
    done = _wait_job_terminal(client, job["id"])
    assert done["status"] == "completed"
    assert done["classified_files"] >= 1

    items = client.get("/api/items").json()["items"]
    vid_row = next(it for it in items if it["original_name"] == "C0012.MP4")
    assert vid_row["classified_by"] == "siglip_onnx"
    assert vid_row["tags"][:3] == ["海边", "日落", "航拍"]
    assert vid_row["caption"] == "海边 · 日落、航拍"
    assert vid_row["suggested_filename"] == "海边_日落航拍_20260809"
    assert vid_row["thumb_relpath"]
    assert vid_row["width"] == 640 and vid_row["height"] == 360
    assert (vid_row["duration_sec"] or 0) >= 2.5

    # On-demand preview endpoint works for tagged video too!
    r_prev = client.get(f"/api/items/{vid_row['id']}/preview")
    assert r_prev.status_code == 200
    assert r_prev.headers.get("content-type", "").startswith("image/jpeg")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe required for real MP4 test")
def test_full_disk_pass3s_indexes_real_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZHENGLI_QUARANTINE_DIR", str(tmp_path / "quarantine"))
    app = create_app(data_dir=tmp_path / "p3s_data", auto_start_watcher=False)
    app.state.engine.semantic_engine = _FakeVideoSemanticEngine(
        tags=["航拍", "山脉", "风景"],
        caption="航拍 · 山脉、风景",
        suggested="航拍_山脉风景_20260809",
    )
    client = TestClient(app)

    src_dir = tmp_path / "p3s_src"
    vid = src_dir / "DJI_0999.MP4"
    _make_sample_mp4(vid, duration_sec=3.0, size="640x360", color="0x33AA55")

    r_scan = client.post(
        "/api/disk/scan",
        json={"source_dir": str(src_dir), "run_pass3a_tags": True, "run_pass3s_semantic": True},
    )
    assert r_scan.status_code == 200
    done = _wait_job_terminal(client, r_scan.json()["id"])
    assert done["status"] == "completed", f"Pass 3S job failed: {done.get('error_message')}"

    items = client.get("/api/items").json()["items"]
    row = next(it for it in items if it["original_name"] == "DJI_0999.MP4")
    assert row["classified_by"] == "siglip_onnx"
    assert row["caption"] == "航拍 · 山脉、风景"
    assert row["suggested_filename"] == "航拍_山脉风景_20260809"
    assert row["thumb_relpath"]
    assert row["width"] == 640 and row["height"] == 360
    assert (row["duration_sec"] or 0) >= 2.5
    stats = app.state.db.get_semantic_index_stats()
    assert stats["visual_vectors"] >= 1
