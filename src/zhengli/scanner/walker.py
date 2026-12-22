"""Recursive file scanner with atomic project-folder protection and sidecar pairing."""

from __future__ import annotations

import fnmatch
import heapq
import os
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from zhengli.config import AppSettings
from zhengli.utils import is_subpath, normalize_ext, to_long_path

MediaKind = Literal[
    "photo",
    "raw",
    "video",
    "document",
    "design",
    "audio",
    "ebook",
    "code_data",
    "archive_installer",
    "other",
]

PHOTO_EXTS = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".bmp", ".tif", ".tiff", ".avif"}
)
RAW_EXTS = frozenset(
    {".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".raf", ".rw2", ".pef", ".srw"}
)
VIDEO_EXTS = frozenset(
    {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".flv", ".wmv", ".mts", ".m2ts", ".ts", ".3gp"}
)
DOC_EXTS = frozenset(
    {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".rtf", ".odt", ".ods", ".odp"}
)
DESIGN_EXTS = frozenset(
    {".psd", ".psb", ".ai", ".svg", ".eps", ".fig", ".sketch", ".ttf", ".otf", ".woff", ".woff2", ".cube", ".3dl", ".blend", ".obj", ".fbx", ".glb", ".gltf", ".c4d"}
)
AUDIO_EXTS = frozenset(
    {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".opus", ".wma", ".aiff", ".alac"}
)
EBOOK_EXTS = frozenset({".epub", ".mobi", ".azw3", ".azw", ".cbz", ".cbr"})
CODE_DATA_EXTS = frozenset(
    {
        ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".java", ".kt", ".go", ".rs",
        ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".swift", ".sh", ".ps1", ".bat",
        ".sql", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".xml", ".csv", ".tsv",
        ".ipynb", ".sqlite", ".db", ".parquet", ".html", ".css", ".scss", ".vue", ".svelte",
    }
)
ARCHIVE_INSTALLER_EXTS = frozenset(
    {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".exe", ".msi", ".msix", ".iso", ".img", ".dmg", ".apk"}
)

SIDECAR_METADATA_EXTS = frozenset({".xmp", ".aae", ".thm", ".pp3", ".dop"})
VIDEO_SUBTITLE_EXTS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".nfo", ".lrc"})

EXTENSION_KIND_MAP: dict[str, MediaKind] = {}
for _exts, _kind in (
    (PHOTO_EXTS, "photo"),
    (RAW_EXTS, "raw"),
    (VIDEO_EXTS, "video"),
    (DOC_EXTS, "document"),
    (DESIGN_EXTS, "design"),
    (AUDIO_EXTS, "audio"),
    (EBOOK_EXTS, "ebook"),
    (CODE_DATA_EXTS, "code_data"),
    (ARCHIVE_INSTALLER_EXTS, "archive_installer"),
):
    for _ext in _exts:
        EXTENSION_KIND_MAP[_ext] = _kind


def classify_media_kind(ext: str) -> MediaKind:
    return EXTENSION_KIND_MAP.get(normalize_ext(ext), "other")


def is_ignored_file(name: str, globs: list[str]) -> bool:
    lower = name.lower()
    return any(fnmatch.fnmatch(lower, g.lower()) for g in globs)


def is_project_directory(dir_path: Path, markers: list[str]) -> str | None:
    """Return the matched marker if dir_path looks like an atomic multi-file project."""
    try:
        entries = list(os.scandir(to_long_path(dir_path)))
    except OSError:
        return None
    names = [e.name for e in entries]
    names_lower = {n.lower(): n for n in names}
    for marker in markers:
        if any(ch in marker for ch in "*?[]"):
            for n in names:
                if fnmatch.fnmatch(n.lower(), marker.lower()):
                    return marker
        else:
            if marker.lower() in names_lower:
                return marker
    return None


@dataclass
class ScannedUnit:
    path: Path
    original_name: str
    ext: str
    media_kind: MediaKind
    size_bytes: int
    mtime_ns: int
    is_project_dir: bool = False
    project_marker: str = ""
    sidecars: list[str] = field(default_factory=list)


@dataclass
class ScanResult:
    units: list[ScannedUnit] = field(default_factory=list)
    skipped_projects: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)


def _dir_size_and_mtime(dir_path: Path) -> tuple[int, int]:
    total = 0
    latest_mtime = 0
    try:
        st = os.stat(to_long_path(dir_path))
        latest_mtime = st.st_mtime_ns
    except OSError:
        pass
    for root, _dirs, files in os.walk(to_long_path(dir_path)):
        for fn in files:
            try:
                st = os.stat(os.path.join(root, fn))
                total += st.st_size
                if st.st_mtime_ns > latest_mtime:
                    latest_mtime = st.st_mtime_ns
            except OSError:
                continue
    return total, latest_mtime


def _group_directory_files(entries: list[tuple[Path, os.stat_result]]) -> list[ScannedUnit]:
    """Pair companion/sidecar files sharing the same directory + case-insensitive stem.

    Handles:
    - RAW + JPG/JPEG/HEIC + XMP/AAE/THM/PP3/DOP (RAW is primary)
    - HEIC/JPG + MOV (Apple Live Photo, photo is primary if small MOV <= 15 MB)
    - Video + SRT/ASS/SSA/VTT/NFO (video is primary)
    - Photo + XMP/AAE (photo is primary)
    - Audio + LRC (audio is primary)
    """
    by_stem: dict[str, list[tuple[Path, os.stat_result, str]]] = {}
    for p, st in entries:
        ext = normalize_ext(p.suffix)
        stem_key = p.stem.lower()
        # Handle double sidecar extensions like IMG_001.CR3.xmp or movie.en.srt
        if ext in SIDECAR_METADATA_EXTS and "." in p.stem:
            inner_ext = normalize_ext(Path(p.stem).suffix)
            if inner_ext in RAW_EXTS or inner_ext in PHOTO_EXTS or inner_ext in VIDEO_EXTS:
                stem_key = Path(p.stem).stem.lower()
        elif ext in VIDEO_SUBTITLE_EXTS and "." in p.stem:
            lang_part = p.stem.rsplit(".", 1)[-1].lower()
            if lang_part in {"en", "eng", "zh", "chs", "cht", "cn", "jp", "ja", "sc", "tc", "zh-cn", "zh-tw"}:
                stem_key = p.stem.rsplit(".", 1)[0].lower()
        by_stem.setdefault(stem_key, []).append((p, st, ext))

    units: list[ScannedUnit] = []
    for group in by_stem.values():
        if len(group) == 1:
            p, st, ext = group[0]
            units.append(
                ScannedUnit(
                    path=p,
                    original_name=p.name,
                    ext=ext,
                    media_kind=classify_media_kind(ext),
                    size_bytes=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                )
            )
            continue

        consumed: set[int] = set()

        # 1) RAW camera groups: RAW primary absorbs companion JPG/HEIC + metadata sidecars.
        raw_indices = [i for i, (_, _, ext) in enumerate(group) if ext in RAW_EXTS]
        if raw_indices:
            primary_idx = raw_indices[0]
            p, st, ext = group[primary_idx]
            sidecars: list[str] = []
            consumed.add(primary_idx)
            for i, (sp, _, sext) in enumerate(group):
                if i == primary_idx:
                    continue
                if sext in SIDECAR_METADATA_EXTS or sext in {".jpg", ".jpeg", ".heic"}:
                    sidecars.append(str(sp))
                    consumed.add(i)
            units.append(
                ScannedUnit(
                    path=p,
                    original_name=p.name,
                    ext=ext,
                    media_kind="raw",
                    size_bytes=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                    sidecars=sorted(sidecars),
                )
            )

        # 2) Video groups: video primary absorbs subtitles/NFO/metadata sidecars.
        video_indices = [
            i for i, (_, _, ext) in enumerate(group) if i not in consumed and ext in VIDEO_EXTS
        ]
        photo_indices = [
            i for i, (_, _, ext) in enumerate(group) if i not in consumed and ext in PHOTO_EXTS
        ]

        # Check Apple Live Photo (HEIC/JPG + short MOV <= 15 MiB) before standalone video
        if photo_indices and len(video_indices) == 1:
            vi = video_indices[0]
            vp, vst, vext = group[vi]
            pi = photo_indices[0]
            pp, pst, pext = group[pi]
            if vext == ".mov" and pext in {".heic", ".heif", ".jpg", ".jpeg"} and vst.st_size <= 15 * 1024 * 1024:
                sidecars = [str(vp)]
                consumed.add(pi)
                consumed.add(vi)
                for i, (sp, _, sext) in enumerate(group):
                    if i not in consumed and sext in SIDECAR_METADATA_EXTS:
                        sidecars.append(str(sp))
                        consumed.add(i)
                units.append(
                    ScannedUnit(
                        path=pp,
                        original_name=pp.name,
                        ext=pext,
                        media_kind="photo",
                        size_bytes=pst.st_size,
                        mtime_ns=pst.st_mtime_ns,
                        sidecars=sorted(sidecars),
                    )
                )
                video_indices = []
                photo_indices = [i for i in photo_indices if i not in consumed]

        for vi in video_indices:
            if vi in consumed:
                continue
            vp, vst, vext = group[vi]
            sidecars = []
            consumed.add(vi)
            for i, (sp, _, sext) in enumerate(group):
                if i not in consumed and (sext in VIDEO_SUBTITLE_EXTS or sext in SIDECAR_METADATA_EXTS):
                    sidecars.append(str(sp))
                    consumed.add(i)
            units.append(
                ScannedUnit(
                    path=vp,
                    original_name=vp.name,
                    ext=vext,
                    media_kind="video",
                    size_bytes=vst.st_size,
                    mtime_ns=vst.st_mtime_ns,
                    sidecars=sorted(sidecars),
                )
            )

        # 3) Photo + XMP/AAE sidecars
        for pi in photo_indices:
            if pi in consumed:
                continue
            pp, pst, pext = group[pi]
            sidecars = []
            consumed.add(pi)
            for i, (sp, _, sext) in enumerate(group):
                if i not in consumed and sext in SIDECAR_METADATA_EXTS:
                    sidecars.append(str(sp))
                    consumed.add(i)
            units.append(
                ScannedUnit(
                    path=pp,
                    original_name=pp.name,
                    ext=pext,
                    media_kind="photo",
                    size_bytes=pst.st_size,
                    mtime_ns=pst.st_mtime_ns,
                    sidecars=sorted(sidecars),
                )
            )

        # 4) Audio + LRC lyrics
        audio_indices = [
            i for i, (_, _, ext) in enumerate(group) if i not in consumed and ext in AUDIO_EXTS
        ]
        for ai in audio_indices:
            ap, ast, aext = group[ai]
            sidecars = []
            consumed.add(ai)
            for i, (sp, _, sext) in enumerate(group):
                if i not in consumed and sext == ".lrc":
                    sidecars.append(str(sp))
                    consumed.add(i)
            units.append(
                ScannedUnit(
                    path=ap,
                    original_name=ap.name,
                    ext=aext,
                    media_kind="audio",
                    size_bytes=ast.st_size,
                    mtime_ns=ast.st_mtime_ns,
                    sidecars=sorted(sidecars),
                )
            )

        # 5) Remaining independent files sharing a stem (e.g., report.pdf & report.docx)
        for i, (p, st, ext) in enumerate(group):
            if i in consumed:
                continue
            units.append(
                ScannedUnit(
                    path=p,
                    original_name=p.name,
                    ext=ext,
                    media_kind=classify_media_kind(ext),
                    size_bytes=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                )
            )

    return units


def scan_directory(
    source_dir: Path,
    settings: AppSettings,
    *,
    recursive: bool = True,
    exclude_roots: list[Path] | None = None,
) -> ScanResult:
    """Walk source_dir safely, protecting project folders and pairing sidecars."""
    root_path = Path(source_dir).resolve()
    result = ScanResult()
    if not root_path.exists() or not root_path.is_dir():
        result.errors.append({"path": str(root_path), "error": "Source directory does not exist"})
        return result

    ignore_dirs_lower = {d.lower() for d in settings.ignore_dir_names}
    excluded = [Path(p).resolve() for p in (exclude_roots or []) if p]

    stack: list[Path] = [root_path]
    while stack:
        current = stack.pop()
        # Never walk into excluded roots (e.g., destination_root if nested inside source, unless equal to source for in-place)
        if current != root_path and any(is_subpath(current, ex) for ex in excluded):
            continue

        try:
            raw_entries = list(os.scandir(to_long_path(current)))
        except OSError as exc:
            result.errors.append({"path": str(current), "error": str(exc)})
            continue

        file_entries: list[tuple[Path, os.stat_result]] = []
        subdirs: list[Path] = []

        for entry in raw_entries:
            try:
                if entry.is_symlink():
                    continue
                entry_path = current / entry.name
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.lower() in ignore_dirs_lower:
                        continue
                    if any(is_subpath(entry_path, ex) for ex in excluded if ex != root_path):
                        continue
                    subdirs.append(entry_path)
                elif entry.is_file(follow_symlinks=False):
                    if is_ignored_file(entry.name, settings.ignore_file_globs):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    file_entries.append((entry_path, st))
            except OSError as exc:
                result.errors.append({"path": str(current / entry.name), "error": str(exc)})

        if file_entries:
            result.units.extend(_group_directory_files(file_entries))

        if recursive:
            for sub in sorted(subdirs, reverse=True):
                marker = is_project_directory(sub, settings.project_markers)
                if marker is not None:
                    if settings.project_policy == "move_whole":
                        size_bytes, mtime_ns = _dir_size_and_mtime(sub)
                        result.units.append(
                            ScannedUnit(
                                path=sub,
                                original_name=sub.name,
                                ext="",
                                media_kind="code_data" if marker in {".git", "package.json", "pyproject.toml", "Cargo.toml", "go.mod"} else "design",
                                size_bytes=size_bytes,
                                mtime_ns=mtime_ns,
                                is_project_dir=True,
                                project_marker=marker,
                            )
                        )
                    else:
                        result.skipped_projects.append({"path": str(sub), "marker": marker})
                    continue
                stack.append(sub)

    result.units.sort(key=lambda u: str(u.path).lower())
    return result


_AGE_BUCKETS = ("<7d", "7-30d", "30-90d", "90-365d", ">365d")


def _age_bucket_for_days(age_days: float) -> str:
    if age_days < 7.0:
        return "<7d"
    if age_days < 30.0:
        return "7-30d"
    if age_days < 90.0:
        return "30-90d"
    if age_days < 365.0:
        return "90-365d"
    return ">365d"


def audit_directory(
    root: Path,
    settings: AppSettings,
    *,
    recursive: bool = True,
    exclude_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Instant sub-second os.scandir disk audit (WizTree-style overview before AI runs)."""
    t0 = time.perf_counter()
    root_path = Path(root).resolve()
    if not root_path.exists() or not root_path.is_dir():
        raise FileNotFoundError(f"Directory does not exist: {root_path}")

    ignore_dirs_lower = {d.lower() for d in settings.ignore_dir_names}
    excluded = [Path(p).resolve() for p in (exclude_roots or []) if p]

    total_files = 0
    total_bytes = 0
    stale_90d_files = 0
    stale_90d_bytes = 0
    skipped_projects: list[dict[str, str]] = []

    kind_stats: dict[str, list[int]] = {}
    ext_stats: dict[str, list[int]] = {}
    age_stats: dict[str, list[int]] = {b: [0, 0] for b in _AGE_BUCKETS}
    folder_stats: dict[str, list[Any]] = {}  # key -> [name, count, bytes]
    size_counts: Counter[int] = Counter()
    largest_heap: list[tuple[int, int, dict[str, Any]]] = []
    heap_seq = 0
    now_ts = time.time()

    # Stack entries: (dir_path, top_folder_path_str, top_folder_name)
    stack: list[tuple[Path, str, str]] = [(root_path, str(root_path), root_path.name or str(root_path))]

    while stack:
        current, top_path_str, top_name = stack.pop()
        if current != root_path and any(is_subpath(current, ex) for ex in excluded if ex != root_path):
            continue

        try:
            raw_entries = list(os.scandir(to_long_path(current)))
        except OSError:
            continue

        subdirs: list[Path] = []
        for entry in raw_entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.lower() in ignore_dirs_lower:
                        continue
                    entry_path = current / entry.name
                    if any(is_subpath(entry_path, ex) for ex in excluded if ex != root_path):
                        continue
                    subdirs.append(entry_path)
                elif entry.is_file(follow_symlinks=False):
                    if is_ignored_file(entry.name, settings.ignore_file_globs):
                        continue
                    st = entry.stat(follow_symlinks=False)
                    sz = int(st.st_size)
                    mtime_sec = float(st.st_mtime)
                    ext = normalize_ext(Path(entry.name).suffix)
                    kind = classify_media_kind(ext)

                    total_files += 1
                    total_bytes += sz
                    if sz > 0:
                        size_counts[sz] += 1

                    ks = kind_stats.get(kind)
                    if ks is None:
                        kind_stats[kind] = [1, sz]
                    else:
                        ks[0] += 1
                        ks[1] += sz

                    ext_key = ext or "(no ext)"
                    es = ext_stats.get(ext_key)
                    if es is None:
                        ext_stats[ext_key] = [1, sz]
                    else:
                        es[0] += 1
                        es[1] += sz

                    age_days = max(0.0, (now_ts - mtime_sec) / 86400.0)
                    bucket = _age_bucket_for_days(age_days)
                    ab = age_stats[bucket]
                    ab[0] += 1
                    ab[1] += sz
                    if age_days >= 90.0:
                        stale_90d_files += 1
                        stale_90d_bytes += sz

                    fs = folder_stats.get(top_path_str)
                    if fs is None:
                        folder_stats[top_path_str] = [top_name, 1, sz]
                    else:
                        fs[1] += 1
                        fs[2] += sz

                    if len(largest_heap) < 20 or sz > largest_heap[0][0]:
                        heap_seq += 1
                        entry_path = current / entry.name
                        mtime_iso = datetime.fromtimestamp(mtime_sec, tz=UTC).isoformat(timespec="seconds")
                        item = (
                            sz,
                            heap_seq,
                            {
                                "path": str(entry_path),
                                "name": entry.name,
                                "size_bytes": sz,
                                "ext": ext,
                                "media_kind": kind,
                                "mtime_iso": mtime_iso,
                            },
                        )
                        if len(largest_heap) < 20:
                            heapq.heappush(largest_heap, item)
                        else:
                            heapq.heapreplace(largest_heap, item)
            except OSError:
                continue

        if recursive:
            for sub in subdirs:
                marker = is_project_directory(sub, settings.project_markers)
                if marker is not None:
                    skipped_projects.append({"path": str(sub), "marker": marker})
                    continue
                if current == root_path:
                    stack.append((sub, str(sub), sub.name))
                else:
                    stack.append((sub, top_path_str, top_name))

    exact_size_dup_groups = 0
    potential_dup_bytes = 0
    for sz, cnt in size_counts.items():
        if cnt >= 2:
            exact_size_dup_groups += 1
            potential_dup_bytes += sz * (cnt - 1)

    by_kind = [
        {"key": k, "count": v[0], "bytes": v[1]}
        for k, v in sorted(kind_stats.items(), key=lambda kv: (kv[1][1], kv[1][0]), reverse=True)
    ]
    by_ext = [
        {"key": k, "count": v[0], "bytes": v[1]}
        for k, v in sorted(ext_stats.items(), key=lambda kv: (kv[1][1], kv[1][0]), reverse=True)[:30]
    ]
    by_age = [
        {"bucket": b, "count": age_stats[b][0], "bytes": age_stats[b][1]}
        for b in _AGE_BUCKETS
    ]
    top_folders = [
        {"path": p, "name": v[0], "count": v[1], "bytes": v[2]}
        for p, v in sorted(folder_stats.items(), key=lambda kv: (kv[1][2], kv[1][1]), reverse=True)[:25]
    ]
    largest_files = [
        entry[2] for entry in sorted(largest_heap, key=lambda x: x[0], reverse=True)
    ]

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "root": str(root_path),
        "elapsed_ms": elapsed_ms,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "skipped_projects": skipped_projects[:300],
        "by_kind": by_kind,
        "by_ext": by_ext,
        "by_age": by_age,
        "top_folders": top_folders,
        "largest_files": largest_files,
        "exact_size_dup_groups": exact_size_dup_groups,
        "potential_dup_bytes": potential_dup_bytes,
        "stale_90d_files": stale_90d_files,
        "stale_90d_bytes": stale_90d_bytes,
    }


def resolve_unit_with_sidecars(file_path: Path, ignore_globs: list[str]) -> ScannedUnit | None:
    """Resolve a single file path into its grouped ScannedUnit (pairing sibling sidecars).

    If file_path is itself a companion sidecar (e.g., IMG_001.xmp or movie.zh.srt) whose
    primary file sits beside it, returns the primary ScannedUnit (with sidecars attached)
    so watcher automation never detaches sidecars from their primary asset.
    """
    target = Path(file_path).resolve()
    if not target.exists() or not target.is_file():
        return None
    if is_ignored_file(target.name, ignore_globs):
        return None

    parent = target.parent
    target_norm = os.path.normcase(str(target))
    file_entries: list[tuple[Path, os.stat_result]] = []
    try:
        for entry in os.scandir(to_long_path(parent)):
            try:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    continue
                if is_ignored_file(entry.name, ignore_globs):
                    continue
                file_entries.append((parent / entry.name, entry.stat(follow_symlinks=False)))
            except OSError:
                continue
    except OSError:
        st = os.stat(to_long_path(target))
        ext = normalize_ext(target.suffix)
        return ScannedUnit(
            path=target,
            original_name=target.name,
            ext=ext,
            media_kind=classify_media_kind(ext),
            size_bytes=st.st_size,
            mtime_ns=st.st_mtime_ns,
        )

    for unit in _group_directory_files(file_entries):
        if os.path.normcase(str(unit.path.resolve())) == target_norm:
            return unit
        if any(os.path.normcase(str(Path(sc).resolve())) == target_norm for sc in unit.sidecars):
            return unit
    return None
