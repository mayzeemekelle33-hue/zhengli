"""Multimodal semantic engine, model manager, hybrid RRF search, and burst clustering REST API (`/api/semantic`)."""

from __future__ import annotations

import base64
import binascii
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from zhengli.ai.semantic_engine import get_shared_semantic_engine
from zhengli.ai.semantic_models import get_shared_model_downloader
from zhengli.engine.semantic_search import (
    find_semantic_similar_clusters,
    hybrid_search,
    search_by_image,
)


class SemanticDownloadRequest(BaseModel):
    model_ids: list[str] = Field(default_factory=lambda: ["siglip2", "bge_zh"])
    mirror_url: str = ""


class SemanticIndexRequest(BaseModel):
    dir_path: str = ""
    volume_id: str = ""
    item_ids: list[str] = Field(default_factory=list)
    rebuild: bool = False


class SemanticImageSearchRequest(BaseModel):
    item_id: str = ""
    image_b64: str = ""
    volume_id: str = ""
    path_prefix: str = ""
    limit: int = Field(default=40, ge=1, le=200)


def _norm_path(path: str) -> str:
    raw = (path or "").strip()
    if not raw:
        return ""
    norm = os.path.realpath(os.path.abspath(raw))
    if len(norm) >= 3 and norm[1] == ":" and norm[2:].strip("\\/") == "":
        return f"{norm[0].upper()}:\\"
    if norm == "/":
        return "/"
    return norm.rstrip("\\/")


def _ctx(request: Request) -> tuple[Any, Any, Any]:
    s = request.app.state
    return s.config_store, s.db, s.engine


def _get_sem_and_dl(cfg_store: Any, engine: Any) -> tuple[Any, Any]:
    sem = getattr(engine, "semantic_engine", None) or get_shared_semantic_engine(cfg_store)
    dl = getattr(engine, "model_downloader", None) or get_shared_model_downloader()
    return sem, dl


def build_semantic_router() -> APIRouter:
    router = APIRouter(prefix="/api/semantic", tags=["semantic"])

    @router.get("/status")
    def semantic_status(request: Request) -> dict[str, Any]:
        cfg_store, db, engine = _ctx(request)
        sem, dl = _get_sem_and_dl(cfg_store, engine)
        st = sem.get_status(db=db)
        st["download"] = dl.status()
        return st

    @router.post("/models/download")
    def start_model_download(request: Request, body: SemanticDownloadRequest) -> dict[str, Any]:
        cfg_store, _db, engine = _ctx(request)
        _sem, dl = _get_sem_and_dl(cfg_store, engine)
        cfg = cfg_store.load_settings()
        models_dir = cfg_store.resolve_semantic_models_dir(cfg)
        mirror = (body.mirror_url or cfg.semantic_mirror_url or "https://hf-mirror.com").strip()
        try:
            return dl.start(body.model_ids, models_dir, mirror_url=mirror)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/models/download-status")
    def get_download_status(request: Request) -> dict[str, Any]:
        cfg_store, _db, engine = _ctx(request)
        _sem, dl = _get_sem_and_dl(cfg_store, engine)
        return dl.status()

    @router.post("/models/cancel-download")
    def cancel_model_download(request: Request) -> dict[str, Any]:
        cfg_store, _db, engine = _ctx(request)
        _sem, dl = _get_sem_and_dl(cfg_store, engine)
        return dl.cancel()

    @router.post("/models/unload")
    def unload_semantic_models(request: Request) -> dict[str, Any]:
        cfg_store, db, engine = _ctx(request)
        sem, dl = _get_sem_and_dl(cfg_store, engine)
        unloaded = bool(sem.unload())
        st = sem.get_status(db=db)
        st["download"] = dl.status()
        return {"unloaded": unloaded, "status": st}

    @router.post("/index")
    def start_semantic_index(request: Request, body: SemanticIndexRequest) -> dict[str, Any]:
        _cfg_store, _db, engine = _ctx(request)
        dir_norm = _norm_path(body.dir_path)
        item_ids = list(dict.fromkeys(x.strip() for x in body.item_ids if x and x.strip()))
        try:
            job = engine.start_semantic_index_job(
                dir_path=dir_norm,
                volume_id=body.volume_id.strip(),
                item_ids=item_ids or None,
                rebuild=body.rebuild,
            )
        except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        attach = getattr(engine, "attach_job_metrics", None)
        return (attach(job) or job) if (isinstance(job, dict) and callable(attach)) else job

    @router.get("/search")
    def semantic_search(
        request: Request,
        q: str = Query(default=""),
        mode: str = Query(default="hybrid"),
        volume_id: str = Query(default=""),
        path_prefix: str = Query(default=""),
        media_kind: str = Query(default=""),
        category_id: str = Query(default=""),
        limit: int = Query(default=40, ge=1, le=200),
    ) -> dict[str, Any]:
        cfg_store, db, engine = _ctx(request)
        sem, _dl = _get_sem_and_dl(cfg_store, engine)
        return hybrid_search(
            db,
            sem,
            q,
            mode=mode,
            volume_id=volume_id.strip(),
            path_prefix=_norm_path(path_prefix),
            media_kind=media_kind.strip(),
            category_id=category_id.strip(),
            limit=limit,
        )

    @router.post("/search-by-image")
    def semantic_search_by_image(
        request: Request,
        body: SemanticImageSearchRequest,
    ) -> dict[str, Any]:
        cfg_store, db, engine = _ctx(request)
        sem, _dl = _get_sem_and_dl(cfg_store, engine)
        item_id = body.item_id.strip()
        raw_b64 = body.image_b64.strip()
        if not item_id and not raw_b64:
            raise HTTPException(status_code=400, detail="Either item_id or image_b64 must be non-empty")

        image_bytes: bytes | None = None
        if raw_b64:
            if "," in raw_b64 and raw_b64.lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1].strip()
            try:
                image_bytes = base64.b64decode(raw_b64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"Invalid base64 image data: {exc}") from exc
            if not image_bytes:
                raise HTTPException(status_code=400, detail="Decoded image data is empty")

        return search_by_image(
            db,
            sem,
            image_bytes=image_bytes,
            item_id=item_id,
            volume_id=body.volume_id.strip(),
            path_prefix=_norm_path(body.path_prefix),
            limit=body.limit,
        )

    @router.get("/similar-clusters")
    def semantic_similar_clusters(
        request: Request,
        volume_id: str = Query(default=""),
        path_prefix: str = Query(default=""),
        threshold: float = Query(default=0.88, ge=0.5, le=0.999),
        max_clusters: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        _cfg_store, db, _engine = _ctx(request)
        return find_semantic_similar_clusters(
            db,
            volume_id=volume_id.strip(),
            path_prefix=_norm_path(path_prefix),
            threshold=threshold,
            max_clusters=max_clusters,
        )

    return router
