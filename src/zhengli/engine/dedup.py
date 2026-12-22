"""Exact (SHA-256), duplicate folder (Merkle), and perceptual (pHash / dHash) dedup."""

from __future__ import annotations

import hashlib
import os
import re
from collections import defaultdict
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from zhengli.utils import to_long_path

_COPY_BACKUP_RE = re.compile(r"(副本|copy|backup|备份|新建|\(\d+\)|_\d+$)", re.IGNORECASE)
_BYTE_VERIFY_CHUNK = 256 * 1024  # 256 KiB
_MAX_CONCURRENT_VERIFY_HANDLES = 32


def _format_bytes_human(size_bytes: int) -> str:
    n = max(0, int(size_bytes or 0))
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{n / 1024:.1f} KB"
    if n < 1024**3:
        return f"{n / (1024**2):.1f} MB"
    return f"{n / (1024**3):.2f} GB"


def verify_duplicate_files_byte_equal(paths: list[str]) -> dict[str, Any]:
    """Verify files are byte-for-byte identical via streaming 256 KiB comparison and SHA-256."""
    cleaned = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
    if len(cleaned) < 2:
        missing = [p for p in cleaned if not os.path.isfile(to_long_path(Path(p)))]
        return {
            "verified_exact": False,
            "checked_count": len(cleaned),
            "size_bytes": 0,
            "sha256": "",
            "mismatched_paths": [],
            "missing_paths": missing,
            "summary": "至少需要 2 个文件才能进行逐字节比对",
        }

    missing_paths: list[str] = []
    existing: list[tuple[str, str, int]] = []
    for raw_p in cleaned:
        lp = to_long_path(Path(raw_p))
        try:
            if not os.path.isfile(lp):
                missing_paths.append(raw_p)
                continue
            sz = int(os.path.getsize(lp))
        except OSError:
            missing_paths.append(raw_p)
            continue
        existing.append((raw_p, lp, sz))

    if len(existing) < 2:
        ref_size = existing[0][2] if existing else 0
        return {
            "verified_exact": False,
            "checked_count": len(existing),
            "size_bytes": ref_size,
            "sha256": "",
            "mismatched_paths": [],
            "missing_paths": missing_paths,
            "summary": f"可用文件不足 2 个（缺失 {len(missing_paths)} 个），无法完成逐字节比对",
        }

    ref_orig, ref_lp, ref_size = existing[0]
    mismatched_paths: list[str] = []
    same_size_peers: list[tuple[str, str]] = []
    for orig_p, lp, sz in existing[1:]:
        if sz != ref_size:
            mismatched_paths.append(orig_p)
        else:
            same_size_peers.append((orig_p, lp))

    hasher = hashlib.sha256()
    ref_failed = False

    # Process peers in bounded handle batches so huge duplicate groups never hit EMFILE.
    peer_batches: list[list[tuple[str, str]]] = (
        [
            same_size_peers[i : i + _MAX_CONCURRENT_VERIFY_HANDLES]
            for i in range(0, len(same_size_peers), _MAX_CONCURRENT_VERIFY_HANDLES)
        ]
        if same_size_peers
        else [[]]
    )

    for batch_idx, batch in enumerate(peer_batches):
        compute_hash = batch_idx == 0
        with ExitStack() as stack:
            try:
                ref_fh = stack.enter_context(open(ref_lp, "rb"))
            except OSError:
                missing_paths.append(ref_orig)
                ref_failed = True
                break

            active_peers: list[tuple[str, Any]] = []
            for p_orig, p_lp in batch:
                try:
                    p_fh = stack.enter_context(open(p_lp, "rb"))
                    active_peers.append((p_orig, p_fh))
                except OSError:
                    missing_paths.append(p_orig)

            while True:
                if not compute_hash and not active_peers:
                    break
                try:
                    ref_chunk = ref_fh.read(_BYTE_VERIFY_CHUNK)
                except OSError:
                    missing_paths.append(ref_orig)
                    ref_failed = True
                    break

                if compute_hash and ref_chunk:
                    hasher.update(ref_chunk)

                if not ref_chunk:
                    # Ensure no peer grew past EOF mid-comparison.
                    for p_orig, p_fh in active_peers:
                        try:
                            if p_fh.read(1):
                                mismatched_paths.append(p_orig)
                        except OSError:
                            missing_paths.append(p_orig)
                    break

                next_active: list[tuple[str, Any]] = []
                for p_orig, p_fh in active_peers:
                    try:
                        peer_chunk = p_fh.read(_BYTE_VERIFY_CHUNK)
                    except OSError:
                        missing_paths.append(p_orig)
                        continue
                    if peer_chunk != ref_chunk:
                        mismatched_paths.append(p_orig)
                    else:
                        next_active.append((p_orig, p_fh))
                active_peers = next_active

        if ref_failed:
            break

    checked_count = len(existing)
    verified = (not ref_failed) and (not missing_paths) and (not mismatched_paths) and (checked_count >= 2)
    sha_hex = "" if ref_failed else hasher.hexdigest()

    if verified:
        summary = f"已逐字节比对 {checked_count} 个文件（{_format_bytes_human(ref_size)}），100% 完全一致"
    elif mismatched_paths:
        summary = "发现字节差异，非完全相同文件！"
    else:
        summary = f"部分文件缺失或不可读取（缺失 {len(missing_paths)} 个），无法确认完全一致"

    return {
        "verified_exact": verified,
        "checked_count": checked_count,
        "size_bytes": ref_size,
        "sha256": sha_hex,
        "mismatched_paths": mismatched_paths,
        "missing_paths": missing_paths,
        "summary": summary,
    }


def _parse_hex_hash(value: str) -> int | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    try:
        return int(cleaned, 16)
    except ValueError:
        return None


def hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _pair_key(id_a: str, id_b: str) -> tuple[str, str]:
    return (id_a, id_b) if id_a <= id_b else (id_b, id_a)


def _norm_dir_path(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    resolved = os.path.realpath(os.path.abspath(s))
    if os.name == "nt":
        drive, tail = os.path.splitdrive(resolved)
        if drive and tail in ("", "\\", "/"):
            return f"{drive}\\"
        return resolved.rstrip("\\/")
    if resolved == "/":
        return "/"
    return resolved.rstrip("/")


def _is_copy_or_backup_path(path_str: str) -> bool:
    if not path_str:
        return False
    p = Path(path_str)
    return bool(_COPY_BACKUP_RE.search(p.stem) or _COPY_BACKUP_RE.search(p.parent.name))


def _is_copy_or_backup_dir(dir_str: str) -> bool:
    if not dir_str:
        return False
    p = Path(dir_str)
    return bool(_COPY_BACKUP_RE.search(p.name) or _COPY_BACKUP_RE.search(p.parent.name))


def _pick_keep_exact(items: list[dict[str, Any]]) -> str:
    """Prefer clean non-copy names, shallower depth, shorter path, then earlier mtime/created."""
    def _rank(x: dict[str, Any]) -> tuple[int, int, int, float, str]:
        src_path = str(x.get("current_path") or x.get("source_path") or "")
        is_copy = 1 if _is_copy_or_backup_path(src_path) else 0
        depth = len(Path(src_path).parts) if src_path else 0
        mtime_ns = int(x.get("mtime_ns") or 0)
        mtime_rank = float(mtime_ns) if mtime_ns > 0 else float("inf")
        return (is_copy, depth, len(src_path), mtime_rank, str(x.get("created_at", "")))

    ranked = sorted(items, key=_rank)
    return ranked[0]["id"]


def _is_strict_child_of_any(dir_key: str, parents: set[str]) -> bool:
    sep = "\\" if os.name == "nt" else "/"
    for parent in parents:
        if parent == dir_key:
            continue
        prefix = parent if parent.endswith(sep) else parent + sep
        if dir_key.startswith(prefix):
            return True
    return False


def find_duplicate_folders(
    items: list[dict[str, Any]],
    *,
    min_files: int = 2,
    min_bytes: int = 1048576,
) -> list[dict[str, Any]]:
    """Find identical directory subtrees via deterministic bottom-up Merkle hashes.

    Nested duplicate subtrees strictly inside an already-matched duplicate parent
    group are collapsed so reclaimable bytes are never double-counted.
    """
    direct_files: dict[str, list[tuple[str, int, str, str, int]]] = defaultdict(list)
    child_dirs: dict[str, set[str]] = defaultdict(set)
    dir_display: dict[str, str] = {}
    all_dir_keys: set[str] = set()

    for it in items:
        if it.get("status") in ("quarantined", "trashed"):
            continue
        if it.get("is_project_dir"):
            continue
        sha = (it.get("sha256") or "").strip()
        if not sha:
            continue
        raw_path = str(it.get("current_path") or it.get("source_path") or "").strip()
        if not raw_path:
            continue
        norm_file = _norm_dir_path(raw_path)
        parent_raw = os.path.dirname(norm_file)
        if not parent_raw:
            continue
        norm_parent = _norm_dir_path(parent_raw)
        parent_key = os.path.normcase(norm_parent)
        dir_display.setdefault(parent_key, norm_parent)
        all_dir_keys.add(parent_key)

        fname_lower = os.path.basename(norm_file).lower()
        size_bytes = int(it.get("size_bytes") or 0)
        mtime_ns = int(it.get("mtime_ns") or 0)
        item_id = str(it.get("id") or "")
        direct_files[parent_key].append((fname_lower, size_bytes, sha, item_id, mtime_ns))

        # Wire ancestor chain so empty intermediate wrapper directories get Merkle hashes too
        cur_display = norm_parent
        cur_key = parent_key
        while True:
            up_raw = os.path.dirname(cur_display)
            if not up_raw:
                break
            norm_up = _norm_dir_path(up_raw)
            up_key = os.path.normcase(norm_up)
            if up_key == cur_key:
                break
            dir_display.setdefault(up_key, norm_up)
            child_dirs[up_key].add(cur_key)
            all_dir_keys.add(up_key)
            cur_display = norm_up
            cur_key = up_key

    if not all_dir_keys:
        return []

    # Post-order traversal: deepest directories first
    ordered_keys = sorted(
        all_dir_keys,
        key=lambda k: len(Path(dir_display[k]).parts),
        reverse=True,
    )
    merkle_by_dir: dict[str, str] = {}
    stats_by_dir: dict[str, dict[str, Any]] = {}

    for d_key in ordered_keys:
        d_files = direct_files.get(d_key, [])
        d_children = child_dirs.get(d_key, set())
        h = hashlib.blake2b(digest_size=16)

        file_count = 0
        total_bytes = 0
        oldest_mtime_ns = 0
        item_ids: list[str] = []

        for fname_low, sz, sha, iid, mtime_ns in sorted(d_files, key=lambda t: (t[0], t[1], t[2])):
            h.update(b"F\0")
            h.update(fname_low.encode("utf-8"))
            h.update(b"\0")
            h.update(str(sz).encode("ascii"))
            h.update(b"\0")
            h.update(sha.encode("ascii"))
            h.update(b"\n")
            file_count += 1
            total_bytes += sz
            if iid:
                item_ids.append(iid)
            if mtime_ns > 0 and (oldest_mtime_ns == 0 or mtime_ns < oldest_mtime_ns):
                oldest_mtime_ns = mtime_ns

        child_tuples: list[tuple[str, str]] = []
        for c_key in d_children:
            c_hash = merkle_by_dir.get(c_key)
            if not c_hash:
                continue
            c_stats = stats_by_dir[c_key]
            c_name_low = os.path.basename(dir_display[c_key].rstrip("\\/")).lower()
            child_tuples.append((c_name_low, c_hash))
            file_count += c_stats["file_count"]
            total_bytes += c_stats["total_bytes"]
            item_ids.extend(c_stats["item_ids"])
            c_oldest = c_stats["oldest_mtime_ns"]
            if c_oldest > 0 and (oldest_mtime_ns == 0 or c_oldest < oldest_mtime_ns):
                oldest_mtime_ns = c_oldest

        if file_count == 0:
            continue

        for c_name_low, c_hash in sorted(child_tuples):
            h.update(b"D\0")
            h.update(c_name_low.encode("utf-8"))
            h.update(b"\0")
            h.update(c_hash.encode("ascii"))
            h.update(b"\n")

        merkle_by_dir[d_key] = h.hexdigest()
        stats_by_dir[d_key] = {
            "dir_path": dir_display[d_key],
            "file_count": file_count,
            "total_bytes": total_bytes,
            "oldest_mtime_ns": oldest_mtime_ns,
            "item_ids": item_ids,
        }

    by_merkle: dict[str, list[str]] = defaultdict(list)
    for d_key, mhash in merkle_by_dir.items():
        st = stats_by_dir[d_key]
        if st["file_count"] >= min_files and st["total_bytes"] >= min_bytes:
            by_merkle[mhash].append(d_key)

    candidates: list[tuple[str, list[str], int, int, int]] = []
    for mhash, d_keys in by_merkle.items():
        if len(d_keys) < 2:
            continue
        sample = stats_by_dir[d_keys[0]]
        min_depth = min(len(Path(dir_display[k]).parts) for k in d_keys)
        candidates.append((mhash, d_keys, sample["file_count"], sample["total_bytes"], min_depth))

    # Largest groups first; shallower parents win ties (e.g. wrapper/sub vs sub)
    candidates.sort(key=lambda c: (-c[3], -c[2], c[4]))

    claimed_dirs: set[str] = set()
    groups: list[dict[str, Any]] = []

    for mhash, d_keys, file_count, total_bytes, _min_depth in candidates:
        if all(k in claimed_dirs or _is_strict_child_of_any(k, claimed_dirs) for k in d_keys):
            continue
        # Rank directories to pick the cleanest original copy to keep
        ranked_keys = sorted(
            d_keys,
            key=lambda k: (
                1 if _is_copy_or_backup_dir(dir_display[k]) else 0,
                len(Path(dir_display[k]).parts),
                len(dir_display[k]),
                float(stats_by_dir[k]["oldest_mtime_ns"])
                if stats_by_dir[k]["oldest_mtime_ns"] > 0
                else float("inf"),
            ),
        )
        keep_dir = dir_display[ranked_keys[0]]
        dirs_payload = [
            {
                "dir_path": stats_by_dir[k]["dir_path"],
                "file_count": stats_by_dir[k]["file_count"],
                "total_bytes": stats_by_dir[k]["total_bytes"],
                "oldest_mtime_ns": stats_by_dir[k]["oldest_mtime_ns"],
                "item_ids": list(stats_by_dir[k]["item_ids"]),
            }
            for k in ranked_keys
        ]
        reclaimable = total_bytes * (len(dirs_payload) - 1)
        groups.append(
            {
                "group_id": f"dir_{mhash[:12]}",
                "merkle_hash": mhash,
                "folder_name": os.path.basename(keep_dir.rstrip("\\/")) or keep_dir,
                "file_count": file_count,
                "total_bytes": total_bytes,
                "reclaimable_bytes": reclaimable,
                "keep_dir": keep_dir,
                "dirs": dirs_payload,
            }
        )
        claimed_dirs.update(d_keys)

    groups.sort(key=lambda g: g["reclaimable_bytes"], reverse=True)
    return groups


def _pick_keep_visual(items: list[dict[str, Any]]) -> str:
    """Prefer RAW, then highest resolution, then largest byte size, then executed."""
    ranked = sorted(
        items,
        key=lambda x: (
            0 if x.get("media_kind") == "raw" else 1,
            -((x.get("width") or 0) * (x.get("height") or 0)),
            -(x.get("size_bytes") or 0),
            0 if x.get("status") == "executed" else 1,
            str(x.get("created_at", "")),
        ),
    )
    return ranked[0]["id"]


def find_duplicate_groups(
    items: list[dict[str, Any]],
    dismissed_pairs: set[tuple[str, str]],
    *,
    phash_threshold: int = 8,
    max_near_groups: int = 200,
    include_folders: bool = False,
) -> dict[str, Any]:
    """Compute exact (SHA-256) and near-duplicate (pHash) image groups."""
    # 1) Exact duplicates by SHA-256
    by_sha: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        sha = (it.get("sha256") or "").strip()
        if sha:
            by_sha[sha].append(it)

    exact_groups: list[dict[str, Any]] = []
    reclaimable_bytes = 0
    for sha, grp in by_sha.items():
        if len(grp) < 2:
            continue
        # Keep group if at least one pair inside is not dismissed
        has_active_pair = False
        for i in range(len(grp)):
            for j in range(i + 1, len(grp)):
                if _pair_key(grp[i]["id"], grp[j]["id"]) not in dismissed_pairs:
                    has_active_pair = True
                    break
            if has_active_pair:
                break
        if not has_active_pair:
            continue

        keep_id = _pick_keep_exact(grp)
        extra_bytes = sum(x.get("size_bytes", 0) for x in grp if x["id"] != keep_id)
        reclaimable_bytes += extra_bytes
        exact_groups.append(
            {
                "group_id": f"exact_{sha[:12]}",
                "kind": "exact",
                "match_level": "exact_bytes",
                "verified_exact": True,
                "risk_hint": "SHA-256 与字节大小完全一致，可安全清理多余副本",
                "sha256": sha,
                "distance": 0,
                "keep_id": keep_id,
                "reclaimable_bytes": extra_bytes,
                "items": grp,
            }
        )
    exact_groups.sort(key=lambda g: g["reclaimable_bytes"], reverse=True)

    # 2) Near-duplicate images by 64-bit pHash (skip identical sha256 pairs)
    hashed: list[tuple[dict[str, Any], int, int | None]] = []
    for it in items:
        if it.get("media_kind") not in ("photo", "raw", "design"):
            continue
        ph = _parse_hex_hash(it.get("phash", ""))
        if ph is not None:
            dh = _parse_hex_hash(it.get("dhash", ""))
            hashed.append((it, ph, dh))

    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    pair_distances: list[tuple[int, int, int]] = []
    n = len(hashed)

    def _check_pair(i: int, j: int) -> None:
        item_a, ph_a, _ = hashed[i]
        item_b, ph_b, _ = hashed[j]
        sha_a = item_a.get("sha256") or ""
        sha_b = item_b.get("sha256") or ""
        if sha_a and sha_a == sha_b:
            return
        if _pair_key(item_a["id"], item_b["id"]) in dismissed_pairs:
            return
        dist = hamming_distance(ph_a, ph_b)
        if dist <= phash_threshold:
            union(i, j)
            pair_distances.append((i, j, dist))

    if n <= 2500:
        for i in range(n):
            for j in range(i + 1, n):
                _check_pair(i, j)
    else:
        # Multi-band LSH bucketing (8 bands of 8 bits) keeps 50k photo libraries snappy.
        buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
        for idx, (_, ph, _) in enumerate(hashed):
            for band in range(8):
                key = (band, (ph >> (band * 8)) & 0xFF)
                buckets[key].append(idx)
        seen_pairs: set[tuple[int, int]] = set()
        for members in buckets.values():
            if len(members) < 2 or len(members) > 400:
                continue
            for a_i in range(len(members)):
                i = members[a_i]
                for b_i in range(a_i + 1, len(members)):
                    j = members[b_i]
                    pk = (i, j) if i < j else (j, i)
                    if pk in seen_pairs:
                        continue
                    seen_pairs.add(pk)
                    _check_pair(pk[0], pk[1])

    comp_map: dict[int, set[int]] = defaultdict(set)
    comp_min_dist: dict[int, int] = {}
    for i, j, dist in pair_distances:
        root = find(i)
        comp_map[root].add(i)
        comp_map[root].add(j)
        prev = comp_min_dist.get(root)
        if prev is None or dist < prev:
            comp_min_dist[root] = dist

    near_groups: list[dict[str, Any]] = []
    for root, idxs in comp_map.items():
        if len(idxs) < 2:
            continue
        grp_items = [hashed[i][0] for i in sorted(idxs)]
        keep_id = _pick_keep_visual(grp_items)
        near_groups.append(
            {
                "group_id": f"near_{grp_items[0]['id']}",
                "kind": "near",
                "match_level": "suspected_similar",
                "verified_exact": False,
                "risk_hint": "画面近似但不一定完全相同，请先对比预览再决定",
                "sha256": "",
                "distance": comp_min_dist.get(root, 0),
                "keep_id": keep_id,
                "reclaimable_bytes": sum(x.get("size_bytes", 0) for x in grp_items if x["id"] != keep_id),
                "items": grp_items,
            }
        )
    near_groups.sort(key=lambda g: (g["distance"], -g["reclaimable_bytes"]))
    near_groups = near_groups[:max_near_groups]

    result: dict[str, Any] = {
        "exact_groups": exact_groups,
        "near_groups": near_groups,
        "exact_count": len(exact_groups),
        "near_count": len(near_groups),
        "reclaimable_bytes": reclaimable_bytes,
    }
    if include_folders:
        folder_groups = find_duplicate_folders(items)
        result["folder_groups"] = folder_groups
        result["folder_count"] = len(folder_groups)
    return result
