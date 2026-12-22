"""Hybrid RRF semantic search, image-to-image lookup, and burst similarity clustering (v0.9)."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from zhengli.ai.semantic_engine import BGE_DOC_SEARCH_FLOOR, SIGLIP_VISUAL_SEARCH_FLOOR
from zhengli.db.database import Database

_COPY_NAME_RE = re.compile(r"(副本|copy|backup|备份|新建|\(\d+\)|_\d+$)", re.IGNORECASE)


def _norm_key(path: str) -> str:
    raw = (path or "").strip()
    if not raw:
        return ""
    norm = os.path.realpath(os.path.abspath(raw))
    if len(norm) >= 3 and norm[1] == ":" and norm[2:].strip("\\/") == "":
        return os.path.normcase(f"{norm[0].upper()}:\\")
    return os.path.normcase(norm.rstrip("\\/"))


def _matches_prefix(candidate: str, prefix_key: str) -> bool:
    if not prefix_key:
        return True
    ck = _norm_key(candidate)
    if not ck:
        return False
    if ck == prefix_key:
        return True
    base = prefix_key if prefix_key.endswith(("\\", "/")) else prefix_key + os.sep
    return ck.startswith(base)


def _passes_scope(
    item: dict[str, Any],
    *,
    volume_id: str = "",
    prefix_key: str = "",
    media_kind: str = "",
    category_id: str = "",
) -> bool:
    if str(item.get("status") or "") in ("trashed", "quarantined"):
        return False
    if volume_id and str(item.get("volume_id") or "") != volume_id:
        return False
    if media_kind and str(item.get("media_kind") or "") != media_kind:
        return False
    if category_id and str(item.get("category_id") or "") != category_id:
        return False
    if prefix_key:
        p = str(item.get("current_path") or item.get("source_path") or "")
        if not _matches_prefix(p, prefix_key):
            return False
    return True


def _pick_best_keep_visual(items: list[dict[str, Any]]) -> str:
    """Choose the sharpest/cleanest copy in a semantic burst cluster."""

    def _score(it: dict[str, Any]) -> tuple[int, int, int, int, int]:
        src = str(it.get("current_path") or it.get("source_path") or "")
        stem = Path(src).stem if src else str(it.get("original_name") or "")
        is_copy = 1 if _COPY_NAME_RE.search(stem) else 0
        w = int(it.get("width") or 0)
        h = int(it.get("height") or 0)
        pixels = w * h
        size = int(it.get("size_bytes") or 0)
        mtime = int(it.get("mtime_ns") or 0)
        # Prefer non-copy, higher resolution, larger file size, shallower path, older mtime.
        return (is_copy, -pixels, -size, len(Path(src).parts) if src else 999, mtime)

    return str(min(items, key=_score)["item_id"])


def hybrid_search(
    db: Database,
    semantic_engine: Any,
    query: str,
    *,
    mode: str = "hybrid",
    volume_id: str = "",
    path_prefix: str = "",
    media_kind: str = "",
    category_id: str = "",
    limit: int = 40,
    rrf_k: int = 60,
) -> dict[str, Any]:
    """Fuse FTS5/keyword, SigLIP2 visual KNN, and BGE-small-zh doc-chunk KNN via RRF."""
    q = (query or "").strip()
    if not q:
        return {
            "query": "",
            "mode": mode,
            "degraded_to_keyword": False,
            "hits": [],
            "total": 0,
            "channels_used": [],
        }

    req_mode = (mode or "hybrid").strip().lower()
    if req_mode not in ("hybrid", "visual", "document", "keyword"):
        req_mode = "hybrid"

    prefix_key = _norm_key(path_prefix)
    overfetch = max(60, int(limit) * 3)
    channels_used: list[str] = []

    siglip_ready = bool(
        req_mode in ("hybrid", "visual")
        and semantic_engine is not None
        and semantic_engine.is_model_ready("siglip2")
    )
    bge_ready = bool(
        req_mode in ("hybrid", "document")
        and semantic_engine is not None
        and semantic_engine.is_model_ready("bge_zh")
    )
    degraded = False
    if req_mode in ("hybrid", "visual", "document") and not (siglip_ready or bge_ready):
        degraded = True

    scores_rrf: dict[str, float] = defaultdict(float)
    reasons: dict[str, list[str]] = defaultdict(list)
    visual_scores: dict[str, float] = {}
    doc_scores: dict[str, float] = {}
    doc_snippets: dict[str, str] = {}

    # Channel 1: Existing SQLite FTS5 / keyword recall
    fts_items, _fts_total = db.query_file_items(
        q=q,
        volume_id=volume_id or None,
        media_kind=(media_kind or ("document" if req_mode == "document" else None)),
        category_id=category_id or None,
        limit=overfetch,
        offset=0,
    )
    if fts_items:
        channels_used.append("keyword")
    fts_rank = 0
    for it in fts_items:
        if not _passes_scope(it, volume_id=volume_id, prefix_key=prefix_key, media_kind=media_kind, category_id=category_id):
            continue
        iid = str(it["id"])
        fts_rank += 1
        scores_rrf[iid] += 0.85 / (rrf_k + fts_rank)
        if "keyword" not in reasons[iid]:
            reasons[iid].append("keyword")

    # Channel 2: SigLIP2 visual semantic recall
    if siglip_ready:
        try:
            q_vec = semantic_engine.encode_visual_texts([q])
            if q_vec.size > 0:
                vis_hits = db.search_visual_knn(q_vec[0].astype(np.float32).tobytes(), limit=overfetch)
                channels_used.append("visual")
                v_rank = 0
                for vh in vis_hits:
                    sc = float(vh["score"])
                    if sc < SIGLIP_VISUAL_SEARCH_FLOOR:
                        continue
                    iid = str(vh["item_id"])
                    if volume_id and str(vh.get("volume_id") or "") != volume_id:
                        continue
                    v_rank += 1
                    scores_rrf[iid] += 1.0 / (rrf_k + v_rank)
                    visual_scores[iid] = max(visual_scores.get(iid, 0.0), sc)
                    if "visual" not in reasons[iid]:
                        reasons[iid].append("visual")
        except Exception:
            if req_mode == "visual":
                degraded = True

    # Channel 3: BGE-small-zh document chunk semantic recall
    if bge_ready:
        try:
            q_vec = semantic_engine.encode_doc_texts([q], is_query=True)
            if q_vec.size > 0:
                doc_hits = db.search_doc_knn(q_vec[0].astype(np.float32).tobytes(), limit=overfetch)
                channels_used.append("document")
                best_per_item: dict[str, tuple[float, str]] = {}
                for dh in doc_hits:
                    sc = float(dh["score"])
                    if sc < BGE_DOC_SEARCH_FLOOR:
                        continue
                    iid = str(dh["item_id"])
                    if volume_id and str(dh.get("volume_id") or "") != volume_id:
                        continue
                    prev = best_per_item.get(iid)
                    if prev is None or sc > prev[0]:
                        best_per_item[iid] = (sc, str(dh.get("chunk_text") or ""))
                ranked_docs = sorted(best_per_item.items(), key=lambda kv: kv[1][0], reverse=True)
                for d_rank, (iid, (sc, snippet)) in enumerate(ranked_docs, start=1):
                    scores_rrf[iid] += 1.0 / (rrf_k + d_rank)
                    doc_scores[iid] = sc
                    doc_snippets[iid] = snippet[:280]
                    if "document" not in reasons[iid]:
                        reasons[iid].append("document")
        except Exception:
            if req_mode == "document":
                degraded = True

    if not scores_rrf:
        return {
            "query": q,
            "mode": req_mode,
            "degraded_to_keyword": degraded,
            "hits": [],
            "total": 0,
            "channels_used": channels_used,
        }

    ranked_ids = sorted(scores_rrf.keys(), key=lambda x: scores_rrf[x], reverse=True)
    item_rows = db.list_items_by_ids(ranked_ids[: max(overfetch, limit * 3)])
    by_id = {str(it["id"]): it for it in item_rows}

    hits: list[dict[str, Any]] = []
    for iid in ranked_ids:
        it = by_id.get(iid)
        if it is None:
            continue
        if not _passes_scope(
            it,
            volume_id=volume_id,
            prefix_key=prefix_key,
            media_kind=media_kind,
            category_id=category_id,
        ):
            continue
        snippet = doc_snippets.get(iid) or str(it.get("doc_snippet") or it.get("ocr_text") or "")[:200]
        hits.append(
            {
                **it,
                "rrf_score": round(float(scores_rrf[iid]), 5),
                "match_reasons": reasons.get(iid, []),
                "visual_score": visual_scores.get(iid),
                "doc_score": doc_scores.get(iid),
                "matched_snippet": snippet,
            }
        )
        if len(hits) >= max(1, int(limit)):
            break

    return {
        "query": q,
        "mode": req_mode,
        "degraded_to_keyword": degraded,
        "hits": hits,
        "total": len(hits),
        "channels_used": channels_used,
    }


def search_by_image(
    db: Database,
    semantic_engine: Any,
    *,
    image_bytes: bytes | None = None,
    item_id: str = "",
    volume_id: str = "",
    path_prefix: str = "",
    limit: int = 40,
) -> dict[str, Any]:
    """Find visually similar items using an uploaded image or an existing item's vector."""
    exclude_id = (item_id or "").strip()
    q_blob: bytes | None = None
    if exclude_id:
        q_blob = db.get_visual_vector(exclude_id)
        if q_blob is None and semantic_engine is not None and semantic_engine.is_model_ready("siglip2"):
            found = db.list_items_by_ids([exclude_id])
            if found:
                src = str(found[0].get("current_path") or found[0].get("source_path") or "")
                if src and os.path.isfile(src):
                    vec = semantic_engine.encode_images([Path(src)])
                    if vec.size > 0:
                        q_blob = vec[0].astype(np.float32).tobytes()
    if q_blob is None and image_bytes:
        if semantic_engine is None or not semantic_engine.is_model_ready("siglip2"):
            return {
                "hits": [],
                "total": 0,
                "degraded": True,
                "error": "SigLIP2 ONNX model is not installed",
            }
        vec = semantic_engine.encode_images([image_bytes])
        if vec.size > 0:
            q_blob = vec[0].astype(np.float32).tobytes()

    if q_blob is None:
        return {"hits": [], "total": 0, "degraded": False, "error": "No image source or vector available"}

    prefix_key = _norm_key(path_prefix)
    overfetch = max(60, int(limit) * 3)
    raw_hits = db.search_visual_knn(q_blob, limit=overfetch)
    by_id = {
        str(it["id"]): it
        for it in db.list_items_by_ids([str(h["item_id"]) for h in raw_hits if str(h["item_id"]) != exclude_id])
    }
    hits: list[dict[str, Any]] = []
    for h in raw_hits:
        iid = str(h["item_id"])
        if iid == exclude_id:
            continue
        it = by_id.get(iid)
        if it is None:
            continue
        if not _passes_scope(it, volume_id=volume_id, prefix_key=prefix_key):
            continue
        hits.append(
            {
                **it,
                "rrf_score": float(h["score"]),
                "match_reasons": ["image_sim"],
                "visual_score": float(h["score"]),
                "doc_score": None,
                "matched_snippet": "",
            }
        )
        if len(hits) >= max(1, int(limit)):
            break

    return {"hits": hits, "total": len(hits), "degraded": False, "error": ""}


def find_semantic_similar_clusters(
    db: Database,
    *,
    volume_id: str = "",
    path_prefix: str = "",
    threshold: float = 0.88,
    max_clusters: int = 100,
    block_size: int = 512,
) -> dict[str, Any]:
    """Cluster burst/cropped/filtered visually similar images via block-wise cosine similarity."""
    rows = db.list_visual_vectors_in_scope(volume_id=volume_id, path_prefix=path_prefix)
    thr = max(0.5, min(0.999, float(threshold)))
    if len(rows) < 2:
        return {"clusters": [], "total_clusters": 0, "reclaimable_bytes": 0, "threshold": thr}

    mat = np.stack([np.frombuffer(r["embedding_blob"], dtype=np.float32) for r in rows], axis=0)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    mat = (mat / np.maximum(norms, 1e-12)).astype(np.float32)
    n = len(rows)

    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    pair_max_sim: dict[tuple[int, int], float] = {}
    bs = max(64, int(block_size))
    for i0 in range(0, n, bs):
        i1 = min(n, i0 + bs)
        block_a = mat[i0:i1]
        for j0 in range(i0, n, bs):
            j1 = min(n, j0 + bs)
            sims = block_a @ mat[j0:j1].T
            ii, jj = np.where(sims >= thr)
            for li, lj in zip(ii.tolist(), jj.tolist()):
                gi = i0 + li
                gj = j0 + lj
                if gj <= gi:
                    continue
                sc = float(sims[li, lj])
                _union(gi, gj)
                key = (gi, gj)
                if sc > pair_max_sim.get(key, 0.0):
                    pair_max_sim[key] = sc

    groups_idx: dict[int, list[int]] = defaultdict(list)
    for idx in range(n):
        groups_idx[_find(idx)].append(idx)

    clusters: list[dict[str, Any]] = []
    total_reclaimable = 0
    for idxs in groups_idx.values():
        if len(idxs) < 2:
            continue
        group_rows = [rows[i] for i in idxs]
        # Skip trivial groups where every item shares the exact same non-empty SHA-256 (already handled in Exact Dupes).
        shas = {str(r.get("sha256") or "") for r in group_rows}
        if len(shas) == 1 and next(iter(shas)) != "":
            continue

        keep_id = _pick_best_keep_visual(group_rows)
        idx_set = set(idxs)
        edge_sims = [sc for (a, b), sc in pair_max_sim.items() if a in idx_set and b in idx_set]
        avg_sim = round(sum(edge_sims) / len(edge_sims), 4) if edge_sims else thr

        items_out: list[dict[str, Any]] = []
        keep_bytes = 0
        sum_bytes = 0
        for r in group_rows:
            sz = int(r.get("size_bytes") or 0)
            sum_bytes += sz
            if str(r["item_id"]) == keep_id:
                keep_bytes = sz
            items_out.append(
                {
                    "id": str(r["item_id"]),
                    "source_path": str(r.get("source_path") or ""),
                    "current_path": str(r.get("current_path") or r.get("source_path") or ""),
                    "original_name": str(r.get("original_name") or ""),
                    "ext": str(r.get("ext") or ""),
                    "media_kind": str(r.get("media_kind") or "image"),
                    "width": r.get("width"),
                    "height": r.get("height"),
                    "size_bytes": sz,
                    "mtime_ns": int(r.get("mtime_ns") or 0),
                    "thumb_relpath": str(r.get("thumb_relpath") or ""),
                    "category_id": str(r.get("category_id") or "other"),
                    "subcategory_id": str(r.get("subcategory_id") or "misc"),
                    "sensitive": bool(r.get("sensitive")),
                }
            )
        reclaim = max(0, sum_bytes - keep_bytes)
        total_reclaimable += reclaim
        items_out.sort(key=lambda x: (0 if x["id"] == keep_id else 1, -x["size_bytes"]))
        clusters.append(
            {
                "cluster_id": f"sem_{keep_id[:12]}",
                "keep_id": keep_id,
                "avg_similarity": avg_sim,
                "count": len(items_out),
                "reclaimable_bytes": reclaim,
                "items": items_out,
            }
        )

    clusters.sort(key=lambda c: (-int(c["reclaimable_bytes"]), -float(c["avg_similarity"])))
    if len(clusters) > max_clusters:
        clusters = clusters[: max(1, int(max_clusters))]
    return {
        "clusters": clusters,
        "total_clusters": len(clusters),
        "reclaimable_bytes": total_reclaimable,
        "threshold": thr,
    }
