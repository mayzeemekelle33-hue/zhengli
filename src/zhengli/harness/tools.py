"""Decoupled OpenAI-JSON-Schema Tool Registry for Zhengli's Local File Agent Harness."""

from __future__ import annotations

import difflib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zhengli.ai.client import LocalAIClient
from zhengli.ai.strategy import ClassificationStrategy, propose_strategy
from zhengli.config import ConfigStore
from zhengli.db.database import Database
from zhengli.engine.dedup import find_duplicate_folders, find_duplicate_groups
from zhengli.engine.rulebook import _validate_and_normalize_rule
from zhengli.engine.rules import simulate_rule
from zhengli.harness.batch_extract import batch_extract_structured_files
from zhengli.harness.readers import (
    TEXT_LIKE_EXTS,
    compare_two_documents,
    inspect_visual_file,
    query_spreadsheet_file,
    read_document_file,
    read_text_bounded,
    search_inside_candidate_files,
)
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.skills import load_skill_content
from zhengli.harness.types import Citation, ToolSpec
from zhengli.scanner.walker import classify_media_kind
from zhengli.utils import is_subpath, normalize_ext, to_long_path, unique_destination_path


@dataclass
class ToolContext:
    """Mutable per-turn execution context passed into every tool handler."""

    db: Database
    config_store: ConfigStore
    engine: Any
    client: LocalAIClient
    session: dict[str, Any]
    scope: ScopeGuard
    citations: list[Citation] = field(default_factory=list)
    _citation_keys: dict[str, int] = field(default_factory=dict)
    created_proposals: list[dict[str, Any]] = field(default_factory=list)
    sensitive_blocks: list[dict[str, Any]] = field(default_factory=list)
    on_plan_update: Callable[[list[dict[str, Any]]], None] | None = None
    on_batch_progress: Callable[[int, int, str], None] | None = None
    mcp_manager: Any = None

    def add_citation(
        self,
        *,
        ref: str,
        item: dict[str, Any] | None = None,
        path: Path | None = None,
        location: str = "",
    ) -> int:
        key = str((item or {}).get("id") or os.path.normcase(os.path.abspath(str(path or ref))))
        if key in self._citation_keys:
            return self._citation_keys[key]

        vols = {v["volume_id"]: v for v in self.db.list_volumes()}
        vid = str((item or {}).get("volume_id") or "")
        vol = vols.get(vid) if vid else None
        p_str = str((item or {}).get("current_path") or path or ref)
        name = str((item or {}).get("original_name") or (Path(p_str).name if p_str else ref))
        media_kind = str((item or {}).get("media_kind") or (classify_media_kind(Path(p_str).suffix) if p_str else ""))
        idx = len(self.citations) + 1
        cit = Citation(
            index=idx,
            ref=str((item or {}).get("id") or p_str),
            item_id=str((item or {}).get("id") or ""),
            name=name,
            path=p_str,
            media_kind=media_kind,
            size_bytes=int((item or {}).get("size_bytes") or 0),
            volume_id=vid,
            volume_label=str((vol or {}).get("label") or ""),
            mount_letter=str((vol or {}).get("last_mount_letter") or ""),
            is_online=bool(vol.get("is_online", True)) if vol else True,
            sensitive=bool((item or {}).get("sensitive", False)),
            location=location,
        )
        self.citations.append(cit)
        self._citation_keys[key] = idx
        return idx

    def record_sensitive_block(self, block: dict[str, Any]) -> None:
        key = f"{block.get('item_id','')}|{block.get('path','')}"
        for existing in self.sensitive_blocks:
            if f"{existing.get('item_id','')}|{existing.get('path','')}" == key:
                return
        self.sensitive_blocks.append(block)


def _compact_item_summary(
    item: dict[str, Any],
    scope: ScopeGuard,
    vols_by_id: dict[str, dict[str, Any]],
    *,
    cite_idx: int | None = None,
) -> dict[str, Any]:
    safe = scope.scrub_item_if_sensitive(item)
    vid = str(safe.get("volume_id") or "")
    vol = vols_by_id.get(vid) if vid else None
    meta = safe.get("metadata") if isinstance(safe.get("metadata"), dict) else {}
    return {
        "cite": cite_idx,
        "item_id": safe.get("id", ""),
        "name": safe.get("original_name", ""),
        "path": safe.get("current_path", ""),
        "ext": safe.get("ext", ""),
        "media_kind": safe.get("media_kind", ""),
        "size_bytes": int(safe.get("size_bytes") or 0),
        "category_id": safe.get("category_id", ""),
        "subcategory_id": safe.get("subcategory_id", ""),
        "tags": safe.get("tags", []),
        "width": safe.get("width"),
        "height": safe.get("height"),
        "duration_sec": safe.get("duration_sec"),
        "captured_at": safe.get("captured_at") or "",
        "orientation": meta.get("orientation") or "",
        "resolution_tier": meta.get("resolution_tier") or "",
        "has_alpha": meta.get("has_alpha"),
        "volume_id": vid,
        "volume_label": (vol or {}).get("label", ""),
        "is_online": bool((vol or {}).get("is_online", True)),
        "sensitive": bool(safe.get("sensitive", False)),
        "sensitive_masked": bool(safe.get("sensitive_masked", False)),
        "caption": str(safe.get("caption") or "")[:180],
        "ocr_preview": str(safe.get("ocr_text") or "")[:180],
        "doc_preview": str(safe.get("doc_snippet") or "")[:180],
    }


def _scan_attached_ad_hoc(
    scope: ScopeGuard,
    *,
    q: str = "",
    media_kind: str = "",
    ext: str = "",
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Find non-indexed files inside explicitly attached paths."""
    attached = scope.attached_paths()
    if not attached:
        return []
    norm_ext = normalize_ext(ext) if ext else ""
    q_low = q.strip().lower()
    results: list[dict[str, Any]] = []

    def _visit_file(fp: Path) -> None:
        if len(results) >= limit or scope.is_blocked_system_path(fp):
            return
        try:
            st = os.stat(to_long_path(fp))
        except OSError:
            return
        fext = normalize_ext(fp.suffix)
        kind = classify_media_kind(fext)
        if media_kind and kind != media_kind:
            return
        if norm_ext and fext != norm_ext:
            return
        if q_low and q_low not in fp.name.lower() and q_low not in str(fp).lower():
            return
        is_sens = scope.is_sensitive(fp, None)
        results.append(
            {
                "id": "",
                "original_name": fp.name,
                "current_path": str(fp),
                "ext": fext,
                "media_kind": kind,
                "size_bytes": int(st.st_size),
                "mtime_ns": int(st.st_mtime_ns),
                "category_id": "",
                "subcategory_id": "",
                "tags": [],
                "sensitive": is_sens,
                "sensitive_masked": (
                    bool(getattr(scope, "_mask_sensitive", False))
                    and is_sens
                    and not scope.is_sensitive_unlocked(path=fp)
                ),
                "caption": "",
                "ocr_text": "",
                "doc_snippet": "",
                "ad_hoc": True,
            }
        )

    for ap in attached:
        if os.path.isfile(to_long_path(ap)):
            _visit_file(ap)
        elif os.path.isdir(to_long_path(ap)):
            for root, dirs, files in os.walk(to_long_path(ap)):
                dirs[:] = [
                    d
                    for d in dirs
                    if not d.startswith(".")
                    and d.lower() not in {"$recycle.bin", "system volume information", "node_modules", ".git"}
                ]
                for fn in files:
                    _visit_file(Path(root) / fn)
                    if len(results) >= limit:
                        break
                if len(results) >= limit:
                    break
    return results


# ---- Read-Only Tool Handlers ----


def _tool_search_files(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    q = str(args.get("query") or "").strip()
    media_kind = str(args.get("media_kind") or "").strip() or None
    ext_filter = normalize_ext(str(args.get("ext") or "")) if args.get("ext") else ""
    category_id = str(args.get("category_id") or "").strip() or None
    volume_id = str(args.get("volume_id") or "").strip() or None
    tag_filter = str(args.get("tag") or "").strip().lower()
    orientation = str(args.get("orientation") or "").strip() or None
    res_tier = str(args.get("resolution_tier") or "").strip().lower()
    has_alpha = args.get("has_alpha")
    online_only = bool(args.get("online_only", False))
    path_prefix = str(args.get("path_prefix") or "").strip()
    min_mb = args.get("min_size_mb")
    max_mb = args.get("max_size_mb")
    date_from = str(args.get("date_from") or "").strip() or None
    date_to = str(args.get("date_to") or "").strip() or None
    limit = max(1, min(50, int(args.get("limit") or 20)))

    allowed_vols = set(ctx.scope.session_volume_ids())
    if volume_id and allowed_vols and volume_id not in allowed_vols:
        return {"ok": False, "error": f"当前会话作用域未包含硬盘 {volume_id}"}

    vols_by_id = {v["volume_id"]: v for v in ctx.db.list_volumes()}

    # Pull extra candidates when doing post-filtering in Python
    fetch_limit = min(400, max(limit * 4, 80))
    rows, total_db = ctx.db.query_file_items(
        q=q,
        media_kind=media_kind,
        category_id=category_id,
        volume_id=volume_id,
        date_from=date_from,
        date_to=date_to,
        orientation=orientation,
        has_alpha=bool(has_alpha) if has_alpha is not None else None,
        limit=fetch_limit,
        offset=0,
    )

    filtered: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for it in rows:
        if it.get("status") == "trashed":
            continue
        vid = str(it.get("volume_id") or "")
        if allowed_vols and vid not in allowed_vols:
            continue
        if online_only and vid and not (vols_by_id.get(vid) or {}).get("is_online", True):
            continue
        if ext_filter and normalize_ext(str(it.get("ext") or "")) != ext_filter:
            continue
        sz = int(it.get("size_bytes") or 0)
        if min_mb is not None and sz < float(min_mb) * 1024 * 1024:
            continue
        if max_mb is not None and sz > float(max_mb) * 1024 * 1024:
            continue
        if tag_filter:
            tags = [str(t).lower() for t in (it.get("tags") or [])]
            if not any(tag_filter in tg for tg in tags):
                continue
        if res_tier:
            meta = it.get("metadata") or {}
            if str(meta.get("resolution_tier") or "").lower() != res_tier:
                continue
        cur_p = str(it.get("current_path") or "")
        if path_prefix and not is_subpath(Path(cur_p), Path(path_prefix)):
            continue
        seen_paths.add(os.path.normcase(os.path.abspath(cur_p)))
        filtered.append(it)

    # Also inspect attached ad-hoc paths if scope allows
    if not volume_id and not category_id:
        for ad in _scan_attached_ad_hoc(
            ctx.scope,
            q=q,
            media_kind=media_kind or "",
            ext=ext_filter,
            limit=limit,
        ):
            ad_key = os.path.normcase(os.path.abspath(ad["current_path"]))
            if ad_key in seen_paths:
                continue
            if path_prefix and not is_subpath(Path(ad["current_path"]), Path(path_prefix)):
                continue
            sz = int(ad.get("size_bytes") or 0)
            if min_mb is not None and sz < float(min_mb) * 1024 * 1024:
                continue
            if max_mb is not None and sz > float(max_mb) * 1024 * 1024:
                continue
            filtered.append(ad)

    items_out: list[dict[str, Any]] = []
    for it in filtered[:limit]:
        cite_idx = ctx.add_citation(ref=str(it.get("id") or it.get("current_path")), item=it)
        items_out.append(_compact_item_summary(it, ctx.scope, vols_by_id, cite_idx=cite_idx))

    return {
        "ok": True,
        "returned": len(items_out),
        "matched_candidates": len(filtered),
        "db_total": total_db,
        "items": items_out,
    }


def _tool_aggregate_library(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    group_by = str(args.get("group_by") or "media_kind").strip().lower()
    volume_id = str(args.get("volume_id") or "").strip() or None
    media_kind = str(args.get("media_kind") or "").strip() or None
    include_top_n = max(0, min(50, int(args.get("top_largest") or 10)))
    include_dups = bool(args.get("include_duplicates", False))

    allowed_vols = set(ctx.scope.session_volume_ids())
    vols_by_id = {v["volume_id"]: v for v in ctx.db.list_volumes()}

    items = [it for it in ctx.db.export_all_items() if it.get("status") != "trashed"]
    if volume_id:
        items = [it for it in items if it.get("volume_id") == volume_id]
    elif allowed_vols:
        items = [it for it in items if it.get("volume_id") in allowed_vols]
    if media_kind:
        items = [it for it in items if it.get("media_kind") == media_kind]

    buckets: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for it in items:
        sz = int(it.get("size_bytes") or 0)
        total_bytes += sz
        vid = str(it.get("volume_id") or "")
        meta = it.get("metadata") if isinstance(it.get("metadata"), dict) else {}

        if group_by == "volume":
            vol = vols_by_id.get(vid)
            key = f"{(vol or {}).get('label') or '本机默认'} ({(vol or {}).get('last_mount_letter') or vid or '-'})"
        elif group_by == "category":
            key = str(it.get("category_id") or "uncategorized")
        elif group_by == "ext":
            key = str(it.get("ext") or "(无扩展名)")
        elif group_by == "resolution_tier":
            key = str(meta.get("resolution_tier") or "unknown")
        elif group_by == "year_month":
            dt_str = str(it.get("captured_at") or "")
            if len(dt_str) >= 7:
                key = dt_str[:7].replace(":", "-")
            else:
                mtime_ns = int(it.get("mtime_ns") or 0)
                if mtime_ns > 0:
                    key = datetime.fromtimestamp(mtime_ns / 1e9, tz=UTC).strftime("%Y-%m")
                else:
                    key = "unknown"
        else:
            key = str(it.get("media_kind") or "other")

        b = buckets.setdefault(key, {"group": key, "count": 0, "total_bytes": 0})
        b["count"] += 1
        b["total_bytes"] += sz

    groups_sorted = sorted(buckets.values(), key=lambda x: x["total_bytes"], reverse=True)
    for g in groups_sorted:
        g["total_gb"] = round(g["total_bytes"] / (1024**3), 3)
        g["total_mb"] = round(g["total_bytes"] / (1024**2), 2)

    out: dict[str, Any] = {
        "ok": True,
        "group_by": group_by,
        "total_files": len(items),
        "total_bytes": total_bytes,
        "total_gb": round(total_bytes / (1024**3), 3),
        "groups": groups_sorted[:60],
    }

    if include_top_n > 0:
        largest = sorted(items, key=lambda x: int(x.get("size_bytes") or 0), reverse=True)[:include_top_n]
        top_list = []
        for it in largest:
            c_idx = ctx.add_citation(ref=str(it["id"]), item=it)
            top_list.append(_compact_item_summary(it, ctx.scope, vols_by_id, cite_idx=c_idx))
        out["top_largest"] = top_list

    if include_dups:
        dup_info = find_duplicate_groups(items, ctx.db.get_dismissed_pairs())
        out["duplicates_summary"] = {
            "exact_groups": len(dup_info.get("exact_groups") or []),
            "near_groups": len(dup_info.get("near_groups") or []),
            "reclaimable_bytes": int(dup_info.get("reclaimable_bytes") or 0),
            "reclaimable_gb": round(int(dup_info.get("reclaimable_bytes") or 0) / (1024**3), 3),
        }

    return out


def _tool_list_volumes_and_folders(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    directory = str(args.get("directory") or "").strip()
    vols = ctx.db.list_volumes()
    allowed_vols = set(ctx.scope.session_volume_ids())
    vol_rows = []
    for v in vols:
        if allowed_vols and v["volume_id"] not in allowed_vols:
            continue
        vol_rows.append(
            {
                "volume_id": v["volume_id"],
                "label": v["label"],
                "last_mount_letter": v["last_mount_letter"],
                "is_online": v["is_online"],
                "files_indexed": v["files_indexed"],
                "indexed_bytes": v["indexed_bytes"],
                "free_bytes": v["free_bytes"],
                "total_bytes": v["total_bytes"],
                "default_archive_mode": v["default_archive_mode"],
                "has_active_strategy": bool(v.get("active_strategy")),
            }
        )

    out: dict[str, Any] = {
        "ok": True,
        "volumes": vol_rows,
        "watched_folders": [w["source_dir"] for w in ctx.db.list_watched_folders()],
        "attached_paths": [str(p) for p in ctx.scope.attached_paths()],
        "allowed_roots": [str(r) for r in ctx.scope.allowed_roots()],
    }

    if directory:
        target = Path(os.path.abspath(directory))
        ok, err = ctx.scope.is_path_allowed(target)
        if not ok:
            out["directory_error"] = err
        elif not os.path.isdir(to_long_path(target)):
            out["directory_error"] = f"目录不存在：{target}"
        else:
            entries = []
            try:
                for ent in sorted(os.scandir(to_long_path(target)), key=lambda e: (not e.is_dir(), e.name.lower()))[:150]:
                    try:
                        st = ent.stat(follow_symlinks=False)
                        entries.append(
                            {
                                "name": ent.name,
                                "path": str(target / ent.name),
                                "is_dir": ent.is_dir(follow_symlinks=False),
                                "size_bytes": 0 if ent.is_dir(follow_symlinks=False) else int(st.st_size),
                            }
                        )
                    except OSError:
                        continue
                out["directory_entries"] = entries
            except OSError as exc:
                out["directory_error"] = str(exc)
    return out


def _tool_semantic_search_files(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Read-only hybrid multimodal semantic search (SigLIP2 + BGE-small-zh + FTS5 RRF)."""
    from zhengli.ai.semantic_engine import get_shared_semantic_engine
    from zhengli.engine.semantic_search import hybrid_search

    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query 不能为空"}
    mode = str(args.get("mode") or "hybrid").strip().lower()
    if mode not in ("hybrid", "visual", "document"):
        mode = "hybrid"
    raw_prefix = str(args.get("path_prefix") or "").strip()
    norm_prefix = os.path.realpath(os.path.abspath(raw_prefix)) if raw_prefix else ""
    if norm_prefix:
        ok, err = ctx.scope.is_path_allowed(Path(norm_prefix))
        if not ok:
            return {"ok": False, "error": err}
    media_kind = str(args.get("media_kind") or "").strip()
    limit = max(1, min(40, int(args.get("limit") or 15)))

    sem_eng = getattr(ctx.engine, "semantic_engine", None) or get_shared_semantic_engine(ctx.config_store)
    res = hybrid_search(
        ctx.db,
        sem_eng,
        query,
        mode=mode,
        path_prefix=norm_prefix,
        media_kind=media_kind,
        limit=max(limit * 3, 30),
    )
    vols_by_id = {v["volume_id"]: v for v in ctx.db.list_volumes()}
    allowed_vols = set(ctx.scope.session_volume_ids())
    unlocked = set(str(x) for x in (ctx.session.get("unlocked_sensitive") or []))
    mask_sensitive = bool(getattr(ctx.scope, "_mask_sensitive", False))

    hits_out: list[dict[str, Any]] = []
    for it in res.get("hits") or []:
        vid = str(it.get("volume_id") or "")
        if allowed_vols and vid and vid not in allowed_vols:
            continue
        fp = str(it.get("current_path") or it.get("source_path") or "")
        if not fp:
            continue
        ok, _err = ctx.scope.is_path_allowed(Path(fp))
        if not ok:
            continue
        iid = str(it.get("id") or "")
        is_sens = bool(it.get("sensitive"))
        masked = mask_sensitive and is_sens and iid not in unlocked and fp not in unlocked
        cite_idx = ctx.add_citation(ref=iid or fp, path=Path(fp))
        vol = vols_by_id.get(vid) or {}
        hits_out.append(
            {
                "cite": cite_idx,
                "id": iid,
                "name": it.get("original_name") or Path(fp).name,
                "path": fp,
                "volume": vol.get("last_mount_letter") or vol.get("label") or "",
                "media_kind": it.get("media_kind") or "",
                "category_id": it.get("category_id") or "",
                "subcategory_id": it.get("subcategory_id") or "",
                "sensitive": is_sens,
                "masked": masked,
                "match_reasons": it.get("match_reasons") or [],
                "rrf_score": it.get("rrf_score"),
                "visual_score": it.get("visual_score"),
                "doc_score": it.get("doc_score"),
                "matched_snippet": "[敏感文件已脱敏，需用户解锁后读取]" if masked else str(it.get("matched_snippet") or "")[:240],
                "caption": "[已脱敏]" if masked else str(it.get("caption") or "")[:160],
                "tags": [] if masked else list(it.get("tags") or [])[:8],
            }
        )
        if len(hits_out) >= limit:
            break

    return {
        "ok": True,
        "query": query,
        "mode": mode,
        "degraded_to_keyword": bool(res.get("degraded_to_keyword")),
        "channels_used": res.get("channels_used") or [],
        "total": len(hits_out),
        "hits": hits_out,
    }


def _tool_query_disk_space_tree(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    raw_parent = str(args.get("parent_dir") or "").strip()
    raw_root = str(args.get("root_path") or "").strip()
    volume_id = str(args.get("volume_id") or "").strip()
    limit = max(1, min(100, int(args.get("limit") or 50)))

    allowed_vols = set(ctx.scope.session_volume_ids())
    if volume_id and allowed_vols and volume_id not in allowed_vols:
        return {"ok": False, "error": f"当前会话作用域未包含硬盘 {volume_id}"}

    norm_parent = os.path.realpath(os.path.abspath(raw_parent)) if raw_parent else ""
    norm_root = os.path.realpath(os.path.abspath(raw_root)) if raw_root else ""
    for candidate in (norm_parent, norm_root):
        if candidate:
            ok, err = ctx.scope.is_path_allowed(Path(candidate))
            if not ok:
                return {"ok": False, "error": err}

    tree = ctx.db.query_dir_space_tree(
        parent_dir=norm_parent,
        root_path=norm_root,
        volume_id=volume_id,
        limit=limit,
    )
    if not (tree.get("children") or []) and int(tree.get("root_total_bytes") or 0) == 0:
        ctx.db.rebuild_dir_stats(volume_id=volume_id, root_path=norm_root or norm_parent)
        tree = ctx.db.query_dir_space_tree(
            parent_dir=norm_parent,
            root_path=norm_root,
            volume_id=volume_id,
            limit=limit,
        )

    children_out: list[dict[str, Any]] = []
    for child in tree.get("children") or []:
        c_path_str = str(child.get("dir_path") or "")
        if not c_path_str or ctx.scope.is_blocked_system_path(Path(c_path_str)):
            continue
        cite_idx = ctx.add_citation(ref=c_path_str, path=Path(c_path_str))
        children_out.append(
            {
                "cite": cite_idx,
                "dir_path": c_path_str,
                "name": child.get("name") or Path(c_path_str).name,
                "depth": int(child.get("depth") or 0),
                "file_count": int(child.get("file_count") or 0),
                "direct_file_count": int(child.get("direct_file_count") or 0),
                "total_bytes": int(child.get("total_bytes") or 0),
                "total_mb": round(int(child.get("total_bytes") or 0) / (1024**2), 2),
                "percent": float(child.get("percent") or 0.0),
            }
        )

    vols_by_id = {v["volume_id"]: v for v in ctx.db.list_volumes()}
    top_files_out: list[dict[str, Any]] = []
    for it in (tree.get("direct_top_files") or [])[:20]:
        f_path = str(it.get("current_path") or it.get("source_path") or "")
        if f_path and ctx.scope.is_blocked_system_path(Path(f_path)):
            continue
        cite_idx = ctx.add_citation(ref=str(it.get("id") or f_path), item=it)
        top_files_out.append(_compact_item_summary(it, ctx.scope, vols_by_id, cite_idx=cite_idx))

    root_bytes = int(tree.get("root_total_bytes") or 0)
    return {
        "ok": True,
        "parent_dir": str(tree.get("parent_dir") or norm_parent or norm_root),
        "root_total_bytes": root_bytes,
        "root_total_gb": round(root_bytes / (1024**3), 3),
        "children": children_out,
        "direct_top_files": top_files_out,
    }


def _tool_find_duplicate_folders(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    volume_id = str(args.get("volume_id") or "").strip()
    raw_prefix = str(args.get("path_prefix") or "").strip()
    min_files = max(1, int(args.get("min_files") or 2))
    min_mb = max(0.0, float(args.get("min_mb") if args.get("min_mb") is not None else 1.0))
    limit = max(1, min(50, int(args.get("limit") or 20)))

    allowed_vols = set(ctx.scope.session_volume_ids())
    if volume_id and allowed_vols and volume_id not in allowed_vols:
        return {"ok": False, "error": f"当前会话作用域未包含硬盘 {volume_id}"}

    norm_prefix = os.path.realpath(os.path.abspath(raw_prefix)) if raw_prefix else ""
    if norm_prefix:
        ok, err = ctx.scope.is_path_allowed(Path(norm_prefix))
        if not ok:
            return {"ok": False, "error": err}

    items: list[dict[str, Any]] = []
    prefix_path = Path(norm_prefix) if norm_prefix else None
    for it in ctx.db.export_all_items():
        if it.get("status") in ("trashed", "quarantined"):
            continue
        vid = str(it.get("volume_id") or "")
        if volume_id and vid != volume_id:
            continue
        if allowed_vols and vid not in allowed_vols:
            continue
        cur_str = str(it.get("current_path") or it.get("source_path") or "")
        if not cur_str:
            continue
        cur_norm = Path(os.path.realpath(os.path.abspath(cur_str)))
        if ctx.scope.is_blocked_system_path(cur_norm):
            continue
        if prefix_path is not None and not is_subpath(cur_norm, prefix_path):
            continue
        items.append(it)

    groups = find_duplicate_folders(
        items,
        min_files=min_files,
        min_bytes=int(min_mb * 1024 * 1024),
    )
    total_reclaimable = sum(int(g.get("reclaimable_bytes") or 0) for g in groups)

    out_groups: list[dict[str, Any]] = []
    for g in groups[:limit]:
        keep_dir = str(g.get("keep_dir") or "")
        cite_idx = ctx.add_citation(ref=keep_dir, path=Path(keep_dir)) if keep_dir else None
        dirs_compact = []
        for d in g.get("dirs") or []:
            dp = str(d.get("dir_path") or "")
            d_cite = ctx.add_citation(ref=dp, path=Path(dp)) if dp else None
            dirs_compact.append(
                {
                    "cite": d_cite,
                    "dir_path": dp,
                    "file_count": int(d.get("file_count") or 0),
                    "total_bytes": int(d.get("total_bytes") or 0),
                    "total_mb": round(int(d.get("total_bytes") or 0) / (1024**2), 2),
                }
            )
        out_groups.append(
            {
                "group_id": g.get("group_id", ""),
                "folder_name": g.get("folder_name", ""),
                "file_count": int(g.get("file_count") or 0),
                "total_bytes": int(g.get("total_bytes") or 0),
                "reclaimable_bytes": int(g.get("reclaimable_bytes") or 0),
                "reclaimable_mb": round(int(g.get("reclaimable_bytes") or 0) / (1024**2), 2),
                "keep_dir": keep_dir,
                "cite": cite_idx,
                "dirs": dirs_compact,
            }
        )

    return {
        "ok": True,
        "group_count": len(groups),
        "returned": len(out_groups),
        "total_reclaimable_bytes": total_reclaimable,
        "total_reclaimable_gb": round(total_reclaimable / (1024**3), 3),
        "groups": out_groups,
    }


def _tool_get_file_details(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    refs = list(args.get("refs") or [])
    if not refs and args.get("ref"):
        refs = [args["ref"]]
    if not refs:
        return {"ok": False, "error": "请提供至少一个文件 item_id 或路径。"}

    vols_by_id = {v["volume_id"]: v for v in ctx.db.list_volumes()}
    details: list[dict[str, Any]] = []
    for ref in refs[:10]:
        item, path, err = ctx.scope.resolve_ref(str(ref), require_exists_on_disk=False)
        if err and item is None:
            details.append({"ref": ref, "ok": False, "error": err})
            continue
        if item is not None:
            cite_idx = ctx.add_citation(ref=str(item["id"]), item=item)
            safe = ctx.scope.scrub_item_if_sensitive(item)
            vid = str(safe.get("volume_id") or "")
            vol = vols_by_id.get(vid) if vid else None
            details.append(
                {
                    "ok": True,
                    "cite": cite_idx,
                    "item_id": safe["id"],
                    "name": safe["original_name"],
                    "path": safe["current_path"],
                    "ext": safe["ext"],
                    "media_kind": safe["media_kind"],
                    "size_bytes": safe["size_bytes"],
                    "category_id": safe["category_id"],
                    "subcategory_id": safe["subcategory_id"],
                    "tags": safe["tags"],
                    "metadata": safe.get("metadata", {}),
                    "caption": safe.get("caption", ""),
                    "ocr_text": safe.get("ocr_text", ""),
                    "doc_snippet": safe.get("doc_snippet", ""),
                    "sensitive": safe.get("sensitive", False),
                    "sensitive_masked": safe.get("sensitive_masked", False),
                    "volume_label": (vol or {}).get("label", ""),
                    "is_online": bool((vol or {}).get("is_online", True)),
                }
            )
        elif path is not None:
            lp = to_long_path(path)
            st = os.stat(lp) if os.path.exists(lp) else None
            cite_idx = ctx.add_citation(ref=str(path), path=path)
            is_sens = ctx.scope.is_sensitive(path, None)
            details.append(
                {
                    "ok": True,
                    "cite": cite_idx,
                    "item_id": "",
                    "name": path.name,
                    "path": str(path),
                    "ext": normalize_ext(path.suffix),
                    "media_kind": classify_media_kind(path.suffix),
                    "size_bytes": int(st.st_size) if st else 0,
                    "sensitive": is_sens,
                    "exists": st is not None,
                }
            )
    return {"ok": True, "files": details}


def _tool_read_document(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    ref = str(args.get("ref") or "").strip()
    item, path, err = ctx.scope.resolve_ref(ref, require_exists_on_disk=True)
    if err or path is None:
        return {"ok": False, "error": err or "无法解析文件路径"}
    block = ctx.scope.check_sensitive_block(item=item, path=path)
    if block:
        ctx.record_sensitive_block(block)
        return block

    cite_idx = ctx.add_citation(
        ref=str((item or {}).get("id") or path),
        item=item,
        path=path,
        location=f"p.{args.get('page_start', 1)}-{args.get('page_end', 5)}"
        if normalize_ext(path.suffix) in {".pdf", ".pptx"}
        else f"L{args.get('line_start', 1)}-{args.get('line_end', 200)}",
    )
    res = read_document_file(
        path,
        page_start=int(args.get("page_start") or 1),
        page_end=int(args.get("page_end") or 5),
        line_start=int(args.get("line_start") or 1),
        line_end=int(args.get("line_end") or 200),
        max_chars=int(args.get("max_chars") or 5500),
    )
    res["cite"] = cite_idx
    return res


def _tool_query_spreadsheet(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    ref = str(args.get("ref") or "").strip()
    item, path, err = ctx.scope.resolve_ref(ref, require_exists_on_disk=True)
    if err or path is None:
        return {"ok": False, "error": err or "无法解析表格路径"}
    block = ctx.scope.check_sensitive_block(item=item, path=path)
    if block:
        ctx.record_sensitive_block(block)
        return block

    cite_idx = ctx.add_citation(ref=str((item or {}).get("id") or path), item=item, path=path)
    res = query_spreadsheet_file(
        path,
        sheet=args.get("sheet"),
        filters=args.get("filters"),
        group_by=args.get("group_by"),
        agg_col=args.get("agg_col"),
        agg_fn=args.get("agg_fn"),
        row_start=int(args.get("row_start") or 1),
        limit=int(args.get("limit") or 50),
    )
    res["cite"] = cite_idx
    return res


def _tool_search_inside_files(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    refs = list(args.get("refs") or [])
    is_regex = bool(args.get("is_regex", False))

    candidates: list[tuple[str, Path]] = []
    skipped_sensitive: list[str] = []
    skipped_offline: list[str] = []

    if refs:
        for r in refs[:25]:
            item, path, err = ctx.scope.resolve_ref(str(r), require_exists_on_disk=True)
            if err or path is None:
                if item and err and "离线" in err:
                    skipped_offline.append(str(item.get("original_name") or r))
                continue
            block = ctx.scope.check_sensitive_block(item=item, path=path)
            if block:
                ctx.record_sensitive_block(block)
                skipped_sensitive.append(str(block.get("name") or path.name))
                continue
            ctx.add_citation(ref=str((item or {}).get("id") or path), item=item, path=path)
            candidates.append((str((item or {}).get("id") or path), path))
    else:
        allowed_vols = set(ctx.scope.session_volume_ids())
        rows, _ = ctx.db.query_file_items(limit=120, offset=0)
        for it in rows:
            if it.get("status") == "trashed":
                continue
            if allowed_vols and it.get("volume_id") not in allowed_vols:
                continue
            if it.get("media_kind") not in ("document", "code_data"):
                continue
            p = Path(it["current_path"])
            if ctx.scope.check_volume_online(it):
                skipped_offline.append(it["original_name"])
                continue
            block = ctx.scope.check_sensitive_block(item=it, path=p)
            if block:
                skipped_sensitive.append(it["original_name"])
                continue
            if os.path.isfile(to_long_path(p)):
                candidates.append((it["id"], p))
                if len(candidates) >= 20:
                    break
        for ad in _scan_attached_ad_hoc(ctx.scope, limit=20):
            p = Path(ad["current_path"])
            block = ctx.scope.check_sensitive_block(path=p)
            if block:
                skipped_sensitive.append(p.name)
                continue
            candidates.append((str(p), p))

    res = search_inside_candidate_files(query, candidates, is_regex=is_regex)
    if skipped_sensitive:
        res["skipped_sensitive"] = skipped_sensitive
    if skipped_offline:
        res["skipped_offline"] = skipped_offline
    return res


def _tool_inspect_visual(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    ref = str(args.get("ref") or "").strip()
    question = str(args.get("question") or "请描述画面内容、主要主体与图片上的关键文字信息。").strip()
    page = args.get("page")

    item, path, err = ctx.scope.resolve_ref(ref, require_exists_on_disk=True)
    if err or path is None:
        return {"ok": False, "error": err or "无法解析图像路径"}
    block = ctx.scope.check_sensitive_block(item=item, path=path)
    if block:
        ctx.record_sensitive_block(block)
        return block

    cite_idx = ctx.add_citation(
        ref=str((item or {}).get("id") or path),
        item=item,
        path=path,
        location=f"p.{page}" if page else "",
    )
    res = inspect_visual_file(
        ctx.client,
        path,
        question,
        page=int(page) if page is not None else None,
        sidecars=item.get("sidecars") if item else None,
    )
    res["cite"] = cite_idx
    return res


def _tool_compare_documents(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    ref_a = str(args.get("ref_a") or "").strip()
    ref_b = str(args.get("ref_b") or "").strip()
    item_a, path_a, err_a = ctx.scope.resolve_ref(ref_a, require_exists_on_disk=True)
    if err_a or path_a is None:
        return {"ok": False, "error": f"文件 A 不可读取：{err_a}"}
    item_b, path_b, err_b = ctx.scope.resolve_ref(ref_b, require_exists_on_disk=True)
    if err_b or path_b is None:
        return {"ok": False, "error": f"文件 B 不可读取：{err_b}"}

    for it, p in ((item_a, path_a), (item_b, path_b)):
        block = ctx.scope.check_sensitive_block(item=it, path=p)
        if block:
            ctx.record_sensitive_block(block)
            return block

    cite_a = ctx.add_citation(ref=str((item_a or {}).get("id") or path_a), item=item_a, path=path_a)
    cite_b = ctx.add_citation(ref=str((item_b or {}).get("id") or path_b), item=item_b, path=path_b)
    res = compare_two_documents(path_a, path_b)
    res["cite_a"] = cite_a
    res["cite_b"] = cite_b
    return res


# ---- Write-Proposal Tool Handlers (NEVER touch disk directly) ----


def _tool_propose_file_operations(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    raw_ops = list(args.get("operations") or [])
    title = str(args.get("title") or "文件整理与变更提案").strip()
    summary = str(args.get("summary") or "").strip()
    if not raw_ops:
        return {"ok": False, "error": "operations 列表不能为空。"}

    validated_ops: list[dict[str, Any]] = []
    preview_rows: list[dict[str, str]] = []
    errors: list[str] = []
    quarantine_root = ctx.config_store.data_dir / "quarantine"

    for op in raw_ops[:200]:
        if not isinstance(op, dict):
            continue
        action = str(op.get("action") or "").strip().lower()
        if action in ("delete", "unlink", "rm", "remove"):
            return {
                "ok": False,
                "error": "安全底线禁止永久删除文件；如需清理请改用 action='quarantine' 移入安全隔离区。",
            }
        if action not in ("move", "rename", "copy", "mkdir", "quarantine"):
            errors.append(f"不支持的动作 '{action}'")
            continue

        if action == "mkdir":
            dst_raw = str(op.get("dst_path") or op.get("path") or "").strip()
            if not dst_raw:
                errors.append("mkdir 缺少 dst_path")
                continue
            dst_p = Path(os.path.abspath(dst_raw))
            ok_dst, err_dst = ctx.scope.is_path_allowed(dst_p, for_write_report=True)
            if not ok_dst:
                errors.append(err_dst)
                continue
            validated_ops.append({"action": "mkdir", "src_path": "", "dst_path": str(dst_p), "item_id": ""})
            preview_rows.append({"action": "新建文件夹", "before": "-", "after": str(dst_p)})
            continue

        ref = str(op.get("ref") or op.get("src_path") or "").strip()
        item, src_p, err = ctx.scope.resolve_ref(ref, require_exists_on_disk=True)
        if err or src_p is None:
            errors.append(err or f"源路径无效：{ref}")
            continue

        if action == "quarantine":
            dst_p = unique_destination_path(quarantine_root / src_p.name)
        elif action == "rename":
            new_name = str(op.get("new_name") or "").strip()
            dst_raw = str(op.get("dst_path") or "").strip()
            if new_name:
                dst_p = src_p.parent / Path(new_name).name
            elif dst_raw:
                dst_p = Path(os.path.abspath(dst_raw))
            else:
                errors.append(f"rename 缺少 new_name 或 dst_path：{src_p.name}")
                continue
        else:
            dst_raw = str(op.get("dst_path") or "").strip()
            if not dst_raw:
                errors.append(f"{action} 缺少 dst_path：{src_p.name}")
                continue
            dst_p = Path(os.path.abspath(dst_raw))
            if dst_raw.endswith(("/", "\\")) or os.path.isdir(to_long_path(dst_p)):
                dst_p = dst_p / src_p.name

        if action != "quarantine":
            ok_dst, err_dst = ctx.scope.is_path_allowed(dst_p, for_write_report=True)
            if not ok_dst:
                errors.append(err_dst)
                continue

        validated_ops.append(
            {
                "action": action,
                "item_id": str((item or {}).get("id") or ""),
                "src_path": str(src_p),
                "dst_path": str(dst_p),
            }
        )
        preview_rows.append({"action": action, "before": str(src_p), "after": str(dst_p)})

    if not validated_ops:
        return {"ok": False, "error": "没有可执行的合法操作：" + "; ".join(errors[:5])}

    prop = ctx.db.create_agent_proposal(
        ctx.session["id"],
        "file_ops",
        title,
        summary or f"共 {len(validated_ops)} 项文件变更（保留原修改时间 · 支持一键撤销）",
        payload={
            "operations": validated_ops,
            "preserve_mtime": bool(args.get("preserve_mtime", True)),
            "preserve_ctime": bool(args.get("preserve_ctime", True)),
        },
        preview={"count": len(validated_ops), "rows": preview_rows[:80], "warnings": errors},
    )
    ctx.created_proposals.append(prop)
    return {
        "ok": True,
        "proposal_id": prop["id"],
        "status": "pending_confirmation",
        "count": len(validated_ops),
        "warnings": errors,
        "message": "已生成待确认提案卡片，等待用户点击确认后才会实际修改磁盘。",
    }


def _tool_propose_metadata_update(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    raw_updates = list(args.get("updates") or [])
    title = str(args.get("title") or "批量更新文件标签与分类提案").strip()
    summary = str(args.get("summary") or "").strip()
    if not raw_updates:
        return {"ok": False, "error": "updates 列表不能为空。"}

    updates_clean: list[dict[str, Any]] = []
    preview_rows: list[dict[str, Any]] = []
    for u in raw_updates[:200]:
        if not isinstance(u, dict):
            continue
        ref = str(u.get("ref") or u.get("item_id") or "").strip()
        item, _p, err = ctx.scope.resolve_ref(ref, require_exists_on_disk=False)
        if item is None:
            return {"ok": False, "error": err or f"文件未入库，无法更新元数据：{ref}"}
        patch: dict[str, Any] = {}
        if "tags" in u and isinstance(u["tags"], list):
            patch["tags"] = [str(t).strip() for t in u["tags"] if str(t).strip()]
        if u.get("category_id"):
            patch["category_id"] = str(u["category_id"]).strip()
        if u.get("subcategory_id"):
            patch["subcategory_id"] = str(u["subcategory_id"]).strip()
        if "caption" in u and u["caption"] is not None:
            patch["caption"] = str(u["caption"])
        if not patch:
            continue
        updates_clean.append({"item_id": item["id"], "patch": patch})
        preview_rows.append(
            {
                "name": item["original_name"],
                "before": {"tags": item.get("tags", []), "category_id": item.get("category_id", "")},
                "after": patch,
            }
        )

    if not updates_clean:
        return {"ok": False, "error": "未提供有效字段更新。"}

    prop = ctx.db.create_agent_proposal(
        ctx.session["id"],
        "metadata_update",
        title,
        summary or f"准备更新 {len(updates_clean)} 个已入库文件的标签/分类并同步硬盘记忆",
        payload={"updates": updates_clean},
        preview={"count": len(updates_clean), "rows": preview_rows[:50]},
    )
    ctx.created_proposals.append(prop)
    return {
        "ok": True,
        "proposal_id": prop["id"],
        "status": "pending_confirmation",
        "count": len(updates_clean),
    }


def _tool_propose_write_report(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    title = str(args.get("title") or "导出分析报告").strip()
    fmt = str(args.get("format") or "md").strip().lower()
    if fmt not in ("md", "csv"):
        return {"ok": False, "error": "报告格式仅支持 'md' 或 'csv'。"}
    content = str(args.get("content") or "")
    if not content.strip():
        return {"ok": False, "error": "报告内容不能为空。"}

    raw_path = str(args.get("output_path") or "").strip()
    filename = str(args.get("filename") or "").strip()
    if not raw_path:
        settings = ctx.config_store.load_settings()
        base_dir = Path(settings.destination_root) / "AI分析报告" if settings.destination_root else (
            ctx.scope.allowed_roots(include_destination=True)[0]
            if ctx.scope.allowed_roots(include_destination=True)
            else ctx.config_store.data_dir.parent / "AI分析报告"
        )
        safe_stem = Path(filename or title or "zhengli_report").stem or "zhengli_report"
        safe_stem = "".join(c if c not in '<>:"/\\|?*' else "_" for c in safe_stem).strip() or "report"
        target_path = base_dir / f"{safe_stem}.{fmt}"
    else:
        target_path = Path(os.path.abspath(raw_path))
        if target_path.suffix.lower() != f".{fmt}":
            target_path = target_path.with_suffix(f".{fmt}")

    ok, err = ctx.scope.is_path_allowed(target_path, for_write_report=True)
    if not ok:
        return {"ok": False, "error": err}

    prop = ctx.db.create_agent_proposal(
        ctx.session["id"],
        "write_report",
        title,
        f"导出 {fmt.upper()} 文件至 {target_path}",
        payload={"output_path": str(target_path), "format": fmt, "content": content},
        preview={
            "output_path": str(target_path),
            "format": fmt,
            "content_preview": content[:2500],
            "chars": len(content),
        },
    )
    ctx.created_proposals.append(prop)
    return {
        "ok": True,
        "proposal_id": prop["id"],
        "output_path": str(target_path),
        "status": "pending_confirmation",
    }


def _tool_propose_edit_text_file(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    ref = str(args.get("ref") or "").strip()
    title = str(args.get("title") or "").strip()
    item, path, err = ctx.scope.resolve_ref(ref, require_exists_on_disk=True)
    if err or path is None:
        return {"ok": False, "error": err or "无法解析文件路径"}
    block = ctx.scope.check_sensitive_block(item=item, path=path)
    if block:
        ctx.record_sensitive_block(block)
        return block

    ext = normalize_ext(path.suffix)
    if ext not in TEXT_LIKE_EXTS and classify_media_kind(ext) != "code_data":
        return {"ok": False, "error": f"仅支持编辑纯文本/Markdown/JSON/YAML/CSV/代码文件，当前格式为 {ext}"}

    lp = to_long_path(path)
    if os.path.getsize(lp) > 2 * 1024 * 1024:
        return {"ok": False, "error": "文件超过 2 MB，不支持在线补丁编辑。"}

    orig_text = read_text_bounded(path, max_bytes=2 * 1024 * 1024)
    edits = args.get("edits")
    new_content_arg = args.get("new_content")

    if isinstance(edits, list) and edits:
        updated = orig_text
        for idx, h in enumerate(edits):
            if not isinstance(h, dict):
                continue
            target = str(h.get("target") or "")
            replacement = str(h.get("replacement") or "")
            if not target:
                return {"ok": False, "error": f"第 {idx + 1} 条 edit 缺少 target 原文。"}
            cnt = updated.count(target)
            if cnt == 0:
                return {"ok": False, "error": f"未能在 {path.name} 中精确匹配到第 {idx + 1} 处原文，请先 read_document 确认精确内容。"}
            if cnt > 1 and not h.get("replace_all"):
                return {"ok": False, "error": f"第 {idx + 1} 处 target 在文件中出现 {cnt} 次，请补充前后文使其唯一或设置 replace_all=true。"}
            updated = updated.replace(target, replacement) if h.get("replace_all") else updated.replace(target, replacement, 1)
    elif isinstance(new_content_arg, str):
        updated = new_content_arg
    else:
        return {"ok": False, "error": "请提供 edits([{target, replacement}]) 补丁数组或 new_content 完整文本。"}

    diff_text = "\n".join(
        difflib.unified_diff(
            orig_text.splitlines(),
            updated.splitlines(),
            fromfile=f"{path.name} (修改前)",
            tofile=f"{path.name} (修改后)",
            lineterm="",
            n=2,
        )
    )
    if not diff_text:
        return {"ok": False, "error": "编辑后的内容与原文件完全一致，无需生成修改提案。"}

    prop = ctx.db.create_agent_proposal(
        ctx.session["id"],
        "edit_text",
        title or f"编辑文本文件：{path.name}",
        str(args.get("summary") or f"对 {path} 执行文本修改（自动备份原文并保留原时间戳）"),
        payload={
            "item_id": str((item or {}).get("id") or ""),
            "path": str(path),
            "new_content": updated,
        },
        preview={"path": str(path), "diff": diff_text[:4500]},
    )
    ctx.created_proposals.append(prop)
    return {
        "ok": True,
        "proposal_id": prop["id"],
        "path": str(path),
        "status": "pending_confirmation",
    }


def _tool_propose_create_rule(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    raw_rule = args.get("rule") if isinstance(args.get("rule"), dict) else args
    try:
        normalized = _validate_and_normalize_rule(raw_rule, 0)
    except Exception as exc:
        return {"ok": False, "error": f"规则格式校验失败：{exc}"}

    settings = ctx.config_store.load_settings()
    taxonomy = ctx.config_store.load_taxonomy()
    all_items = [it for it in ctx.db.export_all_items() if it.get("status") != "trashed"]
    sim = simulate_rule(
        normalized,
        all_items[:1500],
        taxonomy,
        dest_root=settings.destination_root,
        output_lang=settings.output_language,
    )
    sample_names = [m.get("original_name", "") for m in (sim.get("matches") or [])[:8]]

    prop = ctx.db.create_agent_proposal(
        ctx.session["id"],
        "create_rule",
        str(args.get("title") or f"新增自动分类规则：{normalized['name']}"),
        f"当前入库样本中预计命中 {sim.get('matched_count', 0)} 个文件",
        payload={"rule": normalized},
        preview={
            "rule": normalized,
            "matched_count": int(sim.get("matched_count") or 0),
            "sample_matches": sample_names,
        },
    )
    ctx.created_proposals.append(prop)
    return {
        "ok": True,
        "proposal_id": prop["id"],
        "matched_count": int(sim.get("matched_count") or 0),
        "status": "pending_confirmation",
    }


def _tool_propose_organize_strategy(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    volume_id = str(args.get("volume_id") or "").strip()
    source_dir = str(args.get("source_dir") or "").strip()
    archive_mode = str(args.get("archive_mode") or "in_place").strip()
    rename_enabled = bool(args.get("rename_enabled", False))

    items = [it for it in ctx.db.export_all_items() if it.get("status") not in ("trashed", "executed", "quarantined")]
    if volume_id:
        items = [it for it in items if it.get("volume_id") == volume_id]
    if source_dir:
        sp = Path(os.path.abspath(source_dir))
        items = [it for it in items if is_subpath(Path(str(it.get("current_path") or "")), sp)]

    if not items:
        return {"ok": False, "error": "目标范围内暂无待整理的已入库文件，请先前往「5 步整理工作台」扫描该目录。"}

    settings = ctx.config_store.load_settings()
    taxonomy = ctx.config_store.load_taxonomy()
    vol = ctx.db.get_volume(volume_id) if volume_id else None
    strategy: ClassificationStrategy = propose_strategy(
        items,
        settings,
        taxonomy,
        volume=vol,
        ai_client=ctx.client,
        use_ai=bool(args.get("use_ai", False)),
        force_new=True,
    )

    prop = ctx.db.create_agent_proposal(
        ctx.session["id"],
        "organize_strategy",
        str(args.get("title") or f"分类整理策略：{strategy.title}"),
        f"{strategy.summary}（覆盖 {len(items)} 个待整理文件 · 模式 {archive_mode}）",
        payload={
            "strategy": strategy.model_dump(),
            "item_ids": [str(it["id"]) for it in items],
            "volume_id": volume_id,
            "source_dir": source_dir or str((vol or {}).get("last_mount_letter") or ""),
            "archive_mode": archive_mode,
            "rename_enabled": rename_enabled,
        },
        preview={
            "strategy_name": strategy.title,
            "summary": strategy.summary,
            "item_count": len(items),
            "rules": [
                {"label": r.name, "media_kinds": r.media_kinds, "template": r.target_folder_template}
                for r in strategy.rules[:15]
            ],
        },
    )
    ctx.created_proposals.append(prop)
    return {
        "ok": True,
        "proposal_id": prop["id"],
        "item_count": len(items),
        "strategy_name": strategy.title,
        "status": "pending_confirmation",
    }


def _tool_load_skill(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    return load_skill_content(ctx.config_store.skills_dir, name)


def _tool_update_task_plan(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    raw_steps = list(args.get("steps") or [])
    clean_steps: list[dict[str, str]] = []
    for s in raw_steps[:12]:
        if not isinstance(s, dict):
            continue
        title = str(s.get("title") or "").strip()[:80]
        status = str(s.get("status") or "pending").strip().lower()
        if status not in ("pending", "in_progress", "done"):
            status = "pending"
        if title:
            clean_steps.append({"title": title, "status": status})
    if not clean_steps:
        return {"ok": False, "error": "steps 不能为空。"}
    if ctx.on_plan_update is not None:
        ctx.on_plan_update(clean_steps)
    return {"ok": True, "steps": clean_steps}


def _tool_batch_extract_files(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    refs = [str(r) for r in (args.get("refs") or [])]
    fields = [str(f) for f in (args.get("fields") or [])]
    instruction = str(args.get("instruction") or "").strip()
    max_files = int(args.get("max_files") or 30)
    use_vision = bool(args.get("use_vision", False))
    return batch_extract_structured_files(
        refs,
        fields,
        instruction,
        ctx,
        max_files=max_files,
        use_vision=use_vision,
        on_progress=ctx.on_batch_progress,
    )


def execute_external_mcp_tool(
    server_id: str,
    server_name: str,
    tool_name: str,
    readonly: bool,
    args: dict[str, Any],
    ctx: ToolContext,
) -> dict[str, Any]:
    """Dispatch an external stdio MCP tool with strict write-confirmation guarding."""
    if ctx.mcp_manager is None:
        return {"ok": False, "error": "MCP 客户端管理器未初始化。"}

    if readonly:
        return ctx.mcp_manager.call_external_tool(server_id, tool_name, args)

    args_preview = json.dumps(args, ensure_ascii=False, indent=2)[:2500]
    prop = ctx.db.create_agent_proposal(
        ctx.session["id"],
        "mcp_call",
        f"外部 MCP 工具调用：{server_name} / {tool_name}",
        f"工具 `{tool_name}` 属于非只读（含潜在写副作用）外部 MCP 动作，请确认参数无误后再执行。",
        payload={
            "server_id": server_id,
            "server_name": server_name,
            "tool_name": tool_name,
            "arguments": args,
        },
        preview={
            "server_id": server_id,
            "server_name": server_name,
            "tool_name": tool_name,
            "content_preview": args_preview,
        },
    )
    ctx.created_proposals.append(prop)
    return {
        "ok": True,
        "proposal_id": prop["id"],
        "status": "pending_confirmation",
        "message": f"外部写操作 MCP 工具 `{tool_name}` 已生成待确认卡片，等待用户点击确认后执行。",
    }


class ToolRegistry:
    """Central registry of OpenAI-schema Harness tools."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._register_defaults()

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def get_openai_schemas(self) -> list[dict[str, Any]]:
        return [s.to_openai_tool() for s in self._specs.values()]

    def execute(self, name: str, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        spec = self._specs.get(name)
        if spec is None:
            return {"ok": False, "error": f"未知工具：{name}"}
        try:
            return spec.handler(args, ctx)
        except Exception as exc:
            return {"ok": False, "error": f"工具 {name} 执行异常：{exc}"}

    def _register_defaults(self) -> None:
        specs = [
            ToolSpec(
                name="search_files",
                description="检索电脑上已扫描入库的文件及当前会话临时挂载的目录/文件。支持按关键字(中文/英文/OCR/摘要/标签)、文件类型(photo/video/document/audio/design/code_data/archive_installer)、扩展名、硬盘volume_id、大小范围、分辨率/方向/透明底等筛选。",
                readonly=True,
                handler=_tool_search_files,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "文件名/OCR/正文摘要/标签搜索关键词"},
                        "media_kind": {"type": "string", "description": "photo|raw|video|document|design|audio|ebook|archive_installer|code_data"},
                        "ext": {"type": "string", "description": "扩展名过滤，如 .pdf, .xlsx, .mp4"},
                        "category_id": {"type": "string"},
                        "volume_id": {"type": "string"},
                        "tag": {"type": "string"},
                        "orientation": {"type": "string", "description": "landscape|portrait|square"},
                        "resolution_tier": {"type": "string", "description": "8k|4k|hd|sd"},
                        "has_alpha": {"type": "boolean"},
                        "online_only": {"type": "boolean"},
                        "path_prefix": {"type": "string"},
                        "min_size_mb": {"type": "number"},
                        "max_size_mb": {"type": "number"},
                        "date_from": {"type": "string"},
                        "date_to": {"type": "string"},
                        "limit": {"type": "integer", "description": "最多返回条数(1-50)"},
                    },
                },
            ),
            ToolSpec(
                name="aggregate_library",
                description="对全部或指定硬盘/类型的已入库文件做精确统计汇总：按硬盘、文件类型、分类、扩展名、分辨率或年月分组统计数量与总空间(GB/MB)，可顺带列出 Top-N 最大文件及重复文件可清理空间。所有数量/体积统计必须调用此工具。",
                readonly=True,
                handler=_tool_aggregate_library,
                parameters={
                    "type": "object",
                    "properties": {
                        "group_by": {"type": "string", "description": "volume|media_kind|category|ext|resolution_tier|year_month"},
                        "volume_id": {"type": "string"},
                        "media_kind": {"type": "string"},
                        "top_largest": {"type": "integer", "description": "列出体积最大的前 N 个文件(0-50)"},
                        "include_duplicates": {"type": "boolean"},
                    },
                },
            ),
            ToolSpec(
                name="list_volumes_and_folders",
                description="列出所有已记忆的物理硬盘（含在线/离线状态、盘符、容量）及已扫描监控目录与当前会话临时挂载目录；传入 directory 时可浏览该目录直属子项。",
                readonly=True,
                handler=_tool_list_volumes_and_folders,
                parameters={
                    "type": "object",
                    "properties": {
                        "directory": {"type": "string", "description": "可选，浏览允许范围内的特定本地目录"},
                    },
                },
            ),
            ToolSpec(
                name="semantic_search_files",
                description="基于本地多模态语义引擎（SigLIP2 图文向量 + BGE-small-zh 文档段落向量 + FTS5 混合 RRF）按自然语言描述跨盘检索图片、视频关键帧和长文档段落。回答“找一张XX画面”“找哪份合同提到XX条款”等问题时优先调用。",
                readonly=True,
                handler=_tool_semantic_search_files,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "自然语言检索描述（中文或英文）"},
                        "mode": {"type": "string", "description": "hybrid|visual|document（默认 hybrid）"},
                        "path_prefix": {"type": "string", "description": "可选，限定目录前缀"},
                        "media_kind": {"type": "string", "description": "可选，限定类型 photo|video|document|raw|design"},
                        "limit": {"type": "integer", "description": "返回条数上限（1-40，默认 15）"},
                    },
                    "required": ["query"],
                },
            ),
            ToolSpec(
                name="query_disk_space_tree",
                description="查询指定目录或硬盘的文件夹空间占用树（按递归总大小降序），支持逐层下钻查看哪些子文件夹和大文件占用空间最多。回答磁盘空间分布问题时优先调用此工具。",
                readonly=True,
                handler=_tool_query_disk_space_tree,
                parameters={
                    "type": "object",
                    "properties": {
                        "parent_dir": {"type": "string", "description": "要下钻查看的父目录路径"},
                        "root_path": {"type": "string", "description": "扫描根目录路径（parent_dir 为空时生效）"},
                        "volume_id": {"type": "string", "description": "可选，限定硬盘 volume_id"},
                        "limit": {"type": "integer", "description": "最多返回子文件夹数量(1-100)"},
                    },
                },
            ),
            ToolSpec(
                name="find_duplicate_folders",
                description="基于 Merkle 哈希检测内容完全一致的重复文件夹（已自动折叠子目录避免重复计算可释放空间），返回保留建议目录与可释放空间汇总。",
                readonly=True,
                handler=_tool_find_duplicate_folders,
                parameters={
                    "type": "object",
                    "properties": {
                        "volume_id": {"type": "string", "description": "可选，限定硬盘 volume_id"},
                        "path_prefix": {"type": "string", "description": "可选，限定扫描目录前缀"},
                        "min_files": {"type": "integer", "description": "最少文件数阈值（默认 2）"},
                        "min_mb": {"type": "number", "description": "最小文件夹体积 MB（默认 1.0）"},
                        "limit": {"type": "integer", "description": "最多返回重复组数（默认 20）"},
                    },
                },
            ),
            ToolSpec(
                name="get_file_details",
                description="查看 1~10 个文件（传入 item_id 或本地路径 refs）的完整元数据、EXIF 拍摄信息、分类标签、OCR 文本、摘要及所属硬盘。",
                readonly=True,
                handler=_tool_get_file_details,
                parameters={
                    "type": "object",
                    "properties": {
                        "refs": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["refs"],
                },
            ),
            ToolSpec(
                name="read_document",
                description="分页/分段实时深读本地原文件：支持 PDF（page_start~page_end）、Word .docx（line_start~line_end 段落与表格）、PPT .pptx（page_start~page_end 幻灯片与备注）、压缩包 .zip/.7z 清单、以及文本/MD/JSON/YAML/代码按行读取。",
                readonly=True,
                handler=_tool_read_document,
                parameters={
                    "type": "object",
                    "properties": {
                        "ref": {"type": "string", "description": "文件的 item_id 或完整路径"},
                        "page_start": {"type": "integer"},
                        "page_end": {"type": "integer"},
                        "line_start": {"type": "integer"},
                        "line_end": {"type": "integer"},
                        "max_chars": {"type": "integer"},
                    },
                    "required": ["ref"],
                },
            ),
            ToolSpec(
                name="query_spreadsheet",
                description="确定性读取与分析 Excel (.xlsx/.xlsm) 或 CSV/TSV 表格：列出工作表、查看表头、按条件过滤行、按列分组并精确计算 sum/avg/min/max/count（如统计发票金额、台账总和）。禁止自己口算表格数字。",
                readonly=True,
                handler=_tool_query_spreadsheet,
                parameters={
                    "type": "object",
                    "properties": {
                        "ref": {"type": "string", "description": "表格文件的 item_id 或路径"},
                        "sheet": {"type": "string"},
                        "filters": {"type": "object", "description": "列过滤条件，如 {\"类别\": \"差旅\"} 或 {\"金额\": {\"gte\": 100}}"},
                        "group_by": {"type": "string"},
                        "agg_col": {"type": "string"},
                        "agg_fn": {"type": "string", "description": "sum|avg|min|max|count"},
                        "row_start": {"type": "integer"},
                        "limit": {"type": "integer"},
                    },
                    "required": ["ref"],
                },
            ),
            ToolSpec(
                name="search_inside_files",
                description="在指定候选文件（或当前作用域文档）的完整正文（含长 PDF/Word/PPT/Excel/文本，突破入库摘要截断）中精确搜索关键词或正则表达式。",
                readonly=True,
                handler=_tool_search_inside_files,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "refs": {"type": "array", "items": {"type": "string"}},
                        "is_regex": {"type": "boolean"},
                    },
                    "required": ["query"],
                },
            ),
            ToolSpec(
                name="inspect_visual",
                description="调用本地视觉模型查看特定图片、截图、设计稿（PSD/SVG/RAW）或扫描版 PDF 指定页，回答画面主体、配色、清晰文字、发票/表单明细等视觉问题。",
                readonly=True,
                handler=_tool_inspect_visual,
                parameters={
                    "type": "object",
                    "properties": {
                        "ref": {"type": "string", "description": "图片/PDF 的 item_id 或路径"},
                        "question": {"type": "string"},
                        "page": {"type": "integer", "description": "PDF 指定页码（从1开始）"},
                    },
                    "required": ["ref", "question"],
                },
            ),
            ToolSpec(
                name="compare_documents",
                description="结构化对比两份文档（TXT/MD/代码/Word/PDF）的文字差异，返回新增/删除行统计与 Unified Diff。",
                readonly=True,
                handler=_tool_compare_documents,
                parameters={
                    "type": "object",
                    "properties": {
                        "ref_a": {"type": "string"},
                        "ref_b": {"type": "string"},
                    },
                    "required": ["ref_a", "ref_b"],
                },
            ),
            ToolSpec(
                name="propose_file_operations",
                description="生成待确认的文件批量变更提案卡片（不会立即改盘！支持 move/rename/copy/mkdir/quarantine，默认保留原修改/创建时间，严禁永久删除）。用户确认后才执行且全部支持一键撤销。",
                readonly=False,
                handler=_tool_propose_file_operations,
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "summary": {"type": "string"},
                        "preserve_mtime": {"type": "boolean"},
                        "preserve_ctime": {"type": "boolean"},
                        "operations": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "action": {"type": "string", "description": "move|rename|copy|mkdir|quarantine"},
                                    "ref": {"type": "string"},
                                    "dst_path": {"type": "string"},
                                    "new_name": {"type": "string"},
                                },
                                "required": ["action"],
                            },
                        },
                    },
                    "required": ["title", "operations"],
                },
            ),
            ToolSpec(
                name="propose_metadata_update",
                description="生成待确认提案卡片，批量修改已入库文件的标签(tags)、一级分类(category_id)、二级分类(subcategory_id)或备注(caption)。",
                readonly=False,
                handler=_tool_propose_metadata_update,
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "summary": {"type": "string"},
                        "updates": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "ref": {"type": "string"},
                                    "tags": {"type": "array", "items": {"type": "string"}},
                                    "category_id": {"type": "string"},
                                    "subcategory_id": {"type": "string"},
                                    "caption": {"type": "string"},
                                },
                                "required": ["ref"],
                            },
                        },
                    },
                    "required": ["title", "updates"],
                },
            ),
            ToolSpec(
                name="propose_write_report",
                description="生成待确认提案卡片，将分析结论、清单或汇总表导出为新的 Markdown (.md) 或 CSV (.csv) 文件到允许目录。",
                readonly=False,
                handler=_tool_propose_write_report,
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "format": {"type": "string", "description": "md|csv"},
                        "filename": {"type": "string"},
                        "output_path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["title", "format", "content"],
                },
            ),
            ToolSpec(
                name="propose_edit_text_file",
                description="生成待确认提案卡片，对允许范围内的纯文本/Markdown/JSON/YAML/CSV/代码文件进行精准补丁修改，展示前后 Unified Diff，确认后自动备份原文件且支持一键恢复原内容和原时间戳。",
                readonly=False,
                handler=_tool_propose_edit_text_file,
                parameters={
                    "type": "object",
                    "properties": {
                        "ref": {"type": "string"},
                        "title": {"type": "string"},
                        "summary": {"type": "string"},
                        "edits": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "target": {"type": "string"},
                                    "replacement": {"type": "string"},
                                    "replace_all": {"type": "boolean"},
                                },
                                "required": ["target", "replacement"],
                            },
                        },
                        "new_content": {"type": "string"},
                    },
                    "required": ["ref"],
                },
            ),
            ToolSpec(
                name="propose_create_rule",
                description="生成待确认提案卡片，根据用户自然语言描述创建一条 Rulebook 自动分类规则，并先在现有已入库样本中模拟计算预计命中文件数。",
                readonly=False,
                handler=_tool_propose_create_rule,
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "name": {"type": "string"},
                        "priority": {"type": "integer"},
                        "ext_pattern": {"type": "string"},
                        "name_regex": {"type": "string"},
                        "keyword": {"type": "string"},
                        "category_id": {"type": "string"},
                        "subcategory_id": {"type": "string"},
                        "spec": {"type": "object"},
                        "actions": {"type": "object"},
                    },
                    "required": ["name", "category_id"],
                },
            ),
            ToolSpec(
                name="propose_organize_strategy",
                description="生成待确认提案卡片，为指定目录或硬盘生成系统化的多层级分类整理策略，用户确认后可直接应用并归档执行。",
                readonly=False,
                handler=_tool_propose_organize_strategy,
                parameters={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "volume_id": {"type": "string"},
                        "source_dir": {"type": "string"},
                        "archive_mode": {"type": "string", "description": "in_place|move_new|copy_new|tag_only"},
                        "rename_enabled": {"type": "boolean"},
                    },
                },
            ),
            ToolSpec(
                name="load_skill",
                description="按名称加载 .zhengli/skills/ 下的专业技能规范（例如 invoice-reconcile, contract-review, media-asset-audit, folder-knowledge-brief）。仅当目录中的技能匹配当前复杂任务时按需调用。",
                readonly=True,
                handler=_tool_load_skill,
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "技能名称，如 invoice-reconcile"},
                    },
                    "required": ["name"],
                },
            ),
            ToolSpec(
                name="update_task_plan",
                description="面对复杂多步任务时，创建或更新前端可见的实时步骤清单（最多 12 步），让用户清晰看到当前推进到第几步。",
                readonly=True,
                handler=_tool_update_task_plan,
                parameters={
                    "type": "object",
                    "properties": {
                        "steps": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "title": {"type": "string"},
                                    "status": {"type": "string", "description": "pending|in_progress|done"},
                                },
                                "required": ["title", "status"],
                            },
                        },
                    },
                    "required": ["steps"],
                },
            ),
            ToolSpec(
                name="batch_extract_files",
                description="批量结构化提炼多份文件（最多 30 份，支持 PDF/Word/PPT/TXT/CSV/Excel/发票截图/扫描件）：按指定 fields 逐个精准提取，并自动用 Python 计算数值列的 sum/avg/min/max 合计。",
                readonly=True,
                handler=_tool_batch_extract_files,
                parameters={
                    "type": "object",
                    "properties": {
                        "refs": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "要批量提炼的文件 item_id 或路径数组",
                        },
                        "fields": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "需提取的统一字段列表，如 [\"日期\", \"商家\", \"金额\"]",
                        },
                        "instruction": {"type": "string", "description": "补充提取口径说明"},
                        "max_files": {"type": "integer"},
                        "use_vision": {"type": "boolean"},
                    },
                    "required": ["refs", "fields"],
                },
            ),
        ]
        for s in specs:
            self.register(s)
