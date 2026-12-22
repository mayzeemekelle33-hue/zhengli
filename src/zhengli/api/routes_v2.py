"""V2 REST API routes: taxonomy presets, disk audit, plan tree diff, and Rulebook v2 studio."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from zhengli.engine.rulebook import (
    export_rulebook,
    get_rule_pack,
    import_rulebook,
    list_rule_packs,
)
from zhengli.engine.rules import simulate_rule
from zhengli.engine.tree_diff import build_plan_tree
from zhengli.scanner.walker import audit_directory
from zhengli.taxonomy import list_taxonomy_presets
from zhengli.utils import is_subpath

TERMINAL_ITEM_STATUSES = ("executed", "trashed", "quarantined")
VALID_CONFLICT_POLICIES = frozenset({"rename_new", "skip", "keep_newer", "keep_larger"})


class DiskAuditRequest(BaseModel):
    source_dir: str = Field(min_length=1)
    recursive: bool = True


class PlanTreeActionRequest(BaseModel):
    item_ids: list[str] = Field(min_length=1)
    action: Literal["approve", "skip", "needs_review", "reassign"]
    category_id: str | None = None
    subcategory_id: str | None = None


class RuleSimulateRequest(BaseModel):
    rule: dict[str, Any] | None = None
    use_all_rules: bool = False
    limit: int = Field(default=200, ge=1, le=2000)


class RuleImportRequest(BaseModel):
    content: str = Field(min_length=1)
    format: Literal["auto", "yaml", "json"] = "auto"
    replace: bool = False


def apply_item_patches(db: Any, patches: list[tuple[str, dict[str, Any]]]) -> int:
    """Apply multiple file item patches in a single DB transaction when bulk API is available."""
    filtered = [(item_id, patch) for item_id, patch in patches if patch]
    if not filtered:
        return 0
    bulk_fn = getattr(db, "update_file_items_bulk", None)
    if callable(bulk_fn):
        res = bulk_fn(filtered)
        return int(res) if res is not None else len(filtered)
    count = 0
    for item_id, patch in filtered:
        db.update_file_item(item_id, **patch)
        count += 1
    return count


def annotate_item_collisions(db: Any, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Populate the transient `collision` flag on pending/approved file items."""
    dup_dests = db.get_pending_destination_collisions()
    for it in items:
        dp = (it.get("destination_path") or "").strip()
        cur = (it.get("current_path") or it.get("source_path") or "").strip()
        is_pending = it.get("status") in ("needs_review", "approved")
        same_as_src = bool(
            dp and cur and os.path.normcase(os.path.abspath(dp)) == os.path.normcase(os.path.abspath(cur))
        )
        disk_exists = bool(is_pending and dp and not same_as_src and os.path.exists(dp))
        it["collision"] = bool(is_pending and dp and (dp.lower() in dup_dests or disk_exists))
    return items


def _resolve_dest_root(
    cfg_store: Any,
    db: Any,
    items: list[dict[str, Any]],
    *,
    job_id: str | None = None,
    validate_against_items: bool = True,
) -> str:
    candidates: list[str] = []
    if job_id:
        job = db.get_job(job_id)
        if job and job.get("dest_root"):
            candidates.append(str(job["dest_root"]))
    else:
        job_ids = {str(it["job_id"]) for it in items if it.get("job_id")}
        if len(job_ids) == 1:
            job = db.get_job(next(iter(job_ids)))
            if job and job.get("dest_root"):
                candidates.append(str(job["dest_root"]))
    settings = cfg_store.load_settings()
    if settings.destination_root:
        candidates.append(str(settings.destination_root))

    if not candidates:
        return ""
    if not validate_against_items:
        return candidates[0]

    dest_paths = [
        str(it.get("destination_path") or "").strip()
        for it in items
        if (it.get("destination_path") or "").strip()
    ]
    if not dest_paths:
        return candidates[0]

    for cand in candidates:
        cand_path = Path(cand)
        if any(is_subpath(Path(dp), cand_path) for dp in dest_paths):
            return cand
    return ""


def build_v2_router() -> APIRouter:
    router = APIRouter(prefix="/api")

    def _ctx(request: Request) -> tuple[Any, Any, Any, Any]:
        s = request.app.state
        return s.config_store, s.db, s.engine, s.watcher

    # ---- Taxonomy Presets ----

    @router.get("/taxonomy/presets")
    def get_taxonomy_presets() -> list[dict[str, Any]]:
        return list_taxonomy_presets()

    # ---- Instant Disk Audit ----

    @router.post("/audit/disk")
    def audit_disk(request: Request, body: DiskAuditRequest) -> dict[str, Any]:
        cfg_store, *_ = _ctx(request)
        raw_dir = body.source_dir.strip()
        if not raw_dir:
            raise HTTPException(status_code=400, detail="source_dir is required")
        src = Path(raw_dir).resolve()
        if not src.exists() or not src.is_dir():
            raise HTTPException(status_code=400, detail=f"Folder does not exist: {src}")
        settings = cfg_store.load_settings()
        try:
            return audit_directory(
                src,
                settings,
                recursive=body.recursive,
                exclude_roots=[cfg_store.data_dir],
            )
        except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    # ---- Plan Tree Diff & Folder-Level Actions ----

    @router.get("/plan/tree")
    def get_plan_tree(
        request: Request,
        status: str | None = Query(default="needs_review,approved"),
        job_id: str | None = Query(default=None),
        volume_id: str | None = Query(default=None),
        category_id: str | None = Query(default=None),
        q: str = Query(default=""),
        limit: int = Query(default=5000, ge=1, le=20000),
    ) -> dict[str, Any]:
        cfg_store, db, *_ = _ctx(request)
        raw_status = (status or "").strip()
        if not raw_status or raw_status.lower() == "all":
            statuses = None
        else:
            statuses = [s.strip() for s in raw_status.split(",") if s.strip()]

        items, _total = db.query_file_items(
            q=q,
            statuses=statuses,
            category_id=category_id or None,
            job_id=job_id or None,
            volume_id=volume_id or None,
            limit=limit,
            offset=0,
        )
        annotate_item_collisions(db, items)
        dest_root = _resolve_dest_root(cfg_store, db, items, job_id=job_id)
        return build_plan_tree(items, dest_root=dest_root)

    @router.post("/plan/tree/action")
    def plan_tree_action(request: Request, body: PlanTreeActionRequest) -> dict[str, Any]:
        cfg_store, db, engine, _watcher = _ctx(request)
        item_ids = list(dict.fromkeys(body.item_ids))
        items = db.list_items_by_ids(item_ids)

        cat_id = ""
        sub_id = ""
        is_sensitive_pair = False
        if body.action == "reassign":
            if not (body.category_id or "").strip():
                raise HTTPException(
                    status_code=400,
                    detail="category_id is required when action is 'reassign'",
                )
            tax = cfg_store.load_taxonomy()
            cat, sub = tax.resolve(body.category_id, body.subcategory_id)
            cat_id = cat.id
            sub_id = sub.id
            is_sensitive_pair = tax.is_sensitive_pair(cat.id, sub.id)

        status_map = {
            "approve": "approved",
            "skip": "skipped",
            "needs_review": "needs_review",
        }

        patches: list[tuple[str, dict[str, Any]]] = []
        for item in items:
            if item.get("status") in TERMINAL_ITEM_STATUSES:
                continue
            if body.action == "reassign":
                patch: dict[str, Any] = {
                    "category_id": cat_id,
                    "subcategory_id": sub_id,
                    "classified_by": "manual",
                }
                if is_sensitive_pair:
                    patch["sensitive"] = True
                patch["destination_path"] = engine.recompute_item_destination({**item, **patch})
                patches.append((item["id"], patch))
            else:
                patches.append((item["id"], {"status": status_map[body.action]}))

        updated = apply_item_patches(db, patches)
        return {"updated": updated, "action": body.action}

    # ---- Rulebook v2 Studio: Simulate, Export, Import, Starter Packs ----

    @router.post("/rules/simulate")
    def simulate_rules_api(request: Request, body: RuleSimulateRequest) -> dict[str, Any]:
        cfg_store, db, *_ = _ctx(request)
        if body.use_all_rules:
            rules = db.list_rules(enabled_only=True)
            if body.rule is not None:
                draft_id = body.rule.get("id")
                merged_rules = [r for r in rules if not draft_id or r.get("id") != draft_id]
                merged_rules.append(body.rule)
                merged_rules.sort(key=lambda r: int(r.get("priority", 100)))
                target_rules: Any = merged_rules
            else:
                target_rules = rules
        else:
            if body.rule is None:
                raise HTTPException(
                    status_code=400,
                    detail="Either 'rule' or 'use_all_rules=true' must be provided",
                )
            target_rules = body.rule

        items, _total = db.query_file_items(
            statuses=["needs_review", "approved", "executed"],
            limit=body.limit,
            offset=0,
        )
        if not items:
            items, _total = db.query_file_items(limit=body.limit, offset=0)

        settings = cfg_store.load_settings()
        tax = cfg_store.load_taxonomy()
        dest_root = _resolve_dest_root(cfg_store, db, items, validate_against_items=False)
        if not dest_root:
            if items and items[0].get("source_path"):
                dest_root = str(Path(items[0]["source_path"]).parent / "_Organized")
            else:
                dest_root = str(cfg_store.data_dir / "_Organized")

        try:
            return simulate_rule(
                target_rules,
                items,
                tax,
                dest_root=dest_root,
                output_lang=settings.output_language,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/rules/export")
    def export_rules_api(
        request: Request,
        fmt: Literal["yaml", "json"] = Query(default="yaml", alias="format"),
    ) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        rules = db.list_rules(enabled_only=False)
        try:
            content = export_rulebook(rules, fmt=fmt)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"format": fmt, "content": content, "count": len(rules)}

    @router.post("/rules/import")
    def import_rules_api(request: Request, body: RuleImportRequest) -> dict[str, Any]:
        _cfg, db, *_ = _ctx(request)
        try:
            parsed_rules = import_rulebook(body.content, fmt=body.format)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if body.replace:
            for existing in db.list_rules(enabled_only=False):
                db.delete_rule(existing["id"])
            existing_names: set[str] = set()
        else:
            existing_names = {r["name"] for r in db.list_rules(enabled_only=False)}

        imported = 0
        skipped = 0
        for rule in parsed_rules:
            name = str(rule.get("name") or "").strip()
            if not name or name in existing_names:
                skipped += 1
                continue
            rule_data = dict(rule)
            rule_data.pop("id", None)
            rule_data["name"] = name
            if rule_data.get("category_id") is None:
                rule_data["category_id"] = ""
            if rule_data.get("subcategory_id") is None:
                rule_data["subcategory_id"] = ""
            db.create_rule(rule_data)
            existing_names.add(name)
            imported += 1

        return {"imported": imported, "skipped": skipped}

    @router.get("/rules/packs")
    def list_rule_packs_api() -> list[dict[str, Any]]:
        return list_rule_packs()

    @router.post("/rules/seed-pack/{pack_id}")
    def seed_rule_pack_api(request: Request, pack_id: str) -> dict[str, Any]:
        cfg_store, db, *_ = _ctx(request)
        tax = cfg_store.load_taxonomy()
        try:
            pack_rules = get_rule_pack(pack_id, tax)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        existing_names = {r["name"] for r in db.list_rules(enabled_only=False)}
        created = 0
        for rule in pack_rules:
            name = str(rule.get("name") or "").strip()
            if not name or name in existing_names:
                continue
            rule_data = dict(rule)
            rule_data.pop("id", None)
            rule_data["name"] = name
            if rule_data.get("category_id") is None:
                rule_data["category_id"] = ""
            if rule_data.get("subcategory_id") is None:
                rule_data["subcategory_id"] = ""
            db.create_rule(rule_data)
            existing_names.add(name)
            created += 1

        return {"created": created, "pack_id": pack_id}

    return router
