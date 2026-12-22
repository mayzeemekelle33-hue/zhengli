"""REST & SSE API routes for Zhengli (bound strictly to 127.0.0.1)."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import string
import subprocess
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from zhengli import __version__
from zhengli.ai.client import (
    LocalAIClient,
    get_strata_inventory,
    start_local_strata,
    stop_local_strata,
)
from zhengli.api.routes_agent import build_agent_router
from zhengli.api.routes_disk import build_disk_router
from zhengli.api.routes_preview import build_preview_router
from zhengli.api.routes_semantic import build_semantic_router
from zhengli.api.routes_v2 import (
    VALID_CONFLICT_POLICIES,
    annotate_item_collisions,
    apply_item_patches,
    build_v2_router,
)
from zhengli.api.routes_v3 import build_v3_router
from zhengli.config import AppSettings
from zhengli.engine import (
    execute_items,
    find_duplicate_groups,
    preset_static_rules,
    quarantine_batch,
    quarantine_item,
    trash_item,
    undo_batch,
    undo_transaction,
)
from zhengli.extractors.pipeline import check_extractor_capabilities, render_preview_jpeg
from zhengli.taxonomy import TaxonomyConfig
from zhengli.utils import is_subpath


class ScanJobRequest(BaseModel):
    source_dir: str
    dest_root: str = ""
    in_place: bool = False
    recursive: bool = True
    action_mode: Literal["move", "copy"] = "move"
    use_ai: bool = True


class ItemPatchRequest(BaseModel):
    category_id: str | None = None
    subcategory_id: str | None = None
    proposed_subcategory: str | None = None
    caption: str | None = None
    ocr_text: str | None = None
    tags: list[str] | None = None
    suggested_filename: str | None = None
    rename_enabled: bool | None = None
    clear_rename_override: bool = False
    sensitive: bool | None = None
    planned_action: Literal["move", "copy", "tag_only"] | None = None
    status: Literal["needs_review", "approved", "skipped"] | None = None


class BulkUpdateRequest(BaseModel):
    item_ids: list[str] = Field(min_length=1)
    status: Literal["needs_review", "approved", "skipped"] | None = None
    category_id: str | None = None
    subcategory_id: str | None = None
    rename_enabled: bool | None = None
    planned_action: Literal["move", "copy", "tag_only"] | None = None


class ExecuteRequest(BaseModel):
    item_ids: list[str] | None = None
    include_all_approved: bool = False
    action_override: Literal["move", "copy", "tag_only"] | None = None
    archive_mode: Literal["in_place", "move_new", "copy_new", "tag_only"] | None = None
    preserve_mtime: bool = True
    preserve_ctime: bool = True
    sync_disk_memory: bool = True


class ReclassifyRequest(BaseModel):
    item_ids: list[str] | None = None
    include_all_fallback: bool = False
    use_ai: bool = True
    skip_rules: bool = False


class ApproveHighConfRequest(BaseModel):
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class RulePayload(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    priority: int = Field(default=100, ge=1, le=9999)
    enabled: bool = True
    ext_pattern: str = ""
    name_regex: str = ""
    source_glob: str = ""
    keyword: str = ""
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    category_id: str = ""
    subcategory_id: str = ""
    sensitive: bool = False
    rename_enabled: bool | None = None
    spec: dict[str, Any] = Field(default_factory=dict)
    actions: dict[str, Any] = Field(default_factory=dict)
    stop_on_match: bool = True
    conflict_policy: Literal["rename_new", "skip", "keep_newer", "keep_larger"] = "rename_new"


class SaveRuleFromItemRequest(BaseModel):
    name: str = ""
    match_by: Literal["extension", "keyword", "folder_ext"] = "keyword"
    keyword: str = ""


class ProposalApproveRequest(BaseModel):
    label_zh: str | None = None
    label_en: str | None = None
    merge_into_sub_id: str | None = None


class WatchPayload(BaseModel):
    source_dir: str
    dest_root: str = ""
    in_place: bool = False
    recursive: bool = True
    enabled: bool = True
    auto_move: bool = False
    confidence_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    action_mode: Literal["move", "copy"] = "move"
    use_ai: bool = True


class DismissDuplicateRequest(BaseModel):
    item_ids: list[str] = Field(min_length=2)
    kind: str = "any"


def _recompute_pending_destinations(db: Any, engine: Any) -> int:
    pending, _ = db.query_file_items(statuses=["needs_review", "approved"], limit=10000)
    patches = [
        (item["id"], {"destination_path": engine.recompute_item_destination(item)})
        for item in pending
    ]
    return apply_item_patches(db, patches)


def build_router() -> APIRouter:
    router = APIRouter(prefix="/api")

    def _ctx(request: Request) -> tuple[Any, Any, Any, Any]:
        s = request.app.state
        return s.config_store, s.db, s.engine, s.watcher

    # ---- Health & Stats ----

    @router.get("/health")
    def get_health(request: Request, check_ai: bool = Query(default=False)) -> dict[str, Any]:
        cfg_store, db, _engine, watcher = _ctx(request)
        settings = cfg_store.load_settings()
        ai_status = LocalAIClient(settings).health_check(timeout_sec=3.0) if check_ai else None
        return {
            "ok": True,
            "version": __version__,
            "data_dir": str(cfg_store.data_dir),
            "fts_tokenizer": db.fts_tokenizer,
            "capabilities": check_extractor_capabilities(),
            "watcher": watcher.status(),
            "ai": ai_status,
        }

    @router.get("/stats")
    def get_stats(request: Request) -> dict[str, Any]:
        _cfg_store, db, _engine, watcher = _ctx(request)
        stats = db.get_stats()
        stats["watcher"] = watcher.status()
        return stats

    @router.post("/ai/check")
    def check_ai(request: Request, override: AppSettings | None = None) -> dict[str, Any]:
        cfg_store, _db, _engine, _watcher = _ctx(request)
        settings = override or cfg_store.load_settings()
        health = LocalAIClient(settings).health_check(timeout_sec=5.0)
        mgr = getattr(request.app.state, "strata_manager", None)
        if mgr is not None:
            if override is None:
                mgr.sync_from_health(health)
            health["auto_stop"] = mgr.status()
        return health

    @router.get("/ai/strata/info")
    def api_strata_info(request: Request) -> dict[str, Any]:
        cfg_store, _db, _engine, _watcher = _ctx(request)
        settings = cfg_store.load_settings()
        info = get_strata_inventory(settings)
        mgr = getattr(request.app.state, "strata_manager", None)
        if mgr is not None:
            info["auto_stop"] = mgr.status()
        return info

    @router.get("/ai/auto-stop")
    def api_strata_auto_stop(request: Request, probe: bool = Query(default=False)) -> dict[str, Any]:
        mgr = getattr(request.app.state, "strata_manager", None)
        if mgr is None:
            return {
                "enabled": False,
                "timeout_minutes": 15,
                "model_running": False,
                "busy": False,
                "idle_seconds": 0,
                "remaining_seconds": None,
            }
        return mgr.status(probe=probe)

    @router.post("/ai/start-strata")
    def api_start_strata(request: Request, override: AppSettings | None = None) -> dict[str, Any]:
        cfg_store, _db, _engine, _watcher = _ctx(request)
        settings = override or cfg_store.load_settings()
        try:
            res = start_local_strata(settings, wait_sec=12.0)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mgr = getattr(request.app.state, "strata_manager", None)
        if mgr is not None and (res.get("ok") or res.get("started")):
            mgr.mark_started()
            res["auto_stop"] = mgr.status()
        return res

    @router.post("/ai/stop-strata")
    def api_stop_strata(request: Request, override: AppSettings | None = None) -> dict[str, Any]:
        cfg_store, _db, _engine, _watcher = _ctx(request)
        settings = override or cfg_store.load_settings()
        try:
            res = stop_local_strata(settings)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mgr = getattr(request.app.state, "strata_manager", None)
        if mgr is not None and res.get("ok"):
            mgr.mark_stopped()
            res["auto_stop"] = mgr.status()
        return res

    # ---- Settings ----

    @router.get("/settings")
    def get_settings(request: Request) -> dict[str, Any]:
        cfg_store, *_ = _ctx(request)
        return cfg_store.load_settings().model_dump()

    @router.put("/settings")
    def put_settings(request: Request, payload: AppSettings) -> dict[str, Any]:
        cfg_store, db, engine, _watcher = _ctx(request)
        old = cfg_store.load_settings()
        try:
            saved = cfg_store.save_settings(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        mgr = getattr(request.app.state, "strata_manager", None)
        if mgr is not None:
            mgr.notify_settings_changed(old, saved)

        # If output language or destination_root changed, refresh pending destination previews.
        if (
            old.output_language != saved.output_language
            or old.destination_root != saved.destination_root
        ):
            _recompute_pending_destinations(db, engine)

        return saved.model_dump()

    # ---- Taxonomy & AI-Proposed Subcategories ----

    @router.get("/taxonomy")
    def get_taxonomy(request: Request) -> dict[str, Any]:
        cfg_store, *_ = _ctx(request)
        return cfg_store.load_taxonomy().model_dump()

    @router.put("/taxonomy")
    def put_taxonomy(request: Request, payload: TaxonomyConfig) -> dict[str, Any]:
        cfg_store, db, engine, _watcher = _ctx(request)
        if not payload.categories:
            raise HTTPException(status_code=400, detail="Taxonomy must have at least one category")
        saved = cfg_store.save_taxonomy(payload)
        _recompute_pending_destinations(db, engine)
        return saved.model_dump()

    @router.post("/taxonomy/reset")
    def reset_taxonomy(request: Request) -> dict[str, Any]:
        cfg_store, db, engine, _watcher = _ctx(request)
        saved = cfg_store.reset_taxonomy()
        _recompute_pending_destinations(db, engine)
        return saved.model_dump()

    @router.post("/taxonomy/preset/{preset_id}")
    def apply_taxonomy_preset(request: Request, preset_id: str) -> dict[str, Any]:
        cfg_store, db, engine, _watcher = _ctx(request)
        try:
            saved = cfg_store.apply_taxonomy_preset(preset_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _recompute_pending_destinations(db, engine)
        return saved.model_dump()

    @router.get("/proposals")
    def list_proposals(
        request: Request, status: str | None = Query(default="pending")
    ) -> list[dict[str, Any]]:
        _cfg, db, *_ = _ctx(request)
        return db.list_proposed_subcategories(status=status if status != "all" else None)

    @router.post("/proposals/{proposal_id}/approve")
    def approve_proposal(
        request: Request, proposal_id: str, body: ProposalApproveRequest
    ) -> dict[str, Any]:
        _cfg, _db, engine, _watcher = _ctx(request)
        try:
            return engine.approve_proposal(
                proposal_id,
                label_zh=body.label_zh,
                label_en=body.label_en,
                merge_into_sub_id=body.merge_into_sub_id,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/proposals/{proposal_id}/reject")
    def reject_proposal(request: Request, proposal_id: str) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        updated = db.update_proposed_subcategory(proposal_id, "rejected")
        if not updated:
            raise HTTPException(status_code=404, detail="Proposal not found")
        return updated

    # ---- Jobs ----

    @router.get("/jobs")
    def list_jobs(request: Request, limit: int = Query(default=30, ge=1, le=200)) -> list[dict[str, Any]]:
        _cfg, db, engine, _watcher = _ctx(request)
        return [engine.attach_job_metrics(j) or j for j in db.list_jobs(limit=limit)]

    @router.post("/jobs/scan")
    def create_scan_job(request: Request, body: ScanJobRequest) -> dict[str, Any]:
        _cfg, _db, engine, _watcher = _ctx(request)
        try:
            return engine.start_scan_job(
                body.source_dir,
                dest_root=body.dest_root,
                in_place=body.in_place,
                recursive=body.recursive,
                action_mode=body.action_mode,
                use_ai=body.use_ai,
                sync=False,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/jobs/{job_id}")
    def get_job(request: Request, job_id: str) -> dict[str, Any]:
        _cfg, db, engine, _watcher = _ctx(request)
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return engine.attach_job_metrics(job) or job

    @router.post("/jobs/{job_id}/pause")
    def pause_job(request: Request, job_id: str) -> dict[str, Any]:
        _cfg, _db, engine, _w = _ctx(request)
        job = engine.pause_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    @router.post("/jobs/{job_id}/resume")
    def resume_job(request: Request, job_id: str) -> dict[str, Any]:
        _cfg, _db, engine, _w = _ctx(request)
        job = engine.resume_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    @router.post("/jobs/{job_id}/cancel")
    def cancel_job(request: Request, job_id: str) -> dict[str, Any]:
        _cfg, _db, engine, _w = _ctx(request)
        job = engine.cancel_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    # ---- File Items & Catalog Search ----

    @router.get("/items")
    def list_items(
        request: Request,
        q: str = "",
        status: str | None = None,
        category_id: str | None = None,
        subcategory_id: str | None = None,
        media_kind: str | None = None,
        sensitive: bool | None = None,
        job_id: str | None = None,
        volume_id: str | None = None,
        min_confidence: float | None = None,
        max_confidence: float | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        has_proposal: bool | None = None,
        classified_by: str | None = None,
        orientation: str | None = None,
        has_alpha: bool | None = None,
        sort: str = "updated_desc",
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        statuses = [s.strip() for s in status.split(",") if s.strip()] if status else None
        by_list = [s.strip() for s in classified_by.split(",") if s.strip()] if classified_by else None
        items, total = db.query_file_items(
            q=q,
            statuses=statuses,
            category_id=category_id or None,
            subcategory_id=subcategory_id or None,
            media_kind=media_kind or None,
            sensitive=sensitive,
            job_id=job_id or None,
            volume_id=volume_id or None,
            min_confidence=min_confidence,
            max_confidence=max_confidence,
            date_from=date_from or None,
            date_to=date_to or None,
            has_proposal=has_proposal,
            classified_by=by_list,
            orientation=orientation or None,
            has_alpha=has_alpha,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        annotate_item_collisions(db, items)
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @router.get("/items/{item_id}")
    def get_item(request: Request, item_id: str) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        item = db.get_file_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        return item

    @router.patch("/items/{item_id}")
    def patch_item(request: Request, item_id: str, body: ItemPatchRequest) -> dict[str, Any]:
        cfg_store, db, engine, _w = _ctx(request)
        item = db.get_file_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        tax = cfg_store.load_taxonomy()
        updates: dict[str, Any] = {}
        recompute = False

        if body.category_id is not None or body.subcategory_id is not None:
            cat, sub = tax.resolve(
                body.category_id or item["category_id"],
                body.subcategory_id or item["subcategory_id"],
            )
            updates["category_id"] = cat.id
            updates["subcategory_id"] = sub.id
            updates["classified_by"] = "manual"
            if body.sensitive is None and tax.is_sensitive_pair(cat.id, sub.id):
                updates["sensitive"] = True
            recompute = True

        for field_name in ("proposed_subcategory", "caption", "ocr_text", "tags", "sensitive", "planned_action", "status"):
            val = getattr(body, field_name)
            if val is not None:
                updates[field_name] = val

        if body.suggested_filename is not None:
            updates["suggested_filename"] = body.suggested_filename.strip()
            recompute = True
        if body.clear_rename_override:
            updates["rename_enabled"] = None
            recompute = True
        elif body.rename_enabled is not None:
            updates["rename_enabled"] = body.rename_enabled
            recompute = True

        merged = {**item, **updates}
        if recompute and item["status"] not in ("executed", "quarantined", "trashed"):
            updates["destination_path"] = engine.recompute_item_destination(merged)

        updated = db.update_file_item(item_id, **updates)
        return updated or merged

    @router.post("/items/bulk-update")
    def bulk_update_items(request: Request, body: BulkUpdateRequest) -> dict[str, Any]:
        cfg_store, db, engine, _w = _ctx(request)
        tax = cfg_store.load_taxonomy()
        items = db.list_items_by_ids(body.item_ids)
        patches: list[tuple[str, dict[str, Any]]] = []
        for item in items:
            updates: dict[str, Any] = {}
            recompute = False
            if body.status is not None and item["status"] not in ("executed", "trashed", "quarantined"):
                updates["status"] = body.status
            if body.category_id is not None:
                cat, sub = tax.resolve(body.category_id, body.subcategory_id)
                updates["category_id"] = cat.id
                updates["subcategory_id"] = sub.id
                updates["classified_by"] = "manual"
                if tax.is_sensitive_pair(cat.id, sub.id):
                    updates["sensitive"] = True
                recompute = True
            if body.rename_enabled is not None:
                updates["rename_enabled"] = body.rename_enabled
                recompute = True
            if body.planned_action is not None:
                updates["planned_action"] = body.planned_action
            if recompute and item["status"] not in ("executed", "trashed", "quarantined"):
                updates["destination_path"] = engine.recompute_item_destination({**item, **updates})
            if updates:
                patches.append((item["id"], updates))
        return {"updated": apply_item_patches(db, patches)}

    @router.post("/items/{item_id}/save-rule")
    def save_rule_from_item(
        request: Request, item_id: str, body: SaveRuleFromItemRequest
    ) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        item = db.get_file_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        rule_data: dict[str, Any] = {
            "category_id": item["category_id"],
            "subcategory_id": item["subcategory_id"],
            "sensitive": bool(item["sensitive"]),
            "rename_enabled": item.get("rename_enabled"),
            "priority": 50,
        }
        if body.match_by == "extension":
            if not item.get("ext"):
                raise HTTPException(status_code=400, detail="Item has no file extension")
            rule_data["ext_pattern"] = item["ext"]
            rule_data["name"] = body.name or f"Ext {item['ext']} -> {item['category_id']}/{item['subcategory_id']}"
        elif body.match_by == "folder_ext":
            parent = Path(item["source_path"]).parent
            rule_data["source_glob"] = f"*{parent.name}/*"
            rule_data["ext_pattern"] = item.get("ext", "")
            rule_data["name"] = body.name or f"{parent.name}/*{item.get('ext', '')} -> {item['subcategory_id']}"
        else:
            kw = (body.keyword or Path(item["original_name"]).stem[:24]).strip()
            if not kw:
                raise HTTPException(status_code=400, detail="Keyword cannot be empty")
            rule_data["keyword"] = kw
            rule_data["name"] = body.name or f"Keyword '{kw}' -> {item['category_id']}/{item['subcategory_id']}"
        return db.create_rule(rule_data)

    @router.post("/items/reclassify")
    def reclassify_items_api(request: Request, body: ReclassifyRequest) -> dict[str, Any]:
        _cfg, db, engine, _w = _ctx(request)
        ids = list(body.item_ids or [])
        if body.include_all_fallback:
            fb_items, _ = db.query_file_items(
                statuses=["needs_review", "approved", "error"],
                classified_by=["fallback", "pending"],
                limit=5000,
            )
            ids.extend(it["id"] for it in fb_items)
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise HTTPException(status_code=400, detail="No items selected to reclassify")
        return engine.reclassify_items(ids, use_ai=body.use_ai, skip_rules=body.skip_rules)

    @router.post("/items/approve-high-conf")
    def approve_high_conf_api(request: Request, body: ApproveHighConfRequest | None = None) -> dict[str, int]:
        _cfg, _db, engine, _w = _ctx(request)
        return engine.approve_high_confidence(
            min_confidence=body.min_confidence if body else None
        )

    @router.post("/items/execute")
    def execute_plan(request: Request, body: ExecuteRequest) -> dict[str, Any]:
        cfg_store, db, engine, _w = _ctx(request)
        ids = list(body.item_ids or [])
        if body.include_all_approved:
            approved_items, _ = db.query_file_items(statuses=["approved"], limit=10000)
            ids.extend(it["id"] for it in approved_items)
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise HTTPException(status_code=400, detail="No file items selected to execute")
        res = execute_items(
            db,
            cfg_store,
            ids,
            source="manual",
            action_override=body.action_override,
            preserve_mtime=body.preserve_mtime,
            preserve_ctime=body.preserve_ctime,
            archive_mode=body.archive_mode,
            sync_disk_memory=body.sync_disk_memory,
        )
        engine.events.publish("batch_executed", {k: v for k, v in res.items() if k != "transactions"})
        return res

    @router.post("/items/{item_id}/quarantine")
    def quarantine_file(request: Request, item_id: str) -> dict[str, Any]:
        cfg_store, db, engine, _w = _ctx(request)
        try:
            tx = quarantine_item(db, cfg_store, item_id)
            engine.events.publish("item_quarantined", {"item_id": item_id, "dst": tx["dst_path"]})
            return tx
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/items/{item_id}/trash")
    def trash_file(request: Request, item_id: str) -> dict[str, Any]:
        _cfg, db, engine, _w = _ctx(request)
        try:
            tx = trash_item(db, item_id)
            engine.events.publish("item_trashed", {"item_id": item_id})
            return tx
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/items/{item_id}/reveal")
    def reveal_in_explorer(request: Request, item_id: str) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        item = db.get_file_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        target = Path(item["current_path"])
        if not target.exists():
            raise HTTPException(status_code=404, detail="File not found on disk")
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(target)])
        return {"ok": True, "path": str(target)}

    @router.get("/items/{item_id}/thumbnail")
    def get_thumbnail(request: Request, item_id: str) -> FileResponse:
        cfg_store, db, *_ = _ctx(request)
        item = db.get_file_item(item_id)
        if not item or not item.get("thumb_relpath"):
            raise HTTPException(status_code=404, detail="Thumbnail unavailable")
        thumb_path = (cfg_store.thumbs_dir / item["thumb_relpath"]).resolve()
        if not is_subpath(thumb_path, cfg_store.thumbs_dir) or not thumb_path.exists():
            raise HTTPException(status_code=404, detail="Thumbnail missing")
        return FileResponse(str(thumb_path), media_type="image/jpeg")

    @router.get("/items/{item_id}/preview")
    def get_highres_preview(request: Request, item_id: str) -> Response:
        cfg_store, db, *_ = _ctx(request)
        item = db.get_file_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        cur_path = Path(item["current_path"])
        raw = render_preview_jpeg(
            cur_path,
            item.get("media_kind", "other"),
            item.get("ext", ""),
            sidecars=item.get("sidecars", []),
            max_dim=1600,
        )
        if raw is not None:
            return Response(content=raw, media_type="image/jpeg")
        if item.get("thumb_relpath"):
            thumb_path = (cfg_store.thumbs_dir / item["thumb_relpath"]).resolve()
            if is_subpath(thumb_path, cfg_store.thumbs_dir) and thumb_path.exists():
                return FileResponse(str(thumb_path), media_type="image/jpeg")
        raise HTTPException(status_code=404, detail="Preview unavailable")

    @router.get("/export")
    def export_catalog(
        request: Request, fmt: Literal["json", "csv"] = Query(default="json", alias="format")
    ) -> Response:
        _cfg, db, *_ = _ctx(request)
        items = db.export_all_items()
        if fmt == "json":
            return JSONResponse(
                content={"version": __version__, "count": len(items), "items": items},
                headers={"Content-Disposition": 'attachment; filename="zhengli_catalog.json"'},
            )
        buf = io.StringIO()
        fieldnames = [
            "id", "original_name", "ext", "media_kind", "size_bytes", "status",
            "category_id", "subcategory_id", "confidence", "sensitive", "classified_by",
            "caption", "ocr_text", "tags", "suggested_filename",
            "source_path", "current_path", "destination_path", "sha256", "captured_at", "updated_at",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for it in items:
            row = {k: it.get(k, "") for k in fieldnames}
            row["tags"] = ", ".join(it.get("tags", []))
            writer.writerow(row)
        # UTF-8 with BOM so Microsoft Excel on Windows displays Chinese cleanly.
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="zhengli_catalog.csv"'},
        )

    # ---- Duplicates ----

    @router.get("/duplicates")
    def get_duplicates(
        request: Request,
        phash_threshold: int | None = Query(default=None, ge=0, le=24),
    ) -> dict[str, Any]:
        cfg_store, db, *_ = _ctx(request)
        cfg = cfg_store.load_settings()
        threshold = cfg.phash_threshold if phash_threshold is None else phash_threshold
        items = db.list_all_active_for_dedup()
        dismissed = db.get_dismissed_pairs()
        return find_duplicate_groups(items, dismissed, phash_threshold=threshold)

    @router.post("/duplicates/dismiss")
    def dismiss_duplicates(request: Request, body: DismissDuplicateRequest) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        ids = body.item_ids
        pairs = 0
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                db.dismiss_duplicate_pair(ids[i], ids[j], kind=body.kind)
                pairs += 1
        return {"dismissed_pairs": pairs}

    @router.post("/duplicates/quarantine-all-exact")
    def quarantine_all_exact_duplicates(request: Request) -> dict[str, Any]:
        cfg_store, db, engine, _w = _ctx(request)
        items = db.list_all_active_for_dedup()
        dismissed = db.get_dismissed_pairs()
        report = find_duplicate_groups(items, dismissed, phash_threshold=0)
        extra_ids: list[str] = []
        for grp in report["exact_groups"]:
            keep_id = grp["keep_id"]
            for it in grp["items"]:
                if it["id"] != keep_id:
                    extra_ids.append(it["id"])
        extra_ids = list(dict.fromkeys(extra_ids))
        if not extra_ids:
            return {"batch_id": "", "total": 0, "succeeded": 0, "failed": 0}
        res = quarantine_batch(db, cfg_store, extra_ids, source="dedup_batch")
        engine.events.publish(
            "batch_executed",
            {"batch_id": res["batch_id"], "succeeded": res["succeeded"], "source": "dedup_batch"},
        )
        return {k: v for k, v in res.items() if k != "transactions"}

    # ---- Rules ----

    @router.get("/rules")
    def list_rules(request: Request) -> list[dict[str, Any]]:
        _cfg, db, *_ = _ctx(request)
        return db.list_rules(enabled_only=False)

    @router.post("/rules")
    def create_rule(request: Request, body: RulePayload) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        return db.create_rule(body.model_dump())

    @router.patch("/rules/{rule_id}")
    def patch_rule(request: Request, rule_id: str, body: dict[str, Any]) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        if "conflict_policy" in body and body["conflict_policy"] not in VALID_CONFLICT_POLICIES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid conflict_policy: {body['conflict_policy']}",
            )
        if "spec" in body and body["spec"] is not None and not isinstance(body["spec"], dict):
            raise HTTPException(status_code=400, detail="spec must be a JSON object")
        if "actions" in body and body["actions"] is not None and not isinstance(body["actions"], dict):
            raise HTTPException(status_code=400, detail="actions must be a JSON object")
        updated = db.update_rule(rule_id, body)
        if not updated:
            raise HTTPException(status_code=404, detail="Rule not found")
        return updated

    @router.delete("/rules/{rule_id}")
    def delete_rule(request: Request, rule_id: str) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        if not db.delete_rule(rule_id):
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"deleted": True}

    @router.post("/rules/seed-presets")
    def seed_rules(request: Request) -> dict[str, Any]:
        cfg_store, db, *_ = _ctx(request)
        tax = cfg_store.load_taxonomy()
        existing_names = {r["name"] for r in db.list_rules(enabled_only=False)}
        created = 0
        for rule in preset_static_rules(tax):
            if rule["name"] not in existing_names:
                db.create_rule(rule)
                created += 1
        return {"created": created}

    @router.post("/rules/apply")
    def apply_rules_now(request: Request) -> dict[str, int]:
        _cfg, _db, engine, _w = _ctx(request)
        return engine.reapply_rules_to_pending()

    # ---- Maintenance ----

    @router.post("/maintenance/cleanup")
    def maintenance_cleanup(request: Request) -> dict[str, Any]:
        _cfg, _db, engine, _w = _ctx(request)
        return engine.run_maintenance()

    # ---- Watched Folders ----

    @router.get("/watches")
    def list_watches(request: Request) -> list[dict[str, Any]]:
        _cfg, db, *_ = _ctx(request)
        return db.list_watched_folders()

    @router.post("/watches")
    def upsert_watch(request: Request, body: WatchPayload) -> dict[str, Any]:
        _cfg, db, _engine, watcher = _ctx(request)
        src = Path(body.source_dir).resolve()
        if not src.exists() or not src.is_dir():
            raise HTTPException(status_code=400, detail=f"Folder does not exist: {src}")
        row = db.upsert_watched_folder(body.model_dump())
        watcher.reload()
        return row

    @router.delete("/watches/{watch_id}")
    def delete_watch(request: Request, watch_id: str) -> dict[str, Any]:
        _cfg, db, _engine, watcher = _ctx(request)
        if not db.delete_watched_folder(watch_id):
            raise HTTPException(status_code=404, detail="Watched folder not found")
        watcher.reload()
        return {"deleted": True}

    @router.get("/watcher/status")
    def watcher_status(request: Request) -> dict[str, Any]:
        _cfg, _db, _engine, watcher = _ctx(request)
        return watcher.status()

    @router.post("/watcher/start")
    def watcher_start(request: Request) -> dict[str, Any]:
        _cfg, _db, _engine, watcher = _ctx(request)
        watcher.start()
        return watcher.status()

    @router.post("/watcher/stop")
    def watcher_stop(request: Request) -> dict[str, Any]:
        _cfg, _db, _engine, watcher = _ctx(request)
        watcher.stop()
        return watcher.status()

    # ---- History & Undo ----

    @router.get("/batches")
    def list_batches(request: Request, limit: int = Query(default=40, ge=1, le=200)) -> list[dict[str, Any]]:
        _cfg, db, *_ = _ctx(request)
        return db.list_batches(limit=limit)

    @router.post("/batches/{batch_id}/undo")
    def api_undo_batch(request: Request, batch_id: str) -> dict[str, Any]:
        _cfg, db, engine, _w = _ctx(request)
        try:
            res = undo_batch(db, batch_id)
            engine.events.publish("batch_undone", {"batch_id": batch_id, "reverted": res["reverted"]})
            return res
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/transactions/{tx_id}/undo")
    def api_undo_transaction(request: Request, tx_id: str) -> dict[str, Any]:
        _cfg, db, engine, _w = _ctx(request)
        try:
            res = undo_transaction(db, tx_id)
            engine.events.publish("transaction_undone", res)
            return res
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ---- Local Folder Browser (for easy UI path selection) ----

    @router.get("/fs/list")
    def list_local_dirs(path: str = "") -> dict[str, Any]:
        raw = (path or "").strip()
        if not raw:
            if os.name == "nt":
                drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
                home = Path.home()
                shortcuts = [
                    {"name": label, "path": str(p)}
                    for label, p in (
                        ("Desktop", home / "Desktop"),
                        ("Downloads", home / "Downloads"),
                        ("Documents", home / "Documents"),
                        ("Pictures", home / "Pictures"),
                        ("Videos", home / "Videos"),
                    )
                    if p.exists()
                ]
                return {
                    "current": "",
                    "parent": "",
                    "shortcuts": shortcuts,
                    "dirs": [{"name": d, "path": d} for d in drives],
                }
            raw = str(Path.home())

        target = Path(raw).resolve()
        if not target.exists() or not target.is_dir():
            raise HTTPException(status_code=400, detail=f"Not a directory: {raw}")

        dirs: list[dict[str, str]] = []
        try:
            for entry in sorted(os.scandir(str(target)), key=lambda e: e.name.lower()):
                try:
                    if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("$"):
                        dirs.append({"name": entry.name, "path": str(target / entry.name)})
                except OSError:
                    continue
        except OSError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        parent = "" if target == target.parent else str(target.parent)
        return {"current": str(target), "parent": parent, "shortcuts": [], "dirs": dirs[:200]}

    # ---- Server-Sent Events (SSE) ----

    @router.get("/events")
    async def sse_events(request: Request) -> StreamingResponse:
        _cfg, _db, engine, _w = _ctx(request)
        loop = asyncio.get_running_loop()
        q = engine.events.subscribe(loop)

        async def _stream() -> Any:
            try:
                yield "event: connected\ndata: {\"ok\": true}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=20.0)
                        data_str = json.dumps(msg, ensure_ascii=False)
                        yield f"event: {msg['type']}\ndata: {data_str}\n\n"
                    except TimeoutError:
                        yield ": ping\n\n"
            finally:
                engine.events.unsubscribe(q)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    root = APIRouter()
    root.include_router(build_v2_router())
    root.include_router(build_v3_router())
    root.include_router(build_agent_router())
    root.include_router(build_disk_router())
    root.include_router(build_semantic_router())
    root.include_router(build_preview_router())
    root.include_router(router)
    return root
