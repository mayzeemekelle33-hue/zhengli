"""Comprehensive offline tests for Zhengli v0.9 lightweight multimodal semantic engine."""

from __future__ import annotations

import base64
import io
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from zhengli.ai import client as ai_client
from zhengli.ai.semantic_engine import (
    SemanticEngine,
    chunk_document_text,
)
from zhengli.ai.visual_tagger import GridVlmVisualTagger, SiglipOnnxVisualTagger, get_visual_tagger
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine.semantic_search import (
    find_semantic_similar_clusters,
    hybrid_search,
    search_by_image,
)
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.tools import ToolContext, ToolRegistry
from zhengli.main import create_app


def _unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(dim).astype(np.float32)
    return v / max(float(np.linalg.norm(v)), 1e-12)


def _similar_vec(base: np.ndarray, noise: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = base + noise * rng.standard_normal(base.shape).astype(np.float32)
    return (v / max(float(np.linalg.norm(v)), 1e-12)).astype(np.float32)


def _make_jpeg_bytes(color: tuple[int, int, int], size: tuple[int, int] = (128, 128)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class _FakeSemanticEngine:
    """Deterministic in-memory mock matching SemanticEngine interface for offline tests."""

    def __init__(self, *, siglip_ready: bool = True, bge_ready: bool = True) -> None:
        self.siglip_ready = siglip_ready
        self.bge_ready = bge_ready
        self.cat_vec = _unit_vec(768, 101)
        self.ocean_vec = _unit_vec(768, 202)
        self.lease_vec = _unit_vec(512, 303)
        self.recipe_vec = _unit_vec(512, 404)
        self.unloaded = False

    def is_model_ready(self, model_id: str) -> bool:
        if model_id == "siglip2":
            return self.siglip_ready
        if model_id == "bge_zh":
            return self.bge_ready
        return False

    def encode_images(self, sources: list[Any], *, batch_size: int = 16) -> np.ndarray:
        rows = []
        for idx, src in enumerate(sources):
            s = str(src).lower()
            if "ocean" in s or "sunset" in s:
                rows.append(_similar_vec(self.ocean_vec, 0.02, 10 + idx))
            elif "cat" in s:
                rows.append(_similar_vec(self.cat_vec, 0.02, 20 + idx))
            else:
                rows.append(_similar_vec(self.ocean_vec, 0.01, 30 + idx))
        return np.stack(rows, axis=0).astype(np.float32)

    def encode_visual_texts(self, texts: list[str], *, batch_size: int = 32) -> np.ndarray:
        rows = []
        for t in texts:
            if any(k in t for k in ("海", "ocean", "日落", "sunset")):
                rows.append(self.ocean_vec)
            elif any(k in t for k in ("猫", "cat")):
                rows.append(self.cat_vec)
            else:
                rows.append(_unit_vec(768, abs(hash(t)) % 10000))
        return np.stack(rows, axis=0).astype(np.float32)

    def encode_doc_texts(self, texts: list[str], *, is_query: bool = False, batch_size: int = 16) -> np.ndarray:
        rows = []
        for t in texts:
            if any(k in t for k in ("租赁", "合同", "押金", "lease")):
                rows.append(_similar_vec(self.lease_vec, 0.01, 51))
            elif any(k in t for k in ("红烧肉", "菜谱", "recipe")):
                rows.append(_similar_vec(self.recipe_vec, 0.01, 52))
            else:
                rows.append(_unit_vec(512, abs(hash(t)) % 10000))
        return np.stack(rows, axis=0).astype(np.float32)

    def zero_shot_classify_embeddings(
        self,
        image_vecs: np.ndarray,
        taxonomy: Any,
        *,
        lang: str = "zh-CN",
        top_tags: int = 4,
    ) -> list[dict[str, Any]]:
        out = []
        for _ in range(image_vecs.shape[0]):
            out.append(
                {
                    "category_id": "images",
                    "subcategory_id": "photos" if any(s.id == "photos" for c in taxonomy.categories for s in c.subcategories) else taxonomy.categories[0].subcategories[0].id,
                    "confidence": 0.78,
                    "tags": ["海边", "室外", "风景"],
                    "caption": "风景 · 海边、室外",
                    "sensitive": False,
                    "sensitive_reason": "",
                }
            )
        return out

    def get_status(self, db: Any = None) -> dict[str, Any]:
        return {
            "enabled": True,
            "device_policy": "auto",
            "available_providers": ["DmlExecutionProvider", "CPUExecutionProvider"],
            "planned_provider": "CPUExecutionProvider",
            "planned_providers": ["CPUExecutionProvider"],
            "loaded": {"vision": False, "text": False, "doc": False},
            "active_providers": {"vision": "", "text": "", "doc": ""},
            "free_vram_mb": 4096,
            "strata_running": False,
            "models_dir": "",
            "all_ready": self.siglip_ready and self.bge_ready,
            "any_ready": self.siglip_ready or self.bge_ready,
            "models": {},
            "index": db.get_semantic_index_stats() if db is not None else {},
        }

    def unload(self) -> bool:
        self.unloaded = True
        return True


def _wait_job_done(db: Database, job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        j = db.get_job(job_id)
        if j and j["status"] in ("completed", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


def test_sqlite_vec_upsert_knn_delete_and_numpy_fallback(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    assert db.vec_enabled is True

    ocean = _unit_vec(768, 1)
    cat = _unit_vec(768, 2)
    it1 = db.upsert_file_item({"source_path": str(tmp_path / "ocean.jpg"), "current_path": str(tmp_path / "ocean.jpg"), "original_name": "ocean.jpg", "media_kind": "photo"})
    it2 = db.upsert_file_item({"source_path": str(tmp_path / "cat.jpg"), "current_path": str(tmp_path / "cat.jpg"), "original_name": "cat.jpg", "media_kind": "photo"})

    assert db.upsert_visual_vectors([
        {"item_id": it1["id"], "volume_id": "v1", "media_kind": "photo", "embedding": ocean.tobytes(), "content_sig": "1:1", "model_id": "siglip2"},
        {"item_id": it2["id"], "volume_id": "v1", "media_kind": "photo", "embedding": cat.tobytes(), "content_sig": "1:2", "model_id": "siglip2"},
    ]) == 2
    assert db.get_semantic_meta_map("visual")[it1["id"]] == "1:1"

    hits = db.search_visual_knn(_similar_vec(ocean, 0.05, 9).tobytes(), limit=2)
    assert hits[0]["item_id"] == it1["id"]
    assert hits[0]["score"] > hits[1]["score"]

    # Verify numpy cosine fallback works identically when vec_enabled=False.
    db.vec_enabled = False
    hits_fb = db.search_visual_knn(_similar_vec(cat, 0.05, 10).tobytes(), limit=2)
    assert hits_fb[0]["item_id"] == it2["id"]
    db.vec_enabled = True

    # Document chunks upsert + KNN + cascade delete
    d1 = _unit_vec(512, 11)
    d2 = _unit_vec(512, 12)
    doc = db.upsert_file_item({"source_path": str(tmp_path / "lease.txt"), "current_path": str(tmp_path / "lease.txt"), "original_name": "lease.txt", "media_kind": "document"})
    assert db.upsert_doc_chunk_vectors(
        doc["id"],
        "v1",
        [(0, "押金两万元租期两年", d1.tobytes()), (1, "红烧肉做法", d2.tobytes())],
        content_sig="9:9",
    ) == 2
    dhits = db.search_doc_knn(_similar_vec(d1, 0.02, 15).tobytes(), limit=2)
    assert dhits[0]["item_id"] == doc["id"]
    assert dhits[0]["chunk_idx"] == 0
    assert "押金" in dhits[0]["chunk_text"]

    stats = db.get_semantic_index_stats()
    assert stats["visual_vectors"] == 2
    assert stats["doc_chunks"] == 2
    assert stats["indexed_docs"] == 1

    db.delete_item_vectors(it1["id"])
    assert db.get_visual_vector(it1["id"]) is None
    assert db.get_semantic_index_stats()["visual_vectors"] == 1


def test_smart_vram_yield_and_strata_prelaunch_unload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cs = ConfigStore(tmp_path / "data")
    eng = SemanticEngine(cs)
    monkeypatch.setattr(eng, "_available_providers", lambda: ["DmlExecutionProvider", "CPUExecutionProvider"])

    # Case 1: Strata idle + plenty of free VRAM -> DirectML GPU
    monkeypatch.setattr(eng, "_refresh_runtime_probe", lambda cfg, force=False: (4096, False))
    provs, ep = eng._select_providers(cs.load_settings())
    assert ep == "DmlExecutionProvider"
    assert provs[0] == "DmlExecutionProvider"

    # Case 2: Strata running -> auto yield to CPU
    monkeypatch.setattr(eng, "_refresh_runtime_probe", lambda cfg, force=False: (4096, True))
    _provs, ep = eng._select_providers(cs.load_settings())
    assert ep == "CPUExecutionProvider"

    # Case 3: Low free VRAM -> auto yield to CPU
    monkeypatch.setattr(eng, "_refresh_runtime_probe", lambda cfg, force=False: (800, False))
    _provs, ep = eng._select_providers(cs.load_settings())
    assert ep == "CPUExecutionProvider"

    # Case 4: Text-only quantized model always stays on CPU
    _provs, ep = eng._select_providers(cs.load_settings(), for_text_only=True)
    assert ep == "CPUExecutionProvider"

    # Case 5: start_local_strata calls unload_all_semantic_engines() before spawning Strata
    unloaded_flag = {"called": False}

    def _fake_unload() -> int:
        unloaded_flag["called"] = True
        return 1

    monkeypatch.setattr("zhengli.ai.semantic_engine.unload_all_semantic_engines", _fake_unload)
    monkeypatch.setattr(ai_client, "find_strata_executable", lambda: None)
    monkeypatch.setattr(ai_client.LocalAIClient, "health_check", lambda self, timeout_sec=1.5: {"reachable": False})
    res = ai_client.start_local_strata(AppSettings(ai_provider="strata"))
    assert unloaded_flag["called"] is True
    assert res["ok"] is False


def test_visual_tagger_factory_and_chunking(tmp_path: Path) -> None:
    cs = ConfigStore(tmp_path / "data")
    cfg = cs.load_settings()
    fake_client = ai_client.LocalAIClient(cfg)

    # Falls back cleanly to GridVlmVisualTagger when SigLIP2 is absent.
    t_fb = get_visual_tagger(cfg, fake_client, data_dir=cs.data_dir, semantic_engine=_FakeSemanticEngine(siglip_ready=False))
    assert isinstance(t_fb, GridVlmVisualTagger)

    # Uses SiglipOnnxVisualTagger when SigLIP2 is ready.
    t_onnx = get_visual_tagger(cfg, fake_client, data_dir=cs.data_dir, semantic_engine=_FakeSemanticEngine(siglip_ready=True))
    assert isinstance(t_onnx, SiglipOnnxVisualTagger)
    assert t_onnx.supports_semantic_search is True

    chunks = chunk_document_text("这是一段很长的中文合同条款。" * 80, max_chars=200, overlap=40, max_chunks=5)
    assert 2 <= len(chunks) <= 5
    assert all(len(c) >= 20 for c in chunks)


def test_hybrid_search_degraded_fallback_and_burst_clustering(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    fake = _FakeSemanticEngine()

    img_ocean = db.upsert_file_item({
        "source_path": str(tmp_path / "ocean_sunset.jpg"),
        "current_path": str(tmp_path / "ocean_sunset.jpg"),
        "original_name": "ocean_sunset.jpg",
        "media_kind": "photo",
        "width": 1920,
        "height": 1080,
        "size_bytes": 500_000,
        "sha256": "sha_ocean_1",
    })
    img_ocean_burst = db.upsert_file_item({
        "source_path": str(tmp_path / "ocean_sunset_copy.jpg"),
        "current_path": str(tmp_path / "ocean_sunset_copy.jpg"),
        "original_name": "ocean_sunset_copy.jpg",
        "media_kind": "photo",
        "width": 1280,
        "height": 720,
        "size_bytes": 300_000,
        "sha256": "sha_ocean_2",
    })
    img_exact_a = db.upsert_file_item({
        "source_path": str(tmp_path / "cat_a.jpg"),
        "current_path": str(tmp_path / "cat_a.jpg"),
        "original_name": "cat_a.jpg",
        "media_kind": "photo",
        "size_bytes": 200_000,
        "sha256": "sha_cat_same",
    })
    img_exact_b = db.upsert_file_item({
        "source_path": str(tmp_path / "cat_b.jpg"),
        "current_path": str(tmp_path / "cat_b.jpg"),
        "original_name": "cat_b.jpg",
        "media_kind": "photo",
        "size_bytes": 200_000,
        "sha256": "sha_cat_same",
    })
    doc_lease = db.upsert_file_item({
        "source_path": str(tmp_path / "agreement.txt"),
        "current_path": str(tmp_path / "agreement.txt"),
        "original_name": "agreement.txt",
        "media_kind": "document",
        "doc_snippet": "办公室租赁与押金说明",
    })

    db.upsert_visual_vectors([
        {"item_id": img_ocean["id"], "volume_id": "", "media_kind": "photo", "embedding": fake.ocean_vec.tobytes(), "content_sig": "1"},
        {"item_id": img_ocean_burst["id"], "volume_id": "", "media_kind": "photo", "embedding": _similar_vec(fake.ocean_vec, 0.01, 7).tobytes(), "content_sig": "2"},
        {"item_id": img_exact_a["id"], "volume_id": "", "media_kind": "photo", "embedding": fake.cat_vec.tobytes(), "content_sig": "3"},
        {"item_id": img_exact_b["id"], "volume_id": "", "media_kind": "photo", "embedding": fake.cat_vec.tobytes(), "content_sig": "4"},
    ])
    db.upsert_doc_chunk_vectors(
        doc_lease["id"],
        "",
        [(0, "甲方乙方办公室租赁合同，押金两万元。", fake.lease_vec.tobytes())],
        content_sig="d1",
    )

    # Hybrid visual query finds ocean sunset photos
    res_vis = hybrid_search(db, fake, "蓝色海边日落", mode="visual", limit=5)
    assert res_vis["degraded_to_keyword"] is False
    assert res_vis["hits"][0]["id"] in (img_ocean["id"], img_ocean_burst["id"])
    assert "visual" in res_vis["hits"][0]["match_reasons"]

    # Hybrid document query returns matched snippet
    res_doc = hybrid_search(db, fake, "房屋租赁押金条款", mode="document", limit=5)
    assert res_doc["hits"][0]["id"] == doc_lease["id"]
    assert "document" in res_doc["hits"][0]["match_reasons"]
    assert "押金" in res_doc["hits"][0]["matched_snippet"]

    # Degraded fallback to keyword/FTS5 when ONNX models absent
    res_deg = hybrid_search(db, _FakeSemanticEngine(siglip_ready=False, bge_ready=False), "ocean_sunset", mode="hybrid")
    assert res_deg["degraded_to_keyword"] is True
    assert len(res_deg["hits"]) >= 1

    # Find similar excludes self
    sim_res = search_by_image(db, fake, item_id=img_ocean["id"], limit=5)
    assert sim_res["hits"][0]["id"] == img_ocean_burst["id"]
    assert all(h["id"] != img_ocean["id"] for h in sim_res["hits"])

    # Semantic burst clustering groups distinct-hash ocean shots, skips exact-sha256 cat dupes, picks higher-res clean copy!
    cl_res = find_semantic_similar_clusters(db, threshold=0.88)
    assert cl_res["total_clusters"] == 1
    cl = cl_res["clusters"][0]
    assert cl["keep_id"] == img_ocean["id"]
    assert cl["reclaimable_bytes"] == 300_000


def test_pass3s_api_and_harness_semantic_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZHENGLI_QUARANTINE_DIR", str(tmp_path / "quarantine"))
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    fake = _FakeSemanticEngine()
    app.state.engine.semantic_engine = fake
    client = TestClient(app)

    src = tmp_path / "media"
    src.mkdir(parents=True)
    ocean_file = src / "ocean_view.jpg"
    ocean_file.write_bytes(_make_jpeg_bytes((20, 90, 190)))
    secret_doc = src / "secret_lease.txt"
    secret_doc.write_text("甲方与乙方签订办公室租赁合同，押金两万元，保密协议。", encoding="utf-8")

    # 1. Start full-disk scan with Pass 3S enabled -> populates vectors & zero-shot tags
    r_scan = client.post("/api/disk/scan", json={"source_dir": str(src), "run_pass3a_tags": True, "run_pass3s_semantic": True})
    assert r_scan.status_code == 200
    job = _wait_job_done(app.state.db, r_scan.json()["id"])
    assert job["status"] == "completed"
    pm = job["pass_metrics"]
    assert pm["pass3s_visual_indexed"] == 1
    assert pm["pass3s_doc_indexed"] == 1
    assert pm["pass3s_zero_shot_tagged"] == 1

    # 2. Verify /api/semantic/* endpoints
    st = client.get("/api/semantic/status").json()
    assert st["index"]["visual_vectors"] == 1
    assert st["index"]["doc_chunks"] >= 1

    s_vis = client.get("/api/semantic/search", params={"q": "蓝色海边日落", "mode": "hybrid"}).json()
    assert s_vis["hits"][0]["original_name"] == "ocean_view.jpg"

    s_doc = client.get("/api/semantic/search", params={"q": "租赁合同押金条款", "mode": "document"}).json()
    assert s_doc["hits"][0]["original_name"] == "secret_lease.txt"

    img_b64 = base64.b64encode(_make_jpeg_bytes((15, 85, 185))).decode("ascii")
    s_img = client.post("/api/semantic/search-by-image", json={"image_b64": f"data:image/jpeg;base64,{img_b64}"}).json()
    assert s_img["hits"][0]["original_name"] == "ocean_view.jpg"

    r_bad_img = client.post("/api/semantic/search-by-image", json={})
    assert r_bad_img.status_code == 400

    cl = client.get("/api/semantic/similar-clusters", params={"threshold": 0.88}).json()
    assert "clusters" in cl

    r_idx = client.post("/api/semantic/index", json={"dir_path": str(src), "rebuild": True})
    assert r_idx.status_code == 200
    idx_job = _wait_job_done(app.state.db, r_idx.json()["id"])
    assert idx_job["status"] == "completed"

    # 3. Verify graceful Pass 3S skip when models are not installed
    app.state.engine.semantic_engine = _FakeSemanticEngine(siglip_ready=False, bge_ready=False)
    r_scan2 = client.post("/api/disk/scan", json={"source_dir": str(src), "run_pass3a_tags": True, "run_pass3s_semantic": True})
    job2 = _wait_job_done(app.state.db, r_scan2.json()["id"])
    assert job2["status"] == "completed"
    assert job2["pass_metrics"]["pass3s_skipped"] == "models_not_installed"

    # 4. Verify Harness semantic_search_files tool respects ScopeGuard (unmasked by default, masked on opt-in)
    app.state.engine.semantic_engine = fake
    all_items, _ = app.state.db.query_file_items(q="secret_lease.txt")
    app.state.db.update_file_item(all_items[0]["id"], sensitive=True)

    session = {"id": "sess_1", "scope": {"attached_paths": [str(src)]}, "unlocked_sensitive": []}
    app.state.config_store.save_settings(AppSettings(harness_mask_sensitive=True))
    scope = ScopeGuard(app.state.db, app.state.config_store, session)
    ctx = ToolContext(
        db=app.state.db,
        config_store=app.state.config_store,
        engine=app.state.engine,
        client=ai_client.LocalAIClient(app.state.config_store.load_settings()),
        session=session,
        scope=scope,
    )
    reg = ToolRegistry()
    out_ok = reg.execute("semantic_search_files", {"query": "租赁合同押金条款", "mode": "document"}, ctx)
    assert out_ok["ok"] is True
    assert out_ok["hits"][0]["masked"] is True
    assert "脱敏" in out_ok["hits"][0]["matched_snippet"]

    out_blk = reg.execute("semantic_search_files", {"query": "test", "path_prefix": r"C:\Windows\System32"}, ctx)
    assert out_blk["ok"] is False
