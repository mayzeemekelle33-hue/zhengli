"""Job orchestration, incremental caching, VLM queue with pause/resume/throttle, and SSE event bus."""

from __future__ import annotations

import asyncio
import base64
import collections
import concurrent.futures
import copy
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zhengli.ai.client import LocalAIClient, fallback_classify
from zhengli.ai.prompts import ClassificationOutput
from zhengli.ai.semantic_engine import chunk_document_text, get_shared_semantic_engine
from zhengli.ai.semantic_models import get_shared_model_downloader
from zhengli.ai.strategy import ClassificationStrategy, apply_strategy_to_items
from zhengli.ai.tag_normalizer import normalize_tags, pick_primary_content_tag
from zhengli.ai.visual_tagger import (
    SiglipOnnxVisualTagger,
    VideoStoryboardVlmTagger,
    get_visual_tagger,
)
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine.dedup import _parse_hex_hash, find_duplicate_folders, hamming_distance
from zhengli.engine.executor import execute_items
from zhengli.engine.rules import (
    RuleEvaluation,
    evaluate_rules,
    match_builtin_asset_rule,
    rule_needs_extraction,
)
from zhengli.extractors.pipeline import (
    ExtractedContent,
    extract_unit,
    extract_video_content_bundle,
    render_preview_jpeg,
)
from zhengli.scanner.walker import (
    ScannedUnit,
    classify_media_kind,
    is_ignored_file,
    is_project_directory,
    resolve_unit_with_sidecars,
    scan_directory,
)
from zhengli.taxonomy import Language, SubcategoryDef, TaxonomyConfig, render_destination_path
from zhengli.utils import (
    compute_3point_partial_hash,
    compute_partial_hash,
    compute_sha256,
    is_subpath,
    normalize_ext,
    slugify_id,
    to_long_path,
    utc_now_iso,
)

FULL_HASH_EAGER_LIMIT = 256 * 1024 * 1024  # Legacy eager cap when lazy_full_hash=False
LAZY_FULL_HASH_THRESHOLD = 2 * 1024 * 1024  # <= 2 MiB hashed eagerly (<1.5ms); > 2 MiB only on size+partial collision
_L0_LIKELY_EXTS = {
    ".ttf", ".otf", ".woff", ".woff2", ".ttc", ".fon",
    ".cube", ".3dl", ".look",
    ".abr", ".asl", ".atn", ".pat", ".grd", ".lrtemplate", ".ffx", ".prfpset", ".mogrt",
    ".blend", ".fbx", ".obj", ".glb", ".gltf", ".c4d", ".max", ".ma", ".mb", ".stl", ".usdz",
    ".exe", ".msi", ".msix", ".dmg", ".pkg", ".apk", ".deb", ".rpm",
    ".iso", ".img", ".vhd", ".vhdx",
    ".ipynb", ".cbr",
}
_VISUAL_MEDIA_KINDS = {"photo", "raw", "video", "design"}
_OCR_FAST_ROUTE_MIN_CHARS = 25
_ART_VISUAL_HINTS = (
    "wallpaper",
    "wallpapers",
    "poster",
    "banner",
    "illustration",
    "artwork",
    "painting",
    "drawing",
    "sketch",
    "render",
    "concept",
    "character",
    "portrait",
    "landscape",
    "sunset",
    "sprite",
    "texture",
    "mockup",
    "壁纸",
    "海报",
    "插画",
    "原画",
    "手绘",
    "油画",
    "摄影",
    "风景",
    "人像",
    "贴图",
    "素材",
)
_NO_PHASH_REUSE_HINTS = (
    "id_front",
    "id_back",
    "idcard",
    "passport",
    "license",
    "medical",
    "receipt",
    "invoice",
    "身份证",
    "护照",
    "驾照",
    "银行卡",
    "发票",
    "小票",
    "体检",
    "病历",
)


def _unit_schedule_key(unit: ScannedUnit) -> tuple[int, str, str]:
    """Group L0 static files first, text-only items second (for batching), visual items last (for KV prefix hits)."""
    ext = normalize_ext(unit.ext)
    if ext in _L0_LIKELY_EXTS:
        return (0, ext, unit.original_name.lower())
    if unit.media_kind in _VISUAL_MEDIA_KINDS or ext in {".pdf", ".cbz"}:
        return (2, unit.media_kind, unit.original_name.lower())
    return (1, unit.media_kind, unit.original_name.lower())


def _enrich_asset_tags(tags: list[str], extracted: ExtractedContent, lang: Language) -> list[str]:
    """Append concise zero-LLM creative asset facet tags (alpha, 4K, orientation, RAW, GIF) without dupes."""
    meta = extracted.metadata or {}
    extras: list[str] = []
    if meta.get("has_alpha"):
        extras.append("透明背景" if lang == "zh-CN" else "transparent")
    tier = str(meta.get("resolution_tier") or "")
    if tier in ("4K+", "2K"):
        extras.append(tier.rstrip("+"))
    orient = str(meta.get("orientation") or "")
    if orient in ("portrait", "vertical"):
        extras.append("竖屏" if lang == "zh-CN" else "portrait")
    elif orient == "ultrawide":
        extras.append("超宽屏" if lang == "zh-CN" else "ultrawide")
    if meta.get("animated"):
        extras.append("动态" if lang == "zh-CN" else "animated")
    if meta.get("is_raw"):
        extras.append("RAW")

    seen = {str(t).strip().lower() for t in tags if str(t).strip()}
    merged = [str(t).strip()[:32] for t in tags if str(t).strip()]
    for ex in extras:
        if len(merged) >= 10:
            break
        if ex.lower() not in seen:
            seen.add(ex.lower())
            merged.append(ex)
    return merged[:10]


def _try_import_storage() -> tuple[Any, Any]:
    """Lazily import disk-memory storage modules so coordinator stays resilient."""
    try:
        from zhengli.storage import checkpoint as ckpt_mod
        from zhengli.storage import volumes as vol_mod

        return vol_mod, ckpt_mod
    except Exception:
        return None, None


@dataclass
class _PreparedUnit:
    unit: ScannedUnit
    existing_cached: dict[str, Any] | None = None
    memory_cached: dict[str, Any] | None = None
    partial_hash: str = ""
    sha256: str = ""
    extracted: ExtractedContent | None = None
    rule_eval: RuleEvaluation | None = None
    rule_overrides: RuleEvaluation | None = None
    l0_match: dict[str, Any] | None = None
    dup_cached: dict[str, Any] | None = None
    ocr_routed: bool = False
    volume_id: str = ""
    rel_path: str = ""
    error: str = ""


def _is_routing_rule_eval(ev: RuleEvaluation | None) -> bool:
    """Return True if a RuleEvaluation decides routing/disposition (skipping AI)."""
    if ev is None or not ev.matched_rules:
        return False
    if ev.category_id and ev.subcategory_id:
        return True
    if ev.action_mode in ("skip", "trash", "quarantine"):
        return True
    for r in ev.matched_rules:
        actions = r.get("actions") if isinstance(r.get("actions"), dict) else {}
        if actions.get("skip_ai"):
            return True
    return False


def _can_ocr_fast_route(unit: ScannedUnit, extracted: ExtractedContent, cfg: AppSettings) -> bool:
    """Return True if a text-rich non-art image or scanned PDF should bypass 5s VLM via text LLM."""
    if not getattr(cfg, "ocr_fast_route", True):
        return False
    if getattr(cfg, "analysis_profile", "fast") != "fast":
        return False
    if unit.media_kind not in ("photo", "document"):
        return False
    ocr_clean = "".join((extracted.ocr_text or "").split())
    if len(ocr_clean) < _OCR_FAST_ROUTE_MIN_CHARS:
        return False
    meta = extracted.metadata or {}
    if meta.get("has_alpha"):
        return False
    if unit.ext == ".pdf":
        return True
    name_l = unit.original_name.lower()
    if any(tok in name_l for tok in _ART_VISUAL_HINTS):
        return False
    return True


def _make_ocr_text_extracted(extracted: ExtractedContent) -> ExtractedContent:
    """Build a text-only ExtractedContent copy carrying local OCR text for batched text LLM routing."""
    ocr_ext = copy.copy(extracted)
    ocr_ext.vlm_images_b64 = []
    ocr_block = f"[Local OCR Text]\n{extracted.ocr_text}"
    ocr_ext.doc_snippet = (
        f"{ocr_block}\n\n{extracted.doc_snippet}" if extracted.doc_snippet else ocr_block
    )
    return ocr_ext


def _extracted_from_cached_item(item: dict[str, Any]) -> ExtractedContent:
    """Reconstruct lightweight ExtractedContent from an existing catalog row (zero disk decode)."""
    return ExtractedContent(
        width=item.get("width"),
        height=item.get("height"),
        duration_sec=item.get("duration_sec"),
        captured_at=item.get("captured_at"),
        phash=str(item.get("phash") or ""),
        dhash=str(item.get("dhash") or ""),
        thumb_relpath=str(item.get("thumb_relpath") or ""),
        doc_snippet=str(item.get("doc_snippet") or ""),
        ocr_text=str(item.get("ocr_text") or ""),
        metadata=dict(item.get("metadata") or {}),
    )


_GENERIC_FOLDER_TAGS = frozenset(
    {
        "users",
        "desktop",
        "downloads",
        "documents",
        "temp",
        "tmp",
        "new folder",
        "新建文件夹",
        "misc",
        "other",
        "files",
        "data",
        "backup",
        "old",
    }
)


def _norm_real_path(path: str | Path) -> str:
    return os.path.realpath(os.path.abspath(str(path)))


def _norm_path_key(path: str | Path) -> str:
    return os.path.normcase(_norm_real_path(path))


def _extract_folder_semantic_tags(file_path: Path, root_path: Path) -> list[str]:
    """Extract up to 2 meaningful ancestor folder names between root_path and file_path."""
    tags: list[str] = []
    cur = file_path.parent
    root_norm = _norm_path_key(root_path)
    for _ in range(2):
        if not cur or cur == cur.parent:
            break
        cur_norm = _norm_path_key(cur)
        if cur_norm == root_norm:
            break
        name = cur.name.strip()
        if name and len(name) >= 2 and name.lower() not in _GENERIC_FOLDER_TAGS and not name.startswith("."):
            tags.append(name[:24])
        cur = cur.parent
    return tags


def _size_tier_tag(size_bytes: int, lang: Language) -> str:
    if size_bytes >= 1024**3:
        return "超大文件" if lang == "zh-CN" else "huge-1gb+"
    if size_bytes >= 100 * 1024**2:
        return "大文件" if lang == "zh-CN" else "large-100mb+"
    if size_bytes >= 10 * 1024**2:
        return "中型文件" if lang == "zh-CN" else "medium-10mb+"
    return ""


def _new_stage_counts() -> dict[str, int]:
    return {
        "disk_memory": 0,
        "rule_l0": 0,
        "rule_v2": 0,
        "ocr_routed": 0,
        "phash_cache": 0,
        "sha_cache": 0,
        "text_batch": 0,
        "vlm": 0,
        "escalated": 0,
        "fallback": 0,
    }


class EventBus:
    """Thread-safe broadcast pub/sub delivering real-time JSON events to async SSE clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers.append((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers = [(lp, sq) for lp, sq in self._subscribers if sq is not q]

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        msg = {"type": event_type, "timestamp": utc_now_iso(), "data": payload}
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            if loop.is_closed():
                continue

            def _put(queue: asyncio.Queue[dict[str, Any]] = q, item: dict[str, Any] = msg) -> None:
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    queue.put_nowait(item)
                except asyncio.QueueFull:
                    pass

            try:
                loop.call_soon_threadsafe(_put)
            except RuntimeError:
                pass


@dataclass
class _JobControl:
    pause_event: threading.Event = field(default_factory=lambda: _set_event())
    cancel_event: threading.Event = field(default_factory=threading.Event)


def _set_event() -> threading.Event:
    ev = threading.Event()
    ev.set()
    return ev


class ZhengliEngine:
    """Coordinates scanning, extraction, caching, AI classification, rules, and job control."""

    def __init__(self, config_store: ConfigStore, db: Database, events: EventBus | None = None) -> None:
        self.config_store = config_store
        self.db = db
        self.events = events or EventBus()
        self._job_controls: dict[str, _JobControl] = {}
        self._job_metrics: dict[str, dict[str, Any]] = {}
        self._synced_checkpoints: dict[str, int] = {}
        self._lock = threading.Lock()
        self._ai_sem_lock = threading.Lock()
        self._ai_sem_limit = max(1, config_store.load_settings().ai_concurrency)
        self._ai_semaphore = threading.Semaphore(self._ai_sem_limit)
        self.semantic_engine = get_shared_semantic_engine(config_store)
        self.model_downloader = get_shared_model_downloader()

    def _identify_volume(self, path: Path) -> dict[str, Any] | None:
        vol_mod, _ = _try_import_storage()
        if vol_mod is None:
            return None
        try:
            info = vol_mod.identify_volume_for_path(path)
            return info if isinstance(info, dict) else None
        except Exception:
            return None

    def _compute_rel_path(self, path: Path, mount_letter: str) -> str:
        if not mount_letter:
            return ""
        vol_mod, _ = _try_import_storage()
        if vol_mod is None:
            return ""
        try:
            return str(vol_mod.split_volume_relpath(path, mount_letter) or "")
        except Exception:
            return ""

    def _prepare_volume_for_scan(self, src: Path, cfg: AppSettings) -> tuple[str, str]:
        """Identify volume for `src`, upsert it in SQLite, and import `.zhengli-disk` checkpoint if present."""
        vol_mod, ckpt_mod = _try_import_storage()
        if vol_mod is None:
            return "", ""
        try:
            vol_info = vol_mod.identify_volume_for_path(src)
        except Exception:
            return "", ""
        if not isinstance(vol_info, dict) or not vol_info.get("volume_id"):
            return "", ""

        volume_id = str(vol_info["volume_id"])
        mount_letter = str(vol_info.get("mount_letter") or vol_info.get("last_mount_letter") or "")
        if hasattr(self.db, "upsert_volume"):
            try:
                self.db.upsert_volume(vol_info)
            except Exception:
                pass

        if ckpt_mod is not None and getattr(cfg, "disk_checkpoint_enabled", True):
            ckpt_name = str(getattr(ckpt_mod, "CHECKPOINT_DIR_NAME", ".zhengli-disk"))
            candidates: list[Path] = []
            if mount_letter:
                candidates.append(Path(mount_letter) / ckpt_name)
            candidates.append(src / ckpt_name)
            seen_keys: set[str] = set()
            for ckpt_dir in candidates:
                key = os.path.normcase(os.path.abspath(str(ckpt_dir)))
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                manifest = ckpt_dir / "disk_manifest.json"
                try:
                    if not manifest.is_file():
                        continue
                    mtime_ns = manifest.stat().st_mtime_ns
                    with self._lock:
                        prev_mtime = self._synced_checkpoints.get(key)
                    if prev_mtime == mtime_ns:
                        break
                    res = ckpt_mod.import_volume_checkpoint(
                        self.db, ckpt_dir, current_mount_letter=mount_letter
                    )
                    if isinstance(res, dict) and res.get("ok"):
                        with self._lock:
                            self._synced_checkpoints[key] = mtime_ns
                        break
                except Exception:
                    continue

        return volume_id, mount_letter

    def _export_checkpoint_safe(
        self,
        volume_id: str,
        cfg: AppSettings,
        *,
        fallback_dir: Path | None = None,
    ) -> dict[str, Any] | None:
        """Safely export `.zhengli-disk` checkpoint without ever failing the parent operation."""
        if not volume_id or not getattr(cfg, "disk_checkpoint_enabled", True):
            return None
        _, ckpt_mod = _try_import_storage()
        if ckpt_mod is None:
            return None
        try:
            res = ckpt_mod.export_volume_checkpoint(
                self.db, volume_id, fallback_dir=fallback_dir
            )
            if isinstance(res, dict) and res.get("ok") and res.get("checkpoint_dir"):
                ckpt_dir = Path(str(res["checkpoint_dir"]))
                manifest = ckpt_dir / "disk_manifest.json"
                if manifest.is_file():
                    key = os.path.normcase(os.path.abspath(str(ckpt_dir)))
                    with self._lock:
                        self._synced_checkpoints[key] = manifest.stat().st_mtime_ns
            return res if isinstance(res, dict) else None
        except Exception:
            return None

    def attach_job_metrics(self, job: dict[str, Any] | None) -> dict[str, Any] | None:
        if job is None:
            return None
        with self._lock:
            metrics = self._job_metrics.get(job["id"])
        if not metrics:
            return job
        return {**job, "metrics": dict(metrics)}

    def _load_phash_index(self) -> list[tuple[int, int | None, dict[str, Any]]]:
        index: list[tuple[int, int | None, dict[str, Any]]] = []
        for row in self.db.list_classified_phashes():
            parsed = _parse_hex_hash(row.get("phash", ""))
            if parsed is not None:
                parsed_dh = _parse_hex_hash(str(row.get("dhash") or ""))
                index.append((parsed, parsed_dh, row))
        return index

    @staticmethod
    def _match_phash_index(
        extracted: ExtractedContent,
        original_name: str,
        src_str: str,
        max_dist: int,
        index: list[tuple[int, int | None, dict[str, Any]]],
    ) -> tuple[dict[str, Any], int] | None:
        name_l = original_name.lower()
        if any(tok in name_l for tok in _NO_PHASH_REUSE_HINTS):
            return None
        target = _parse_hex_hash(extracted.phash)
        if target is None or not index:
            return None
        target_dh = _parse_hex_hash(extracted.dhash)
        cur_meta = extracted.metadata or {}
        cur_color = str(cur_meta.get("dominant_color") or "")
        cur_alpha = bool(cur_meta.get("has_alpha", False))
        cur_ar = cur_meta.get("aspect_ratio")
        best_row: dict[str, Any] | None = None
        best_dist = max_dist + 1
        for ph_int, ref_dh, row in index:
            if row.get("source_path") == src_str or row.get("sensitive"):
                continue
            dist = hamming_distance(target, ph_int)
            if dist > max_dist or dist >= best_dist:
                continue
            if target_dh is not None and ref_dh is not None and hamming_distance(target_dh, ref_dh) > max_dist + 2:
                continue
            ref_meta = row.get("metadata") or {}
            ref_color = str(ref_meta.get("dominant_color") or "")
            if cur_color and ref_color and cur_color != ref_color:
                continue
            if bool(ref_meta.get("has_alpha", False)) != cur_alpha:
                continue
            ref_ar = ref_meta.get("aspect_ratio")
            if isinstance(cur_ar, (int, float)) and isinstance(ref_ar, (int, float)) and abs(cur_ar - ref_ar) > 0.15:
                continue
            best_dist = dist
            best_row = row
            if dist == 0:
                break
        if best_row is not None and best_dist <= max_dist:
            return best_row, best_dist
        return None

    def _classify_with_escalation(
        self,
        unit: ScannedUnit,
        extracted: ExtractedContent,
        cfg: AppSettings,
        tax: TaxonomyConfig,
        client: LocalAIClient,
    ) -> tuple[ClassificationOutput, str, str, bool]:
        """Run L1 inference and optionally escalate ambiguous/sensitive compact images to high-res L2 deep pass."""
        output, model_used, classified_by = client.classify(unit, extracted, tax)
        escalated = False
        orig_long = max(extracted.width or 0, extracted.height or 0)
        was_downscaled = orig_long > extracted.used_image_dim if orig_long > 0 else True
        needs_l2 = output.confidence < 0.70 or (output.sensitive and output.confidence < 0.85)
        if (
            cfg.auto_escalate_low_conf
            and extracted.vlm_images_b64
            and unit.media_kind in ("photo", "raw", "design")
            and was_downscaled
            and 0 < extracted.used_image_dim < cfg.max_image_dim
            and needs_l2
        ):
            hi_bytes = render_preview_jpeg(
                unit.path,
                unit.media_kind,
                unit.ext,
                unit.sidecars,
                max_dim=cfg.max_image_dim,
            )
            if hi_bytes:
                hi_extracted = copy.copy(extracted)
                hi_extracted.vlm_images_b64 = [base64.b64encode(hi_bytes).decode("ascii")]
                hi_extracted.used_image_dim = cfg.max_image_dim
                try:
                    hi_out, hi_model, hi_by = client.classify(
                        unit, hi_extracted, tax, analysis_profile="deep"
                    )
                    tag_note = f"[L2 {cfg.max_image_dim}px]"
                    hi_out.reasoning = f"{tag_note} {hi_out.reasoning}".strip() if hi_out.reasoning else tag_note
                    return hi_out, hi_model, hi_by, True
                except Exception:
                    pass
        return output, model_used, classified_by, escalated

    def _prepare_unit(
        self,
        unit: ScannedUnit,
        dest_root: Path,
        *,
        action_mode: str,
        job_id: str | None,
        cfg: AppSettings,
        tax: TaxonomyConfig,
        active_rules: list[dict[str, Any]],
        use_ai: bool = True,
        has_extract_rules: bool | None = None,
        partial_seen: dict[tuple[int, str], list[str]] | None = None,
        partial_lock: threading.Lock | None = None,
        backfilled_sha: dict[str, str] | None = None,
        volume_id: str = "",
        mount_letter: str = "",
    ) -> _PreparedUnit:
        """Stage 0 (pre-extract rules/L0) -> Lazy Hash -> Disk memory & exact-dup shortcut -> Stage 1 extract+OCR -> Full Rulebook v2."""
        src_str = str(unit.path)
        rel_path = self._compute_rel_path(unit.path, mount_letter) if mount_letter else ""
        existing = self.db.get_file_item_by_source(src_str)
        if (
            existing is not None
            and existing["size_bytes"] == unit.size_bytes
            and existing["mtime_ns"] == unit.mtime_ns
            and existing["classified_by"] in ("rule", "vlm", "vlm_cache", "llm", "ocr_llm", "manual")
            and existing["status"] not in ("pending", "analyzing", "error")
        ):
            ex_meta = existing.get("metadata") or {}
            is_manual = existing.get("classified_by") == "manual"
            new_dst = render_destination_path(
                dest_root,
                tax,
                existing["category_id"],
                existing["subcategory_id"],
                unit.original_name,
                unit.ext,
                lang=cfg.output_language,
                captured_at=existing.get("captured_at"),
                mtime_ns=unit.mtime_ns,
                suggested_filename=existing.get("suggested_filename"),
                force_rename=existing.get("rename_enabled"),
                metadata=ex_meta,
                is_project_dir=unit.is_project_dir,
                captures=ex_meta.get("rule_captures") if isinstance(ex_meta.get("rule_captures"), dict) else None,
                tags=existing.get("tags") or None,
                source_path=src_str,
                size_bytes=unit.size_bytes,
                duration_sec=existing.get("duration_sec"),
                media_kind=unit.media_kind,
                template_override=None if is_manual else (ex_meta.get("rule_dest_template") or None),
                rename_template_override=None if is_manual else (ex_meta.get("rule_rename_template") or None),
            )
            patch: dict[str, Any] = {
                "sidecars": unit.sidecars,
                "planned_action": existing.get("planned_action") if existing.get("classified_by") == "rule" else action_mode,
                "job_id": job_id or existing.get("job_id"),
            }
            if volume_id:
                patch["volume_id"] = volume_id
            if rel_path:
                patch["rel_path"] = rel_path
            if existing["status"] not in ("executed", "quarantined", "trashed"):
                patch["destination_path"] = str(new_dst)
            updated = self.db.update_file_item(existing["id"], **patch)
            return _PreparedUnit(
                unit=unit,
                existing_cached=updated or existing,
                volume_id=volume_id,
                rel_path=rel_path,
            )

        # ---- Disk Memory Hit (0 ms): same physical volume + rel_path (e.g. drive-letter change / checkpoint import) ----
        if (
            existing is None
            and volume_id
            and rel_path
            and hasattr(self.db, "find_item_by_volume_relpath")
        ):
            try:
                by_rel = self.db.find_item_by_volume_relpath(volume_id, rel_path)
            except Exception:
                by_rel = None
            if (
                isinstance(by_rel, dict)
                and by_rel.get("size_bytes") == unit.size_bytes
                and by_rel.get("mtime_ns") == unit.mtime_ns
                and by_rel.get("classified_by") in ("rule", "vlm", "vlm_cache", "llm", "ocr_llm", "manual")
                and by_rel.get("status") not in ("pending", "analyzing", "error")
            ):
                extracted = _extracted_from_cached_item(by_rel)
                return _PreparedUnit(
                    unit=unit,
                    partial_hash=str(by_rel.get("partial_hash") or ""),
                    sha256=str(by_rel.get("sha256") or ""),
                    extracted=extracted,
                    memory_cached=by_rel,
                    volume_id=volume_id,
                    rel_path=rel_path,
                )

        # ---- Fast partial hash (128 KiB head+tail) -> Disk Memory In-Disk Move Hit BEFORE heavy SHA-256 or decode ----
        partial_hash = (
            ""
            if unit.is_project_dir
            else compute_partial_hash(unit.path, size_bytes=unit.size_bytes)
        )

        if (
            volume_id
            and unit.size_bytes > 0
            and partial_hash
            and hasattr(self.db, "find_item_by_volume_partial")
        ):
            try:
                raw_vol_hit = self.db.find_item_by_volume_partial(
                    volume_id, unit.size_bytes, partial_hash, exclude_source=src_str
                )
            except Exception:
                raw_vol_hit = None
            vol_candidates = (
                raw_vol_hit
                if isinstance(raw_vol_hit, list)
                else ([raw_vol_hit] if isinstance(raw_vol_hit, dict) else [])
            )
            vol_hit = next(
                (
                    c
                    for c in vol_candidates
                    if isinstance(c, dict)
                    and c.get("source_path") != src_str
                    and c.get("classified_by") in ("rule", "vlm", "vlm_cache", "llm", "ocr_llm", "manual")
                    and c.get("status") not in ("pending", "analyzing", "error")
                ),
                None,
            )
            if vol_hit is not None:
                extracted = _extracted_from_cached_item(vol_hit)
                full_eval = (
                    evaluate_rules(
                        active_rules,
                        unit,
                        extracted=extracted,
                        doc_snippet=extracted.doc_snippet,
                        ocr_text=extracted.ocr_text,
                        pre_extract_only=False,
                    )
                    if (active_rules and vol_hit.get("classified_by") != "manual")
                    else None
                )
                if _is_routing_rule_eval(full_eval):
                    return _PreparedUnit(
                        unit=unit,
                        partial_hash=partial_hash,
                        sha256=str(vol_hit.get("sha256") or ""),
                        extracted=extracted,
                        rule_eval=full_eval,
                        volume_id=volume_id,
                        rel_path=rel_path,
                    )
                return _PreparedUnit(
                    unit=unit,
                    partial_hash=partial_hash,
                    sha256=str(vol_hit.get("sha256") or ""),
                    extracted=extracted,
                    rule_overrides=full_eval,
                    memory_cached=vol_hit,
                    volume_id=volume_id,
                    rel_path=rel_path,
                )

        # ---- Stage 0: Pre-extract deterministic rules & L0 static rules BEFORE full SHA-256 & heavy decode ----
        need_ext_rules = (
            has_extract_rules
            if has_extract_rules is not None
            else any(rule_needs_extraction(r) for r in active_rules if r.get("enabled", True))
        )
        stage0_eval = (
            evaluate_rules(active_rules, unit, pre_extract_only=True)
            if active_rules
            else None
        )
        stage0_routed = _is_routing_rule_eval(stage0_eval)
        stage0_l0 = (
            match_builtin_asset_rule(unit, ExtractedContent(), tax)
            if (not stage0_routed and not need_ext_rules and cfg.asset_fast_rules)
            else None
        )

        # ---- Lazy Hash: reuse partial hash; full SHA-256 only on <=2 MiB or size+partial collisions ----
        partial_hash, sha256 = self._compute_hashes(
            unit,
            cfg,
            partial_seen=partial_seen,
            partial_lock=partial_lock,
            backfilled_sha=backfilled_sha,
            precomputed_partial=partial_hash,
        )
        cache_key = sha256 or f"{src_str}|{unit.size_bytes}|{unit.mtime_ns}"

        if stage0_routed:
            # Skip VLM encode completely; only generate lightweight thumb/EXIF for photos/RAW if not skipping/trashing.
            assert stage0_eval is not None
            if (
                stage0_eval.action_mode not in ("skip", "trash", "quarantine")
                and unit.media_kind in ("photo", "raw")
            ):
                extracted = extract_unit(
                    unit,
                    cfg,
                    self.config_store.thumbs_dir,
                    cache_key=cache_key,
                    skip_vlm_encode=True,
                )
            else:
                extracted = ExtractedContent()
            return _PreparedUnit(
                unit=unit,
                partial_hash=partial_hash,
                sha256=sha256,
                extracted=extracted,
                rule_eval=stage0_eval,
                volume_id=volume_id,
                rel_path=rel_path,
            )

        if stage0_l0 is not None:
            # Static L0 binary/font/LUT/3D/installer assets need zero heavy extraction.
            return _PreparedUnit(
                unit=unit,
                partial_hash=partial_hash,
                sha256=sha256,
                extracted=ExtractedContent(),
                rule_overrides=stage0_eval if stage0_eval is not None else None,
                l0_match=stage0_l0,
                volume_id=volume_id,
                rel_path=rel_path,
            )

        # ---- Fast Exact SHA-256 Duplicate Shortcut (skip heavy decode/ffmpeg/pdfium on exact duplicates!) ----
        dup_cached = self.db.get_file_item_by_sha256(sha256) if sha256 else None
        if dup_cached is not None and dup_cached["source_path"] == src_str:
            dup_cached = None

        if dup_cached is not None:
            extracted = _extracted_from_cached_item(dup_cached)
            full_eval = (
                evaluate_rules(
                    active_rules,
                    unit,
                    extracted=extracted,
                    doc_snippet=extracted.doc_snippet,
                    ocr_text=extracted.ocr_text,
                    pre_extract_only=False,
                )
                if active_rules
                else None
            )
            if _is_routing_rule_eval(full_eval):
                return _PreparedUnit(
                    unit=unit,
                    partial_hash=partial_hash,
                    sha256=sha256,
                    extracted=extracted,
                    rule_eval=full_eval,
                    volume_id=volume_id,
                    rel_path=rel_path,
                )
            return _PreparedUnit(
                unit=unit,
                partial_hash=partial_hash,
                sha256=sha256,
                extracted=extracted,
                rule_overrides=full_eval,
                dup_cached=dup_cached,
                volume_id=volume_id,
                rel_path=rel_path,
            )

        # ---- Stage 1: Fast Extraction + Zero-VRAM Local OCR -> Full Rulebook v2 & Stage-1 L0 ----
        extracted = extract_unit(
            unit,
            cfg,
            self.config_store.thumbs_dir,
            cache_key=cache_key,
            skip_vlm_encode=(not use_ai),
        )
        full_eval = (
            evaluate_rules(
                active_rules,
                unit,
                extracted=extracted,
                doc_snippet=extracted.doc_snippet,
                ocr_text=extracted.ocr_text,
                pre_extract_only=False,
            )
            if active_rules
            else None
        )
        if _is_routing_rule_eval(full_eval):
            return _PreparedUnit(
                unit=unit,
                partial_hash=partial_hash,
                sha256=sha256,
                extracted=extracted,
                rule_eval=full_eval,
                volume_id=volume_id,
                rel_path=rel_path,
            )

        l0_match = (
            match_builtin_asset_rule(unit, extracted, tax)
            if cfg.asset_fast_rules
            else None
        )
        return _PreparedUnit(
            unit=unit,
            partial_hash=partial_hash,
            sha256=sha256,
            extracted=extracted,
            rule_overrides=full_eval,
            l0_match=l0_match,
            dup_cached=None,
            volume_id=volume_id,
            rel_path=rel_path,
        )

    def _persist_classification(
        self,
        prep: _PreparedUnit,
        dest_root: Path,
        *,
        action_mode: str,
        job_id: str | None,
        cfg: AppSettings,
        tax: TaxonomyConfig,
        output: ClassificationOutput,
        model_used: str,
        classified_by: str,
        error_msg: str = "",
        rename_override: bool | None = None,
        rule_eval: RuleEvaluation | None = None,
    ) -> dict[str, Any]:
        unit = prep.unit
        extracted = prep.extracted or ExtractedContent()
        src_str = str(unit.path)
        active_eval = rule_eval or prep.rule_eval or prep.rule_overrides

        proposed = (output.proposed_subcategory or "").strip()
        if proposed:
            slug = slugify_id(proposed)
            cat_def = tax.get_category(output.category_id)
            if cat_def and cat_def.get_subcategory(slug) is None:
                self.db.record_proposed_subcategory(
                    output.category_id,
                    slug,
                    label_zh=proposed,
                    label_en=proposed,
                )
            else:
                proposed = ""

        merged_tags = list(output.tags)
        if active_eval and active_eval.tags:
            seen_low = {t.lower() for t in merged_tags}
            for rt in active_eval.tags:
                if rt.lower() not in seen_low:
                    merged_tags.append(rt)
                    seen_low.add(rt.lower())

        sensitive = (
            bool(output.sensitive)
            or bool(active_eval and active_eval.sensitive)
            or tax.is_sensitive_pair(output.category_id, output.subcategory_id)
        )
        effective_rename = (
            rename_override
            if rename_override is not None
            else (active_eval.rename_enabled if active_eval is not None else None)
        )
        effective_action = (
            active_eval.action_mode
            if (active_eval is not None and active_eval.action_mode)
            else action_mode
        )
        item_status = "skipped" if effective_action == "skip" else "needs_review"

        meta = dict(extracted.metadata or {})
        captures = dict(active_eval.captures) if (active_eval and active_eval.captures) else None
        dest_tmpl = active_eval.dest_template if active_eval else None
        rename_tmpl = active_eval.rename_template if active_eval else None
        conflict_policy = (
            active_eval.conflict_policy
            if (active_eval and active_eval.conflict_policy)
            else "rename_new"
        )
        if conflict_policy and conflict_policy != "rename_new":
            meta["conflict_policy"] = conflict_policy
        if dest_tmpl:
            meta["rule_dest_template"] = dest_tmpl
        if rename_tmpl:
            meta["rule_rename_template"] = rename_tmpl
        if captures:
            meta["rule_captures"] = captures

        enriched_tags = normalize_tags(
            _enrich_asset_tags(merged_tags, extracted, cfg.output_language),
            lang=cfg.output_language,
            max_tags=5,
        )
        atime_ns = 0
        if not unit.is_project_dir:
            try:
                st_cur = os.stat(to_long_path(unit.path))
                atime_ns = int(getattr(st_cur, "st_atime_ns", 0) or 0)
            except OSError:
                atime_ns = 0
        dst = render_destination_path(
            dest_root,
            tax,
            output.category_id,
            output.subcategory_id,
            unit.original_name,
            unit.ext,
            lang=cfg.output_language,
            captured_at=extracted.captured_at,
            mtime_ns=unit.mtime_ns,
            suggested_filename=output.suggested_filename,
            force_rename=effective_rename,
            metadata=meta,
            is_project_dir=unit.is_project_dir,
            captures=captures,
            tags=enriched_tags,
            source_path=src_str,
            size_bytes=unit.size_bytes,
            duration_sec=extracted.duration_sec,
            media_kind=unit.media_kind,
            template_override=dest_tmpl,
            rename_template_override=rename_tmpl,
        )
        final_ocr = (output.ocr_text or "").strip() or (extracted.ocr_text or "").strip()
        record: dict[str, Any] = {
            "source_path": src_str,
            "current_path": src_str,
            "original_name": unit.original_name,
            "ext": unit.ext,
            "media_kind": unit.media_kind,
            "is_project_dir": unit.is_project_dir,
            "size_bytes": unit.size_bytes,
            "mtime_ns": unit.mtime_ns,
            "atime_ns": atime_ns,
            "partial_hash": prep.partial_hash,
            "sha256": prep.sha256,
            "phash": extracted.phash,
            "dhash": extracted.dhash,
            "width": extracted.width,
            "height": extracted.height,
            "duration_sec": extracted.duration_sec,
            "captured_at": extracted.captured_at,
            "metadata": meta,
            "sidecars": unit.sidecars,
            "thumb_relpath": extracted.thumb_relpath,
            "category_id": output.category_id,
            "subcategory_id": output.subcategory_id,
            "proposed_subcategory": proposed,
            "confidence": output.confidence,
            "caption": output.caption,
            "ocr_text": final_ocr,
            "doc_snippet": extracted.doc_snippet,
            "tags": enriched_tags,
            "suggested_filename": output.suggested_filename,
            "sensitive": sensitive,
            "sensitive_reason": output.sensitive_reason,
            "reasoning": output.reasoning,
            "classified_by": classified_by,
            "model_used": model_used,
            "destination_path": str(dst),
            "planned_action": effective_action,
            "status": item_status,
            "error_message": error_msg,
            "job_id": job_id,
        }
        if prep.volume_id:
            record["volume_id"] = prep.volume_id
        if prep.rel_path:
            record["rel_path"] = prep.rel_path
        if effective_rename is not None:
            record["rename_enabled"] = effective_rename
        return self.db.upsert_file_item(record)

    def _try_resolve_non_ai(
        self,
        prep: _PreparedUnit,
        dest_root: Path,
        *,
        action_mode: str,
        job_id: str | None,
        cfg: AppSettings,
        tax: TaxonomyConfig,
        use_ai: bool,
        phash_index: list[tuple[int, int | None, dict[str, Any]]] | None,
        allow_near_dup_reuse: bool = True,
    ) -> tuple[dict[str, Any], bool, str] | None:
        """Resolve unchanged cache, Rulebook v2, L0 fast router, exact SHA-256, or near-dup pHash without calling LLM."""
        if prep.existing_cached is not None:
            return prep.existing_cached, True, "unchanged"

        unit = prep.unit
        extracted = prep.extracted or ExtractedContent()
        src_str = str(unit.path)

        if prep.memory_cached is not None:
            mc = prep.memory_cached
            cat, sub = tax.resolve(mc["category_id"], mc["subcategory_id"])
            out = ClassificationOutput(
                category_id=cat.id,
                subcategory_id=sub.id,
                proposed_subcategory=mc.get("proposed_subcategory", ""),
                confidence=float(mc.get("confidence", 0.9)),
                caption=mc.get("caption", ""),
                ocr_text=mc.get("ocr_text", "") or extracted.ocr_text,
                tags=list(mc.get("tags", [])),
                suggested_filename=mc.get("suggested_filename", ""),
                sensitive=bool(mc.get("sensitive")),
                sensitive_reason=mc.get("sensitive_reason", ""),
                reasoning=mc.get("reasoning") or f"Reused disk memory from {mc.get('original_name', '')}",
            )
            item = self._persist_classification(
                prep,
                dest_root,
                action_mode=action_mode,
                job_id=job_id,
                cfg=cfg,
                tax=tax,
                output=out,
                model_used=mc.get("model_used", ""),
                classified_by=mc["classified_by"],
                rename_override=mc.get("rename_enabled"),
            )
            return item, True, "disk_memory"

        if prep.rule_eval is not None:
            ev = prep.rule_eval
            cat, sub = tax.resolve(ev.category_id or "other", ev.subcategory_id or "misc")
            sensitive = bool(ev.sensitive) or tax.is_sensitive_pair(cat.id, sub.id)
            primary_name = str(ev.matched_rules[0].get("name") or "Rule") if ev.matched_rules else "Rule"
            rule_tags = [*ev.tags, cat.id, sub.id, "rule"]
            out = ClassificationOutput(
                category_id=cat.id,
                subcategory_id=sub.id,
                confidence=1.0,
                caption=f"{unit.original_name} ({primary_name})",
                ocr_text=extracted.ocr_text,
                tags=rule_tags,
                sensitive=sensitive,
                sensitive_reason="Matched sensitive rule/category" if sensitive else "",
                reasoning=ev.reasoning or f"Rule matched: {primary_name}",
            )
            item = self._persist_classification(
                prep,
                dest_root,
                action_mode=action_mode,
                job_id=job_id,
                cfg=cfg,
                tax=tax,
                output=out,
                model_used="",
                classified_by="rule",
                rename_override=ev.rename_enabled,
                rule_eval=ev,
            )
            return item, False, "rule_v2"

        if prep.l0_match is not None:
            l0 = prep.l0_match
            cat, sub = tax.resolve(l0["category_id"], l0["subcategory_id"])
            sensitive = tax.is_sensitive_pair(cat.id, sub.id)
            out = ClassificationOutput(
                category_id=cat.id,
                subcategory_id=sub.id,
                confidence=float(l0["confidence"]),
                caption=f"{unit.original_name} ({sub.label(cfg.output_language)})",
                tags=list(l0.get("tags", [])),
                sensitive=sensitive,
                sensitive_reason="Sensitive category" if sensitive else "",
                reasoning=str(l0.get("reasoning", "Auto asset router (L0)")),
            )
            item = self._persist_classification(
                prep,
                dest_root,
                action_mode=action_mode,
                job_id=job_id,
                cfg=cfg,
                tax=tax,
                output=out,
                model_used="",
                classified_by="rule",
            )
            return item, False, "rule_l0"

        if prep.dup_cached is not None:
            dc = prep.dup_cached
            cat, sub = tax.resolve(dc["category_id"], dc["subcategory_id"])
            out = ClassificationOutput(
                category_id=cat.id,
                subcategory_id=sub.id,
                proposed_subcategory=dc.get("proposed_subcategory", ""),
                confidence=float(dc.get("confidence", 0.9)),
                caption=dc.get("caption", ""),
                ocr_text=dc.get("ocr_text", "") or extracted.ocr_text,
                tags=list(dc.get("tags", [])),
                suggested_filename=dc.get("suggested_filename", ""),
                sensitive=bool(dc.get("sensitive")),
                sensitive_reason=dc.get("sensitive_reason", ""),
                reasoning=f"Reused cached SHA-256 classification from {dc['original_name']}",
            )
            item = self._persist_classification(
                prep,
                dest_root,
                action_mode=action_mode,
                job_id=job_id,
                cfg=cfg,
                tax=tax,
                output=out,
                model_used=dc.get("model_used", ""),
                classified_by=dc["classified_by"],
            )
            return item, True, "sha_cache"

        # Stage 1.5: Perceptual near-duplicate classification reuse (e.g., resized copies / burst frames)
        if (
            use_ai
            and allow_near_dup_reuse
            and cfg.reuse_near_dup_classification
            and extracted.phash
            and unit.media_kind in ("photo", "raw", "design")
        ):
            idx = phash_index if phash_index is not None else self._load_phash_index()
            hit = self._match_phash_index(extracted, unit.original_name, src_str, cfg.near_dup_reuse_distance, idx)
            if hit is not None:
                ref, dist = hit
                cat, sub = tax.resolve(ref["category_id"], ref["subcategory_id"])
                out = ClassificationOutput(
                    category_id=cat.id,
                    subcategory_id=sub.id,
                    proposed_subcategory=ref.get("proposed_subcategory", ""),
                    confidence=max(0.5, round(float(ref.get("confidence", 0.9)) - dist * 0.015, 3)),
                    caption=ref.get("caption", ""),
                    ocr_text=ref.get("ocr_text", "") or extracted.ocr_text,
                    tags=list(ref.get("tags", [])),
                    suggested_filename=ref.get("suggested_filename", ""),
                    sensitive=bool(ref.get("sensitive")),
                    sensitive_reason=ref.get("sensitive_reason", ""),
                    reasoning=f"Reused near-duplicate pHash (d={dist}) classification from {ref['original_name']}",
                )
                item = self._persist_classification(
                    prep,
                    dest_root,
                    action_mode=action_mode,
                    job_id=job_id,
                    cfg=cfg,
                    tax=tax,
                    output=out,
                    model_used=ref.get("model_used", ""),
                    classified_by="vlm_cache",
                )
                return item, True, "phash_cache"

        return None

    def _get_ai_semaphore(self, concurrency: int) -> threading.Semaphore:
        target = max(1, min(4, concurrency))
        with self._ai_sem_lock:
            if target != self._ai_sem_limit:
                self._ai_sem_limit = target
                self._ai_semaphore = threading.Semaphore(target)
            return self._ai_semaphore

    def resolve_dest_root(
        self,
        source_dir: Path,
        dest_root: str | None = None,
        *,
        in_place: bool = False,
        settings: AppSettings | None = None,
    ) -> Path:
        cfg = settings or self.config_store.load_settings()
        if in_place:
            return source_dir.resolve()
        if dest_root and dest_root.strip():
            return Path(dest_root.strip()).resolve()
        if cfg.destination_root and cfg.destination_root.strip():
            return Path(cfg.destination_root.strip()).resolve()
        return (source_dir.resolve() / "_Organized").resolve()

    def _compute_hashes(
        self,
        unit: ScannedUnit,
        cfg: AppSettings | None = None,
        *,
        partial_seen: dict[tuple[int, str], list[str]] | None = None,
        partial_lock: threading.Lock | None = None,
        backfilled_sha: dict[str, str] | None = None,
        precomputed_partial: str = "",
    ) -> tuple[str, str]:
        if unit.is_project_dir:
            return "", ""
        partial = precomputed_partial or compute_partial_hash(unit.path, size_bytes=unit.size_bytes)
        lazy_enabled = True if cfg is None else bool(getattr(cfg, "lazy_full_hash", True))
        eager_limit = LAZY_FULL_HASH_THRESHOLD if lazy_enabled else FULL_HASH_EAGER_LIMIT
        if unit.size_bytes <= eager_limit:
            return partial, compute_sha256(unit.path)

        src_str = str(unit.path)
        # Lazy full SHA-256: only compute full hash when size_bytes + partial_hash collides in DB or in-flight job.
        db_matches = self.db.find_by_size_and_partial(
            unit.size_bytes, partial, exclude_source=src_str
        )
        peer_paths: list[str] = []
        if partial_seen is not None and partial_lock is not None:
            key = (unit.size_bytes, partial)
            with partial_lock:
                seen_list = partial_seen.get(key)
                if seen_list:
                    peer_paths = [p for p in seen_list if p != src_str]
                    if src_str not in seen_list:
                        seen_list.append(src_str)
                else:
                    partial_seen[key] = [src_str]

        if not db_matches and not peer_paths:
            return partial, ""

        sha = compute_sha256(unit.path)
        patches: list[tuple[str, dict[str, Any]]] = []
        for m in db_matches:
            if not m.get("sha256") and os.path.exists(to_long_path(Path(m["current_path"]))):
                try:
                    other_sha = compute_sha256(Path(m["current_path"]))
                    patches.append((m["id"], {"sha256": other_sha}))
                except OSError:
                    pass
        if patches:
            self.db.update_file_items_bulk(patches)

        if peer_paths and backfilled_sha is not None and partial_lock is not None:
            late_patches: list[tuple[str, dict[str, Any]]] = []
            for peer in peer_paths:
                with partial_lock:
                    already = peer in backfilled_sha
                if not already and os.path.exists(to_long_path(Path(peer))):
                    try:
                        peer_sha = compute_sha256(Path(peer))
                        with partial_lock:
                            backfilled_sha[peer] = peer_sha
                        existing_peer = self.db.get_file_item_by_source(peer)
                        if existing_peer is not None and not existing_peer.get("sha256"):
                            late_patches.append((existing_peer["id"], {"sha256": peer_sha}))
                    except OSError:
                        pass
            if late_patches:
                self.db.update_file_items_bulk(late_patches)
        return partial, sha

    def analyze_unit(
        self,
        unit: ScannedUnit,
        dest_root: Path,
        *,
        action_mode: str = "move",
        use_ai: bool = True,
        job_id: str | None = None,
        settings: AppSettings | None = None,
        taxonomy: TaxonomyConfig | None = None,
        rules: list[dict[str, Any]] | None = None,
        ai_client: LocalAIClient | None = None,
        ai_reachable_hint: bool = True,
        allow_near_dup_reuse: bool = True,
        volume_id: str = "",
        mount_letter: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """Extract and classify a single unit through Stage 0 -> Lazy Hash -> Stage 1 -> Stage 1.5 -> Stage 2 -> Stage 3."""
        cfg = settings or self.config_store.load_settings()
        tax = taxonomy or self.config_store.load_taxonomy()
        active_rules = rules if rules is not None else self.db.list_rules(enabled_only=True)
        eff_vol_id = volume_id
        eff_mount = mount_letter
        if not eff_vol_id:
            vol_info = self._identify_volume(unit.path)
            if isinstance(vol_info, dict) and vol_info.get("volume_id"):
                eff_vol_id = str(vol_info["volume_id"])
                eff_mount = str(vol_info.get("mount_letter") or vol_info.get("last_mount_letter") or "")

        prep = self._prepare_unit(
            unit,
            dest_root,
            action_mode=action_mode,
            job_id=job_id,
            cfg=cfg,
            tax=tax,
            active_rules=active_rules,
            use_ai=use_ai,
            volume_id=eff_vol_id,
            mount_letter=eff_mount,
        )
        fast = self._try_resolve_non_ai(
            prep,
            dest_root,
            action_mode=action_mode,
            job_id=job_id,
            cfg=cfg,
            tax=tax,
            use_ai=use_ai,
            phash_index=None,
            allow_near_dup_reuse=allow_near_dup_reuse,
        )
        if fast is not None:
            return fast[0], fast[1]

        extracted = prep.extracted or ExtractedContent()
        model_used = ""
        classified_by = "fallback"
        error_msg = ""

        if use_ai and ai_reachable_hint:
            owned_client = ai_client is None
            client = ai_client or LocalAIClient(cfg)
            sem = self._get_ai_semaphore(cfg.ai_concurrency)
            with sem:
                try:
                    routed_ok = False
                    if _can_ocr_fast_route(unit, extracted, cfg):
                        ocr_ext = _make_ocr_text_extracted(extracted)
                        ocr_out, ocr_model, _ = client.classify(unit, ocr_ext, tax)
                        needs_vlm = (
                            bool(extracted.vlm_images_b64)
                            and cfg.auto_escalate_low_conf
                            and (ocr_out.confidence < 0.70 or (ocr_out.sensitive and ocr_out.confidence < 0.85))
                        )
                        if not needs_vlm:
                            output = ocr_out
                            model_used = ocr_model
                            classified_by = "ocr_llm"
                            routed_ok = True
                    if not routed_ok:
                        output, model_used, classified_by, _esc = self._classify_with_escalation(
                            unit, extracted, cfg, tax, client
                        )
                except Exception as exc:
                    error_msg = str(exc)
                    output = fallback_classify(unit, extracted, reason=f"AI fallback: {exc}", taxonomy=tax)
                    classified_by = "fallback"
                finally:
                    if cfg.ai_throttle_ms > 0:
                        time.sleep(cfg.ai_throttle_ms / 1000.0)
                    if owned_client:
                        client.close()
        else:
            reason = "AI disabled (--no-ai)" if not use_ai else "Local AI server unreachable"
            output = fallback_classify(unit, extracted, reason=reason, taxonomy=tax)

        item = self._persist_classification(
            prep,
            dest_root,
            action_mode=action_mode,
            job_id=job_id,
            cfg=cfg,
            tax=tax,
            output=output,
            model_used=model_used,
            classified_by=classified_by,
            error_msg=error_msg,
        )
        return item, False

    def start_scan_job(
        self,
        source_dir: str,
        *,
        dest_root: str = "",
        in_place: bool = False,
        recursive: bool = True,
        action_mode: str = "move",
        use_ai: bool = True,
        sync: bool = False,
    ) -> dict[str, Any]:
        """Create and launch a resumable background scan + classification job."""
        src = Path(source_dir).resolve()
        if not src.exists() or not src.is_dir():
            raise FileNotFoundError(f"Source directory does not exist: {src}")

        cfg = self.config_store.load_settings()
        resolved_dest = self.resolve_dest_root(src, dest_root, in_place=in_place, settings=cfg)
        vol_info = self._identify_volume(src)
        volume_id = ""
        if isinstance(vol_info, dict) and vol_info.get("volume_id"):
            volume_id = str(vol_info["volume_id"])
            if hasattr(self.db, "upsert_volume"):
                try:
                    self.db.upsert_volume(vol_info)
                except Exception:
                    pass
        job = self.db.create_job(
            str(src),
            str(resolved_dest),
            in_place=in_place,
            recursive=recursive,
            action_mode=action_mode,
            use_ai=use_ai,
            volume_id=volume_id,
        )
        ctrl = _JobControl()
        with self._lock:
            self._job_controls[job["id"]] = ctrl

        if sync:
            self._run_job(job["id"], ctrl)
            return self.db.get_job(job["id"]) or job

        t = threading.Thread(
            target=self._run_job,
            args=(job["id"], ctrl),
            name=f"zhengli-{job['id']}",
            daemon=True,
        )
        t.start()
        return job

    def pause_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            ctrl = self._job_controls.get(job_id)
        if ctrl:
            ctrl.pause_event.clear()
        job = self.db.update_job(job_id, status="paused")
        if job:
            self.events.publish("job_updated", job)
        return job

    def resume_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            ctrl = self._job_controls.get(job_id)
        if ctrl:
            ctrl.pause_event.set()
            job = self.db.update_job(job_id, status="running")
            if job:
                self.events.publish("job_updated", job)
            return job
        # Restart paused/interrupted job from DB (incremental cache skips finished files!)
        existing = self.db.get_job(job_id)
        if not existing:
            return None
        new_ctrl = _JobControl()
        with self._lock:
            self._job_controls[job_id] = new_ctrl
        job_mode = str(existing.get("job_mode") or "standard")
        pm = existing.get("pass_metrics") if isinstance(existing.get("pass_metrics"), dict) else {}
        if job_mode == "full_disk":
            target_fn = self._run_full_disk_job
            target_kwargs: dict[str, Any] = {
                "run_pass3a_tags": bool(pm.get("run_pass3a_tags", True)),
                "run_pass3b_ai_visual": bool(pm.get("run_pass3b_ai_visual", existing.get("use_ai", False))),
                "run_pass3s_semantic": pm.get("run_pass3s_semantic"),
            }
        elif job_mode == "visual_grid":
            target_fn = self._run_visual_grid_job
            saved_ids = pm.get("target_item_ids")
            target_kwargs = {
                "item_ids": [str(x) for x in saved_ids] if isinstance(saved_ids, list) else None,
            }
        elif job_mode == "semantic_index":
            target_fn = self._run_semantic_index_job
            saved_ids = pm.get("target_item_ids")
            target_kwargs = {
                "volume_id": str(existing.get("volume_id") or ""),
                "item_ids": [str(x) for x in saved_ids] if isinstance(saved_ids, list) else None,
                "rebuild": bool(pm.get("rebuild", False)),
            }
        elif job_mode == "video_tag":
            target_fn = self._run_video_content_job
            saved_ids = pm.get("target_item_ids")
            target_kwargs = {
                "item_ids": [str(x) for x in saved_ids] if isinstance(saved_ids, list) else None,
                "mode": str(pm.get("video_tag_mode") or "fast_onnx"),
                "force": bool(pm.get("force", False)),
            }
        else:
            target_fn = self._run_job
            target_kwargs = {}
        t = threading.Thread(
            target=target_fn,
            args=(job_id, new_ctrl),
            kwargs=target_kwargs,
            name=f"zhengli-resume-{job_id}",
            daemon=True,
        )
        t.start()
        return self.db.get_job(job_id)

    def start_full_disk_scan(
        self,
        source_dir: str,
        *,
        recursive: bool = True,
        run_pass3a_tags: bool = True,
        run_pass3b_ai_visual: bool = False,
        run_pass3s_semantic: bool | None = None,
    ) -> dict[str, Any]:
        """Launch progressive full-disk scan (Pass 1 space -> Pass 2 lazy dedup -> Pass 3A fast tags -> Pass 3S ONNX semantic -> optional Pass 3B VLM)."""
        src = Path(_norm_real_path(source_dir))
        if not src.exists() or not src.is_dir():
            raise FileNotFoundError(f"Source directory does not exist: {src}")

        cfg = self.config_store.load_settings()
        eff_pass3s = bool(cfg.semantic_pass3s_enabled) if run_pass3s_semantic is None else bool(run_pass3s_semantic)
        resolved_dest = self.resolve_dest_root(src, "", in_place=True, settings=cfg)
        vol_info = self._identify_volume(src)
        volume_id = ""
        if isinstance(vol_info, dict) and vol_info.get("volume_id"):
            volume_id = str(vol_info["volume_id"])
            if hasattr(self.db, "upsert_volume"):
                try:
                    self.db.upsert_volume(vol_info)
                except Exception:
                    pass

        init_pm: dict[str, Any] = {
            "run_pass3a_tags": bool(run_pass3a_tags),
            "run_pass3b_ai_visual": bool(run_pass3b_ai_visual),
            "run_pass3s_semantic": eff_pass3s,
        }
        job = self.db.create_job(
            str(src),
            str(resolved_dest),
            in_place=True,
            recursive=recursive,
            action_mode="tag_only",
            use_ai=run_pass3b_ai_visual,
            volume_id=volume_id,
            job_mode="full_disk",
            phase="pass1_space",
        )
        job = self.db.update_job(
            job["id"],
            status="running",
            phase="pass1_space",
            job_mode="full_disk",
            started_at=utc_now_iso(),
            pass_metrics_json=json.dumps(init_pm, ensure_ascii=False),
        ) or job

        ctrl = _JobControl()
        with self._lock:
            self._job_controls[job["id"]] = ctrl
        self.events.publish("job_phase_updated", job)
        self.events.publish("job_updated", job)

        t = threading.Thread(
            target=self._run_full_disk_job,
            args=(job["id"], ctrl),
            kwargs={
                "run_pass3a_tags": bool(run_pass3a_tags),
                "run_pass3b_ai_visual": bool(run_pass3b_ai_visual),
                "run_pass3s_semantic": eff_pass3s,
            },
            name=f"zhengli-fulldisk-{job['id']}",
            daemon=True,
        )
        t.start()
        return job

    def start_semantic_index_job(
        self,
        *,
        dir_path: str = "",
        volume_id: str = "",
        item_ids: list[str] | None = None,
        rebuild: bool = False,
    ) -> dict[str, Any]:
        """Launch incremental/full Pass 3S ONNX semantic indexing job."""
        src_str = _norm_real_path(dir_path) if dir_path else ""
        if src_str and (not Path(src_str).exists() or not Path(src_str).is_dir()):
            raise FileNotFoundError(f"Directory does not exist: {src_str}")
        init_pm: dict[str, Any] = {
            "rebuild": bool(rebuild),
            "target_item_ids": [str(x) for x in (item_ids or []) if x],
        }
        job = self.db.create_job(
            src_str,
            "",
            in_place=True,
            recursive=True,
            action_mode="tag_only",
            use_ai=False,
            volume_id=volume_id or "",
            job_mode="semantic_index",
            phase="pass3s_semantic",
        )
        job = self.db.update_job(
            job["id"],
            status="running",
            phase="pass3s_semantic",
            job_mode="semantic_index",
            started_at=utc_now_iso(),
            pass_metrics_json=json.dumps(init_pm, ensure_ascii=False),
        ) or job

        ctrl = _JobControl()
        with self._lock:
            self._job_controls[job["id"]] = ctrl
        self.events.publish("job_phase_updated", job)
        self.events.publish("job_updated", job)

        t = threading.Thread(
            target=self._run_semantic_index_job,
            args=(job["id"], ctrl),
            kwargs={
                "volume_id": volume_id or "",
                "item_ids": item_ids,
                "rebuild": bool(rebuild),
            },
            name=f"zhengli-semantic-{job['id']}",
            daemon=True,
        )
        t.start()
        return job

    def _execute_pass3s_semantic_indexing(
        self,
        job_id: str,
        items: list[dict[str, Any]],
        cfg: AppSettings,
        tax: TaxonomyConfig,
        *,
        wait_if_paused: Any,
        rebuild: bool = False,
        on_progress: Any = None,
    ) -> dict[str, Any]:
        """Run incremental SigLIP2 visual vectorization + zero-shot tagging + BGE document chunk indexing."""
        t0 = time.perf_counter()
        if not getattr(cfg, "semantic_enabled", True):
            return {"pass3s_skipped": "semantic_disabled", "pass3s_sec": 0.0}
        siglip_ready = self.semantic_engine.is_model_ready("siglip2")
        bge_ready = self.semantic_engine.is_model_ready("bge_zh")
        if not (siglip_ready or bge_ready):
            return {"pass3s_skipped": "models_not_installed", "pass3s_sec": 0.0}

        existing_vis = {} if rebuild else self.db.get_semantic_meta_map("visual")
        existing_doc = {} if rebuild else self.db.get_semantic_meta_map("document")

        visual_targets: list[dict[str, Any]] = []
        doc_targets: list[dict[str, Any]] = []
        for it in items:
            if str(it.get("status") or "") in ("trashed", "quarantined"):
                continue
            iid = str(it.get("id") or "")
            if not iid:
                continue
            sig = f"{int(it.get('size_bytes') or 0)}:{int(it.get('mtime_ns') or 0)}"
            mk = str(it.get("media_kind") or "").lower()
            if siglip_ready and (mk in _VISUAL_MEDIA_KINDS or mk == "image"):
                if rebuild or existing_vis.get(iid) != sig:
                    visual_targets.append(it)
            if bge_ready and (
                mk == "document"
                or str(it.get("doc_snippet") or "").strip()
                or str(it.get("ocr_text") or "").strip()
            ):
                if rebuild or existing_doc.get(iid) != sig:
                    doc_targets.append(it)

        vis_indexed = 0
        zs_tagged = 0
        doc_indexed = 0
        doc_chunks_added = 0
        preserve_classes = {"manual", "rule", "vlm", "vlm_cache", "llm", "ocr_llm"}
        total_work = len(visual_targets) + len(doc_targets)
        done_work = 0

        if siglip_ready and visual_targets:
            tagger = SiglipOnnxVisualTagger(
                self.semantic_engine,
                data_dir=self.config_store.data_dir,
                batch_size=16,
            )
            for start in range(0, len(visual_targets), 16):
                if not wait_if_paused():
                    break
                batch = visual_targets[start : start + 16]
                try:
                    results, embs = asyncio.run(
                        tagger.tag_batch_with_embeddings(
                            batch,
                            taxonomy=tax,
                            lang=cfg.output_language,
                        )
                    )
                except Exception:
                    done_work += len(batch)
                    continue
                vec_rows: list[dict[str, Any]] = []
                tag_updates: list[dict[str, Any]] = []
                by_id = {str(it["id"]): it for it in batch}
                for res in results:
                    it = by_id.get(res.item_id)
                    if it is None:
                        continue
                    blob = embs.get(res.item_id)
                    if blob:
                        sig = f"{int(it.get('size_bytes') or 0)}:{int(it.get('mtime_ns') or 0)}"
                        vec_rows.append(
                            {
                                "item_id": res.item_id,
                                "volume_id": str(it.get("volume_id") or ""),
                                "media_kind": str(it.get("media_kind") or "photo"),
                                "embedding": blob,
                                "content_sig": sig,
                                "model_id": "siglip2",
                            }
                        )
                    if (
                        res.provider == "siglip_onnx"
                        and str(it.get("classified_by") or "") not in preserve_classes
                    ):
                        prev_tags = [str(x).strip() for x in (it.get("tags") or []) if str(x).strip()]
                        merged = normalize_tags(
                            [*res.tags, *prev_tags],
                            lang=cfg.output_language,
                            max_tags=5,
                        )
                        upd_row: dict[str, Any] = {
                            "id": res.item_id,
                            "category_id": res.category_id,
                            "subcategory_id": res.subcategory_id,
                            "tags": merged,
                            "confidence": res.confidence,
                            "reasoning": res.caption or "Pass 3S SigLIP2 zero-shot tag",
                            "sensitive": res.sensitive,
                            "sensitive_reason": res.sensitive_reason,
                            "classified_by": "siglip_onnx",
                        }
                        if res.caption:
                            upd_row["caption"] = res.caption
                        if res.suggested_filename:
                            upd_row["suggested_filename"] = res.suggested_filename
                        if res.thumb_relpath:
                            upd_row["thumb_relpath"] = res.thumb_relpath
                        if res.width is not None:
                            upd_row["width"] = res.width
                        if res.height is not None:
                            upd_row["height"] = res.height
                        if res.duration_sec is not None:
                            upd_row["duration_sec"] = res.duration_sec
                        if res.captured_at:
                            upd_row["captured_at"] = res.captured_at
                        if res.metadata_patch:
                            upd_row["metadata_patch"] = res.metadata_patch
                        tag_updates.append(upd_row)
                if vec_rows:
                    vis_indexed += self.db.upsert_visual_vectors(vec_rows)
                if tag_updates:
                    zs_tagged += self.db.batch_update_fast_tags(tag_updates)
                done_work += len(batch)
                if on_progress is not None:
                    on_progress(done_work, total_work, str(batch[-1].get("original_name") or ""))

        if bge_ready and doc_targets:
            for it in doc_targets:
                if not wait_if_paused():
                    break
                iid = str(it.get("id") or "")
                text_parts: list[str] = []
                title = str(it.get("original_name") or "").strip()
                if title:
                    text_parts.append(title)
                for field_name in ("doc_snippet", "ocr_text", "caption"):
                    val = str(it.get(field_name) or "").strip()
                    if val:
                        text_parts.append(val)
                # Lightweight live extract for un-extracted text/PDF/DOCX documents on Pass 3S.
                raw_text = "\n".join(text_parts)
                if len(raw_text) < 80 and str(it.get("media_kind") or "") == "document":
                    src_str = str(it.get("current_path") or it.get("source_path") or "")
                    if src_str and os.path.isfile(to_long_path(Path(src_str))):
                        try:
                            from zhengli.harness.readers import _extract_full_text_by_ext

                            body, _meta = _extract_full_text_by_ext(Path(src_str), max_pages=8)
                            body = str(body or "").strip()[:4500]
                            if body:
                                raw_text = f"{title}\n{body}" if title else body
                        except Exception:
                            pass
                chunks = chunk_document_text(raw_text)
                if chunks:
                    try:
                        vecs = self.semantic_engine.encode_doc_texts(chunks, is_query=False, batch_size=16)
                        chunk_rows = [
                            (idx, txt, vecs[idx].astype("float32").tobytes())
                            for idx, txt in enumerate(chunks)
                        ]
                        sig = f"{int(it.get('size_bytes') or 0)}:{int(it.get('mtime_ns') or 0)}"
                        doc_chunks_added += self.db.upsert_doc_chunk_vectors(
                            iid,
                            str(it.get("volume_id") or ""),
                            chunk_rows,
                            content_sig=sig,
                            model_id="bge_zh",
                        )
                        doc_indexed += 1
                    except Exception:
                        pass
                done_work += 1
                if on_progress is not None and (done_work % 4 == 0 or done_work == total_work):
                    on_progress(done_work, total_work, str(it.get("original_name") or ""))

        st = self.semantic_engine.get_status()
        device_used = (
            st.get("active_providers", {}).get("vision")
            or st.get("active_providers", {}).get("doc")
            or st.get("planned_provider")
            or ""
        )
        return {
            "pass3s_sec": round(time.perf_counter() - t0, 3),
            "pass3s_visual_indexed": vis_indexed,
            "pass3s_doc_indexed": doc_indexed,
            "pass3s_doc_chunks": doc_chunks_added,
            "pass3s_zero_shot_tagged": zs_tagged,
            "pass3s_device": device_used,
            "pass3s_skipped": "",
        }

    def _run_semantic_index_job(
        self,
        job_id: str,
        ctrl: _JobControl,
        *,
        volume_id: str = "",
        item_ids: list[str] | None = None,
        rebuild: bool = False,
    ) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return

        def _wait_if_paused() -> bool:
            while not ctrl.pause_event.is_set():
                if ctrl.cancel_event.is_set():
                    return False
                time.sleep(0.25)
            return not ctrl.cancel_event.is_set()

        pass_metrics: dict[str, Any] = dict(job.get("pass_metrics") or {})
        try:
            cfg = self.config_store.load_settings()
            tax = self.config_store.load_taxonomy()
            if item_ids:
                targets = self.db.list_items_by_ids(list(item_ids))
            elif job.get("source_dir"):
                targets = self._query_active_items_under(Path(_norm_real_path(job["source_dir"])), volume_id=volume_id)
            else:
                targets = [
                    it
                    for it in self.db.list_all_active_for_dedup()
                    if not volume_id or str(it.get("volume_id") or "") == volume_id
                ]

            def _progress(done: int, total: int, cur_name: str) -> None:
                upd = self.db.update_job(
                    job_id,
                    total_files=max(1, total),
                    processed_files=done,
                    current_file=cur_name,
                )
                if upd:
                    self.events.publish("job_updated", upd)

            res = self._execute_pass3s_semantic_indexing(
                job_id,
                targets,
                cfg,
                tax,
                wait_if_paused=_wait_if_paused,
                rebuild=rebuild,
                on_progress=_progress,
            )
            pass_metrics.update(res)
            cancelled = ctrl.cancel_event.is_set()
            final_status = "cancelled" if cancelled else "completed"
            final_phase = "cancelled" if cancelled else "completed"
            upd = self.db.update_job(
                job_id,
                status=final_status,
                phase=final_phase,
                pass_metrics_json=json.dumps(pass_metrics, ensure_ascii=False),
                current_file="",
                error_message=str(res.get("pass3s_skipped") or ""),
                finished_at=utc_now_iso(),
            )
            if upd:
                self.events.publish("job_phase_updated", upd)
                self.events.publish("job_updated", upd)
        except Exception as exc:
            err_job = self.db.update_job(
                job_id,
                status="failed",
                phase="failed",
                error_message=str(exc),
                pass_metrics_json=json.dumps(pass_metrics, ensure_ascii=False),
                finished_at=utc_now_iso(),
            )
            if err_job:
                self.events.publish("job_phase_updated", err_job)
                self.events.publish("job_updated", err_job)
        finally:
            with self._lock:
                self._job_controls.pop(job_id, None)

    def start_branch_visual_tagging(
        self,
        *,
        dir_path: str = "",
        item_ids: list[str] | None = None,
        media_kind: str = "",
        max_items: int = 200,
    ) -> dict[str, Any]:
        """Run 2x2 grid VLM visual tagging ONLY on a targeted subset of images/videos."""
        cap = max(1, min(2000, int(max_items or 200)))
        norm_dir = _norm_real_path(dir_path) if (dir_path or "").strip() else ""
        want_kind = (media_kind or "").strip().lower()
        allowed_kinds = {want_kind} if want_kind else {"photo", "raw", "video", "design"}

        if item_ids:
            candidates = self.db.list_items_by_ids([str(i) for i in item_ids if str(i).strip()])
        else:
            candidates = [
                it
                for it in self.db.export_all_items()
                if it.get("status") not in ("trashed", "quarantined")
            ]

        targets: list[dict[str, Any]] = []
        dir_obj = Path(norm_dir) if norm_dir else None
        for it in candidates:
            if it.get("status") in ("trashed", "quarantined"):
                continue
            if str(it.get("media_kind") or "").lower() not in allowed_kinds:
                continue
            if dir_obj is not None:
                cur_str = str(it.get("current_path") or it.get("source_path") or "")
                if not cur_str or not is_subpath(Path(_norm_real_path(cur_str)), dir_obj):
                    continue
            targets.append(it)
            if len(targets) >= cap:
                break

        source_dir = norm_dir
        if not source_dir and targets:
            parents = [
                str(Path(_norm_real_path(str(it.get("current_path") or it.get("source_path")))).parent)
                for it in targets
                if it.get("current_path") or it.get("source_path")
            ]
            if parents:
                try:
                    source_dir = os.path.commonpath(parents)
                except ValueError:
                    source_dir = parents[0]
        if not source_dir:
            source_dir = _norm_real_path(Path.cwd())

        vol_info = self._identify_volume(Path(source_dir))
        volume_id = str(vol_info["volume_id"]) if isinstance(vol_info, dict) and vol_info.get("volume_id") else ""
        target_ids = [str(it["id"]) for it in targets]
        init_pm: dict[str, Any] = {
            "target_item_ids": target_ids,
            "pass3b_tagged": 0,
            "pass3b_sec": 0.0,
        }

        job = self.db.create_job(
            source_dir,
            source_dir,
            in_place=True,
            recursive=True,
            action_mode="tag_only",
            use_ai=True,
            volume_id=volume_id,
            job_mode="visual_grid",
            phase="pass3b_visual",
        )
        job = self.db.update_job(
            job["id"],
            status="running",
            phase="pass3b_visual",
            job_mode="visual_grid",
            total_files=len(target_ids),
            processed_files=0,
            classified_files=0,
            started_at=utc_now_iso(),
            pass_metrics_json=json.dumps(init_pm, ensure_ascii=False),
        ) or job

        ctrl = _JobControl()
        with self._lock:
            self._job_controls[job["id"]] = ctrl
        self.events.publish("job_phase_updated", job)
        self.events.publish("job_updated", job)

        t = threading.Thread(
            target=self._run_visual_grid_job,
            args=(job["id"], ctrl),
            kwargs={"item_ids": target_ids},
            name=f"zhengli-visgrid-{job['id']}",
            daemon=True,
        )
        t.start()
        return job

    def start_video_content_tagging(
        self,
        *,
        dir_path: str = "",
        item_ids: list[str] | None = None,
        mode: str = "fast_onnx",
        max_items: int = 300,
        force: bool = False,
    ) -> dict[str, Any]:
        """Run Pass 3V multi-frame video content tagging (`fast_onnx` or `deep_vlm`)."""
        eff_mode = str(mode or "fast_onnx").strip().lower()
        if eff_mode not in ("fast_onnx", "deep_vlm"):
            raise ValueError(f"Unsupported video tagging mode: {mode!r}")
        cap = max(1, min(2000, int(max_items or 300)))
        norm_dir = _norm_real_path(dir_path) if (dir_path or "").strip() else ""

        if item_ids:
            candidates = self.db.list_items_by_ids([str(i) for i in item_ids if str(i).strip()])
        else:
            candidates = [
                it
                for it in self.db.export_all_items()
                if it.get("status") not in ("trashed", "quarantined")
            ]

        targets: list[dict[str, Any]] = []
        dir_obj = Path(norm_dir) if norm_dir else None
        for it in candidates:
            if it.get("status") in ("trashed", "quarantined"):
                continue
            ext = normalize_ext(str(it.get("ext") or Path(str(it.get("source_path") or "")).suffix))
            mk = str(it.get("media_kind") or classify_media_kind(ext)).lower()
            if mk != "video":
                continue
            if dir_obj is not None:
                cur_str = str(it.get("current_path") or it.get("source_path") or "")
                if not cur_str or not is_subpath(Path(_norm_real_path(cur_str)), dir_obj):
                    continue
            if not force:
                cby = str(it.get("classified_by") or "")
                has_tags = bool(it.get("tags"))
                has_thumb = bool(str(it.get("thumb_relpath") or "").strip())
                if eff_mode == "deep_vlm" and cby == "video_storyboard_vlm" and has_tags and has_thumb:
                    continue
                if eff_mode == "fast_onnx" and cby in ("siglip_onnx", "video_storyboard_vlm") and has_tags and has_thumb:
                    continue
            targets.append(it)
            if len(targets) >= cap:
                break

        source_dir = norm_dir
        if not source_dir and targets:
            parents = [
                str(Path(_norm_real_path(str(it.get("current_path") or it.get("source_path")))).parent)
                for it in targets
                if it.get("current_path") or it.get("source_path")
            ]
            if parents:
                try:
                    source_dir = os.path.commonpath(parents)
                except ValueError:
                    source_dir = parents[0]
        if not source_dir:
            source_dir = _norm_real_path(Path.cwd())

        vol_info = self._identify_volume(Path(source_dir))
        volume_id = str(vol_info["volume_id"]) if isinstance(vol_info, dict) and vol_info.get("volume_id") else ""
        target_ids = [str(it["id"]) for it in targets]
        init_pm: dict[str, Any] = {
            "target_item_ids": target_ids,
            "video_tag_mode": eff_mode,
            "force": bool(force),
            "pass3v_tagged": 0,
            "pass3v_sec": 0.0,
        }

        job = self.db.create_job(
            source_dir,
            source_dir,
            in_place=True,
            recursive=True,
            action_mode="tag_only",
            use_ai=(eff_mode == "deep_vlm"),
            volume_id=volume_id,
            job_mode="video_tag",
            phase="pass3v_video",
        )
        job = self.db.update_job(
            job["id"],
            status="running",
            phase="pass3v_video",
            job_mode="video_tag",
            total_files=len(target_ids),
            processed_files=0,
            classified_files=0,
            started_at=utc_now_iso(),
            pass_metrics_json=json.dumps(init_pm, ensure_ascii=False),
        ) or job

        ctrl = _JobControl()
        with self._lock:
            self._job_controls[job["id"]] = ctrl
        self.events.publish("job_phase_updated", job)
        self.events.publish("job_updated", job)

        t = threading.Thread(
            target=self._run_video_content_job,
            args=(job["id"], ctrl),
            kwargs={"item_ids": target_ids, "mode": eff_mode, "force": bool(force)},
            name=f"zhengli-vidtag-{job['id']}",
            daemon=True,
        )
        t.start()
        return job

    def _run_video_content_job(
        self,
        job_id: str,
        ctrl: _JobControl,
        *,
        item_ids: list[str] | None = None,
        mode: str = "fast_onnx",
        force: bool = False,
    ) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return
        t0 = time.perf_counter()

        def _wait_if_paused() -> bool:
            while not ctrl.pause_event.is_set():
                if ctrl.cancel_event.is_set():
                    return False
                time.sleep(0.25)
            return not ctrl.cancel_event.is_set()

        def _bundle_fallback_row(
            it: dict[str, Any],
            cfg: AppSettings,
            tax: TaxonomyConfig,
        ) -> dict[str, Any] | None:
            src_str = str(it.get("current_path") or it.get("source_path") or "").strip()
            src_path = Path(src_str) if src_str else None
            if src_path is None or not os.path.isfile(to_long_path(src_path)):
                return None
            cache_key = f"{src_str}|{int(it.get('size_bytes') or 0)}|{int(it.get('mtime_ns') or 0)}"
            bundle = extract_video_content_bundle(
                src_path,
                thumbs_dir=self.config_store.data_dir / "thumbnails",
                cache_key=cache_key,
                max_frames=4,
                thumb_dim=384,
                build_storyboard=False,
            )
            primary = pick_primary_content_tag(it, lang=cfg.output_language)
            raw_tags = [*( [primary] if primary else [] ), *list(it.get("tags") or []), *list(bundle.get("spec_tags") or [])]
            merged = normalize_tags(raw_tags, lang=cfg.output_language, max_tags=5)
            row: dict[str, Any] = {
                "id": str(it["id"]),
                "tags": merged,
                "classified_by": str(it.get("classified_by") or "fast_tag"),
                "reasoning": "Pass 3V ffprobe + filename tag fallback",
            }
            if bundle.get("thumb_relpath"):
                row["thumb_relpath"] = str(bundle["thumb_relpath"])
            if bundle.get("width") is not None:
                row["width"] = bundle["width"]
            if bundle.get("height") is not None:
                row["height"] = bundle["height"]
            if bundle.get("duration_sec") is not None:
                row["duration_sec"] = bundle["duration_sec"]
            if bundle.get("captured_at"):
                row["captured_at"] = bundle["captured_at"]
            if bundle.get("metadata"):
                row["metadata_patch"] = dict(bundle["metadata"])
            if it.get("status") == "pending":
                row["status"] = "needs_review"
            return row

        try:
            cfg = self.config_store.load_settings()
            tax = self.config_store.load_taxonomy()
            pm = dict(job.get("pass_metrics") or {})
            ids = item_ids if item_ids is not None else [str(x) for x in (pm.get("target_item_ids") or [])]
            targets = self.db.list_items_by_ids(ids) if ids else []
            by_id = {str(it["id"]): it for it in targets}
            tagged = 0
            processed = 0
            note = ""

            if mode == "fast_onnx":
                siglip_ready = self.semantic_engine.is_model_ready("siglip2")
                if siglip_ready and targets:
                    tagger = SiglipOnnxVisualTagger(
                        self.semantic_engine,
                        data_dir=self.config_store.data_dir,
                        batch_size=8,
                    )
                    for start in range(0, len(targets), 8):
                        if not _wait_if_paused():
                            break
                        chunk = targets[start : start + 8]
                        results, embs = asyncio.run(
                            tagger.tag_batch_with_embeddings(
                                chunk,
                                taxonomy=tax,
                                lang=cfg.output_language,
                            )
                        )
                        vec_rows: list[dict[str, Any]] = []
                        tag_updates: list[dict[str, Any]] = []
                        for res in results:
                            processed += 1
                            orig = by_id.get(res.item_id)
                            if orig is None:
                                continue
                            blob = embs.get(res.item_id)
                            if blob:
                                sig = f"{int(orig.get('size_bytes') or 0)}:{int(orig.get('mtime_ns') or 0)}"
                                vec_rows.append(
                                    {
                                        "item_id": res.item_id,
                                        "volume_id": str(orig.get("volume_id") or ""),
                                        "media_kind": "video",
                                        "embedding": blob,
                                        "content_sig": sig,
                                        "model_id": "siglip2",
                                    }
                                )
                            if res.provider == "siglip_onnx":
                                upd_row: dict[str, Any] = {
                                    "id": res.item_id,
                                    "category_id": res.category_id,
                                    "subcategory_id": res.subcategory_id,
                                    "tags": list(res.tags or []),
                                    "caption": res.caption,
                                    "confidence": res.confidence,
                                    "reasoning": res.caption or "Pass 3V multi-frame SigLIP2 video tag",
                                    "sensitive": bool(res.sensitive) or tax.is_sensitive_pair(res.category_id, res.subcategory_id),
                                    "sensitive_reason": res.sensitive_reason,
                                    "classified_by": "siglip_onnx",
                                }
                                if res.suggested_filename:
                                    upd_row["suggested_filename"] = res.suggested_filename
                                if res.thumb_relpath:
                                    upd_row["thumb_relpath"] = res.thumb_relpath
                                if res.width is not None:
                                    upd_row["width"] = res.width
                                if res.height is not None:
                                    upd_row["height"] = res.height
                                if res.duration_sec is not None:
                                    upd_row["duration_sec"] = res.duration_sec
                                if res.captured_at:
                                    upd_row["captured_at"] = res.captured_at
                                if res.metadata_patch:
                                    upd_row["metadata_patch"] = res.metadata_patch
                                if orig.get("status") == "pending":
                                    upd_row["status"] = "needs_review"
                                tag_updates.append(upd_row)
                            else:
                                fb = _bundle_fallback_row(orig, cfg, tax)
                                if fb is not None:
                                    tag_updates.append(fb)
                        if vec_rows:
                            self.db.upsert_visual_vectors(vec_rows)
                        if tag_updates:
                            tagged += self.db.batch_update_fast_tags(tag_updates)
                            for row in tag_updates:
                                orig = by_id.get(row["id"])
                                self.events.publish(
                                    "item_classified",
                                    {
                                        "job_id": job_id,
                                        "item_id": row["id"],
                                        "name": str(orig.get("original_name") or "") if orig else "",
                                        "category_id": str(row.get("category_id") or (orig.get("category_id") if orig else "")),
                                        "subcategory_id": str(row.get("subcategory_id") or (orig.get("subcategory_id") if orig else "")),
                                        "cached": False,
                                        "classified_by": str(row.get("classified_by") or "siglip_onnx"),
                                    },
                                )
                        prog = self.db.update_job(
                            job_id,
                            processed_files=processed,
                            classified_files=tagged,
                            current_file=str(chunk[-1].get("original_name") or ""),
                        )
                        if prog:
                            self.events.publish("job_updated", prog)
                elif targets:
                    note = "SigLIP2 ONNX model not installed — used ffprobe + filename fallback."
                    tag_updates_fb: list[dict[str, Any]] = []
                    for it in targets:
                        if not _wait_if_paused():
                            break
                        processed += 1
                        fb = _bundle_fallback_row(it, cfg, tax)
                        if fb is not None:
                            tag_updates_fb.append(fb)
                        if len(tag_updates_fb) >= 16:
                            tagged += self.db.batch_update_fast_tags(tag_updates_fb)
                            tag_updates_fb.clear()
                            prog = self.db.update_job(
                                job_id,
                                processed_files=processed,
                                classified_files=tagged,
                                current_file=str(it.get("original_name") or ""),
                            )
                            if prog:
                                self.events.publish("job_updated", prog)
                    if tag_updates_fb:
                        tagged += self.db.batch_update_fast_tags(tag_updates_fb)
            else:
                ai_client = LocalAIClient(cfg)
                try:
                    health = ai_client.health_check(timeout_sec=3.0)
                    reachable = bool(health.get("reachable"))
                    model_name = str(health.get("active_model") or cfg.ai_model or "")
                    if not reachable:
                        note = "Local AI server unreachable — updated video metadata & objective tags only."
                        fb_rows: list[dict[str, Any]] = []
                        for it in targets:
                            if not _wait_if_paused():
                                break
                            processed += 1
                            fb = _bundle_fallback_row(it, cfg, tax)
                            if fb is not None:
                                fb_rows.append(fb)
                        if fb_rows:
                            tagged += self.db.batch_update_fast_tags(fb_rows)
                    else:
                        vtagger = VideoStoryboardVlmTagger(
                            ai_client,
                            data_dir=self.config_store.data_dir,
                            settings=cfg,
                        )
                        for start in range(0, len(targets), 2):
                            if not _wait_if_paused():
                                break
                            chunk = targets[start : start + 2]
                            results = asyncio.run(
                                vtagger.tag_batch(chunk, taxonomy=tax, lang=cfg.output_language)
                            )
                            upd_rows: list[dict[str, Any]] = []
                            for res in results:
                                processed += 1
                                orig = by_id.get(res.item_id)
                                if orig is None:
                                    continue
                                is_ai = res.provider != "fallback"
                                urow: dict[str, Any] = {
                                    "id": res.item_id,
                                    "tags": list(res.tags or orig.get("tags") or []),
                                    "classified_by": "video_storyboard_vlm" if is_ai else str(orig.get("classified_by") or "fast_tag"),
                                }
                                if is_ai:
                                    urow["category_id"] = res.category_id
                                    urow["subcategory_id"] = res.subcategory_id
                                    urow["caption"] = res.caption or orig.get("caption", "")
                                    urow["confidence"] = res.confidence
                                    urow["sensitive"] = bool(res.sensitive) or tax.is_sensitive_pair(res.category_id, res.subcategory_id)
                                    urow["sensitive_reason"] = res.sensitive_reason
                                    urow["model_used"] = model_name
                                    urow["reasoning"] = res.caption or "Pass 3V 6-frame VLM storyboard tag"
                                if res.suggested_filename:
                                    urow["suggested_filename"] = res.suggested_filename
                                if res.thumb_relpath:
                                    urow["thumb_relpath"] = res.thumb_relpath
                                if res.width is not None:
                                    urow["width"] = res.width
                                if res.height is not None:
                                    urow["height"] = res.height
                                if res.duration_sec is not None:
                                    urow["duration_sec"] = res.duration_sec
                                if res.captured_at:
                                    urow["captured_at"] = res.captured_at
                                if res.metadata_patch:
                                    urow["metadata_patch"] = res.metadata_patch
                                if orig.get("status") == "pending":
                                    urow["status"] = "needs_review"
                                upd_rows.append(urow)
                            if upd_rows:
                                tagged += self.db.batch_update_fast_tags(upd_rows)
                                for urow in upd_rows:
                                    orig = by_id.get(urow["id"])
                                    self.events.publish(
                                        "item_classified",
                                        {
                                            "job_id": job_id,
                                            "item_id": urow["id"],
                                            "name": str(orig.get("original_name") or "") if orig else "",
                                            "category_id": str(urow.get("category_id") or (orig.get("category_id") if orig else "")),
                                            "subcategory_id": str(urow.get("subcategory_id") or (orig.get("subcategory_id") if orig else "")),
                                            "cached": False,
                                            "classified_by": str(urow.get("classified_by") or "video_storyboard_vlm"),
                                        },
                                    )
                            prog = self.db.update_job(
                                job_id,
                                processed_files=processed,
                                classified_files=tagged,
                                current_file=str(chunk[-1].get("original_name") or ""),
                            )
                            if prog:
                                self.events.publish("job_updated", prog)
                finally:
                    ai_client.close()

            pm["pass3v_tagged"] = tagged
            pm["pass3v_sec"] = round(time.perf_counter() - t0, 3)
            cancelled = ctrl.cancel_event.is_set()
            done_job = self.db.update_job(
                job_id,
                status="cancelled" if cancelled else "completed",
                phase="cancelled" if cancelled else "completed",
                processed_files=len(targets) if not cancelled else processed,
                classified_files=tagged,
                current_file="",
                error_message=note,
                pass_metrics_json=json.dumps(pm, ensure_ascii=False),
                finished_at=utc_now_iso(),
            )
            if done_job:
                self.events.publish("job_phase_updated", done_job)
                self.events.publish("job_updated", done_job)
        except Exception as exc:
            err_job = self.db.update_job(
                job_id,
                status="failed",
                phase="failed",
                error_message=str(exc),
                finished_at=utc_now_iso(),
            )
            if err_job:
                self.events.publish("job_phase_updated", err_job)
                self.events.publish("job_updated", err_job)
        finally:
            with self._lock:
                self._job_controls.pop(job_id, None)

    def _query_active_items_under(self, root_path: Path, *, volume_id: str = "") -> list[dict[str, Any]]:
        """Return active (non-trashed, non-quarantined) catalog items under root_path."""
        norm_root = _norm_real_path(root_path)
        root_key_path = Path(_norm_path_key(norm_root))
        rows = self.db.export_all_items()
        out: list[dict[str, Any]] = []
        for it in rows:
            if it.get("status") in ("trashed", "quarantined"):
                continue
            if volume_id and str(it.get("volume_id") or "") not in ("", volume_id):
                continue
            cur_str = str(it.get("current_path") or it.get("source_path") or "")
            if not cur_str:
                continue
            if is_subpath(Path(_norm_path_key(cur_str)), root_key_path):
                out.append(it)
        return out

    def _execute_visual_grid_tagging(
        self,
        job_id: str,
        ctrl: _JobControl,
        targets: list[dict[str, Any]],
        cfg: AppSettings,
        tax: TaxonomyConfig,
        *,
        wait_if_paused: Any,
    ) -> tuple[int, float, str]:
        """Run 2x2 GridVlmVisualTagger over targets in chunks of 4; returns (tagged_count, elapsed_sec, note)."""
        t0 = time.perf_counter()
        if not targets:
            return 0, 0.0, ""

        ai_client = LocalAIClient(cfg)
        note = ""
        tagged = 0
        processed = 0
        total = len(targets)
        try:
            health = ai_client.health_check(timeout_sec=3.0)
            reachable = bool(health.get("reachable"))
            model_name = str(health.get("active_model") or cfg.ai_model or "")
            if not reachable:
                note = "Local AI server unreachable — skipped 2x2 visual grid tagging."
                return 0, round(time.perf_counter() - t0, 3), note

            tagger = get_visual_tagger(cfg, ai_client, data_dir=self.config_store.data_dir)
            items_by_id = {str(it["id"]): it for it in targets}

            async def _run_all() -> None:
                nonlocal tagged, processed
                for start in range(0, total, 4):
                    if not wait_if_paused():
                        return
                    chunk = targets[start : start + 4]
                    results = await tagger.tag_batch(chunk, taxonomy=tax, lang=cfg.output_language)
                    for res in results:
                        processed += 1
                        orig = items_by_id.get(res.item_id)
                        if orig is None:
                            continue
                        is_ai = res.provider != "fallback"
                        classified_label = (
                            "video_storyboard_vlm"
                            if (is_ai and res.provider == "video_storyboard_vlm")
                            else ("vlm" if is_ai else "fallback")
                        )
                        patch: dict[str, Any] = {
                            "category_id": res.category_id,
                            "subcategory_id": res.subcategory_id,
                            "caption": res.caption or orig.get("caption", ""),
                            "tags": normalize_tags(
                                list(res.tags or orig.get("tags", [])),
                                lang=cfg.output_language,
                                max_tags=5,
                            ),
                            "confidence": res.confidence,
                            "sensitive": bool(res.sensitive) or tax.is_sensitive_pair(res.category_id, res.subcategory_id),
                            "sensitive_reason": res.sensitive_reason,
                            "classified_by": classified_label,
                            "model_used": model_name if is_ai else "",
                        }
                        if orig.get("status") == "pending":
                            patch["status"] = "needs_review"
                        upd = self.db.update_file_item(res.item_id, **patch)
                        extra_row: dict[str, Any] = {"id": res.item_id}
                        if res.suggested_filename:
                            extra_row["suggested_filename"] = res.suggested_filename
                        if res.thumb_relpath:
                            extra_row["thumb_relpath"] = res.thumb_relpath
                        if res.width is not None:
                            extra_row["width"] = res.width
                        if res.height is not None:
                            extra_row["height"] = res.height
                        if res.duration_sec is not None:
                            extra_row["duration_sec"] = res.duration_sec
                        if res.captured_at:
                            extra_row["captured_at"] = res.captured_at
                        if res.metadata_patch:
                            extra_row["metadata_patch"] = res.metadata_patch
                        if len(extra_row) > 1:
                            self.db.batch_update_fast_tags([extra_row])
                            upd = self.db.get_file_item(res.item_id) or upd
                        if upd:
                            tagged += 1
                            self.events.publish(
                                "item_classified",
                                {
                                    "job_id": job_id,
                                    "item_id": upd["id"],
                                    "name": upd["original_name"],
                                    "category_id": upd["category_id"],
                                    "subcategory_id": upd["subcategory_id"],
                                    "cached": False,
                                    "classified_by": upd["classified_by"],
                                },
                            )
                    prog = self.db.update_job(
                        job_id,
                        processed_files=processed,
                        classified_files=tagged,
                        current_file=str(chunk[-1].get("original_name") or ""),
                    )
                    if prog:
                        self.events.publish("job_updated", prog)

            asyncio.run(_run_all())
        except Exception as exc:
            note = f"Visual grid tagging error: {exc}"
        finally:
            ai_client.close()
        return tagged, round(time.perf_counter() - t0, 3), note

    def _run_visual_grid_job(
        self,
        job_id: str,
        ctrl: _JobControl,
        *,
        item_ids: list[str] | None = None,
    ) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return

        def _wait_if_paused() -> bool:
            while not ctrl.pause_event.is_set():
                if ctrl.cancel_event.is_set():
                    return False
                time.sleep(0.25)
            return not ctrl.cancel_event.is_set()

        try:
            cfg = self.config_store.load_settings()
            tax = self.config_store.load_taxonomy()
            pm = dict(job.get("pass_metrics") or {})
            ids = item_ids if item_ids is not None else [str(x) for x in (pm.get("target_item_ids") or [])]
            targets = self.db.list_items_by_ids(ids) if ids else []

            tagged, elapsed, note = self._execute_visual_grid_tagging(
                job_id,
                ctrl,
                targets,
                cfg,
                tax,
                wait_if_paused=_wait_if_paused,
            )
            pm["pass3b_tagged"] = tagged
            pm["pass3b_sec"] = elapsed

            cancelled = ctrl.cancel_event.is_set()
            final_status = "cancelled" if cancelled else "completed"
            final_phase = "cancelled" if cancelled else "completed"
            done_job = self.db.update_job(
                job_id,
                status=final_status,
                phase=final_phase,
                processed_files=len(targets) if not cancelled else int(job.get("processed_files") or 0),
                classified_files=tagged,
                current_file="",
                error_message=note,
                pass_metrics_json=json.dumps(pm, ensure_ascii=False),
                finished_at=utc_now_iso(),
            )
            if done_job:
                self.events.publish("job_phase_updated", done_job)
                self.events.publish("job_updated", done_job)
        except Exception as exc:
            err_job = self.db.update_job(
                job_id,
                status="failed",
                phase="failed",
                error_message=str(exc),
                finished_at=utc_now_iso(),
            )
            if err_job:
                self.events.publish("job_phase_updated", err_job)
                self.events.publish("job_updated", err_job)
        finally:
            with self._lock:
                self._job_controls.pop(job_id, None)

    def _run_full_disk_job(
        self,
        job_id: str,
        ctrl: _JobControl,
        *,
        run_pass3a_tags: bool = True,
        run_pass3b_ai_visual: bool = False,
        run_pass3s_semantic: bool | None = None,
    ) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return

        def _wait_if_paused() -> bool:
            while not ctrl.pause_event.is_set():
                if ctrl.cancel_event.is_set():
                    return False
                time.sleep(0.25)
            return not ctrl.cancel_event.is_set()

        pass_metrics: dict[str, Any] = dict(job.get("pass_metrics") or {})
        pass_metrics["run_pass3a_tags"] = bool(run_pass3a_tags)
        pass_metrics["run_pass3b_ai_visual"] = bool(run_pass3b_ai_visual)

        def _emit_phase(phase: str, **extra: Any) -> dict[str, Any] | None:
            upd = self.db.update_job(
                job_id,
                phase=phase,
                pass_metrics_json=json.dumps(pass_metrics, ensure_ascii=False),
                **extra,
            )
            if upd:
                self.events.publish("job_phase_updated", upd)
                self.events.publish("job_updated", upd)
            return upd

        try:
            cfg = self.config_store.load_settings()
            tax = self.config_store.load_taxonomy()
            active_rules = self.db.list_rules(enabled_only=True)
            src = Path(_norm_real_path(job["source_dir"]))
            recursive = bool(job.get("recursive", True))
            volume_id, mount_letter = self._prepare_volume_for_scan(src, cfg)
            if not volume_id and job.get("volume_id"):
                volume_id = str(job["volume_id"])
            if volume_id:
                self.db.update_job(job_id, volume_id=volume_id)

            # ---- Pass 1: Fast metadata-only traversal + volume_dir_stats ----
            t_p1 = time.perf_counter()
            _emit_phase("pass1_space", status="running", current_file="", error_message="")

            ignore_dirs_lower = {d.lower() for d in cfg.ignore_dir_names} | {
                ".zhengli",
                ".zhengli-disk",
                ".zhengli-quarantine",
            }
            excluded = [Path(_norm_real_path(self.config_store.data_dir))]
            root_norm_key = Path(_norm_path_key(src))

            # Preload existing metadata under src for O(1) incremental skip detection.
            existing_map: dict[str, tuple[int, int]] = {}
            for row in self.db.export_all_items():
                sp = str(row.get("source_path") or "")
                if not sp:
                    continue
                sp_key = _norm_path_key(sp)
                if is_subpath(Path(sp_key), root_norm_key):
                    existing_map[sp_key] = (int(row.get("size_bytes") or 0), int(row.get("mtime_ns") or 0))

            chunk: list[dict[str, Any]] = []
            pass1_files = 0
            pass1_upserted = 0
            skipped_projects: list[dict[str, str]] = []
            stack: list[Path] = [src]
            last_flush_ts = time.monotonic()

            while stack:
                if not _wait_if_paused():
                    break
                current = stack.pop()
                if current != src and any(is_subpath(current, ex) for ex in excluded):
                    continue
                try:
                    raw_entries = list(os.scandir(to_long_path(current)))
                except OSError:
                    continue

                subdirs: list[Path] = []
                for entry in raw_entries:
                    if ctrl.cancel_event.is_set():
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        entry_path = Path(_norm_real_path(current / entry.name))
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name.lower() in ignore_dirs_lower:
                                continue
                            if any(is_subpath(entry_path, ex) for ex in excluded if ex != src):
                                continue
                            subdirs.append(entry_path)
                        elif entry.is_file(follow_symlinks=False):
                            if is_ignored_file(entry.name, cfg.ignore_file_globs):
                                continue
                            st = entry.stat(follow_symlinks=False)
                            sz = int(st.st_size)
                            mtime_ns = int(st.st_mtime_ns)
                            atime_ns = int(getattr(st, "st_atime_ns", 0) or 0)
                            pass1_files += 1
                            key = _norm_path_key(entry_path)
                            prev = existing_map.get(key)
                            if prev is not None and prev[0] == sz and prev[1] == mtime_ns:
                                continue
                            ext = normalize_ext(entry_path.suffix)
                            rel_p = self._compute_rel_path(entry_path, mount_letter) if mount_letter else ""
                            chunk.append(
                                {
                                    "source_path": str(entry_path),
                                    "current_path": str(entry_path),
                                    "original_name": entry.name,
                                    "ext": ext,
                                    "media_kind": classify_media_kind(ext),
                                    "size_bytes": sz,
                                    "mtime_ns": mtime_ns,
                                    "atime_ns": atime_ns,
                                    "planned_action": "tag_only",
                                    "status": "pending",
                                    "classified_by": "pending",
                                    "job_id": job_id,
                                    "volume_id": volume_id,
                                    "rel_path": rel_p,
                                }
                            )
                            if len(chunk) >= 1000:
                                pass1_upserted += self.db.batch_upsert_pass1_items(chunk, chunk_size=1000)
                                chunk.clear()
                                if (time.monotonic() - last_flush_ts) >= 0.4:
                                    last_flush_ts = time.monotonic()
                                    upd = self.db.update_job(
                                        job_id,
                                        total_files=pass1_files,
                                        processed_files=pass1_files,
                                        current_file=entry.name,
                                    )
                                    if upd:
                                        self.events.publish("job_updated", upd)
                    except OSError:
                        continue

                if recursive and not ctrl.cancel_event.is_set():
                    for sub in sorted(subdirs, reverse=True):
                        marker = is_project_directory(sub, cfg.project_markers)
                        if marker is not None:
                            skipped_projects.append({"path": str(sub), "marker": marker})
                            continue
                        stack.append(sub)

            if chunk and not ctrl.cancel_event.is_set():
                pass1_upserted += self.db.batch_upsert_pass1_items(chunk, chunk_size=1000)
                chunk.clear()

            if ctrl.cancel_event.is_set():
                _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                return

            stats_res = self.db.rebuild_dir_stats(volume_id=volume_id, root_path=str(src))
            pass_metrics["pass1_sec"] = round(time.perf_counter() - t_p1, 3)
            pass_metrics["pass1_files"] = pass1_files
            pass_metrics["pass1_new_or_updated"] = pass1_upserted
            pass_metrics["pass1_dirs"] = int(stats_res.get("dirs_indexed") or 0)
            _emit_phase(
                "pass1_done",
                total_files=pass1_files,
                processed_files=pass1_files,
                skipped_projects=len(skipped_projects),
                skipped_project_list=skipped_projects[:300],
                current_file="",
            )

            # ---- Pass 2: Lazy size-collision -> 3-point partial hash -> full SHA-256 ----
            if not _wait_if_paused():
                _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                return
            t_p2 = time.perf_counter()
            _emit_phase("pass2_dedup", current_file="")

            candidates = self.db.query_size_collision_candidates(
                volume_id=volume_id,
                path_prefix=str(src),
                min_size_bytes=1,
            )
            pass2_skipped_unique = max(0, pass1_files - len(candidates))
            to_partial = [
                c
                for c in candidates
                if not str(c.get("partial_hash") or "").startswith("3p:")
                and os.path.isfile(to_long_path(Path(str(c.get("current_path") or c.get("source_path") or ""))))
            ]
            partial_by_id: dict[str, str] = {
                str(c["id"]): str(c.get("partial_hash") or "") for c in candidates
            }
            hashed_partial_count = 0

            def _do_partial(item: dict[str, Any]) -> tuple[str, str]:
                p = Path(str(item.get("current_path") or item.get("source_path")))
                try:
                    digest = compute_3point_partial_hash(p, size_bytes=int(item.get("size_bytes") or 0))
                    return str(item["id"]), digest
                except OSError:
                    return str(item["id"]), ""

            if to_partial:
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    for iid, digest in pool.map(_do_partial, to_partial):
                        if not _wait_if_paused():
                            _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                            return
                        if digest:
                            partial_by_id[iid] = digest
                            hashed_partial_count += 1

            by_size_partial: dict[tuple[int, str], list[dict[str, Any]]] = collections.defaultdict(list)
            for c in candidates:
                ph = partial_by_id.get(str(c["id"]), "")
                if ph:
                    by_size_partial[(int(c.get("size_bytes") or 0), ph)].append(c)

            to_full: list[dict[str, Any]] = []
            sha_by_id: dict[str, str] = {
                str(c["id"]): str(c.get("sha256") or "") for c in candidates
            }
            for grp in by_size_partial.values():
                if len(grp) < 2:
                    continue
                for c in grp:
                    cid = str(c["id"])
                    if not sha_by_id.get(cid) and os.path.isfile(
                        to_long_path(Path(str(c.get("current_path") or c.get("source_path") or "")))
                    ):
                        to_full.append(c)

            hashed_full_count = 0

            def _do_full(item: dict[str, Any]) -> tuple[str, str]:
                p = Path(str(item.get("current_path") or item.get("source_path")))
                try:
                    return str(item["id"]), compute_sha256(p)
                except OSError:
                    return str(item["id"]), ""

            if to_full:
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    for iid, digest in pool.map(_do_full, to_full):
                        if not _wait_if_paused():
                            _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                            return
                        if digest:
                            sha_by_id[iid] = digest
                            hashed_full_count += 1

            hash_updates: list[tuple[str, str, str]] = []
            for c in candidates:
                cid = str(c["id"])
                new_ph = partial_by_id.get(cid, "")
                new_sha = sha_by_id.get(cid, "")
                if new_ph != str(c.get("partial_hash") or "") or new_sha != str(c.get("sha256") or ""):
                    hash_updates.append((cid, new_ph, new_sha))
            if hash_updates:
                self.db.batch_update_hashes(hash_updates)

            scoped_after_p2 = self._query_active_items_under(src, volume_id=volume_id)
            dup_folder_groups = len(find_duplicate_folders(scoped_after_p2))

            pass_metrics["pass2_sec"] = round(time.perf_counter() - t_p2, 3)
            pass_metrics["pass2_hashed_partial"] = hashed_partial_count
            pass_metrics["pass2_hashed_full"] = hashed_full_count
            pass_metrics["pass2_skipped_unique"] = pass2_skipped_unique
            pass_metrics["dup_folder_groups"] = dup_folder_groups
            _emit_phase("pass2_done", current_file="")

            # ---- Pass 3A: Zero-VRAM fast metadata / Rulebook v2 / L0 tagging ----
            if run_pass3a_tags:
                if not _wait_if_paused():
                    _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                    return
                t_p3a = time.perf_counter()
                _emit_phase("pass3_fast_tag", current_file="")

                tag_updates: list[dict[str, Any]] = []
                pass3a_tagged = 0
                preserve_ai = {"manual", "vlm", "vlm_cache", "llm", "ocr_llm"}
                for it in scoped_after_p2:
                    if not _wait_if_paused():
                        _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                        return
                    if str(it.get("classified_by") or "") in preserve_ai:
                        continue
                    fp = Path(str(it.get("current_path") or it.get("source_path") or ""))
                    ext = normalize_ext(str(it.get("ext") or fp.suffix))
                    kind = str(it.get("media_kind") or classify_media_kind(ext))
                    sz = int(it.get("size_bytes") or 0)
                    unit = ScannedUnit(
                        path=fp,
                        original_name=str(it.get("original_name") or fp.name),
                        ext=ext,
                        media_kind=kind,  # type: ignore[arg-type]
                        size_bytes=sz,
                        mtime_ns=int(it.get("mtime_ns") or 0),
                        is_project_dir=bool(it.get("is_project_dir", False)),
                        sidecars=list(it.get("sidecars") or []) if isinstance(it.get("sidecars"), list) else [],
                    )
                    ext_obj = _extracted_from_cached_item(it)
                    ev = (
                        evaluate_rules(
                            active_rules,
                            unit,
                            extracted=ext_obj,
                            doc_snippet=ext_obj.doc_snippet,
                            ocr_text=ext_obj.ocr_text,
                            pre_extract_only=False,
                        )
                        if active_rules
                        else None
                    )
                    l0 = match_builtin_asset_rule(unit, ext_obj, tax) if (ev is None or not ev.category_id) else None
                    if ev is not None and ev.category_id:
                        cat, sub = tax.resolve(ev.category_id, ev.subcategory_id or "misc")
                        base_tags = [cat.id, sub.id, "rule", *ev.tags]
                        conf = 1.0
                        sensitive = bool(ev.sensitive) or tax.is_sensitive_pair(cat.id, sub.id)
                        sensitive_reason = "Matched sensitive rule/category" if sensitive else ""
                        reasoning = ev.reasoning or "Pass 3A Rulebook v2 match"
                        fast_by = "rule"
                    elif l0 is not None:
                        cat, sub = tax.resolve(l0["category_id"], l0["subcategory_id"])
                        base_tags = list(l0.get("tags") or [])
                        conf = float(l0.get("confidence", 0.95))
                        sensitive = tax.is_sensitive_pair(cat.id, sub.id)
                        sensitive_reason = "Sensitive category" if sensitive else ""
                        reasoning = str(l0.get("reasoning") or "Pass 3A L0 router")
                        fast_by = "asset_rule"
                    else:
                        fb = fallback_classify(unit, ext_obj, reason="Pass 3A fast metadata tag", taxonomy=tax)
                        cat, sub = tax.resolve(fb.category_id, fb.subcategory_id)
                        base_tags = list(fb.tags)
                        conf = float(fb.confidence)
                        sensitive = bool(fb.sensitive) or tax.is_sensitive_pair(cat.id, sub.id)
                        sensitive_reason = fb.sensitive_reason
                        reasoning = fb.reasoning
                        fast_by = "fast_tag"

                    extra_tags: list[str] = [kind]
                    if ext:
                        extra_tags.append(ext.lstrip("."))
                    size_tag = _size_tier_tag(sz, cfg.output_language)
                    if size_tag:
                        extra_tags.append(size_tag)
                    extra_tags.extend(_extract_folder_semantic_tags(fp, src))
                    prioritized_rule_tags = list(ev.tags) if (ev is not None and ev.tags) else []

                    merged_tags = normalize_tags(
                        [*prioritized_rule_tags, *base_tags, *extra_tags],
                        lang=cfg.output_language,
                        max_tags=5,
                    )

                    tag_updates.append(
                        {
                            "id": str(it["id"]),
                            "category_id": cat.id,
                            "subcategory_id": sub.id,
                            "tags": merged_tags,
                            "confidence": conf,
                            "reasoning": reasoning,
                            "sensitive": sensitive,
                            "sensitive_reason": sensitive_reason,
                            "classified_by": fast_by,
                        }
                    )
                    if len(tag_updates) >= 500:
                        pass3a_tagged += self.db.batch_update_fast_tags(tag_updates)
                        tag_updates.clear()
                        upd = self.db.update_job(
                            job_id,
                            classified_files=pass3a_tagged,
                            current_file=unit.original_name,
                        )
                        if upd:
                            self.events.publish("job_updated", upd)

                if tag_updates:
                    pass3a_tagged += self.db.batch_update_fast_tags(tag_updates)
                    tag_updates.clear()

                pass_metrics["pass3a_sec"] = round(time.perf_counter() - t_p3a, 3)
                pass_metrics["pass3a_tagged"] = pass3a_tagged

            # ---- Pass 3S (v0.9): Incremental ONNX semantic indexing & zero-shot tagging ----
            eff_pass3s = bool(cfg.semantic_pass3s_enabled) if run_pass3s_semantic is None else bool(run_pass3s_semantic)
            pass_metrics["run_pass3s_semantic"] = eff_pass3s
            if eff_pass3s:
                if not _wait_if_paused():
                    _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                    return
                _emit_phase("pass3s_semantic", current_file="")
                refreshed_after_p3a = self._query_active_items_under(src, volume_id=volume_id)

                def _p3s_progress(done: int, total: int, cur_name: str) -> None:
                    upd = self.db.update_job(
                        job_id,
                        total_files=max(pass1_files, total),
                        processed_files=min(max(pass1_files, total), done),
                        current_file=cur_name,
                    )
                    if upd:
                        self.events.publish("job_updated", upd)

                s_metrics = self._execute_pass3s_semantic_indexing(
                    job_id,
                    refreshed_after_p3a,
                    cfg,
                    tax,
                    wait_if_paused=_wait_if_paused,
                    rebuild=False,
                    on_progress=_p3s_progress,
                )
                pass_metrics.update(s_metrics)

            # ---- Pass 3B (optional): 2x2 Grid VLM visual tagging ----
            note = ""
            if run_pass3b_ai_visual:
                if not _wait_if_paused():
                    _emit_phase("cancelled", status="cancelled", current_file="", finished_at=utc_now_iso())
                    return
                _emit_phase("pass3b_visual", current_file="")
                visual_targets = [
                    it
                    for it in scoped_after_p2
                    if str(it.get("media_kind") or "").lower() in _VISUAL_MEDIA_KINDS
                    and str(it.get("classified_by") or "") not in ("manual", "vlm")
                ]
                v_tagged, v_sec, v_note = self._execute_visual_grid_tagging(
                    job_id,
                    ctrl,
                    visual_targets,
                    cfg,
                    tax,
                    wait_if_paused=_wait_if_paused,
                )
                pass_metrics["pass3b_sec"] = v_sec
                pass_metrics["pass3b_tagged"] = v_tagged
                if v_note:
                    note = v_note

            cancelled = ctrl.cancel_event.is_set()
            final_status = "cancelled" if cancelled else "completed"
            final_phase = "cancelled" if cancelled else "completed"
            _emit_phase(
                final_phase,
                status=final_status,
                total_files=pass1_files,
                processed_files=pass1_files,
                classified_files=int(pass_metrics.get("pass3a_tagged") or 0) + int(pass_metrics.get("pass3b_tagged") or 0),
                current_file="",
                error_message=note,
                finished_at=utc_now_iso(),
            )
            if not cancelled and volume_id:
                self._export_checkpoint_safe(volume_id, cfg, fallback_dir=src)
        except Exception as exc:
            err_job = self.db.update_job(
                job_id,
                status="failed",
                phase="failed",
                error_message=str(exc),
                pass_metrics_json=json.dumps(pass_metrics, ensure_ascii=False),
                finished_at=utc_now_iso(),
            )
            if err_job:
                self.events.publish("job_phase_updated", err_job)
                self.events.publish("job_updated", err_job)
        finally:
            with self._lock:
                self._job_controls.pop(job_id, None)

    def cancel_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            ctrl = self._job_controls.get(job_id)
        if ctrl:
            ctrl.cancel_event.set()
            ctrl.pause_event.set()
        job = self.db.update_job(job_id, status="cancelled", finished_at=utc_now_iso())
        if job:
            self.events.publish("job_updated", job)
        return job

    def _run_job(self, job_id: str, ctrl: _JobControl) -> None:
        job = self.db.get_job(job_id)
        if not job:
            return
        try:
            cfg = self.config_store.load_settings()
            tax = self.config_store.load_taxonomy()
            rules = self.db.list_rules(enabled_only=True)
            src = Path(job["source_dir"])
            dest = Path(job["dest_root"])
            use_ai = bool(job["use_ai"])
            volume_id, mount_letter = self._prepare_volume_for_scan(src, cfg)
            if not volume_id and job.get("volume_id"):
                volume_id = str(job["volume_id"])

            job_updates: dict[str, Any] = {
                "status": "running",
                "started_at": job.get("started_at") or utc_now_iso(),
                "error_message": "",
            }
            if volume_id:
                job_updates["volume_id"] = volume_id
            job = self.db.update_job(job_id, **job_updates)
            self.events.publish("job_updated", job)

            excludes = [self.config_store.data_dir]
            if not job["in_place"]:
                excludes.append(dest)
            scan_res = scan_directory(
                src,
                cfg,
                recursive=bool(job["recursive"]),
                exclude_roots=excludes,
            )

            ai_client: LocalAIClient | None = None
            ai_reachable = False
            if use_ai:
                try:
                    ai_client = LocalAIClient(cfg)
                    health = ai_client.health_check(timeout_sec=3.0)
                    ai_reachable = bool(health.get("reachable"))
                except Exception:
                    ai_reachable = False

            job = self.db.update_job(
                job_id,
                total_files=len(scan_res.units),
                processed_files=0,
                classified_files=0,
                cached_files=0,
                skipped_projects=len(scan_res.skipped_projects),
                skipped_project_list=scan_res.skipped_projects[:300],
                failed_files=len(scan_res.errors),
            )
            self.events.publish("job_updated", job)

            processed = 0
            classified = 0
            cached = 0
            failed = len(scan_res.errors)
            l0_routed = 0
            near_dup_reused = 0
            batched_text = 0
            escalated_count = 0
            stage_counts = _new_stage_counts()
            total_units = len(scan_res.units)
            started_mono = time.monotonic()
            last_job_flush_mono = started_mono
            unsynced_updates = 0
            current_file_name = ""
            phash_index = self._load_phash_index() if (use_ai and cfg.reuse_near_dup_classification) else []
            ordered_units = sorted(scan_res.units, key=_unit_schedule_key)
            has_extract_rules = any(rule_needs_extraction(r) for r in rules if r.get("enabled", True))
            partial_seen: dict[tuple[int, str], list[str]] = {}
            partial_lock = threading.Lock()
            backfilled_sha: dict[str, str] = {}

            def _build_metrics(done_count: int) -> dict[str, Any]:
                elapsed = max(0.05, time.monotonic() - started_mono)
                rate = round((done_count / elapsed) * 60.0, 1) if done_count > 0 else 0.0
                remaining = max(0, total_units - done_count)
                eta = round((remaining / (done_count / elapsed)), 1) if (done_count > 0 and remaining > 0) else 0.0
                return {
                    "elapsed_sec": round(elapsed, 1),
                    "rate_per_min": rate,
                    "eta_sec": eta,
                    "l0_routed": l0_routed,
                    "near_dup_reused": near_dup_reused,
                    "batched_text": batched_text,
                    "escalated": escalated_count,
                    "stage_counts": dict(stage_counts),
                }

            def _flush_job_progress(metrics: dict[str, Any], *, force: bool = False) -> None:
                nonlocal last_job_flush_mono, unsynced_updates
                now_mono = time.monotonic()
                if not force and unsynced_updates < 5 and (now_mono - last_job_flush_mono) < 0.5:
                    return
                last_job_flush_mono = now_mono
                unsynced_updates = 0
                updated = self.db.update_job(
                    job_id,
                    processed_files=processed,
                    classified_files=classified,
                    cached_files=cached,
                    failed_files=failed,
                    current_file=current_file_name,
                    metrics=metrics,
                )
                if updated:
                    self.events.publish("job_updated", {**updated, "metrics": metrics})

            def _record_done(item: dict[str, Any], was_cached: bool, source_tag: str = "") -> None:
                nonlocal processed, classified, cached, l0_routed, near_dup_reused, batched_text, escalated_count, unsynced_updates
                processed += 1
                unsynced_updates += 1
                if was_cached:
                    cached += 1
                else:
                    classified += 1
                if source_tag == "disk_memory":
                    stage_counts["disk_memory"] += 1
                elif source_tag in ("l0", "rule_l0"):
                    l0_routed += 1
                    stage_counts["rule_l0"] += 1
                elif source_tag in ("rule", "rule_v2"):
                    stage_counts["rule_v2"] += 1
                elif source_tag == "ocr_routed":
                    batched_text += 1
                    stage_counts["ocr_routed"] += 1
                elif source_tag == "phash_cache":
                    near_dup_reused += 1
                    stage_counts["phash_cache"] += 1
                elif source_tag == "sha_cache":
                    stage_counts["sha_cache"] += 1
                elif source_tag in ("text_batch", "llm"):
                    batched_text += 1
                    stage_counts["text_batch"] += 1
                elif source_tag == "escalated":
                    escalated_count += 1
                    stage_counts["escalated"] += 1
                    stage_counts["vlm"] += 1
                elif source_tag == "vlm":
                    stage_counts["vlm"] += 1
                elif source_tag == "fallback":
                    stage_counts["fallback"] += 1
                if item.get("classified_by") == "vlm" and item.get("phash") and cfg.reuse_near_dup_classification:
                    ph_int = _parse_hex_hash(item["phash"])
                    if ph_int is not None:
                        dh_int = _parse_hex_hash(str(item.get("dhash") or ""))
                        phash_index.append((ph_int, dh_int, item))
                metrics = _build_metrics(processed)
                with self._lock:
                    self._job_metrics[job_id] = metrics
                self.events.publish(
                    "item_classified",
                    {
                        "job_id": job_id,
                        "item_id": item["id"],
                        "name": item["original_name"],
                        "category_id": item["category_id"],
                        "subcategory_id": item["subcategory_id"],
                        "cached": was_cached,
                        "classified_by": item["classified_by"],
                    },
                )
                _flush_job_progress(metrics, force=(processed == total_units))

            def _record_error(unit: ScannedUnit, err_text: str) -> None:
                nonlocal processed, failed, unsynced_updates
                processed += 1
                failed += 1
                unsynced_updates += 1
                err_record: dict[str, Any] = {
                    "source_path": str(unit.path),
                    "current_path": str(unit.path),
                    "original_name": unit.original_name,
                    "ext": unit.ext,
                    "media_kind": unit.media_kind,
                    "size_bytes": unit.size_bytes,
                    "mtime_ns": unit.mtime_ns,
                    "status": "error",
                    "error_message": err_text,
                    "job_id": job_id,
                }
                if volume_id:
                    err_record["volume_id"] = volume_id
                err_rel = self._compute_rel_path(unit.path, mount_letter) if mount_letter else ""
                if err_rel:
                    err_record["rel_path"] = err_rel
                self.db.upsert_file_item(err_record)
                metrics = _build_metrics(processed)
                with self._lock:
                    self._job_metrics[job_id] = metrics
                _flush_job_progress(metrics, force=True)

            def _wait_if_paused() -> bool:
                while not ctrl.pause_event.is_set():
                    if ctrl.cancel_event.is_set():
                        return False
                    time.sleep(0.25)
                return not ctrl.cancel_event.is_set()

            def _hydrate_backfilled_sha(prep: _PreparedUnit) -> None:
                if prep.sha256:
                    return
                src_s = str(prep.unit.path)
                with partial_lock:
                    bf = backfilled_sha.get(src_s)
                if bf:
                    prep.sha256 = bf

            def _classify_single_prep(prep: _PreparedUnit, *, force_vlm: bool = False) -> None:
                nonlocal current_file_name
                unit = prep.unit
                extracted = prep.extracted or ExtractedContent()
                current_file_name = unit.original_name
                _hydrate_backfilled_sha(prep)
                # Re-check SHA-256 & near-dup cache right before calling LLM (covers duplicates prefetched concurrently)
                if prep.sha256 and prep.dup_cached is None:
                    fresh_dup = self.db.get_file_item_by_sha256(prep.sha256)
                    if fresh_dup is not None and fresh_dup["source_path"] != str(unit.path):
                        prep.dup_cached = fresh_dup
                recheck = self._try_resolve_non_ai(
                    prep,
                    dest,
                    action_mode=job["action_mode"],
                    job_id=job_id,
                    cfg=cfg,
                    tax=tax,
                    use_ai=use_ai,
                    phash_index=phash_index,
                )
                if recheck is not None:
                    _record_done(recheck[0], recheck[1], recheck[2])
                    return

                model_used = ""
                classified_by = "fallback"
                error_msg = ""
                tag = "fallback"
                if use_ai and ai_reachable and ai_client is not None:
                    sem = self._get_ai_semaphore(cfg.ai_concurrency)
                    with sem:
                        try:
                            routed_ok = False
                            if prep.ocr_routed and not force_vlm:
                                ocr_ext = _make_ocr_text_extracted(extracted)
                                ocr_out, ocr_model, _ = ai_client.classify(unit, ocr_ext, tax)
                                needs_vlm = (
                                    bool(extracted.vlm_images_b64)
                                    and cfg.auto_escalate_low_conf
                                    and (
                                        ocr_out.confidence < 0.70
                                        or (ocr_out.sensitive and ocr_out.confidence < 0.85)
                                    )
                                )
                                if not needs_vlm:
                                    output = ocr_out
                                    model_used = ocr_model
                                    classified_by = "ocr_llm"
                                    tag = "ocr_routed"
                                    routed_ok = True
                            if not routed_ok:
                                output, model_used, classified_by, was_esc = self._classify_with_escalation(
                                    unit, extracted, cfg, tax, ai_client
                                )
                                if was_esc:
                                    tag = "escalated"
                                elif classified_by == "vlm":
                                    tag = "vlm"
                                else:
                                    tag = "llm"
                        except Exception as exc:
                            error_msg = str(exc)
                            output = fallback_classify(unit, extracted, reason=f"AI fallback: {exc}", taxonomy=tax)
                            classified_by = "fallback"
                            tag = "fallback"
                        finally:
                            if cfg.ai_throttle_ms > 0:
                                time.sleep(cfg.ai_throttle_ms / 1000.0)
                else:
                    reason = "AI disabled (--no-ai)" if not use_ai else "Local AI server unreachable"
                    output = fallback_classify(unit, extracted, reason=reason, taxonomy=tax)
                    tag = "fallback"

                item = self._persist_classification(
                    prep,
                    dest,
                    action_mode=job["action_mode"],
                    job_id=job_id,
                    cfg=cfg,
                    tax=tax,
                    output=output,
                    model_used=model_used,
                    classified_by=classified_by,
                    error_msg=error_msg,
                )
                _record_done(item, False, tag)

            pending_text: list[_PreparedUnit] = []

            def _flush_text_batch() -> None:
                nonlocal pending_text, current_file_name
                if not pending_text:
                    return
                batch = pending_text
                pending_text = []
                if len(batch) == 1 or not (use_ai and ai_reachable and ai_client is not None):
                    for p_unit in batch:
                        if not _wait_if_paused():
                            return
                        _classify_single_prep(p_unit)
                    return

                current_file_name = f"{batch[0].unit.original_name} (+{len(batch) - 1} batch)"
                entries = [
                    (
                        str(i),
                        p_unit.unit,
                        _make_ocr_text_extracted(p_unit.extracted)
                        if (p_unit.ocr_routed and p_unit.extracted is not None)
                        else (p_unit.extracted or ExtractedContent()),
                    )
                    for i, p_unit in enumerate(batch)
                ]
                batch_map: dict[str, ClassificationOutput] = {}
                batch_model = ""
                sem = self._get_ai_semaphore(cfg.ai_concurrency)
                with sem:
                    try:
                        batch_map, batch_model = ai_client.classify_text_batch(entries, tax)
                    except Exception:
                        batch_map = {}
                    finally:
                        if cfg.ai_throttle_ms > 0:
                            time.sleep(cfg.ai_throttle_ms / 1000.0)

                for i, p_unit in enumerate(batch):
                    if not _wait_if_paused():
                        return
                    out = batch_map.get(str(i))
                    if out is not None:
                        ext_cur = p_unit.extracted or ExtractedContent()
                        needs_vlm = (
                            p_unit.ocr_routed
                            and bool(ext_cur.vlm_images_b64)
                            and cfg.auto_escalate_low_conf
                            and (out.confidence < 0.70 or (out.sensitive and out.confidence < 0.85))
                        )
                        if needs_vlm:
                            _classify_single_prep(p_unit, force_vlm=True)
                            continue
                        _hydrate_backfilled_sha(p_unit)
                        item = self._persist_classification(
                            p_unit,
                            dest,
                            action_mode=job["action_mode"],
                            job_id=job_id,
                            cfg=cfg,
                            tax=tax,
                            output=out,
                            model_used=batch_model,
                            classified_by="ocr_llm" if p_unit.ocr_routed else "llm",
                        )
                        _record_done(item, False, "ocr_routed" if p_unit.ocr_routed else "text_batch")
                    else:
                        _classify_single_prep(p_unit)

            def _safe_prepare(unit: ScannedUnit) -> _PreparedUnit:
                try:
                    return self._prepare_unit(
                        unit,
                        dest,
                        action_mode=job["action_mode"],
                        job_id=job_id,
                        cfg=cfg,
                        tax=tax,
                        active_rules=rules,
                        use_ai=use_ai,
                        has_extract_rules=has_extract_rules,
                        partial_seen=partial_seen,
                        partial_lock=partial_lock,
                        backfilled_sha=backfilled_sha,
                        volume_id=volume_id,
                        mount_letter=mount_letter,
                    )
                except Exception as exc:
                    return _PreparedUnit(unit=unit, error=str(exc))

            # Producer-consumer bounded prefetch overlaps disk/EXIF/pHash/ffmpeg/WinRT-OCR extraction with Strata inference.
            prefetch_workers = max(1, min(12, int(cfg.prefetch_workers)))
            max_in_flight = max(2, prefetch_workers * 2)
            unit_iter = iter(ordered_units)
            inflight: collections.deque[concurrent.futures.Future[_PreparedUnit]] = collections.deque()

            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=prefetch_workers) as prep_pool:
                    for _ in range(max_in_flight):
                        nxt = next(unit_iter, None)
                        if nxt is None:
                            break
                        inflight.append(prep_pool.submit(_safe_prepare, nxt))

                    while inflight:
                        if not _wait_if_paused():
                            break
                        fut = inflight.popleft()
                        nxt = next(unit_iter, None)
                        if nxt is not None and not ctrl.cancel_event.is_set():
                            inflight.append(prep_pool.submit(_safe_prepare, nxt))
                        prep = fut.result()
                        if prep.error:
                            _record_error(prep.unit, prep.error)
                            continue

                        _hydrate_backfilled_sha(prep)
                        if (
                            prep.sha256
                            and prep.dup_cached is None
                            and prep.memory_cached is None
                            and prep.rule_eval is None
                            and prep.l0_match is None
                            and prep.existing_cached is None
                        ):
                            fresh_dup = self.db.get_file_item_by_sha256(prep.sha256)
                            if fresh_dup is not None and fresh_dup["source_path"] != str(prep.unit.path):
                                prep.dup_cached = fresh_dup

                        fast = self._try_resolve_non_ai(
                            prep,
                            dest,
                            action_mode=job["action_mode"],
                            job_id=job_id,
                            cfg=cfg,
                            tax=tax,
                            use_ai=use_ai,
                            phash_index=phash_index,
                        )
                        if fast is not None:
                            current_file_name = prep.unit.original_name
                            _record_done(fast[0], fast[1], fast[2])
                            continue

                        extracted = prep.extracted or ExtractedContent()
                        ocr_fast = use_ai and ai_reachable and _can_ocr_fast_route(prep.unit, extracted, cfg)
                        if ocr_fast:
                            prep.ocr_routed = True

                        if (
                            use_ai
                            and ai_reachable
                            and cfg.text_batch_size > 1
                            and (not extracted.vlm_images_b64 or ocr_fast)
                        ):
                            pending_text.append(prep)
                            if len(pending_text) >= cfg.text_batch_size:
                                _flush_text_batch()
                        else:
                            if pending_text:
                                _flush_text_batch()
                            _classify_single_prep(prep)

                if not ctrl.cancel_event.is_set() and pending_text:
                    _flush_text_batch()
            finally:
                if ai_client is not None:
                    ai_client.close()

            final_status = "cancelled" if ctrl.cancel_event.is_set() else "completed"
            note = ""
            if use_ai and not ai_reachable and final_status == "completed":
                note = "Local AI server unreachable — used heuristic fallback (start Strata and click Reclassify to upgrade)."
            final_metrics = _build_metrics(processed)
            with self._lock:
                self._job_metrics[job_id] = final_metrics
            done_job = self.db.update_job(
                job_id,
                status=final_status,
                processed_files=processed,
                classified_files=classified,
                cached_files=cached,
                failed_files=failed,
                current_file="",
                error_message=note,
                metrics=final_metrics,
                finished_at=utc_now_iso(),
            )
            if done_job:
                self.events.publish("job_updated", {**done_job, "metrics": final_metrics})
            if final_status == "completed" and volume_id:
                self._export_checkpoint_safe(volume_id, cfg, fallback_dir=src)
        except Exception as exc:
            err_job = self.db.update_job(
                job_id,
                status="failed",
                error_message=str(exc),
                finished_at=utc_now_iso(),
            )
            if err_job:
                self.events.publish("job_updated", err_job)
        finally:
            with self._lock:
                self._job_controls.pop(job_id, None)

    def recompute_item_destination(
        self,
        item: dict[str, Any],
        *,
        dest_root: Path | None = None,
    ) -> str:
        """Re-render destination_path for an item after category/rename/language edits."""
        cfg = self.config_store.load_settings()
        tax = self.config_store.load_taxonomy()
        root = dest_root
        if root is None:
            if item.get("job_id"):
                job = self.db.get_job(item["job_id"])
                if job and job.get("dest_root"):
                    root = Path(job["dest_root"])
        if root is None:
            src_parent = Path(item["source_path"]).parent
            root = Path(cfg.destination_root) if cfg.destination_root else src_parent / "_Organized"

        meta = item.get("metadata") or {}
        is_manual = item.get("classified_by") == "manual"
        dst = render_destination_path(
            root,
            tax,
            item.get("category_id"),
            item.get("subcategory_id"),
            item["original_name"],
            item.get("ext", ""),
            lang=cfg.output_language,
            captured_at=item.get("captured_at"),
            mtime_ns=item.get("mtime_ns"),
            suggested_filename=item.get("suggested_filename"),
            force_rename=item.get("rename_enabled"),
            metadata=meta,
            is_project_dir=bool(item.get("is_project_dir")),
            captures=meta.get("rule_captures") if isinstance(meta.get("rule_captures"), dict) else None,
            tags=item.get("tags") or None,
            source_path=item.get("source_path"),
            size_bytes=item.get("size_bytes"),
            duration_sec=item.get("duration_sec"),
            media_kind=item.get("media_kind"),
            template_override=None if is_manual else (meta.get("rule_dest_template") or None),
            rename_template_override=None if is_manual else (meta.get("rule_rename_template") or None),
        )
        return str(dst)

    def approve_proposal(
        self,
        proposal_id: str,
        *,
        label_zh: str | None = None,
        label_en: str | None = None,
        merge_into_sub_id: str | None = None,
    ) -> dict[str, Any]:
        """Approve an AI-proposed subcategory (creating it in taxonomy) or merge into an existing one."""
        proposals = self.db.list_proposed_subcategories(status=None)
        prop = next((p for p in proposals if p["id"] == proposal_id), None)
        if not prop:
            raise FileNotFoundError(f"Proposal not found: {proposal_id}")

        tax = self.config_store.load_taxonomy()
        cat = tax.get_category(prop["category_id"])
        if not cat:
            raise ValueError(f"Unknown category_id: {prop['category_id']}")

        if merge_into_sub_id:
            target_sub = cat.get_subcategory(merge_into_sub_id)
            if not target_sub:
                raise ValueError(f"Unknown target subcategory: {merge_into_sub_id}")
            target_sub_id = target_sub.id
            updated_prop = self.db.update_proposed_subcategory(
                proposal_id, "merged", merged_into=target_sub_id
            )
        else:
            zh = (label_zh or prop["label_zh"]).strip()
            en = (label_en or prop["label_en"]).strip()
            slug = prop["slug"] or slugify_id(en or zh)
            if cat.get_subcategory(slug) is None:
                cat.subcategories.append(
                    SubcategoryDef(id=slug, label_zh=zh, label_en=en, description=f"Approved AI category: {zh}")
                )
                self.config_store.save_taxonomy(tax)
            target_sub_id = slug
            updated_prop = self.db.update_proposed_subcategory(
                proposal_id, "approved", merged_into=target_sub_id
            )

        # Update pending/review items carrying this proposal
        matching, _ = self.db.query_file_items(
            statuses=["needs_review", "approved"],
            category_id=cat.id,
            has_proposal=True,
            limit=5000,
        )
        reassigned = 0
        bulk_patches: list[tuple[str, dict[str, Any]]] = []
        for item in matching:
            if slugify_id(item.get("proposed_subcategory", "")) == prop["slug"] or item.get("proposed_subcategory") in (prop["label_zh"], prop["label_en"]):
                item["subcategory_id"] = target_sub_id
                new_dst = self.recompute_item_destination(item)
                bulk_patches.append(
                    (
                        item["id"],
                        {
                            "subcategory_id": target_sub_id,
                            "proposed_subcategory": "",
                            "destination_path": new_dst,
                        },
                    )
                )
                reassigned += 1
        if bulk_patches:
            self.db.update_file_items_bulk(bulk_patches)

        return {"proposal": updated_prop, "reassigned_items": reassigned}

    def reclassify_items(
        self,
        item_ids: list[str],
        *,
        use_ai: bool = True,
        skip_rules: bool = False,
    ) -> dict[str, Any]:
        """Re-run extraction and local VLM classification on selected existing items without a full scan."""
        cfg = self.config_store.load_settings()
        tax = self.config_store.load_taxonomy()
        rules = [] if skip_rules else self.db.list_rules(enabled_only=True)
        items = self.db.list_items_by_ids(item_ids)
        if not items:
            return {"total": 0, "updated": 0, "failed": 0, "ai_reachable": False, "items": []}

        ai_client: LocalAIClient | None = None
        ai_reachable = False
        if use_ai:
            try:
                ai_client = LocalAIClient(cfg)
                ai_reachable = bool(ai_client.health_check(timeout_sec=3.0).get("reachable"))
            except Exception:
                ai_reachable = False

        updated_items: list[dict[str, Any]] = []
        failed = 0
        for item in items:
            cur_path = Path(item["current_path"])
            if not os.path.exists(to_long_path(cur_path)):
                failed += 1
                self.db.update_file_item(item["id"], status="error", error_message="File missing on disk")
                continue

            try:
                st = os.stat(to_long_path(cur_path))
                ext = normalize_ext(cur_path.suffix)
                unit = ScannedUnit(
                    path=cur_path,
                    original_name=item["original_name"],
                    ext=ext,
                    media_kind=item.get("media_kind") or classify_media_kind(ext),
                    size_bytes=st.st_size if not item.get("is_project_dir") else item["size_bytes"],
                    mtime_ns=st.st_mtime_ns,
                    is_project_dir=bool(item.get("is_project_dir")),
                    sidecars=list(item.get("sidecars", [])),
                )
                cache_key = item.get("sha256") or f"{cur_path}|{unit.size_bytes}|{unit.mtime_ns}"
                extracted = extract_unit(
                    unit,
                    cfg,
                    self.config_store.thumbs_dir,
                    cache_key=cache_key,
                    skip_vlm_encode=(not use_ai),
                )

                rule_eval = (
                    evaluate_rules(
                        rules,
                        unit,
                        extracted=extracted,
                        doc_snippet=extracted.doc_snippet,
                        ocr_text=extracted.ocr_text,
                        pre_extract_only=False,
                    )
                    if rules
                    else None
                )
                if _is_routing_rule_eval(rule_eval):
                    assert rule_eval is not None
                    cat, sub = tax.resolve(rule_eval.category_id or "other", rule_eval.subcategory_id or "misc")
                    sensitive = bool(rule_eval.sensitive) or tax.is_sensitive_pair(cat.id, sub.id)
                    meta = {**(item.get("metadata") or {}), **(extracted.metadata or {})}
                    if rule_eval.conflict_policy and rule_eval.conflict_policy != "rename_new":
                        meta["conflict_policy"] = rule_eval.conflict_policy
                    if rule_eval.dest_template:
                        meta["rule_dest_template"] = rule_eval.dest_template
                    if rule_eval.rename_template:
                        meta["rule_rename_template"] = rule_eval.rename_template
                    if rule_eval.captures:
                        meta["rule_captures"] = dict(rule_eval.captures)
                    patch: dict[str, Any] = {
                        "category_id": cat.id,
                        "subcategory_id": sub.id,
                        "proposed_subcategory": "",
                        "confidence": 1.0,
                        "sensitive": sensitive,
                        "sensitive_reason": "Matched sensitive rule/category" if sensitive else "",
                        "reasoning": rule_eval.reasoning,
                        "classified_by": "rule",
                        "model_used": "",
                        "metadata": meta,
                        "tags": normalize_tags(
                            _enrich_asset_tags([*rule_eval.tags, cat.id, sub.id, "rule"], extracted, cfg.output_language),
                            lang=cfg.output_language,
                            max_tags=5,
                        ),
                        "ocr_text": extracted.ocr_text or item.get("ocr_text", ""),
                        "thumb_relpath": extracted.thumb_relpath or item.get("thumb_relpath", ""),
                        "doc_snippet": extracted.doc_snippet or item.get("doc_snippet", ""),
                        "error_message": "",
                    }
                    if rule_eval.rename_enabled is not None:
                        patch["rename_enabled"] = rule_eval.rename_enabled
                    if rule_eval.action_mode:
                        patch["planned_action"] = rule_eval.action_mode
                        if rule_eval.action_mode == "skip":
                            patch["status"] = "skipped"
                elif use_ai and ai_reachable and ai_client is not None:
                    sem = self._get_ai_semaphore(cfg.ai_concurrency)
                    with sem:
                        try:
                            out, model_used, classified_by, _esc = self._classify_with_escalation(
                                unit, extracted, cfg, tax, ai_client
                            )
                            err_msg = ""
                        except Exception as exc:
                            out = fallback_classify(unit, extracted, reason=f"AI fallback: {exc}", taxonomy=tax)
                            model_used = ""
                            classified_by = "fallback"
                            err_msg = str(exc)
                        finally:
                            if cfg.ai_throttle_ms > 0:
                                time.sleep(cfg.ai_throttle_ms / 1000.0)
                    proposed = (out.proposed_subcategory or "").strip()
                    if proposed:
                        slug = slugify_id(proposed)
                        cat_def = tax.get_category(out.category_id)
                        if cat_def and cat_def.get_subcategory(slug) is None:
                            self.db.record_proposed_subcategory(
                                out.category_id, slug, label_zh=proposed, label_en=proposed
                            )
                        else:
                            proposed = ""
                    sensitive = bool(out.sensitive) or tax.is_sensitive_pair(out.category_id, out.subcategory_id)
                    patch = {
                        "category_id": out.category_id,
                        "subcategory_id": out.subcategory_id,
                        "proposed_subcategory": proposed,
                        "confidence": out.confidence,
                        "caption": out.caption,
                        "ocr_text": (out.ocr_text or "").strip() or extracted.ocr_text or item.get("ocr_text", ""),
                        "doc_snippet": extracted.doc_snippet or item.get("doc_snippet", ""),
                        "metadata": extracted.metadata or item.get("metadata", {}),
                        "tags": normalize_tags(
                            _enrich_asset_tags(out.tags, extracted, cfg.output_language),
                            lang=cfg.output_language,
                            max_tags=5,
                        ),
                        "suggested_filename": out.suggested_filename,
                        "sensitive": sensitive,
                        "sensitive_reason": out.sensitive_reason,
                        "reasoning": out.reasoning,
                        "classified_by": classified_by,
                        "model_used": model_used,
                        "thumb_relpath": extracted.thumb_relpath or item.get("thumb_relpath", ""),
                        "phash": extracted.phash or item.get("phash", ""),
                        "dhash": extracted.dhash or item.get("dhash", ""),
                        "error_message": err_msg,
                    }
                else:
                    reason = "AI disabled" if not use_ai else "Local AI server unreachable"
                    out = fallback_classify(unit, extracted, reason=reason, taxonomy=tax)
                    patch = {
                        "category_id": out.category_id,
                        "subcategory_id": out.subcategory_id,
                        "confidence": out.confidence,
                        "caption": out.caption,
                        "ocr_text": extracted.ocr_text or item.get("ocr_text", ""),
                        "tags": normalize_tags(out.tags, lang=cfg.output_language, max_tags=5),
                        "sensitive": bool(out.sensitive) or tax.is_sensitive_pair(out.category_id, out.subcategory_id),
                        "reasoning": out.reasoning,
                        "classified_by": "fallback",
                        "model_used": "",
                        "thumb_relpath": extracted.thumb_relpath or item.get("thumb_relpath", ""),
                        "error_message": "" if not use_ai else "Local AI server unreachable",
                    }

                if item["status"] in ("error", "pending"):
                    patch["status"] = "needs_review"
                merged = {**item, **patch}
                if item["status"] not in ("executed", "quarantined", "trashed"):
                    patch["destination_path"] = self.recompute_item_destination(merged)
                upd = self.db.update_file_item(item["id"], **patch)
                if upd:
                    updated_items.append(upd)
                    self.events.publish(
                        "item_classified",
                        {
                            "item_id": upd["id"],
                            "name": upd["original_name"],
                            "category_id": upd["category_id"],
                            "subcategory_id": upd["subcategory_id"],
                            "cached": False,
                        },
                    )
            except Exception as exc:
                failed += 1
                self.db.update_file_item(item["id"], error_message=str(exc))

        if ai_client is not None:
            ai_client.close()
        if updated_items:
            touched_volumes: dict[str, Path] = {}
            for upd in updated_items:
                vid = str(upd.get("volume_id") or "")
                cur_p = Path(str(upd.get("current_path") or upd.get("source_path") or ""))
                if not vid and cur_p.exists():
                    vinfo = self._identify_volume(cur_p)
                    if isinstance(vinfo, dict) and vinfo.get("volume_id"):
                        vid = str(vinfo["volume_id"])
                if vid and vid not in touched_volumes:
                    touched_volumes[vid] = cur_p.parent if cur_p.parent else Path.cwd()
            for vid, fallback_dir in touched_volumes.items():
                self._export_checkpoint_safe(vid, cfg, fallback_dir=fallback_dir)
        return {
            "total": len(items),
            "updated": len(updated_items),
            "failed": failed,
            "ai_reachable": ai_reachable,
            "items": updated_items,
        }

    def apply_strategy(
        self,
        strategy: ClassificationStrategy | dict[str, Any],
        item_ids: list[str] | None = None,
        *,
        job_id: str | None = None,
        volume_id: str | None = None,
        source_dir: str = "",
        dest_root: str = "",
        archive_mode: str = "in_place",
        rename_enabled: bool = False,
        preserve_mtime: bool = True,
        preserve_ctime: bool = True,
        save_to_volume: bool = True,
        preview_only: bool = False,
        max_depth: int | None = None,
        merge_scatter_threshold: int | None = None,
        media_content_first_naming: bool | None = None,
    ) -> dict[str, Any]:
        """Apply (or dry-run preview) a ClassificationStrategy, persist defaults to volume/job, and sync checkpoint."""
        strat = (
            strategy.model_copy(deep=True)
            if isinstance(strategy, ClassificationStrategy)
            else ClassificationStrategy.model_validate(strategy)
        )
        if max_depth is not None:
            strat.max_depth = max(1, min(4, int(max_depth)))
        if merge_scatter_threshold is not None:
            strat.merge_scatter_threshold = max(1, min(20, int(merge_scatter_threshold)))
        if media_content_first_naming is not None:
            strat.media_content_first_naming = bool(media_content_first_naming)
        cfg = self.config_store.load_settings()
        tax = self.config_store.load_taxonomy()

        if item_ids:
            items = self.db.list_items_by_ids(item_ids)
        elif job_id:
            items, _ = self.db.query_file_items(
                job_id=job_id,
                statuses=["needs_review", "approved", "pending"],
                limit=50000,
            )
        elif volume_id:
            items, _ = self.db.query_file_items(
                volume_id=volume_id,
                statuses=["needs_review", "approved", "pending"],
                limit=50000,
            )
        else:
            items, _ = self.db.query_file_items(
                statuses=["needs_review", "approved"],
                limit=50000,
            )

        eff_source_dir = (source_dir or "").strip()
        eff_dest_root = (dest_root or "").strip()
        eff_volume_id = (volume_id or "").strip()

        if job_id:
            job = self.db.get_job(job_id)
            if job:
                if not eff_source_dir:
                    eff_source_dir = str(job.get("source_dir") or "")
                if not eff_dest_root:
                    eff_dest_root = str(job.get("dest_root") or "")
                if not eff_volume_id:
                    eff_volume_id = str(job.get("volume_id") or "")

        if not eff_source_dir and items:
            parents = [
                str(Path(str(it.get("source_path") or it.get("current_path"))).parent)
                for it in items
                if it.get("source_path") or it.get("current_path")
            ]
            if parents:
                try:
                    eff_source_dir = os.path.commonpath(parents)
                except ValueError:
                    eff_source_dir = parents[0]

        if not eff_volume_id:
            for it in items:
                if it.get("volume_id"):
                    eff_volume_id = str(it["volume_id"])
                    break
        if not eff_volume_id and eff_source_dir:
            vinfo = self._identify_volume(Path(eff_source_dir))
            if isinstance(vinfo, dict) and vinfo.get("volume_id"):
                eff_volume_id = str(vinfo["volume_id"])

        mode = (archive_mode or "in_place").strip().lower()
        if mode not in ("in_place", "move_new", "copy_new", "tag_only"):
            mode = "in_place"

        if mode == "in_place":
            dest_path = (
                Path(eff_source_dir)
                if eff_source_dir
                else (Path(eff_dest_root) if eff_dest_root else Path.cwd())
            )
        elif eff_dest_root:
            dest_path = Path(eff_dest_root)
        elif cfg.destination_root and cfg.destination_root.strip():
            dest_path = Path(cfg.destination_root.strip())
        elif eff_source_dir:
            dest_path = Path(eff_source_dir) / "_Organized"
        else:
            dest_path = Path.cwd() / "_Organized"

        folder_stats: dict[str, int] = {}
        db_patches, rename_previews = apply_strategy_to_items(
            strat,
            items,
            tax,
            dest_path,
            output_lang=cfg.output_language,
            rename_enabled=bool(rename_enabled),
            archive_mode=mode,
            source_dir=eff_source_dir,
            stats_out=folder_stats,
        )

        if preview_only:
            patch_map = dict(db_patches)
            preview_items: list[dict[str, Any]] = []
            for it in items:
                iid = str(it["id"])
                p = patch_map.get(iid)
                if p is not None:
                    merged_it = {**it, **p}
                    if "metadata" in p and isinstance(it.get("metadata"), dict):
                        merged_it["metadata"] = {**it["metadata"], **p["metadata"]}
                    preview_items.append(merged_it)
                else:
                    preview_items.append(dict(it))
            return {
                "updated": 0,
                "preview_only": True,
                "item_ids": [str(it["id"]) for it in items],
                "preview_items": preview_items,
                "rename_previews": rename_previews,
                "folder_stats": folder_stats,
                "strategy": strat,
                "archive_mode": mode,
                "rename_enabled": bool(rename_enabled),
                "preserve_mtime": bool(preserve_mtime),
                "preserve_ctime": bool(preserve_ctime),
                "volume_id": eff_volume_id,
                "checkpoint_synced": None,
            }

        updated = self.db.update_file_items_bulk(db_patches) if db_patches else 0

        strat_dict = strat.model_dump(mode="json")
        if job_id:
            try:
                self.db.update_job(job_id, strategy=strat_dict)
            except Exception:
                pass

        checkpoint_synced: dict[str, Any] | None = None
        if save_to_volume and eff_volume_id and hasattr(self.db, "update_volume"):
            try:
                existing_vol = self.db.get_volume(eff_volume_id) if hasattr(self.db, "get_volume") else None
                if existing_vol is None and eff_source_dir and hasattr(self.db, "upsert_volume"):
                    vinfo = self._identify_volume(Path(eff_source_dir))
                    if isinstance(vinfo, dict) and vinfo.get("volume_id"):
                        self.db.upsert_volume(vinfo)
                        existing_vol = self.db.get_volume(eff_volume_id)
                vol_patch: dict[str, Any] = {
                    "active_strategy": strat_dict,
                    "default_archive_mode": mode,
                    "default_rename_enabled": bool(rename_enabled),
                    "preserve_ctime": bool(preserve_ctime),
                }
                if mode in ("move_new", "copy_new") and eff_dest_root and existing_vol:
                    mount = str(existing_vol.get("last_mount_letter") or "")
                    if mount:
                        dest_rel = self._compute_rel_path(Path(eff_dest_root), mount)
                        if dest_rel:
                            vol_patch["default_dest_relpath"] = dest_rel
                self.db.update_volume(eff_volume_id, **vol_patch)
            except Exception:
                pass
            checkpoint_synced = self._export_checkpoint_safe(
                eff_volume_id,
                cfg,
                fallback_dir=Path(eff_source_dir) if eff_source_dir else None,
            )

        self.events.publish(
            "strategy_applied",
            {
                "strategy_id": strat.id,
                "updated": updated,
                "archive_mode": mode,
                "rename_enabled": bool(rename_enabled),
                "volume_id": eff_volume_id,
            },
        )
        return {
            "updated": updated,
            "preview_only": False,
            "item_ids": [str(it["id"]) for it in items],
            "rename_previews": rename_previews,
            "folder_stats": folder_stats,
            "strategy": strat,
            "archive_mode": mode,
            "rename_enabled": bool(rename_enabled),
            "preserve_mtime": bool(preserve_mtime),
            "preserve_ctime": bool(preserve_ctime),
            "volume_id": eff_volume_id,
            "checkpoint_synced": checkpoint_synced,
        }

    def reapply_rules_to_pending(self) -> dict[str, int]:
        """Apply enabled deterministic Rulebook v2 rules across pending/needs_review items in one bulk transaction."""
        cfg = self.config_store.load_settings()
        tax = self.config_store.load_taxonomy()
        rules = self.db.list_rules(enabled_only=True)
        pending, _ = self.db.query_file_items(statuses=["needs_review", "approved"], limit=20000)
        if not rules or not pending:
            return {"scanned": len(pending), "matched": 0}

        bulk_patches: list[tuple[str, dict[str, Any]]] = []
        for item in pending:
            if item.get("classified_by") == "manual":
                continue
            unit = ScannedUnit(
                path=Path(item["current_path"]),
                original_name=item["original_name"],
                ext=item.get("ext", ""),
                media_kind=item.get("media_kind", "other"),
                size_bytes=item.get("size_bytes", 0),
                mtime_ns=item.get("mtime_ns", 0),
                is_project_dir=bool(item.get("is_project_dir")),
                sidecars=list(item.get("sidecars", [])),
            )
            ext_obj = _extracted_from_cached_item(item)
            ev = evaluate_rules(
                rules,
                unit,
                extracted=ext_obj,
                doc_snippet=item.get("doc_snippet", ""),
                ocr_text=item.get("ocr_text", ""),
                pre_extract_only=False,
            )
            if not _is_routing_rule_eval(ev):
                continue
            assert ev is not None
            cat, sub = tax.resolve(ev.category_id or item.get("category_id", "other"), ev.subcategory_id or item.get("subcategory_id", "misc"))
            sensitive = bool(ev.sensitive) or tax.is_sensitive_pair(cat.id, sub.id)
            meta = dict(item.get("metadata") or {})
            if ev.conflict_policy and ev.conflict_policy != "rename_new":
                meta["conflict_policy"] = ev.conflict_policy
            if ev.dest_template:
                meta["rule_dest_template"] = ev.dest_template
            if ev.rename_template:
                meta["rule_rename_template"] = ev.rename_template
            if ev.captures:
                meta["rule_captures"] = dict(ev.captures)
            merged_tags = normalize_tags(
                _enrich_asset_tags(
                    [*ev.tags, cat.id, sub.id, "rule"],
                    ext_obj,
                    cfg.output_language,
                ),
                lang=cfg.output_language,
                max_tags=5,
            )
            patch: dict[str, Any] = {
                "category_id": cat.id,
                "subcategory_id": sub.id,
                "proposed_subcategory": "",
                "confidence": 1.0,
                "sensitive": sensitive,
                "sensitive_reason": "Matched sensitive rule/category" if sensitive else "",
                "reasoning": ev.reasoning,
                "classified_by": "rule",
                "model_used": "",
                "metadata": meta,
                "tags": merged_tags,
                "rename_enabled": ev.rename_enabled,
            }
            if ev.action_mode:
                patch["planned_action"] = ev.action_mode
                if ev.action_mode == "skip":
                    patch["status"] = "skipped"
            patch["destination_path"] = self.recompute_item_destination({**item, **patch})
            bulk_patches.append((item["id"], patch))

        matched = self.db.update_file_items_bulk(bulk_patches) if bulk_patches else 0
        if matched:
            self.events.publish("rules_applied", {"matched": matched})
        return {"scanned": len(pending), "matched": matched}

    def approve_high_confidence(self, min_confidence: float | None = None) -> dict[str, int]:
        """Approve all non-sensitive needs_review items meeting confidence threshold or matched by a rule in bulk."""
        cfg = self.config_store.load_settings()
        thresh = cfg.default_confidence_threshold if min_confidence is None else float(min_confidence)
        candidates, _ = self.db.query_file_items(statuses=["needs_review"], sensitive=False, limit=20000)
        bulk_patches = [
            (item["id"], {"status": "approved"})
            for item in candidates
            if item.get("classified_by") == "rule" or float(item.get("confidence", 0.0)) >= thresh
        ]
        approved = self.db.update_file_items_bulk(bulk_patches) if bulk_patches else 0
        return {"approved": approved, "threshold_pct": round(thresh * 100)}

    def run_maintenance(self) -> dict[str, Any]:
        """Delete orphaned cached thumbnails and optimize/VACUUM the SQLite database."""
        referenced = self.db.list_referenced_thumbnails()
        thumbs_root = self.config_store.thumbs_dir
        removed_files = 0
        removed_bytes = 0
        if thumbs_root.exists():
            for p in list(thumbs_root.rglob("*.jpg")):
                rel = p.relative_to(thumbs_root).as_posix()
                if rel not in referenced:
                    try:
                        sz = p.stat().st_size
                        p.unlink()
                        removed_files += 1
                        removed_bytes += sz
                    except OSError:
                        continue
            for d in sorted((x for x in thumbs_root.iterdir() if x.is_dir()), reverse=True):
                try:
                    if not any(d.iterdir()):
                        d.rmdir()
                except OSError:
                    pass
        db_info = self.db.optimize_database()
        return {
            "orphan_thumbs_removed": removed_files,
            "thumbs_reclaimed_bytes": removed_bytes,
            "db": db_info,
        }

    def process_watched_file(self, file_path: Path, watch_cfg: dict[str, Any]) -> dict[str, Any] | None:
        """Analyze a settled newly-arrived file in a watched folder and apply folder policy."""
        cfg = self.config_store.load_settings()
        p = file_path.resolve()
        if not p.exists() or not p.is_file():
            return None
        if is_ignored_file(p.name, cfg.ignore_file_globs):
            return None

        source_root = Path(watch_cfg["source_dir"]).resolve()
        ignore_dirs_lower = {d.lower() for d in cfg.ignore_dir_names}

        # Guard: skip files inside ignored directories or atomic project folders
        cur = p.parent
        while cur != source_root and cur != cur.parent:
            if cur.name.lower() in ignore_dirs_lower:
                return None
            if is_project_directory(cur, cfg.project_markers) is not None:
                return None
            cur = cur.parent

        # Resolve sibling paired sidecars (RAW+JPG+XMP, video+SRT, Live Photos, audio+LRC).
        # If event fired for a sidecar next to its primary, promote to primary so pairs stay intact.
        unit = resolve_unit_with_sidecars(p, cfg.ignore_file_globs)
        if unit is None:
            return None
        p = unit.path.resolve()

        # Guard: prevent move loop when organizing in-place
        with self.db.session() as conn:
            already_moved = conn.execute(
                """
                SELECT id, size_bytes, mtime_ns FROM file_items
                WHERE current_path = ? AND status IN ('executed', 'quarantined')
                LIMIT 1
                """,
                (str(p),),
            ).fetchone()
        if (
            already_moved
            and already_moved["size_bytes"] == unit.size_bytes
            and already_moved["mtime_ns"] == unit.mtime_ns
        ):
            return None
        dest_root = self.resolve_dest_root(
            source_root,
            watch_cfg.get("dest_root", ""),
            in_place=bool(watch_cfg.get("in_place")),
            settings=cfg,
        )

        use_ai = bool(watch_cfg.get("use_ai", True))
        ai_client: LocalAIClient | None = None
        ai_reachable = False
        if use_ai:
            try:
                ai_client = LocalAIClient(cfg)
                ai_reachable = bool(ai_client.health_check(timeout_sec=3.0).get("reachable"))
            except Exception:
                ai_reachable = False

        item, _ = self.analyze_unit(
            unit,
            dest_root,
            action_mode=watch_cfg.get("action_mode", "move"),
            use_ai=use_ai,
            settings=cfg,
            ai_client=ai_client,
            ai_reachable_hint=ai_reachable,
            allow_near_dup_reuse=not bool(watch_cfg.get("auto_move")),
        )
        self.db.touch_watched_folder(watch_cfg["id"])

        # Confidence-gated auto-move with mandatory sensitive holdback
        threshold = float(watch_cfg.get("confidence_threshold", cfg.default_confidence_threshold))
        should_auto = (
            bool(watch_cfg.get("auto_move"))
            and not (item["sensitive"] and cfg.hold_sensitive_from_automove)
            and (item["classified_by"] == "rule" or float(item["confidence"]) >= threshold)
        )

        if should_auto:
            res = execute_items(
                self.db,
                self.config_store,
                [item["id"]],
                source="watcher",
                action_override=watch_cfg.get("action_mode", "move"),
            )
            self.events.publish(
                "watcher_auto_moved",
                {
                    "watch_id": watch_cfg["id"],
                    "item_id": item["id"],
                    "name": item["original_name"],
                    "batch_id": res["batch_id"],
                    "succeeded": res["succeeded"],
                },
            )
            return self.db.get_file_item(item["id"])

        self.events.publish(
            "watcher_staged",
            {
                "watch_id": watch_cfg["id"],
                "item_id": item["id"],
                "name": item["original_name"],
                "confidence": item["confidence"],
                "sensitive": item["sensitive"],
            },
        )
        return item
