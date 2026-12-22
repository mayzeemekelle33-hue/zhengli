"""Before -> After virtual folder tree diff builder for systematic plan review."""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

from zhengli.utils import to_long_path


def _norm_key(path_str: str) -> str:
    cleaned = (path_str or "").strip()
    if not cleaned:
        return ""
    try:
        return os.path.normcase(os.path.abspath(cleaned))
    except OSError:
        return os.path.normcase(cleaned)


def _normalize_tags(item: dict[str, Any]) -> list[str]:
    raw = item.get("tags")
    if isinstance(raw, list):
        return [str(t) for t in raw if str(t).strip()]
    raw_json = item.get("tags_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, list):
                return [str(t) for t in parsed if str(t).strip()]
        except ValueError:
            pass
    return []


def _infer_root(dest_paths: list[str]) -> str:
    parents: list[str] = []
    drives: set[str] = set()
    for dp in dest_paths:
        if not dp:
            continue
        p = str(Path(dp).parent)
        if not p or p == ".":
            continue
        parents.append(p)
        drives.add(os.path.splitdrive(p)[0].lower())
    if not parents or len(drives) > 1:
        return ""
    try:
        return os.path.commonpath(parents)
    except ValueError:
        return ""


def _relative_dir_segments(dst_parent: str, root: str) -> tuple[list[str], bool]:
    """Return (relative folder segments, is_inside_root) preserving original display casing."""
    if not dst_parent or dst_parent == ".":
        return [], True
    if root:
        root_clean = os.path.normpath(root)
        parent_clean = os.path.normpath(dst_parent)
        root_nc = os.path.normcase(root_clean)
        parent_nc = os.path.normcase(parent_clean)
        if parent_nc == root_nc:
            return [], True
        prefix = root_nc.rstrip("\\/") + os.sep
        if parent_nc.startswith(prefix):
            rel = parent_clean[len(root_clean.rstrip("\\/")) :].lstrip("\\/")
            segs = [s for s in rel.replace("\\", "/").split("/") if s and s != "."]
            return segs, True
        # Destination sits outside the configured dest_root.
        drive, tail = os.path.splitdrive(parent_clean)
        segs = [s for s in tail.replace("\\", "/").split("/") if s and s != "."]
        if drive:
            segs = [drive.rstrip(":"), *segs]
        return (["_External", *segs] if segs else ["_External"]), False

    drive, tail = os.path.splitdrive(os.path.normpath(dst_parent))
    segs = [s for s in tail.replace("\\", "/").split("/") if s and s != "."]
    if drive:
        segs = [drive.rstrip(":"), *segs]
    return segs, True


class _MutableNode:
    __slots__ = ("path", "name", "children", "files")

    def __init__(self, path: str, name: str) -> None:
        self.path = path
        self.name = name
        self.children: dict[str, _MutableNode] = {}
        self.files: list[dict[str, Any]] = []


def _finalize_node(
    node: _MutableNode,
    *,
    max_files_per_node: int | None,
) -> dict[str, Any]:
    sorted_children = [
        _finalize_node(child, max_files_per_node=max_files_per_node)
        for _, child in sorted(node.children.items(), key=lambda kv: kv[1].name.lower())
    ]
    sorted_files = sorted(node.files, key=lambda f: str(f.get("original_name", "")).lower())

    direct_bytes = sum(int(f.get("size_bytes") or 0) for f in sorted_files)
    direct_collisions = sum(1 for f in sorted_files if f.get("collision"))
    direct_sensitive = sum(1 for f in sorted_files if f.get("sensitive"))
    item_ids: list[str] = [str(f["id"]) for f in sorted_files if f.get("id")]

    file_count = len(sorted_files)
    total_bytes = direct_bytes
    collision_count = direct_collisions
    sensitive_count = direct_sensitive

    for child_dict in sorted_children:
        file_count += int(child_dict["file_count"])
        total_bytes += int(child_dict["total_bytes"])
        collision_count += int(child_dict["collision_count"])
        sensitive_count += int(child_dict["sensitive_count"])
        item_ids.extend(child_dict["item_ids"])

    exposed_files = (
        sorted_files[:max_files_per_node]
        if max_files_per_node is not None and max_files_per_node >= 0
        else sorted_files
    )

    return {
        "path": node.path,
        "name": node.name,
        "file_count": file_count,
        "total_bytes": total_bytes,
        "collision_count": collision_count,
        "sensitive_count": sensitive_count,
        "item_ids": item_ids,
        "children": sorted_children,
        "files": exposed_files,
    }


def build_plan_tree(
    items: list[dict[str, Any]],
    dest_root: str = "",
    *,
    max_files_per_node: int | None = None,
) -> dict[str, Any]:
    """Build an aggregated Before -> After destination folder tree with collision and stage metrics."""
    clean_root = os.path.normpath(dest_root.strip()) if (dest_root or "").strip() else ""
    dest_list: list[str] = []
    for item in items:
        dst = str(item.get("destination_path") or item.get("current_path") or item.get("source_path") or "").strip()
        dest_list.append(dst)

    effective_root = clean_root or _infer_root(dest_list)
    root_name = (Path(effective_root).name or effective_root) if effective_root else "Root"
    root_node = _MutableNode(path=effective_root, name=root_name)

    dest_counts: Counter[str] = Counter()
    for dst in dest_list:
        key = _norm_key(dst)
        if key:
            dest_counts[key] += 1

    stage_counts: Counter[str] = Counter()

    for item, dst_str in zip(items, dest_list, strict=True):
        src_str = str(item.get("source_path") or "")
        cur_str = str(item.get("current_path") or src_str)
        dst_norm = _norm_key(dst_str)
        src_norm = _norm_key(src_str)
        cur_norm = _norm_key(cur_str)

        has_collision = False
        if dst_norm and dest_counts[dst_norm] > 1:
            has_collision = True
        elif dst_str and dst_norm and dst_norm not in (src_norm, cur_norm):
            try:
                if os.path.exists(to_long_path(Path(dst_str))):
                    has_collision = True
            except OSError:
                pass

        classified_by = str(item.get("classified_by") or "pending")
        stage_counts[classified_by] += 1

        file_entry: dict[str, Any] = {
            "id": str(item.get("id") or ""),
            "original_name": str(item.get("original_name") or (Path(dst_str).name if dst_str else "")),
            "source_path": src_str,
            "destination_path": dst_str,
            "size_bytes": int(item.get("size_bytes") or 0),
            "status": str(item.get("status") or "pending"),
            "classified_by": classified_by,
            "confidence": float(item.get("confidence") or 0.0),
            "sensitive": bool(item.get("sensitive", False)),
            "collision": has_collision,
            "category_id": str(item.get("category_id") or ""),
            "subcategory_id": str(item.get("subcategory_id") or ""),
            "tags": _normalize_tags(item),
        }

        dst_parent = str(Path(dst_str).parent) if dst_str else ""
        segments, is_inside = _relative_dir_segments(dst_parent, effective_root)

        cursor = root_node
        acc_segments: list[str] = []
        for seg in segments:
            acc_segments.append(seg)
            seg_key = seg.lower()
            child = cursor.children.get(seg_key)
            if child is None:
                if effective_root and is_inside:
                    child_path = os.path.join(effective_root, *acc_segments)
                else:
                    child_path = "/".join(acc_segments)
                child = _MutableNode(path=child_path, name=seg)
                cursor.children[seg_key] = child
            cursor = child

        cursor.files.append(file_entry)

    tree_dict = _finalize_node(root_node, max_files_per_node=max_files_per_node)
    return {
        "root": effective_root,
        "total_files": tree_dict["file_count"],
        "total_bytes": tree_dict["total_bytes"],
        "collision_count": tree_dict["collision_count"],
        "sensitive_count": tree_dict["sensitive_count"],
        "stage_counts": dict(sorted(stage_counts.items())),
        "tree": tree_dict,
    }
