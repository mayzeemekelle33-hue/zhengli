"""V3 REST API routes: physical disk volumes, `.zhengli-disk` sync, and dynamic Qwen4 strategy workbench."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError

from zhengli.ai.strategy import (
    ClassificationStrategy,
    build_preset_strategy,
    list_strategy_presets,
    propose_strategy,
    refine_strategy,
)
from zhengli.api.routes_v2 import TERMINAL_ITEM_STATUSES, annotate_item_collisions
from zhengli.engine.tree_diff import build_plan_tree
from zhengli.storage.checkpoint import CHECKPOINT_DIR_NAME, sync_volume_checkpoint
from zhengli.storage.volumes import (
    identify_volume_for_path,
    refresh_and_remap_volumes,
)

ArchiveMode = Literal["in_place", "move_new", "copy_new", "tag_only"]
SyncDirection = Literal["both", "export", "import"]


class VolumeInspectRequest(BaseModel):
    path: str = Field(min_length=1)


class VolumeSyncRequest(BaseModel):
    direction: SyncDirection = "both"
    fallback_dir: str | None = None


class VolumePatchRequest(BaseModel):
    label: str | None = None
    default_archive_mode: ArchiveMode | None = None
    default_dest_relpath: str | None = None
    default_rename_enabled: bool | None = None
    preserve_ctime: bool | None = None


class StrategyProposeRequest(BaseModel):
    job_id: str | None = None
    item_ids: list[str] | None = None
    volume_id: str | None = None
    use_ai: bool = True
    force_new: bool = False
    preset_id: str = ""
    max_depth: int = Field(default=2, ge=1, le=4)
    merge_scatter_threshold: int = Field(default=3, ge=1, le=20)
    media_content_first_naming: bool = True


class StrategyRefineRequest(BaseModel):
    strategy: dict[str, Any]
    instruction: str = Field(min_length=1)
    job_id: str | None = None
    item_ids: list[str] | None = None
    volume_id: str | None = None
    use_ai: bool = True


class StrategyApplyRequest(BaseModel):
    strategy: dict[str, Any]
    job_id: str | None = None
    item_ids: list[str] | None = None
    volume_id: str | None = None
    source_dir: str | None = None
    archive_mode: ArchiveMode = "in_place"
    dest_root: str | None = None
    rename_enabled: bool = False
    preserve_mtime: bool = True
    preserve_ctime: bool = True
    save_to_volume: bool = True
    preview_only: bool = False
    max_depth: int | None = Field(default=None, ge=1, le=4)
    merge_scatter_threshold: int | None = Field(default=None, ge=1, le=20)
    media_content_first_naming: bool | None = None


def _load_strategy_items(
    db: Any,
    *,
    job_id: str | None = None,
    item_ids: list[str] | None = None,
    volume_id: str | None = None,
    exclude_terminal: bool = False,
) -> list[dict[str, Any]]:
    if item_ids:
        deduped = list(dict.fromkeys(item_ids))
        items = db.list_items_by_ids(deduped)
    elif job_id:
        items, _ = db.query_file_items(job_id=job_id, limit=5000, offset=0)
    elif volume_id:
        items, _ = db.query_file_items(
            volume_id=volume_id,
            statuses=["needs_review", "approved"],
            limit=5000,
            offset=0,
        )
        if not items and not exclude_terminal:
            items, _ = db.query_file_items(volume_id=volume_id, limit=5000, offset=0)
    else:
        items, _ = db.query_file_items(statuses=["needs_review", "approved"], limit=5000, offset=0)
        if not items and not exclude_terminal:
            items, _ = db.query_file_items(limit=5000, offset=0)

    if exclude_terminal:
        return [it for it in items if it.get("status") not in TERMINAL_ITEM_STATUSES]
    return [it for it in items if it.get("status") not in ("trashed", "quarantined")]


def _resolve_volume_record(
    db: Any,
    *,
    volume_id: str | None = None,
    job_id: str | None = None,
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    vid = (volume_id or "").strip()
    if not vid and job_id:
        job = db.get_job(job_id)
        if job and job.get("volume_id"):
            vid = str(job["volume_id"]).strip()
    if not vid and items:
        vids = {str(it.get("volume_id") or "").strip() for it in items if it.get("volume_id")}
        if len(vids) == 1:
            vid = next(iter(vids))
    if not vid:
        return None
    return db.get_volume(vid)


def _find_disk_manifest(
    target: Path,
    mount_letter: str,
    existing: dict[str, Any] | None,
) -> Path | None:
    candidates: list[Path] = []
    if existing and existing.get("checkpoint_path"):
        candidates.append(Path(str(existing["checkpoint_path"])) / "disk_manifest.json")
    base_dir = target if target.is_dir() else target.parent
    candidates.append(base_dir / CHECKPOINT_DIR_NAME / "disk_manifest.json")
    if mount_letter:
        candidates.append(Path(mount_letter) / CHECKPOINT_DIR_NAME / "disk_manifest.json")

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _build_transient_volume_record(
    vol_info: dict[str, Any],
    *,
    memory_items: int = 0,
    checkpoint_dir: str = "",
) -> dict[str, Any]:
    mount_letter = str(vol_info.get("mount_letter") or vol_info.get("last_mount_letter") or "")
    return {
        "volume_id": str(vol_info.get("volume_id") or ""),
        "volume_guid": str(vol_info.get("volume_guid") or ""),
        "serial_number": str(vol_info.get("serial_number") or ""),
        "label": str(vol_info.get("label") or ""),
        "fs_type": str(vol_info.get("fs_type") or ""),
        "total_bytes": int(vol_info.get("total_bytes") or 0),
        "free_bytes": int(vol_info.get("free_bytes") or 0),
        "last_mount_letter": mount_letter,
        "checkpoint_path": checkpoint_dir,
        "is_online": bool(vol_info.get("is_online", True)),
        "last_seen_at": None,
        "active_strategy": {},
        "disk_rules": [],
        "default_archive_mode": "in_place",
        "default_dest_relpath": "",
        "default_rename_enabled": False,
        "preserve_ctime": True,
        "checkpoint_synced_at": None,
        "files_indexed": memory_items,
        "created_at": "",
        "updated_at": "",
    }


def build_v3_router() -> APIRouter:
    router = APIRouter(prefix="/api")

    def _ctx(request: Request) -> tuple[Any, Any, Any, Any]:
        s = request.app.state
        return s.config_store, s.db, s.engine, s.watcher

    # ---- Physical Volumes & `.zhengli-disk` Memory Sync ----

    @router.get("/volumes")
    def list_volumes_api(
        request: Request,
        refresh: bool = Query(default=False),
    ) -> list[dict[str, Any]]:
        _cfg, db, *_ = _ctx(request)
        if refresh:
            refresh_and_remap_volumes(db, sync_checkpoints=False)
        return db.list_volumes()

    @router.post("/volumes/refresh")
    def refresh_volumes_api(request: Request) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        res = refresh_and_remap_volumes(db, sync_checkpoints=True)
        if isinstance(res, dict):
            return {
                "volumes": res.get("volumes") if "volumes" in res else db.list_volumes(),
                "remapped_items": int(res.get("remapped_items") or 0),
                "imported_checkpoints": int(res.get("imported_checkpoints") or 0),
            }
        return {
            "volumes": db.list_volumes(),
            "remapped_items": 0,
            "imported_checkpoints": 0,
        }

    @router.post("/volumes/inspect")
    def inspect_volume_api(request: Request, body: VolumeInspectRequest) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        raw_path = body.path.strip()
        if not raw_path:
            raise HTTPException(status_code=400, detail="path is required")
        target = Path(raw_path).resolve()
        if not target.exists():
            raise HTTPException(status_code=400, detail=f"Path does not exist: {target}")

        vol_info = identify_volume_for_path(target)
        if not vol_info:
            return {
                "volume": None,
                "rel_path": "",
                "memory_items": 0,
                "has_saved_strategy": False,
                "checkpoint_exists": False,
            }

        volume_id = str(vol_info.get("volume_id") or "")
        rel_path = str(vol_info.get("rel_path") or "")
        mount_letter = str(vol_info.get("mount_letter") or vol_info.get("last_mount_letter") or "")
        existing = db.get_volume(volume_id) if volume_id else None

        memory_items = 0
        if volume_id:
            _, memory_items = db.query_file_items(volume_id=volume_id, limit=1, offset=0)

        manifest_path = _find_disk_manifest(target, mount_letter, existing)
        checkpoint_exists = manifest_path is not None

        has_saved_strategy = bool(
            existing and isinstance(existing.get("active_strategy"), dict) and existing["active_strategy"]
        )
        if not has_saved_strategy and manifest_path is not None:
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(manifest, dict):
                    manifest_vid = str(manifest.get("volume_id") or "")
                    if (not manifest_vid or manifest_vid == volume_id) and isinstance(
                        manifest.get("active_strategy"), dict
                    ) and manifest["active_strategy"]:
                        has_saved_strategy = True
            except (OSError, ValueError):
                pass

        if existing is not None:
            volume_record = dict(existing)
            volume_record["files_indexed"] = max(int(volume_record.get("files_indexed") or 0), memory_items)
        else:
            volume_record = _build_transient_volume_record(
                vol_info,
                memory_items=memory_items,
                checkpoint_dir=str(manifest_path.parent) if manifest_path is not None else "",
            )

        return {
            "volume": volume_record,
            "rel_path": rel_path,
            "memory_items": memory_items,
            "has_saved_strategy": has_saved_strategy,
            "checkpoint_exists": checkpoint_exists,
        }

    @router.post("/volumes/{volume_id}/sync")
    def sync_volume_api(
        request: Request,
        volume_id: str,
        body: VolumeSyncRequest | None = None,
    ) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        if not db.get_volume(volume_id):
            raise HTTPException(status_code=404, detail="Volume not found")
        direction: SyncDirection = body.direction if body is not None else "both"
        fallback = Path(body.fallback_dir).resolve() if (body and body.fallback_dir) else None
        raw = sync_volume_checkpoint(db, volume_id, direction=direction, fallback_dir=fallback)
        out = dict(raw) if isinstance(raw, dict) else {"ok": False, "error": "Unexpected sync result"}
        exported = out.get("exported") if isinstance(out.get("exported"), dict) else None
        imported = out.get("imported") if isinstance(out.get("imported"), dict) else None
        if exported is not None:
            out.setdefault("exported_items", int(exported.get("exported_items") or 0))
            if exported.get("checkpoint_dir"):
                out.setdefault("checkpoint_dir", str(exported["checkpoint_dir"]))
            if exported.get("synced_at"):
                out.setdefault("synced_at", str(exported["synced_at"]))
        if imported is not None:
            out.setdefault("imported_items", int(imported.get("imported_items") or 0))
            out.setdefault("updated_items", int(imported.get("updated_items") or 0))
            out.setdefault("skipped_items", int(imported.get("skipped_items") or 0))
            out.setdefault("strategy_imported", bool(imported.get("strategy_imported", False)))
        return out

    @router.patch("/volumes/{volume_id}")
    def patch_volume_api(
        request: Request,
        volume_id: str,
        body: VolumePatchRequest,
    ) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        existing = db.get_volume(volume_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Volume not found")
        updates = body.model_dump(exclude_none=True)
        if not updates:
            return existing
        updated = db.update_volume(volume_id, **updates)
        return updated or existing

    # ---- Dynamic Qwen4 Classification Strategy Workbench ----

    @router.get("/strategy/presets")
    def list_strategy_presets_api(
        request: Request,
        lang: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        cfg_store, *_ = _ctx(request)
        eff_lang = (lang or "").strip() or getattr(cfg_store.load_settings(), "output_language", "zh-CN")
        return list_strategy_presets(eff_lang)

    @router.post("/strategy/propose")
    def propose_strategy_api(request: Request, body: StrategyProposeRequest) -> dict[str, Any]:
        cfg_store, db, *_ = _ctx(request)
        items = _load_strategy_items(
            db,
            job_id=body.job_id,
            item_ids=body.item_ids,
            volume_id=body.volume_id,
        )
        volume = _resolve_volume_record(
            db,
            volume_id=body.volume_id,
            job_id=body.job_id,
            items=items,
        )
        settings = cfg_store.load_settings()
        taxonomy = cfg_store.load_taxonomy()
        preset_id = (body.preset_id or "").strip()
        if preset_id:
            try:
                strategy = build_preset_strategy(
                    preset_id,
                    items,
                    taxonomy,
                    lang=settings.output_language,
                    max_depth=body.max_depth,
                    merge_scatter_threshold=body.merge_scatter_threshold,
                    media_content_first_naming=body.media_content_first_naming,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            strategy = propose_strategy(
                items,
                settings,
                taxonomy,
                volume=volume,
                use_ai=body.use_ai,
                force_new=body.force_new,
                max_depth=body.max_depth,
                merge_scatter_threshold=body.merge_scatter_threshold,
                media_content_first_naming=body.media_content_first_naming,
            )
        return {
            "strategy": strategy.model_dump(),
            "item_count": len(items),
        }

    @router.post("/strategy/refine")
    def refine_strategy_api(request: Request, body: StrategyRefineRequest) -> dict[str, Any]:
        cfg_store, db, *_ = _ctx(request)
        instruction = body.instruction.strip()
        if not instruction:
            raise HTTPException(status_code=400, detail="instruction is required")
        try:
            current = ClassificationStrategy.model_validate(body.strategy)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid strategy payload: {exc}") from exc

        items = _load_strategy_items(
            db,
            job_id=body.job_id,
            item_ids=body.item_ids,
            volume_id=body.volume_id,
        )
        settings = cfg_store.load_settings()
        taxonomy = cfg_store.load_taxonomy()
        refined = refine_strategy(
            current,
            instruction,
            items,
            settings,
            taxonomy,
            use_ai=body.use_ai,
        )
        return {
            "strategy": refined.model_dump(),
            "item_count": len(items),
        }

    @router.post("/strategy/apply")
    def apply_strategy_api(request: Request, body: StrategyApplyRequest) -> dict[str, Any]:
        cfg_store, db, engine, _watcher = _ctx(request)
        try:
            strategy = ClassificationStrategy.model_validate(body.strategy)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid strategy payload: {exc}") from exc

        job = db.get_job(body.job_id) if body.job_id else None
        source_dir = (body.source_dir or "").strip() or (str(job.get("source_dir") or "") if job else "")
        settings = cfg_store.load_settings()
        dest_root = (
            (body.dest_root or "").strip()
            or (str(job.get("dest_root") or "") if job else "")
            or str(settings.destination_root or "")
        )

        explicit_ids = list(dict.fromkeys(body.item_ids)) if body.item_ids else None
        if explicit_ids is not None:
            preview_items = [
                it
                for it in db.list_items_by_ids(explicit_ids)
                if it.get("status") not in TERMINAL_ITEM_STATUSES
            ]
            target_ids: list[str] | None = [str(it["id"]) for it in preview_items if it.get("id")]
            if not target_ids:
                tree_root = (
                    dest_root or (str(Path(source_dir) / "_Organized") if source_dir else "")
                    if body.archive_mode in ("move_new", "copy_new")
                    else source_dir
                )
                return {
                    "updated": 0,
                    "preview_only": bool(body.preview_only),
                    "rename_previews": [],
                    "plan_tree": build_plan_tree([], dest_root=tree_root),
                    "folder_stats": {
                        "total_folders": 0,
                        "max_depth": 0,
                        "merged_scatter_folders": 0,
                        "merged_scatter_items": 0,
                    },
                    "strategy": strategy.model_dump(),
                }
        else:
            preview_items = _load_strategy_items(
                db,
                job_id=body.job_id,
                volume_id=body.volume_id,
                exclude_terminal=True,
            )
            target_ids = None

        resolved_vol = _resolve_volume_record(
            db,
            volume_id=body.volume_id,
            job_id=body.job_id,
            items=preview_items,
        )
        effective_volume_id = (body.volume_id or "").strip() or (
            str(resolved_vol["volume_id"]) if resolved_vol else None
        )

        try:
            result = engine.apply_strategy(
                strategy,
                target_ids,
                job_id=body.job_id,
                volume_id=effective_volume_id,
                source_dir=source_dir,
                dest_root=dest_root,
                archive_mode=body.archive_mode,
                rename_enabled=body.rename_enabled,
                preserve_mtime=body.preserve_mtime,
                preserve_ctime=body.preserve_ctime,
                save_to_volume=body.save_to_volume,
                preview_only=body.preview_only,
                max_depth=body.max_depth,
                merge_scatter_threshold=body.merge_scatter_threshold,
                media_content_first_naming=body.media_content_first_naming,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if body.preview_only:
            updated_items = [dict(it) for it in (result.get("preview_items") or [])]
            annotate_item_collisions(db, updated_items)
            # Also mark in-preview destination collisions without mutating DB
            dest_counts: dict[str, int] = {}
            for it in updated_items:
                dp = str(it.get("destination_path") or "").strip().lower()
                if dp:
                    dest_counts[dp] = dest_counts.get(dp, 0) + 1
            for it in updated_items:
                dp = str(it.get("destination_path") or "").strip().lower()
                if dp and dest_counts.get(dp, 0) > 1:
                    it["collision"] = True
        else:
            applied_ids = [str(i) for i in (result.get("item_ids") or []) if i]
            if not applied_ids and target_ids:
                applied_ids = list(target_ids)
            updated_items = db.list_items_by_ids(applied_ids) if applied_ids else []
            annotate_item_collisions(db, updated_items)

        if body.archive_mode == "in_place":
            tree_dest_root = source_dir
        elif body.archive_mode in ("move_new", "copy_new"):
            tree_dest_root = dest_root or (str(Path(source_dir) / "_Organized") if source_dir else "")
        else:
            tree_dest_root = source_dir

        plan_tree = build_plan_tree(updated_items, dest_root=tree_dest_root)
        strategy_out = result.get("strategy")
        if isinstance(strategy_out, BaseModel):
            strategy_payload = strategy_out.model_dump()
        elif isinstance(strategy_out, dict):
            strategy_payload = strategy_out
        else:
            strategy_payload = strategy.model_dump()

        folder_stats = result.get("folder_stats")
        if not isinstance(folder_stats, dict):
            folder_stats = {
                "total_folders": 0,
                "max_depth": 0,
                "merged_scatter_folders": 0,
                "merged_scatter_items": 0,
            }

        return {
            "updated": int(result.get("updated") or 0),
            "preview_only": bool(body.preview_only),
            "rename_previews": list(result.get("rename_previews") or []),
            "plan_tree": plan_tree,
            "folder_stats": folder_stats,
            "strategy": strategy_payload,
        }

    return router
