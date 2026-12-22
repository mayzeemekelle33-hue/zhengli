"""Disk-wide analysis, deduplication, quarantine, and branch tagging REST API (`/api/disk`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from zhengli.db.database import assess_large_file
from zhengli.engine import (
    find_duplicate_folders,
    find_duplicate_groups,
    quarantine_batch,
    quarantine_folder_batch,
    trash_quarantined_batch,
)
from zhengli.engine.dedup import verify_duplicate_files_byte_equal


class DiskScanRequest(BaseModel):
    source_dir: str
    recursive: bool = True
    run_pass3a_tags: bool = True
    run_pass3b_ai_visual: bool = False
    run_pass3s_semantic: bool | None = None


class DiskQuarantineRequest(BaseModel):
    item_ids: list[str] = Field(default_factory=list)
    dir_paths: list[str] = Field(default_factory=list)
    same_volume: bool = True


class DiskTagVisualRequest(BaseModel):
    dir_path: str = ""
    item_ids: list[str] = Field(default_factory=list)
    media_kind: str = ""
    max_items: int = Field(default=200, ge=1, le=5000)


class DiskTagVideosRequest(BaseModel):
    dir_path: str = ""
    item_ids: list[str] = Field(default_factory=list)
    mode: Literal["fast_onnx", "deep_vlm"] = "fast_onnx"
    max_items: int = Field(default=300, ge=1, le=2000)
    force: bool = False


class DiskVerifyDuplicatesRequest(BaseModel):
    item_ids: list[str] = Field(default_factory=list)
    paths: list[str] = Field(default_factory=list)


def _assess_large_file(item: dict[str, Any]) -> dict[str, Any]:
    """Annotate a large-file catalog entry with last-used time, category, and deletion risk."""
    return assess_large_file(item, probe_stat=True)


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


def _path_matches_prefix(candidate: str, prefix_norm: str) -> bool:
    if not prefix_norm:
        return True
    cand_norm = _norm_path(candidate)
    if not cand_norm:
        return False
    cand_cmp = os.path.normcase(cand_norm)
    pref_cmp = os.path.normcase(prefix_norm)
    if cand_cmp == pref_cmp:
        return True
    pref_base = pref_cmp if pref_cmp.endswith(("\\", "/")) else pref_cmp + os.sep
    return cand_cmp.startswith(pref_base)


def _scope_active_items(
    db: Any,
    *,
    volume_id: str = "",
    job_id: str = "",
    path_prefix: str = "",
    hashed_only: bool = False,
) -> list[dict[str, Any]]:
    vid = (volume_id or "").strip()
    jid = (job_id or "").strip()
    prefix_norm = _norm_path(path_prefix)
    items = db.list_all_active_for_dedup()
    out: list[dict[str, Any]] = []
    for it in items:
        if hashed_only and not (it.get("sha256") or "").strip():
            continue
        if vid and str(it.get("volume_id") or "") != vid:
            continue
        if jid and str(it.get("job_id") or "") != jid:
            continue
        if prefix_norm:
            cand = str(it.get("current_path") or it.get("source_path") or "")
            if not _path_matches_prefix(cand, prefix_norm):
                continue
        out.append(it)
    return out


def _select_full_disk_job(
    db: Any,
    engine: Any,
    *,
    job_id: str = "",
    volume_id: str = "",
) -> dict[str, Any] | None:
    jid = (job_id or "").strip()
    vid = (volume_id or "").strip()
    selected: dict[str, Any] | None = None
    if jid:
        selected = db.get_job(jid)
    else:
        for job in db.list_jobs(limit=100):
            if str(job.get("job_mode") or "") != "full_disk":
                continue
            if vid and str(job.get("volume_id") or "") != vid:
                continue
            selected = job
            break
    if selected is None:
        return None
    attach = getattr(engine, "attach_job_metrics", None)
    return (attach(selected) or selected) if callable(attach) else selected


def _ctx(request: Request) -> tuple[Any, Any, Any, Any]:
    s = request.app.state
    return s.config_store, s.db, s.engine, s.watcher


def build_disk_router() -> APIRouter:
    router = APIRouter(prefix="/api/disk", tags=["disk"])

    @router.post("/scan")
    def start_disk_scan(request: Request, body: DiskScanRequest) -> dict[str, Any]:
        _cfg, _db, engine, _w = _ctx(request)
        src_norm = _norm_path(body.source_dir)
        if not src_norm:
            raise HTTPException(status_code=400, detail="source_dir is required")
        src_path = Path(src_norm)
        if not src_path.exists() or not src_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Folder does not exist: {src_norm}")
        try:
            job = engine.start_full_disk_scan(
                src_norm,
                recursive=body.recursive,
                run_pass3a_tags=body.run_pass3a_tags,
                run_pass3b_ai_visual=body.run_pass3b_ai_visual,
                run_pass3s_semantic=body.run_pass3s_semantic,
            )
        except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        attach = getattr(engine, "attach_job_metrics", None)
        return (attach(job) or job) if (isinstance(job, dict) and callable(attach)) else job

    @router.get("/overview")
    def get_disk_overview(
        request: Request,
        volume_id: str = Query(default=""),
        job_id: str = Query(default=""),
        path_prefix: str = Query(default=""),
    ) -> dict[str, Any]:
        _cfg, db, engine, _w = _ctx(request)
        vid = volume_id.strip()
        jid = job_id.strip()
        prefix_norm = _norm_path(path_prefix)

        job = _select_full_disk_job(db, engine, job_id=jid, volume_id=vid)
        summary = db.get_disk_overview(
            volume_id=vid,
            job_id=jid,
            path_prefix=prefix_norm,
        )

        hashed_items = _scope_active_items(
            db,
            volume_id=vid,
            job_id=jid,
            path_prefix=prefix_norm,
            hashed_only=True,
        )
        dup_folders: list[dict[str, Any]] = []
        if hashed_items:
            dup_folders = find_duplicate_folders(hashed_items)
        dup_folders_reclaimable = sum(
            int(g.get("reclaimable_bytes") or 0) for g in dup_folders
        )
        return {
            "job": job,
            "summary": summary,
            "dup_folders_count": len(dup_folders),
            "dup_folders_reclaimable_bytes": dup_folders_reclaimable,
        }

    @router.get("/space-tree")
    def get_disk_space_tree(
        request: Request,
        parent_dir: str = Query(default=""),
        root_path: str = Query(default=""),
        volume_id: str = Query(default=""),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        _cfg, db, _engine, _w = _ctx(request)
        parent_norm = _norm_path(parent_dir)
        root_norm = _norm_path(root_path)
        vid = volume_id.strip()

        tree = db.query_dir_space_tree(
            parent_dir=parent_norm,
            root_path=root_norm,
            volume_id=vid,
            limit=limit,
        )
        if not tree.get("children") and int(tree.get("root_total_bytes") or 0) == 0:
            db.rebuild_dir_stats(volume_id=vid, root_path=root_norm or parent_norm)
            tree = db.query_dir_space_tree(
                parent_dir=parent_norm,
                root_path=root_norm,
                volume_id=vid,
                limit=limit,
            )
        return tree

    @router.get("/large-files")
    def get_disk_large_files(
        request: Request,
        volume_id: str = Query(default=""),
        job_id: str = Query(default=""),
        path_prefix: str = Query(default=""),
        min_size_mb: float = Query(default=0.0, ge=0.0),
        cold_days: int = Query(default=0, ge=0),
        media_kind: str = Query(default=""),
        ext: str = Query(default=""),
        installers_only: bool = Query(default=False),
        large_category: str = Query(default=""),
        risk_level: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        _cfg, db, _engine, _w = _ctx(request)
        lc = large_category.strip().lower()
        rl = risk_level.strip().lower()
        if not lc and not rl:
            res = db.query_large_and_cold_files(
                volume_id=volume_id.strip(),
                job_id=job_id.strip(),
                path_prefix=_norm_path(path_prefix),
                min_size_mb=min_size_mb,
                cold_days=cold_days,
                media_kind=media_kind.strip(),
                ext=ext.strip(),
                installers_only=installers_only,
                limit=limit,
                offset=offset,
            )
            res["items"] = [_assess_large_file(it) for it in res.get("items", [])]
            return res

        # Filter after _assess_large_file (with os.stat fallback) so counts/bytes/pages stay exact.
        res_all = db.query_large_and_cold_files(
            volume_id=volume_id.strip(),
            job_id=job_id.strip(),
            path_prefix=_norm_path(path_prefix),
            min_size_mb=min_size_mb,
            cold_days=cold_days,
            media_kind=media_kind.strip(),
            ext=ext.strip(),
            installers_only=installers_only,
            limit=1_000_000,
            offset=0,
        )
        matched: list[dict[str, Any]] = []
        for it in res_all.get("items", []):
            annotated = _assess_large_file(it)
            if lc and annotated["large_category"] != lc:
                continue
            if rl and annotated["delete_risk"] != rl:
                continue
            matched.append(annotated)
        total_bytes = sum(int(x.get("size_bytes") or 0) for x in matched)
        return {
            "total": len(matched),
            "total_bytes": int(total_bytes),
            "items": matched[offset : offset + limit],
        }

    @router.post("/verify-duplicates")
    def verify_disk_duplicates(
        request: Request,
        body: DiskVerifyDuplicatesRequest,
    ) -> dict[str, Any]:
        _cfg, db, _engine, _w = _ctx(request)
        item_ids = list(dict.fromkeys(x.strip() for x in body.item_ids if x and x.strip()))
        direct_paths = [x.strip() for x in body.paths if x and x.strip()]
        resolved_paths: list[str] = []
        if item_ids:
            by_id = {
                str(it["id"]): it
                for it in db.list_items_by_ids(item_ids)
                if it.get("id")
            }
            for iid in item_ids:
                it = by_id.get(iid)
                if it is None:
                    continue
                p = str(it.get("current_path") or it.get("source_path") or "").strip()
                if p:
                    resolved_paths.append(p)
        resolved_paths.extend(direct_paths)

        seen_keys: set[str] = set()
        unique_paths: list[str] = []
        for p in resolved_paths:
            norm_p = _norm_path(p) or p
            key = os.path.normcase(norm_p)
            if key not in seen_keys:
                seen_keys.add(key)
                unique_paths.append(norm_p)
        if not unique_paths:
            raise HTTPException(
                status_code=400,
                detail="Either item_ids or paths must resolve to at least one file path",
            )
        return verify_duplicate_files_byte_equal(unique_paths)

    @router.get("/duplicates")
    def get_disk_duplicates(
        request: Request,
        volume_id: str = Query(default=""),
        job_id: str = Query(default=""),
        path_prefix: str = Query(default=""),
        phash_threshold: int = Query(default=8, ge=0, le=24),
        min_folder_files: int = Query(default=2, ge=1),
        min_folder_mb: float = Query(default=1.0, ge=0.0),
    ) -> dict[str, Any]:
        _cfg, db, _engine, _w = _ctx(request)
        scoped = _scope_active_items(
            db,
            volume_id=volume_id.strip(),
            job_id=job_id.strip(),
            path_prefix=path_prefix,
            hashed_only=False,
        )
        dismissed = db.get_dismissed_pairs()
        duplicate_folders = find_duplicate_folders(
            scoped,
            min_files=min_folder_files,
            min_bytes=int(min_folder_mb * 1024 * 1024),
        )
        groups = find_duplicate_groups(
            scoped,
            dismissed,
            phash_threshold=phash_threshold,
        )
        folder_reclaimable_bytes = sum(
            int(g.get("reclaimable_bytes") or 0) for g in duplicate_folders
        )
        return {
            "duplicate_folders": duplicate_folders,
            "exact_groups": groups.get("exact_groups", []),
            "near_groups": groups.get("near_groups", []),
            "reclaimable_bytes": int(groups.get("reclaimable_bytes") or 0),
            "folder_reclaimable_bytes": folder_reclaimable_bytes,
        }

    @router.post("/quarantine")
    def quarantine_disk_items(
        request: Request,
        body: DiskQuarantineRequest,
    ) -> dict[str, Any]:
        cfg_store, db, engine, _w = _ctx(request)
        item_ids = list(dict.fromkeys(x.strip() for x in body.item_ids if x and x.strip()))
        dir_paths = list(dict.fromkeys(_norm_path(x) for x in body.dir_paths if x and x.strip()))
        if not item_ids and not dir_paths:
            raise HTTPException(
                status_code=400,
                detail="Either item_ids or dir_paths must be non-empty",
            )

        batch_ids: list[str] = []
        moved = 0
        reclaimed_bytes = 0
        quarantine_paths: list[str] = []
        errors: list[str] = []

        if item_ids:
            size_by_id = {
                str(it["id"]): int(it.get("size_bytes") or 0)
                for it in db.list_items_by_ids(item_ids)
                if it.get("id")
            }
            res_items = quarantine_batch(
                db,
                cfg_store,
                item_ids,
                same_volume=body.same_volume,
            )
            bid = str(res_items.get("batch_id") or "")
            if bid:
                batch_ids.append(bid)
            moved += int(res_items.get("moved", res_items.get("succeeded", 0)) or 0)
            txs = res_items.get("transactions") or []
            if "reclaimed_bytes" in res_items:
                reclaimed_bytes += int(res_items.get("reclaimed_bytes") or 0)
            else:
                reclaimed_bytes += sum(
                    size_by_id.get(str(tx.get("file_item_id") or ""), 0)
                    for tx in txs
                    if tx.get("status") == "applied"
                )
            if res_items.get("quarantine_paths"):
                quarantine_paths.extend(str(p) for p in res_items["quarantine_paths"] if p)
            else:
                for tx in txs:
                    if tx.get("status") == "applied" and tx.get("dst_path"):
                        quarantine_paths.append(str(Path(str(tx["dst_path"])).parent))
            if res_items.get("errors"):
                errors.extend(str(e) for e in res_items["errors"] if e)
            else:
                errors.extend(
                    str(tx.get("error_message") or "")
                    for tx in txs
                    if tx.get("status") == "failed" and tx.get("error_message")
                )

        if dir_paths:
            res_dirs = quarantine_folder_batch(
                db,
                cfg_store,
                dir_paths,
                same_volume=body.same_volume,
            )
            bid = str(res_dirs.get("batch_id") or "")
            if bid:
                batch_ids.append(bid)
            moved += int(res_dirs.get("moved") or 0)
            reclaimed_bytes += int(res_dirs.get("reclaimed_bytes") or 0)
            quarantine_paths.extend(str(p) for p in (res_dirs.get("quarantine_paths") or []) if p)
            errors.extend(str(e) for e in (res_dirs.get("errors") or []) if e)

        result = {
            "batch_id": batch_ids[0] if batch_ids else "",
            "batch_ids": batch_ids,
            "moved": moved,
            "reclaimed_bytes": reclaimed_bytes,
            "quarantine_paths": list(dict.fromkeys(quarantine_paths)),
            "errors": errors,
        }
        engine.events.publish("batch_executed", {**result, "source": "disk_quarantine"})
        return result

    @router.get("/quarantine")
    def list_quarantined_batches(request: Request) -> dict[str, Any]:
        _cfg, db, _engine, _w = _ctx(request)
        return {"batches": db.query_quarantined_batches()}

    @router.post("/quarantine/{batch_id}/trash")
    def trash_disk_quarantine_batch(request: Request, batch_id: str) -> dict[str, Any]:
        cfg_store, db, engine, _w = _ctx(request)
        try:
            res = trash_quarantined_batch(db, cfg_store, batch_id)
        except (FileNotFoundError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        engine.events.publish("batch_executed", {**res, "source": "disk_quarantine_trash"})
        return res

    @router.post("/tag-visual")
    def start_disk_visual_tagging(
        request: Request,
        body: DiskTagVisualRequest,
    ) -> dict[str, Any]:
        _cfg, _db, engine, _w = _ctx(request)
        dir_norm = _norm_path(body.dir_path)
        item_ids = list(dict.fromkeys(x.strip() for x in body.item_ids if x and x.strip()))
        try:
            job = engine.start_branch_visual_tagging(
                dir_path=dir_norm,
                item_ids=item_ids or None,
                media_kind=body.media_kind.strip(),
                max_items=body.max_items,
            )
        except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        attach = getattr(engine, "attach_job_metrics", None)
        return (attach(job) or job) if (isinstance(job, dict) and callable(attach)) else job

    @router.post("/tag-videos")
    def start_disk_video_tagging(
        request: Request,
        body: DiskTagVideosRequest,
    ) -> dict[str, Any]:
        _cfg, _db, engine, _w = _ctx(request)
        dir_norm = _norm_path(body.dir_path)
        item_ids = list(dict.fromkeys(x.strip() for x in body.item_ids if x and x.strip()))
        try:
            job = engine.start_video_content_tagging(
                dir_path=dir_norm,
                item_ids=item_ids or None,
                mode=body.mode,
                max_items=body.max_items,
                force=body.force,
            )
        except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        attach = getattr(engine, "attach_job_metrics", None)
        return (attach(job) or job) if (isinstance(job, dict) and callable(attach)) else job

    return router
