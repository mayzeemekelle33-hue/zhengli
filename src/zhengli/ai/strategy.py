"""Dynamic local Qwen4 classification strategy planner, NL refiner, offline heuristic, and rule applier."""

from __future__ import annotations

import collections
import json
import os
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from zhengli.ai.client import LocalAIClient
from zhengli.ai.prompts import CODE_FENCE_RE, THINK_BLOCK_RE, _extract_balanced_json
from zhengli.ai.tag_normalizer import (
    is_generic_camera_stem,
    normalize_tags,
    pick_primary_content_tag,
)
from zhengli.config import AppSettings
from zhengli.taxonomy import Language, TaxonomyConfig, render_destination_path
from zhengli.utils import (
    normalize_ext,
    parse_iso_datetime,
    sanitize_filename,
    sanitize_path_segment,
    slugify_id,
    utc_now_iso,
)

MediaGroup = Literal["video", "image", "document", "audio", "design", "other"]
StrategySource = Literal["qwen4", "memory", "heuristic"]
ArchiveMode = Literal["in_place", "move_new", "copy_new", "tag_only"]

_MEDIA_GROUP_LABELS: dict[MediaGroup, tuple[str, str]] = {
    "video": ("视频素材", "Videos"),
    "image": ("图片素材", "Images"),
    "document": ("文档资料", "Documents"),
    "design": ("设计资源", "Design"),
    "audio": ("音频素材", "Audio"),
    "other": ("其他文件", "Other"),
}

_MEDIA_GROUP_ORDER: tuple[MediaGroup, ...] = (
    "video",
    "image",
    "document",
    "design",
    "audio",
    "other",
)

_KIND_TO_GROUP: dict[str, MediaGroup] = {
    "video": "video",
    "videos": "video",
    "photo": "image",
    "photos": "image",
    "raw": "image",
    "image": "image",
    "images": "image",
    "document": "document",
    "documents": "document",
    "doc": "document",
    "docs": "document",
    "design": "design",
    "designs": "design",
    "audio": "audio",
    "audios": "audio",
    "music": "audio",
    "ebook": "other",
    "code_data": "other",
    "archive_installer": "other",
    "other": "other",
}

_ORIENTATION_ALIASES: dict[str, str] = {
    "landscape": "landscape",
    "horizontal": "landscape",
    "横屏": "landscape",
    "portrait": "portrait",
    "vertical": "portrait",
    "竖屏": "portrait",
    "square": "square",
    "方形": "square",
    "ultrawide": "ultrawide",
    "超宽屏": "ultrawide",
}

_INVOICE_KEYWORDS = (
    "发票",
    "票据",
    "收据",
    "报销",
    "账单",
    "财务",
    "合同",
    "协议",
    "报价",
    "invoice",
    "receipt",
    "fapiao",
    "contract",
    "agreement",
    "nda",
    "tax",
    "billing",
)

_SCREENSHOT_KEYWORDS = (
    "screenshot",
    "screen shot",
    "屏幕截图",
    "截屏",
    "截图",
    "snip",
    "capture",
    "wechat",
    "微信图片",
)

_DATE_PREFIX_RE = re.compile(r"^(?:19|20)\d{2}[-_.]?\d{2}[-_.]?\d{2}")
_SIZE_SPLIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(tb|gb|mb|kb|g|m)\b", re.IGNORECASE)
_DATE_TOKEN_STRIP_RE = re.compile(r"(?:/?\{(?:YYYY-MM-DD|YYYY-MM|YYYY|Quarter|MM|DD)\})+", re.IGNORECASE)
_CUSTOM_DEST_ZH_RE = re.compile(r"(?:合并到|放到|归入|移到|归类到|放入)\s*[「『\"'【]?([^\s」』\"'】，。,；;]+)")
_CUSTOM_DEST_EN_RE = re.compile(r"(?:into|to)\s+[\"']?([A-Za-z0-9_\-\u4e00-\u9fff/ ]{2,40})[\"']?", re.IGNORECASE)


def _coerce_str_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        parts = [p.strip() for p in re.split(r"[,，;；、]+", v) if p.strip()]
    elif isinstance(v, (list, tuple, set)):
        parts = [str(x).strip() for x in v if str(x).strip()]
    else:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        key = p.lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _coerce_opt_float(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        val = float(v)
    except (TypeError, ValueError):
        return None
    return val if val >= 0 else None


def _coerce_opt_bool(v: Any) -> bool | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    low = str(v).strip().lower()
    if low in ("true", "1", "yes", "y", "是"):
        return True
    if low in ("false", "0", "no", "n", "否"):
        return False
    return None


def _normalize_orientation(val: str | None) -> str | None:
    if val is None:
        return None
    cleaned = str(val).strip().lower()
    if not cleaned:
        return None
    return _ORIENTATION_ALIASES.get(cleaned, cleaned)


def _media_group_for_kind(media_kind: str | None) -> MediaGroup:
    mk = (media_kind or "other").strip().lower()
    return _KIND_TO_GROUP.get(mk, "other")


def _expand_media_kinds(kinds: list[str]) -> set[str]:
    expanded: set[str] = set()
    for raw in kinds:
        k = raw.strip().lower()
        if not k:
            continue
        expanded.add(k)
        if k in ("image", "images", "图片", "照片"):
            expanded.update({"photo", "raw"})
        elif k in ("photo", "photos"):
            expanded.add("photo")
        elif k in ("video", "videos", "视频"):
            expanded.add("video")
        elif k in ("document", "documents", "doc", "docs", "文档", "资料"):
            expanded.add("document")
        elif k in ("design", "designs", "设计"):
            expanded.add("design")
        elif k in ("audio", "audios", "music", "音频"):
            expanded.add("audio")
        elif k in ("other", "其他"):
            expanded.update({"other", "ebook", "code_data", "archive_installer"})
    return expanded


def _item_datetime(item: dict[str, Any]) -> datetime | None:
    dt = parse_iso_datetime(item.get("captured_at"))
    if dt is not None:
        return dt
    mtime_ns = item.get("mtime_ns")
    if isinstance(mtime_ns, (int, float)) and mtime_ns > 0:
        try:
            return datetime.fromtimestamp(mtime_ns / 1e9)
        except (OSError, OverflowError, ValueError):
            pass
    return parse_iso_datetime(item.get("created_at"))


def _item_orientation(item: dict[str, Any]) -> str:
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    raw = str(meta.get("orientation") or "").strip().lower()
    if raw:
        return _ORIENTATION_ALIASES.get(raw, raw)
    w = item.get("width")
    h = item.get("height")
    if isinstance(w, (int, float)) and isinstance(h, (int, float)) and w > 0 and h > 0:
        ratio = w / h
        if ratio >= 2.1:
            return "ultrawide"
        if ratio > 1.05:
            return "landscape"
        if ratio < 0.95:
            return "portrait"
        return "square"
    return ""


def _item_resolution_tier(item: dict[str, Any]) -> str:
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    tier = str(meta.get("resolution_tier") or "").strip()
    if tier:
        return tier
    w = item.get("width") or 0
    h = item.get("height") or 0
    longest = max(int(w), int(h)) if (isinstance(w, (int, float)) and isinstance(h, (int, float))) else 0
    if longest >= 3840:
        return "4K+"
    if longest >= 2560:
        return "2K"
    if longest >= 1280:
        return "HD"
    if longest >= 480:
        return "SD"
    if longest > 0:
        return "icon"
    return ""


def _size_bucket(size_bytes: int) -> str:
    mb = size_bytes / (1024.0 * 1024.0)
    if mb < 10.0:
        return "<10MB"
    if mb < 100.0:
        return "10-100MB"
    if mb <= 500.0:
        return "100-500MB"
    return ">500MB"


def _fmt_bytes_human(num_bytes: int) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num_bytes} B"


def _fmt_mb_label(mb: float) -> str:
    if mb >= 1024.0 and abs(mb % 1024.0) < 1e-6:
        return f"{int(mb // 1024)}GB"
    if abs(mb - round(mb)) < 1e-6:
        return f"{int(round(mb))}MB"
    return f"{mb:.1f}MB"


def _clean_template(tmpl: str, fallback: str) -> str:
    cleaned = (tmpl or "").replace("\\", "/").strip()
    parts = [p.strip() for p in cleaned.split("/") if p.strip() and p.strip() not in (".", "..")]
    return "/".join(parts) if parts else fallback


def _clamp_template_depth(tmpl: str, max_depth: int, fallback: str) -> str:
    """Clamp template folder depth to <= max_depth by folding excess segments with '_' so tokens are preserved."""
    cleaned = _clean_template(tmpl, fallback)
    depth = max(1, min(4, int(max_depth or 2)))
    parts = [p for p in cleaned.split("/") if p]
    if len(parts) <= depth:
        return "/".join(parts)
    head = parts[: depth - 1]
    tail = "_".join(parts[depth - 1 :])
    return "/".join([*head, tail]) if head else tail


def _clamp_strategy_rules(strat: ClassificationStrategy) -> ClassificationStrategy:
    """Ensure every rule template and fallback folder respects strat.max_depth."""
    depth = max(1, min(4, int(strat.max_depth or 2)))
    strat.max_depth = depth
    strat.fallback_folder = _clamp_template_depth(strat.fallback_folder, depth, "其他未归类")
    for rule in strat.rules:
        rule.target_folder_template = _clamp_template_depth(
            rule.target_folder_template,
            depth,
            strat.fallback_folder,
        )
    return strat


_DATE_ANY_RE = re.compile(
    r"(?:^|[_\-\s]+)(?:19|20)\d{2}[-_.]?(?:0[1-9]|1[0-2])(?:[-_.]?(?:0[1-9]|[12]\d|3[01]))?(?=[_\-\s]+|$)"
)
_GENERIC_MEDIA_STEM_RE = re.compile(
    r"^(?:(?:img|dsc|dji|vid|mov|pxl|sam|wp|wx_camera|c\d{2}|mvi|clip|video|movie|photo|image|file|untitled|新建|视频|图片)[_\-\s]*\d*)$",
    re.IGNORECASE,
)


def _strip_date_stamps(text: str) -> str:
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    cleaned = _DATE_ANY_RE.sub("_", cleaned)
    cleaned = re.sub(r"[_\-\s]{2,}", "_", cleaned)
    return cleaned.strip(" _-.")


def _strip_leading_tag_dup(desc: str, tag: str) -> str:
    if not desc or not tag:
        return desc
    d_low = desc.lower()
    t_low = tag.lower()
    if d_low == t_low:
        return ""
    if d_low.startswith(t_low):
        rem = desc[len(tag) :].strip(" _-.")
        return rem
    # Remove duplicate token occurrences separated by _ or whitespace
    parts = [p for p in re.split(r"[_\s]+", desc) if p and p.lower() != t_low]
    return "_".join(parts).strip(" _-.")


def _build_content_first_filename(
    item: dict[str, Any],
    primary_tag: str,
    dt: datetime | None,
    ext: str,
    *,
    output_lang: Language = "zh-CN",
) -> str:
    """Build content-first, date-last filename for photos & videos without duplicated tokens."""
    orig_name = str(item.get("original_name") or Path(str(item.get("source_path") or "")).name)
    raw_stem = Path(orig_name).stem or "media"
    date_compact = dt.strftime("%Y%m%d") if dt is not None else ""

    suggested_raw = str(item.get("suggested_filename") or "").strip()
    if suggested_raw and ext and suggested_raw.lower().endswith(ext.lower()):
        suggested_raw = suggested_raw[: -len(ext)].strip()

    stem_no_date = _strip_date_stamps(raw_stem)
    sugg_no_date = _strip_date_stamps(suggested_raw)
    caption_raw = re.sub(r"[\r\n\t]+", " ", str(item.get("caption") or "")).strip()
    caption_no_date = _strip_date_stamps(caption_raw)

    descriptor = ""
    raw_is_generic = bool(
        not stem_no_date
        or _GENERIC_MEDIA_STEM_RE.match(stem_no_date)
        or is_generic_camera_stem(raw_stem)
        or is_generic_camera_stem(stem_no_date)
    )
    if sugg_no_date:
        descriptor = sugg_no_date
    elif stem_no_date and not raw_is_generic:
        descriptor = stem_no_date
    else:
        norm_tags = normalize_tags(list(item.get("tags") or []), lang=output_lang, max_tags=4)
        secondary_tags = [
            t
            for t in norm_tags
            if t.lower() != primary_tag.lower()
            and t.lower() not in {"4k", "2k", "8k", "hd", "sd", "60fps", "30fps", "横屏", "竖屏", "短视频", "长视频", "静音素材"}
        ]
        if secondary_tags:
            descriptor = "".join(secondary_tags[:2])[:14].strip(" _-.")
        elif caption_no_date:
            cap_clean = re.sub(r"[·•|]+", "_", caption_no_date)
            descriptor = cap_clean[:16].strip(" _-.")
        elif stem_no_date and not raw_is_generic:
            descriptor = stem_no_date

    # Deduplicate against primary_tag so we never emit e.g. 会议_会议_20261215
    clean_tag = _strip_date_stamps(primary_tag)
    descriptor = _strip_leading_tag_dup(descriptor, clean_tag)
    if descriptor and len(descriptor) > 20:
        descriptor = descriptor[:20].strip(" _-.")

    tokens: list[str] = []
    seen_low: set[str] = set()
    for part in (clean_tag, descriptor, date_compact):
        safe = sanitize_path_segment(part, fallback="").strip(" _-.") if part else ""
        if not safe:
            continue
        low = safe.lower()
        if low in seen_low:
            continue
        seen_low.add(low)
        tokens.append(safe)

    if not tokens:
        fallback = sanitize_path_segment(stem_no_date or raw_stem, fallback="media")
        return sanitize_filename(fallback, ext, fallback="media")
    return sanitize_filename("_".join(tokens), ext, fallback=raw_stem)


class StrategyRule(BaseModel):
    id: str = ""
    name: str
    media_kinds: list[str] = Field(default_factory=list)
    dimension: str = "content_kind"
    match_keywords: list[str] = Field(default_factory=list)
    match_tags: list[str] = Field(default_factory=list)
    match_exts: list[str] = Field(default_factory=list)
    min_size_mb: float | None = None
    max_size_mb: float | None = None
    has_alpha: bool | None = None
    orientation: str | None = None
    target_folder_template: str
    rename_template: str = ""
    reason: str = ""

    @field_validator(
        "id",
        "name",
        "dimension",
        "target_folder_template",
        "rename_template",
        "reason",
        mode="before",
    )
    @classmethod
    def _none_to_str(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()

    @field_validator("media_kinds", "match_keywords", "match_tags", mode="before")
    @classmethod
    def _norm_lists(cls, v: Any) -> list[str]:
        return _coerce_str_list(v)

    @field_validator("match_exts", mode="before")
    @classmethod
    def _norm_exts(cls, v: Any) -> list[str]:
        raw = _coerce_str_list(v)
        return [normalize_ext(e) for e in raw if normalize_ext(e)]

    @field_validator("min_size_mb", "max_size_mb", mode="before")
    @classmethod
    def _norm_size_mb(cls, v: Any) -> float | None:
        return _coerce_opt_float(v)

    @field_validator("has_alpha", mode="before")
    @classmethod
    def _norm_alpha(cls, v: Any) -> bool | None:
        return _coerce_opt_bool(v)

    @field_validator("orientation", mode="before")
    @classmethod
    def _norm_orient(cls, v: Any) -> str | None:
        return _normalize_orientation(v)

    @model_validator(mode="after")
    def _ensure_defaults(self) -> StrategyRule:
        if not self.name:
            self.name = self.target_folder_template or "Rule"
        if not self.id:
            self.id = f"rule_{slugify_id(self.name, fallback='r')}_{uuid.uuid4().hex[:4]}"
        if not self.dimension:
            self.dimension = "content_kind"
        self.target_folder_template = _clean_template(self.target_folder_template, "其他未归类")
        return self


class MediaGroupSummary(BaseModel):
    media_group: MediaGroup
    label_zh: str = ""
    label_en: str = ""
    count: int = 0
    total_bytes: int = 0
    dimension_label: str = ""
    folder_pattern: str = ""
    rationale: str = ""

    @field_validator("media_group", mode="before")
    @classmethod
    def _norm_group(cls, v: Any) -> MediaGroup:
        key = str(v or "other").strip().lower()
        return _KIND_TO_GROUP.get(key, "other")

    @field_validator("count", "total_bytes", mode="before")
    @classmethod
    def _norm_int(cls, v: Any) -> int:
        try:
            return max(0, int(v or 0))
        except (TypeError, ValueError):
            return 0

    @field_validator("label_zh", "label_en", "dimension_label", "folder_pattern", "rationale", mode="before")
    @classmethod
    def _none_to_str(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()

    @model_validator(mode="after")
    def _fill_labels(self) -> MediaGroupSummary:
        zh, en = _MEDIA_GROUP_LABELS[self.media_group]
        if not self.label_zh:
            self.label_zh = zh
        if not self.label_en:
            self.label_en = en
        return self


class ClassificationStrategy(BaseModel):
    id: str = Field(default_factory=lambda: f"strat_{uuid.uuid4().hex[:10]}")
    title: str
    summary: str = ""
    rationale: str = ""
    source: StrategySource = "heuristic"
    generated_at: str = Field(default_factory=utc_now_iso)
    model_used: str = ""
    user_instructions: list[str] = Field(default_factory=list)
    recommend_rename: bool = False
    recommend_archive_mode: ArchiveMode = "in_place"
    groups: list[MediaGroupSummary] = Field(default_factory=list)
    rules: list[StrategyRule] = Field(default_factory=list)
    fallback_folder: str = "其他未归类"
    preset_id: str = ""
    max_depth: int = Field(default=2, ge=1, le=4)
    merge_scatter_threshold: int = Field(default=3, ge=1, le=20)
    media_content_first_naming: bool = True

    @field_validator("title", "summary", "rationale", "model_used", "fallback_folder", "preset_id", mode="before")
    @classmethod
    def _none_to_str(cls, v: Any) -> str:
        return "" if v is None else str(v).strip()

    @field_validator("max_depth", mode="before")
    @classmethod
    def _norm_max_depth(cls, v: Any) -> int:
        if v is None or v == "":
            return 2
        try:
            return max(1, min(4, int(v)))
        except (TypeError, ValueError):
            return 2

    @field_validator("merge_scatter_threshold", mode="before")
    @classmethod
    def _norm_scatter_threshold(cls, v: Any) -> int:
        if v is None or v == "":
            return 3
        try:
            return max(1, min(20, int(v)))
        except (TypeError, ValueError):
            return 3

    @field_validator("media_content_first_naming", mode="before")
    @classmethod
    def _norm_content_first(cls, v: Any) -> bool:
        if v is None or v == "":
            return True
        coerced = _coerce_opt_bool(v)
        return True if coerced is None else coerced

    @field_validator("id", mode="before")
    @classmethod
    def _norm_id(cls, v: Any) -> str:
        s = "" if v is None else str(v).strip()
        return s or f"strat_{uuid.uuid4().hex[:10]}"

    @field_validator("generated_at", mode="before")
    @classmethod
    def _norm_generated_at(cls, v: Any) -> str:
        s = "" if v is None else str(v).strip()
        return s or utc_now_iso()

    @field_validator("source", mode="before")
    @classmethod
    def _norm_source(cls, v: Any) -> StrategySource:
        s = str(v or "heuristic").strip().lower()
        if s in ("qwen4", "qwen", "ai", "llm", "strata"):
            return "qwen4"
        if s == "memory":
            return "memory"
        return "heuristic"

    @field_validator("recommend_archive_mode", mode="before")
    @classmethod
    def _norm_mode(cls, v: Any) -> ArchiveMode:
        s = str(v or "in_place").strip().lower()
        if s in ("in_place", "inplace"):
            return "in_place"
        if s in ("move_new", "move"):
            return "move_new"
        if s in ("copy_new", "copy"):
            return "copy_new"
        if s in ("tag_only", "tag"):
            return "tag_only"
        return "in_place"

    @field_validator("user_instructions", mode="before")
    @classmethod
    def _norm_instructions(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            s = v.strip()
            return [s] if s else []
        if isinstance(v, (list, tuple)):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    @model_validator(mode="after")
    def _ensure_fallback(self) -> ClassificationStrategy:
        if not self.title:
            self.title = "定制分类策略方案"
        self.fallback_folder = _clean_template(self.fallback_folder, "其他未归类")
        return self


def build_folder_profile(
    items: list[dict[str, Any]],
    *,
    volume: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate compact statistics & up to ~30 stratified representative samples for Qwen4 strategy planning."""
    total_count = len(items)
    total_bytes = 0
    size_buckets: dict[str, int] = {"<10MB": 0, "10-100MB": 0, "100-500MB": 0, ">500MB": 0}
    years_counter: collections.Counter[str] = collections.Counter()
    months_counter: collections.Counter[str] = collections.Counter()
    orient_counter: collections.Counter[str] = collections.Counter()
    res_counter: collections.Counter[str] = collections.Counter()
    tag_counter: collections.Counter[str] = collections.Counter()
    parent_counter: collections.Counter[str] = collections.Counter()
    ext_counter: collections.Counter[str] = collections.Counter()
    cat_counter: collections.Counter[str] = collections.Counter()

    alpha_count = 0
    sensitive_count = 0
    raw_count = 0
    invoice_like_count = 0
    screenshot_like_count = 0
    min_date_str = ""
    max_date_str = ""

    group_buckets: dict[MediaGroup, list[dict[str, Any]]] = {g: [] for g in _MEDIA_GROUP_ORDER}
    group_stats: dict[MediaGroup, dict[str, Any]] = {
        g: {
            "count": 0,
            "total_bytes": 0,
            "size_buckets": {"<10MB": 0, "10-100MB": 0, "100-500MB": 0, ">500MB": 0},
            "orientations": collections.Counter(),
            "resolutions": collections.Counter(),
            "exts": collections.Counter(),
            "alpha_count": 0,
            "years": set(),
            "months": set(),
        }
        for g in _MEDIA_GROUP_ORDER
    }

    for item in items:
        sz = max(0, int(item.get("size_bytes") or 0))
        total_bytes += sz
        sb = _size_bucket(sz)
        size_buckets[sb] += 1

        mk = str(item.get("media_kind") or "other").strip().lower()
        if mk == "raw":
            raw_count += 1
        grp = _media_group_for_kind(mk)
        group_buckets[grp].append(item)
        gs = group_stats[grp]
        gs["count"] += 1
        gs["total_bytes"] += sz
        gs["size_buckets"][sb] += 1

        ext = normalize_ext(str(item.get("ext") or Path(str(item.get("original_name") or "")).suffix))
        if ext:
            ext_counter[ext] += 1
            gs["exts"][ext] += 1

        dt = _item_datetime(item)
        if dt is not None:
            y_str = f"{dt.year:04d}"
            ym_str = f"{dt.year:04d}-{dt.month:02d}"
            d_str = f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
            years_counter[y_str] += 1
            months_counter[ym_str] += 1
            gs["years"].add(y_str)
            gs["months"].add(ym_str)
            if not min_date_str or d_str < min_date_str:
                min_date_str = d_str
            if not max_date_str or d_str > max_date_str:
                max_date_str = d_str

        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if meta.get("has_alpha"):
            alpha_count += 1
            gs["alpha_count"] += 1
        if item.get("sensitive"):
            sensitive_count += 1

        orient = _item_orientation(item)
        if orient:
            orient_counter[orient] += 1
            gs["orientations"][orient] += 1

        res_tier = _item_resolution_tier(item)
        if res_tier:
            res_counter[res_tier] += 1
            gs["resolutions"][res_tier] += 1

        for t in item.get("tags") or []:
            ts = str(t).strip()
            if ts:
                tag_counter[ts] += 1

        src_p = str(item.get("source_path") or item.get("current_path") or "")
        if src_p:
            parent_name = Path(src_p).parent.name
            if parent_name:
                parent_counter[parent_name] += 1

        cat_id = str(item.get("category_id") or "")
        sub_id = str(item.get("subcategory_id") or "")
        if cat_id and cat_id != "other":
            cat_counter[f"{cat_id}/{sub_id}" if sub_id else cat_id] += 1

        text_blob = " ".join(
            [
                str(item.get("original_name") or ""),
                str(item.get("caption") or ""),
                str(item.get("ocr_text") or "")[:120],
                " ".join(str(t) for t in (item.get("tags") or [])),
                sub_id,
            ]
        ).lower()
        if any(k in text_blob for k in _INVOICE_KEYWORDS):
            invoice_like_count += 1
        if grp == "image" and any(k in text_blob for k in _SCREENSHOT_KEYWORDS):
            screenshot_like_count += 1

    # Format compact per-group statistics
    media_groups_summary: dict[str, dict[str, Any]] = {}
    for g in _MEDIA_GROUP_ORDER:
        gs = group_stats[g]
        if gs["count"] == 0:
            continue
        media_groups_summary[g] = {
            "count": gs["count"],
            "total_bytes": gs["total_bytes"],
            "share_pct": round((gs["count"] / total_count) * 100.0, 1) if total_count else 0.0,
            "size_buckets": {k: v for k, v in gs["size_buckets"].items() if v > 0},
            "top_exts": [ext for ext, _ in gs["exts"].most_common(5)],
            "orientations": dict(gs["orientations"]),
            "resolutions": dict(gs["resolutions"]),
            "alpha_count": gs["alpha_count"],
            "year_count": len(gs["years"]),
            "month_count": len(gs["months"]),
        }

    # Build up to 30 compact stratified representative samples
    samples: list[dict[str, Any]] = []
    max_samples = 30
    non_empty_groups = [g for g in _MEDIA_GROUP_ORDER if group_buckets[g]]
    if non_empty_groups:
        quotas: dict[MediaGroup, int] = {}
        remaining = max_samples
        # Reserve up to 2 samples per present group first so minorities stay visible
        for g in non_empty_groups:
            base = min(len(group_buckets[g]), 2)
            quotas[g] = base
            remaining -= base
        if remaining > 0:
            extras = [
                (g, len(group_buckets[g]) - quotas[g])
                for g in non_empty_groups
                if len(group_buckets[g]) > quotas[g]
            ]
            total_extra = sum(cnt for _, cnt in extras)
            if total_extra > 0:
                for g, avail in extras:
                    add = min(avail, round(remaining * (avail / total_extra)))
                    quotas[g] += add
                # Trim or top-up to exact max_samples
                while sum(quotas.values()) > max_samples:
                    largest_g = max(quotas, key=lambda k: quotas[k])
                    quotas[largest_g] -= 1
                while sum(quotas.values()) < min(max_samples, total_count):
                    candidates = [g for g in non_empty_groups if quotas[g] < len(group_buckets[g])]
                    if not candidates:
                        break
                    best_g = max(candidates, key=lambda k: len(group_buckets[k]) - quotas[k])
                    quotas[best_g] += 1

        for g in non_empty_groups:
            bucket = group_buckets[g]
            q = quotas[g]
            if q <= 0:
                continue
            # Pick diverse spread: largest + alpha/OCR interesting + evenly spaced across bucket
            ordered = sorted(
                bucket,
                key=lambda it: (
                    not bool((it.get("metadata") or {}).get("has_alpha")),
                    not bool(it.get("ocr_text")),
                    -int(it.get("size_bytes") or 0),
                    str(it.get("original_name") or ""),
                ),
            )
            step = max(1, len(ordered) // q)
            picked = ordered[::step][:q]
            if len(picked) < q:
                picked_ids = {id(x) for x in picked}
                for it in ordered:
                    if id(it) not in picked_ids:
                        picked.append(it)
                        if len(picked) >= q:
                            break
            for it in picked:
                dt = _item_datetime(it)
                meta = it.get("metadata") if isinstance(it.get("metadata"), dict) else {}
                traits: list[str] = []
                if meta.get("has_alpha"):
                    traits.append("alpha")
                tier = _item_resolution_tier(it)
                if tier:
                    traits.append(tier)
                orient = _item_orientation(it)
                if orient:
                    traits.append(orient)
                sample_entry: dict[str, Any] = {
                    "name": str(it.get("original_name") or "")[:48],
                    "kind": str(it.get("media_kind") or "other"),
                    "mb": round(int(it.get("size_bytes") or 0) / (1024.0 * 1024.0), 2),
                }
                if dt is not None:
                    sample_entry["date"] = f"{dt.year:04d}-{dt.month:02d}"
                src_p = str(it.get("source_path") or it.get("current_path") or "")
                if src_p and Path(src_p).parent.name:
                    sample_entry["parent"] = Path(src_p).parent.name[:24]
                if it.get("subcategory_id"):
                    sample_entry["sub"] = str(it["subcategory_id"])
                tags = [str(t).strip()[:16] for t in (it.get("tags") or []) if str(t).strip()][:4]
                if tags:
                    sample_entry["tags"] = tags
                cap = str(it.get("caption") or "").strip()
                if cap:
                    sample_entry["caption"] = cap[:52]
                ocr = str(it.get("ocr_text") or "").strip().replace("\n", " ")
                if ocr:
                    sample_entry["ocr"] = ocr[:40]
                if traits:
                    sample_entry["traits"] = traits
                samples.append(sample_entry)

    sorted_years = sorted(years_counter.keys())
    profile: dict[str, Any] = {
        "total_items": total_count,
        "total_bytes": total_bytes,
        "total_size_human": _fmt_bytes_human(total_bytes),
        "media_groups": media_groups_summary,
        "size_distribution": size_buckets,
        "date_range": {
            "min_date": min_date_str,
            "max_date": max_date_str,
            "years": sorted_years,
            "year_counts": dict(years_counter.most_common(10)),
            "month_count": len(months_counter),
            "top_months": [m for m, _ in months_counter.most_common(12)],
        },
        "traits": {
            "orientations": dict(orient_counter),
            "resolutions": dict(res_counter),
            "alpha_count": alpha_count,
            "raw_count": raw_count,
            "sensitive_count": sensitive_count,
            "invoice_like_count": invoice_like_count,
            "screenshot_like_count": screenshot_like_count,
        },
        "top_tags": [{"tag": t, "count": c} for t, c in tag_counter.most_common(20)],
        "top_categories": [{"path": k, "count": c} for k, c in cat_counter.most_common(12)],
        "parent_folders": [{"name": n, "count": c} for n, c in parent_counter.most_common(12)],
        "top_exts": [{"ext": e, "count": c} for e, c in ext_counter.most_common(15)],
        "samples": samples[:max_samples],
    }

    if isinstance(volume, dict) and volume:
        active_strat = volume.get("active_strategy")
        profile["volume"] = {
            "volume_id": str(volume.get("volume_id") or ""),
            "label": str(volume.get("label") or ""),
            "fs_type": str(volume.get("fs_type") or ""),
            "mount_letter": str(volume.get("last_mount_letter") or volume.get("mount_letter") or ""),
            "has_saved_strategy": bool(isinstance(active_strat, dict) and active_strat),
        }

    return profile


_STRATEGY_PRESET_DEFS: tuple[dict[str, Any], ...] = (
    {
        "id": "video_studio",
        "title_zh": "视频素材整理",
        "title_en": "Video Studio",
        "subtitle_zh": "按大原片/画幅/核心内容两级收纳，避免零散小文件夹",
        "subtitle_en": "2-level grouping for footage size, orientation, and topic with anti-scatter merge.",
        "max_depth": 2,
        "merge_scatter_threshold": 3,
        "media_content_first_naming": True,
        "sample_tree_zh": ["视频素材/会议", "视频素材/航拍", "视频素材/竖屏短片", "图片素材/海边", "文档资料"],
        "sample_tree_en": ["Videos/meeting", "Videos/aerial", "Videos/vertical", "Images/beach", "Documents"],
        "sample_rename_zh": "会议_启动会_20261215.mp4",
        "sample_rename_en": "meeting_kickoff_20261215.mp4",
    },
    {
        "id": "photo_story",
        "title_zh": "照片影像整理",
        "title_en": "Photo Story",
        "subtitle_zh": "按拍摄主题（海边/人像/美食/截图）扁平整理，内容在前日期在后",
        "subtitle_en": "Topic-first flat photo library with content-first, date-last naming.",
        "max_depth": 2,
        "merge_scatter_threshold": 3,
        "media_content_first_naming": True,
        "sample_tree_zh": ["图片素材/海边", "图片素材/人像", "图片素材/美食", "图片素材/截图", "视频素材"],
        "sample_tree_en": ["Images/beach", "Images/portrait", "Images/food", "Images/screenshot", "Videos"],
        "sample_rename_zh": "海边_日落_20260809.jpg",
        "sample_rename_en": "beach_sunset_20260809.jpg",
    },
    {
        "id": "office_docs",
        "title_zh": "办公文档归档",
        "title_en": "Office Docs",
        "subtitle_zh": "发票、合同、演示文稿、表格台账集中归类，证件与截图单独收纳",
        "subtitle_en": "Group invoices, contracts, slides, spreadsheets, IDs, and screenshots cleanly.",
        "max_depth": 2,
        "merge_scatter_threshold": 2,
        "media_content_first_naming": True,
        "sample_tree_zh": ["文档资料/发票", "文档资料/合同", "文档资料/演示文稿", "文档资料/表格台账", "图片素材/截图"],
        "sample_tree_en": ["Documents/invoice", "Documents/contract", "Documents/presentation", "Documents/spreadsheet", "Images/screenshot"],
        "sample_rename_zh": "发票_云服务_20261201.pdf",
        "sample_rename_en": "invoice_cloud_20261201.pdf",
    },
    {
        "id": "minimal_anti_scatter",
        "title_zh": "极简防碎片模式",
        "title_en": "Minimal Anti-Scatter",
        "subtitle_zh": "仅保留一级媒体大类目录，强力合并零散文件，目录最干净",
        "subtitle_en": "Single-level media buckets only with aggressive anti-scatter merging.",
        "max_depth": 1,
        "merge_scatter_threshold": 5,
        "media_content_first_naming": True,
        "sample_tree_zh": ["视频素材", "图片素材", "文档资料", "设计资源", "音频素材"],
        "sample_tree_en": ["Videos", "Images", "Documents", "Design", "Audio"],
        "sample_rename_zh": "航拍_海岸_20260812.mp4",
        "sample_rename_en": "aerial_coast_20260812.mp4",
    },
    {
        "id": "media_size_fast",
        "title_zh": "按媒体类型与体积粗分",
        "title_en": "Media & Size Fast",
        "subtitle_zh": "快速分离大原片(>500MB)、常规片段与压缩包，适合大盘空间治理",
        "subtitle_en": "Fast split by media type and file size tiers for large disk cleanup.",
        "max_depth": 2,
        "merge_scatter_threshold": 3,
        "media_content_first_naming": True,
        "sample_tree_zh": ["视频素材/大原片(500MB以上)", "视频素材/常规片段", "图片素材", "文档资料", "软件与压缩包"],
        "sample_tree_en": ["Videos/Large_Over500MB", "Videos/Standard_Clips", "Images", "Documents", "Archives_Installers"],
        "sample_rename_zh": "航拍_海岸_20260812.mp4",
        "sample_rename_en": "aerial_coast_20260812.mp4",
    },
)


def list_strategy_presets(lang: str = "zh-CN") -> list[dict[str, Any]]:
    """Return the 5 built-in anti-scatter classification strategy presets."""
    zh = not str(lang or "zh-CN").lower().startswith("en")
    out: list[dict[str, Any]] = []
    for p in _STRATEGY_PRESET_DEFS:
        out.append(
            {
                "id": p["id"],
                "title_zh": p["title_zh"],
                "title_en": p["title_en"],
                "subtitle_zh": p["subtitle_zh"],
                "subtitle_en": p["subtitle_en"],
                "title": p["title_zh"] if zh else p["title_en"],
                "subtitle": p["subtitle_zh"] if zh else p["subtitle_en"],
                "max_depth": p["max_depth"],
                "merge_scatter_threshold": p["merge_scatter_threshold"],
                "media_content_first_naming": p["media_content_first_naming"],
                "sample_tree": list(p["sample_tree_zh"] if zh else p["sample_tree_en"]),
                "sample_rename": p["sample_rename_zh"] if zh else p["sample_rename_en"],
            }
        )
    return out


def build_preset_strategy(
    preset_id: str,
    items: list[dict[str, Any]],
    taxonomy: TaxonomyConfig,
    *,
    lang: str = "zh-CN",
    max_depth: int = 2,
    merge_scatter_threshold: int = 3,
    media_content_first_naming: bool = True,
) -> ClassificationStrategy:
    """Build a ClassificationStrategy for one of the 5 built-in presets with strict depth clamping."""
    key = (preset_id or "").strip().lower()
    preset = next((p for p in _STRATEGY_PRESET_DEFS if p["id"] == key), None)
    if preset is None:
        allowed = ", ".join(p["id"] for p in _STRATEGY_PRESET_DEFS)
        raise ValueError(f"Unknown strategy preset: {preset_id!r}. Allowed: {allowed}")

    output_lang: Language = "en" if str(lang or "zh-CN").lower().startswith("en") else "zh-CN"
    zh = output_lang == "zh-CN"
    eff_depth = max(1, min(4, int(max_depth or preset["max_depth"])))
    if key == "minimal_anti_scatter":
        eff_depth = min(eff_depth, 1)
    eff_scatter = max(1, min(20, int(merge_scatter_threshold or preset["merge_scatter_threshold"])))
    eff_content_first = bool(media_content_first_naming)

    profile = build_folder_profile(items)
    rules: list[StrategyRule] = []
    fallback = "其他文件" if zh else "Other"

    if key == "video_studio":
        rules = [
            StrategyRule(
                id="preset_vs_vid_meeting",
                name="会议演讲视频" if zh else "Meetings & Talks",
                media_kinds=["video"],
                dimension="content_kind",
                match_tags=["会议", "演讲", "访谈", "meeting", "speech", "interview"],
                match_keywords=["会议", "会场", "发布会", "研讨", "演讲", "访谈", "meeting", "conference", "talk"],
                target_folder_template="视频素材/会议演讲" if zh else "Videos/meetings_talks",
                reason="合并会议、演讲与访谈视频到同一主题目录" if zh else "Group meeting, speech, and interview clips.",
            ),
            StrategyRule(
                id="preset_vs_vid_scenic",
                name="风景与航拍" if zh else "Scenic & Aerial",
                media_kinds=["video"],
                dimension="content_kind",
                match_tags=["航拍", "海边", "日落", "风景", "山脉", "夜景", "延时", "旅行", "aerial", "beach", "sunset", "landscape", "mountain", "night", "timelapse", "travel"],
                match_keywords=["航拍", "无人机", "dji", "海边", "日落", "风景", "山", "夜景", "延时", "drone", "aerial", "beach", "sunset"],
                target_folder_template="视频素材/风景与航拍" if zh else "Videos/scenic_aerial",
                reason="航拍、风光、日落与延时视频集中收纳" if zh else "Consolidate aerial, scenic, sunset, and timelapse footage.",
            ),
            StrategyRule(
                id="preset_vs_vid_screen",
                name="录屏与教程" if zh else "Screen & Tutorials",
                media_kinds=["video"],
                dimension="content_kind",
                match_tags=["录屏", "教育学习", "演示文稿", "表格图表", "代码数据", "游戏", "screen_recording", "study", "presentation", "chart", "code", "gaming"],
                match_keywords=["录屏", "屏幕录制", "教程", "演示", "课件", "rpreplay", "screenrecording", "tutorial", "demo"],
                target_folder_template="视频素材/录屏与教程" if zh else "Videos/screen_tutorials",
                reason="软件录屏、图表讲解与课程视频集中管理" if zh else "Group screen recordings, charts, and tutorials.",
            ),
            StrategyRule(
                id="preset_vs_vid_event",
                name="活动记录" if zh else "Events",
                media_kinds=["video"],
                dimension="content_kind",
                match_tags=["活动", "演出", "婚礼庆典", "运动健身", "event", "performance", "celebration", "sports"],
                match_keywords=["活动", "展会", "年会", "演出", "演唱会", "婚礼", "比赛", "event", "wedding", "concert"],
                target_folder_template="视频素材/活动记录" if zh else "Videos/events",
                reason="展会、演出、庆典与运动现场归为活动记录" if zh else "Consolidate events, performances, celebrations, and sports.",
            ),
            StrategyRule(
                id="preset_vs_vid_people",
                name="人物与生活" if zh else "People & Life",
                media_kinds=["video"],
                dimension="content_kind",
                match_tags=["人像", "合影", "亲子", "宠物", "美食", "Vlog", "家居", "portrait", "group", "family", "pet", "food", "vlog", "home"],
                match_keywords=["vlog", "日常", "亲子", "家庭", "宝宝", "宠物", "猫", "狗", "美食", "居家", "family", "pet", "food"],
                target_folder_template="视频素材/人物与生活" if zh else "Videos/people_life",
                reason="人物、亲子、美食与日常 Vlog 统一归档" if zh else "Group portraits, family, food, pets, and daily vlogs.",
            ),
            StrategyRule(
                id="preset_vs_vid_commercial",
                name="商业与素材" if zh else "Commercial & Assets",
                media_kinds=["video"],
                dimension="content_kind",
                match_tags=["产品", "开箱", "科技", "海报", "3D渲染", "设计素材", "汽车交通", "product", "unboxing", "tech", "poster", "render_3d", "design_asset", "vehicle"],
                match_keywords=["产品", "开箱", "测评", "科技", "广告", "素材", "空镜", "unboxing", "product", "commercial"],
                target_folder_template="视频素材/商业与素材" if zh else "Videos/commercial_assets",
                reason="产品、开箱、科技与动效素材集中管理" if zh else "Group product, unboxing, tech, and motion assets.",
            ),
            StrategyRule(
                id="preset_vs_vid_other",
                name="其他视频" if zh else "Other Videos",
                media_kinds=["video"],
                dimension="content_kind",
                target_folder_template="视频素材/其他视频" if zh else "Videos/other_videos",
                reason="其余未匹配主题的视频统一收敛，防止碎片目录" if zh else "Collect remaining videos in one bucket to avoid scatter.",
            ),
            StrategyRule(
                id="preset_vs_img",
                name="图片按主标签" if zh else "Images by Topic",
                media_kinds=["photo", "raw"],
                dimension="content_kind",
                target_folder_template="图片素材/{PrimaryTag}" if zh else "Images/{PrimaryTag}",
                reason="图片按规范主标签归档" if zh else "Group images by canonical tag.",
            ),
            StrategyRule(
                id="preset_vs_audio",
                name="音频素材" if zh else "Audio",
                media_kinds=["audio"],
                dimension="content_kind",
                target_folder_template="音频素材" if zh else "Audio",
                reason="配乐与音效集中管理" if zh else "Keep audio assets together.",
            ),
            StrategyRule(
                id="preset_vs_design",
                name="设计资源" if zh else "Design",
                media_kinds=["design"],
                dimension="content_kind",
                target_folder_template="设计资源" if zh else "Design",
                reason="工程源文件与字体集中存放" if zh else "Keep design files together.",
            ),
            StrategyRule(
                id="preset_vs_doc",
                name="文档资料" if zh else "Documents",
                media_kinds=["document"],
                dimension="content_kind",
                target_folder_template="文档资料" if zh else "Documents",
                reason="脚本与说明文档统一归档" if zh else "Keep docs together.",
            ),
        ]
    elif key == "photo_story":
        rules = [
            StrategyRule(
                id="preset_ps_invoice",
                name="发票与票据" if zh else "Invoices & Receipts",
                media_kinds=["photo", "document"],
                dimension="content_kind",
                match_tags=["发票", "财务", "invoice", "receipt"],
                match_keywords=["发票", "收据", "小票", "账单", "invoice", "receipt"],
                target_folder_template="文档资料/发票" if zh else "Documents/invoice",
                reason="票据集中归档便于报销核对" if zh else "Group receipts & invoices together.",
            ),
            StrategyRule(
                id="preset_ps_screenshot",
                name="屏幕截图" if zh else "Screenshots",
                media_kinds=["photo"],
                dimension="content_kind",
                match_tags=["截图", "screenshot"],
                match_keywords=["screenshot", "截图", "截屏", "snip"],
                target_folder_template="图片素材/截图" if zh else "Images/screenshot",
                reason="截图与实拍照片分离" if zh else "Separate screenshots from camera photos.",
            ),
            StrategyRule(
                id="preset_ps_alpha",
                name="免扣透明素材" if zh else "Cutouts",
                media_kinds=["photo"],
                dimension="alpha",
                has_alpha=True,
                target_folder_template="图片素材/免扣素材" if zh else "Images/cutouts",
                reason="透明背景图片独立归纳" if zh else "Keep transparent cutouts together.",
            ),
            StrategyRule(
                id="preset_ps_raw",
                name="相机 RAW 原片" if zh else "RAW Originals",
                media_kinds=["raw"],
                dimension="content_kind",
                target_folder_template="图片素材/RAW原片" if zh else "Images/RAW",
                reason="RAW 原片单独归档" if zh else "Keep RAW files together.",
            ),
            StrategyRule(
                id="preset_ps_photo",
                name="照片按主题归档" if zh else "Photos by Topic",
                media_kinds=["photo"],
                dimension="content_kind",
                target_folder_template="图片素材/{PrimaryTag}" if zh else "Images/{PrimaryTag}",
                reason="按去重主内容标签归档照片" if zh else "Group photos by canonical topic tag.",
            ),
            StrategyRule(
                id="preset_ps_video",
                name="视频素材" if zh else "Videos",
                media_kinds=["video"],
                dimension="content_kind",
                target_folder_template="视频素材/{PrimaryTag}" if zh else "Videos/{PrimaryTag}",
                reason="视频按主题标签扁平整理" if zh else "Group videos by topic tag.",
            ),
            StrategyRule(
                id="preset_ps_doc",
                name="文档资料" if zh else "Documents",
                media_kinds=["document"],
                dimension="content_kind",
                target_folder_template="文档资料" if zh else "Documents",
                reason="文档集中存放" if zh else "Keep documents together.",
            ),
            StrategyRule(
                id="preset_ps_design",
                name="设计资源" if zh else "Design",
                media_kinds=["design"],
                dimension="content_kind",
                target_folder_template="设计资源" if zh else "Design",
                reason="设计资源集中存放" if zh else "Keep design files together.",
            ),
            StrategyRule(
                id="preset_ps_audio",
                name="音频素材" if zh else "Audio",
                media_kinds=["audio"],
                dimension="content_kind",
                target_folder_template="音频素材" if zh else "Audio",
                reason="音频文件集中存放" if zh else "Keep audio files together.",
            ),
        ]
    elif key == "office_docs":
        rules = [
            StrategyRule(
                id="preset_od_invoice",
                name="发票与财务" if zh else "Invoices",
                media_kinds=["document", "photo"],
                dimension="content_kind",
                match_tags=["发票", "财务", "invoice"],
                match_keywords=["发票", "收据", "报销", "账单", "invoice", "receipt", "fapiao"],
                target_folder_template="文档资料/发票" if zh else "Documents/invoice",
                reason="发票与财务票据统一归档" if zh else "Consolidate invoices and receipts.",
            ),
            StrategyRule(
                id="preset_od_contract",
                name="合同与协议" if zh else "Contracts",
                media_kinds=["document"],
                dimension="content_kind",
                match_tags=["合同", "contract"],
                match_keywords=["合同", "协议", "保密协议", "contract", "agreement", "nda"],
                target_folder_template="文档资料/合同" if zh else "Documents/contract",
                reason="合同与协议集中管理" if zh else "Consolidate contracts and agreements.",
            ),
            StrategyRule(
                id="preset_od_ppt",
                name="演示文稿" if zh else "Presentations",
                media_kinds=["document"],
                dimension="content_kind",
                match_exts=[".ppt", ".pptx", ".odp", ".key"],
                match_tags=["演示文稿", "presentation"],
                target_folder_template="文档资料/演示文稿" if zh else "Documents/presentation",
                reason="幻灯片与汇报材料集中归档" if zh else "Group slides and decks.",
            ),
            StrategyRule(
                id="preset_od_sheet",
                name="表格台账" if zh else "Spreadsheets",
                media_kinds=["document", "code_data"],
                dimension="content_kind",
                match_exts=[".xls", ".xlsx", ".csv", ".ods"],
                match_tags=["表格台账", "spreadsheet"],
                target_folder_template="文档资料/表格台账" if zh else "Documents/spreadsheet",
                reason="表格、报表与台账集中管理" if zh else "Group spreadsheets and ledgers.",
            ),
            StrategyRule(
                id="preset_od_cert",
                name="证件证书" if zh else "Certificates",
                media_kinds=["document", "photo"],
                dimension="content_kind",
                match_tags=["证件", "certificate"],
                match_keywords=["身份证", "护照", "执照", "证书", "passport", "license", "certificate"],
                target_folder_template="文档资料/证件" if zh else "Documents/certificate",
                reason="证件与资质扫描件独立收纳" if zh else "Keep IDs and certificates together.",
            ),
            StrategyRule(
                id="preset_od_screenshot",
                name="截图资料" if zh else "Screenshots",
                media_kinds=["photo"],
                dimension="content_kind",
                match_tags=["截图", "screenshot"],
                match_keywords=["截图", "截屏", "screenshot", "snip"],
                target_folder_template="图片素材/截图" if zh else "Images/screenshot",
                reason="截图单独归类" if zh else "Separate screenshots from photos.",
            ),
            StrategyRule(
                id="preset_od_doc_rest",
                name="其他办公文档" if zh else "General Documents",
                media_kinds=["document"],
                dimension="content_kind",
                target_folder_template="文档资料/{PrimaryTag}" if zh else "Documents/{PrimaryTag}",
                reason="其余文档按主标签归纳" if zh else "Group remaining documents by primary tag.",
            ),
            StrategyRule(
                id="preset_od_img",
                name="图片素材" if zh else "Images",
                media_kinds=["photo", "raw"],
                dimension="content_kind",
                target_folder_template="图片素材" if zh else "Images",
                reason="非票据图片统一存放" if zh else "Keep general images together.",
            ),
            StrategyRule(
                id="preset_od_vid",
                name="视频素材" if zh else "Videos",
                media_kinds=["video"],
                dimension="content_kind",
                target_folder_template="视频素材" if zh else "Videos",
                reason="视频统一归档" if zh else "Keep videos together.",
            ),
            StrategyRule(
                id="preset_od_audio",
                name="音频素材" if zh else "Audio",
                media_kinds=["audio"],
                dimension="content_kind",
                target_folder_template="音频素材" if zh else "Audio",
                reason="音频统一归档" if zh else "Keep audio together.",
            ),
        ]
    elif key == "minimal_anti_scatter":
        rules = [
            StrategyRule(
                id="preset_min_vid",
                name="视频素材" if zh else "Videos",
                media_kinds=["video"],
                dimension="content_kind",
                target_folder_template="视频素材" if zh else "Videos",
                reason="所有视频统一归入一级目录" if zh else "All videos in one top-level folder.",
            ),
            StrategyRule(
                id="preset_min_img",
                name="图片素材" if zh else "Images",
                media_kinds=["photo", "raw"],
                dimension="content_kind",
                target_folder_template="图片素材" if zh else "Images",
                reason="所有图片统一归入一级目录" if zh else "All images in one top-level folder.",
            ),
            StrategyRule(
                id="preset_min_doc",
                name="文档资料" if zh else "Documents",
                media_kinds=["document"],
                dimension="content_kind",
                target_folder_template="文档资料" if zh else "Documents",
                reason="所有文档统一归入一级目录" if zh else "All documents in one top-level folder.",
            ),
            StrategyRule(
                id="preset_min_design",
                name="设计资源" if zh else "Design",
                media_kinds=["design"],
                dimension="content_kind",
                target_folder_template="设计资源" if zh else "Design",
                reason="所有设计文件统一归入一级目录" if zh else "All design files in one top-level folder.",
            ),
            StrategyRule(
                id="preset_min_audio",
                name="音频素材" if zh else "Audio",
                media_kinds=["audio"],
                dimension="content_kind",
                target_folder_template="音频素材" if zh else "Audio",
                reason="所有音频统一归入一级目录" if zh else "All audio files in one top-level folder.",
            ),
            StrategyRule(
                id="preset_min_arch",
                name="软件与压缩包" if zh else "Archives & Installers",
                media_kinds=["archive_installer"],
                dimension="content_kind",
                target_folder_template="软件与压缩包" if zh else "Archives_Installers",
                reason="安装包与压缩包集中收纳" if zh else "All installers and archives together.",
            ),
        ]
    else:  # media_size_fast
        rules = [
            StrategyRule(
                id="preset_ms_vid_large",
                name="大体积视频原片 (>500MB)" if zh else "Large Videos (>500MB)",
                media_kinds=["video"],
                dimension="size",
                min_size_mb=500.0,
                target_folder_template="视频素材/大原片(500MB以上)" if zh else "Videos/Large_Over500MB",
                reason="优先分离大体积原片" if zh else "Isolate >500MB master video files.",
            ),
            StrategyRule(
                id="preset_ms_vid_mid",
                name="中型视频片段 (100-500MB)" if zh else "Medium Videos (100-500MB)",
                media_kinds=["video"],
                dimension="size",
                min_size_mb=100.0,
                max_size_mb=500.0,
                target_folder_template="视频素材/中型片段" if zh else "Videos/Medium_Clips",
                reason="中等体积视频单独收纳" if zh else "Group medium 100-500MB clips.",
            ),
            StrategyRule(
                id="preset_ms_vid_small",
                name="常规视频片段 (<100MB)" if zh else "Standard Videos (<100MB)",
                media_kinds=["video"],
                dimension="size",
                max_size_mb=100.0,
                target_folder_template="视频素材/常规片段" if zh else "Videos/Standard_Clips",
                reason="轻量视频集中收纳" if zh else "Group clips <=100MB.",
            ),
            StrategyRule(
                id="preset_ms_img_large",
                name="高清大图 (>=10MB)" if zh else "Large Images (>=10MB)",
                media_kinds=["photo", "raw"],
                dimension="size",
                min_size_mb=10.0,
                target_folder_template="图片素材/高清大图" if zh else "Images/Large_Images",
                reason="高像素/RAW大图单独管理" if zh else "Separate >=10MB high-res/RAW images.",
            ),
            StrategyRule(
                id="preset_ms_img_std",
                name="常规图片" if zh else "Standard Images",
                media_kinds=["photo", "raw"],
                dimension="content_kind",
                target_folder_template="图片素材" if zh else "Images",
                reason="常规图片扁平归档" if zh else "Flat bucket for regular images.",
            ),
            StrategyRule(
                id="preset_ms_doc_large",
                name="大型文档 (>=20MB)" if zh else "Large Documents (>=20MB)",
                media_kinds=["document"],
                dimension="size",
                min_size_mb=20.0,
                target_folder_template="文档资料/大型资料" if zh else "Documents/Large_Docs",
                reason="大型 PDF/PPT 独立存放" if zh else "Separate >=20MB heavy documents.",
            ),
            StrategyRule(
                id="preset_ms_doc_std",
                name="文档资料" if zh else "Documents",
                media_kinds=["document"],
                dimension="content_kind",
                target_folder_template="文档资料" if zh else "Documents",
                reason="文档资料统一归档" if zh else "Flat bucket for standard documents.",
            ),
            StrategyRule(
                id="preset_ms_arch",
                name="软件与压缩包" if zh else "Archives & Installers",
                media_kinds=["archive_installer"],
                dimension="content_kind",
                target_folder_template="软件与压缩包" if zh else "Archives_Installers",
                reason="压缩包与安装包集中清理" if zh else "Group archives & installers for cleanup.",
            ),
            StrategyRule(
                id="preset_ms_design",
                name="设计资源" if zh else "Design",
                media_kinds=["design"],
                dimension="content_kind",
                target_folder_template="设计资源" if zh else "Design",
                reason="设计文件集中归档" if zh else "Keep design files together.",
            ),
            StrategyRule(
                id="preset_ms_audio",
                name="音频素材" if zh else "Audio",
                media_kinds=["audio"],
                dimension="content_kind",
                target_folder_template="音频素材" if zh else "Audio",
                reason="音频素材集中归档" if zh else "Keep audio files together.",
            ),
        ]

    strat = ClassificationStrategy(
        id=f"strat_preset_{key}_{uuid.uuid4().hex[:6]}",
        title=preset["title_zh"] if zh else preset["title_en"],
        summary=preset["subtitle_zh"] if zh else preset["subtitle_en"],
        rationale=(
            f"预设「{preset['title_zh']}」（层级上限 {eff_depth} 级，零散合并阈值 <{eff_scatter} 个，内容优先命名={'开启' if eff_content_first else '关闭'}）。"
            if zh
            else f"Preset '{preset['title_en']}' (max_depth={eff_depth}, merge_scatter_threshold={eff_scatter}, content_first_naming={eff_content_first})."
        ),
        source="heuristic",
        generated_at=utc_now_iso(),
        model_used="",
        user_instructions=[],
        recommend_rename=False,
        recommend_archive_mode="in_place",
        rules=rules,
        fallback_folder=fallback,
        preset_id=key,
        max_depth=eff_depth,
        merge_scatter_threshold=eff_scatter,
        media_content_first_naming=eff_content_first,
    )
    _ = taxonomy  # reserved for future category-aware preset customization
    strat = _clamp_strategy_rules(strat)
    return _hydrate_strategy_groups(strat, profile, output_lang)


def build_heuristic_strategy(
    items: list[dict[str, Any]],
    *,
    output_lang: Language = "zh-CN",
    volume: dict[str, Any] | None = None,
    instruction: str = "",
    max_depth: int = 2,
    merge_scatter_threshold: int = 3,
    media_content_first_naming: bool = True,
) -> ClassificationStrategy:
    """Offline fallback strategy generator inspecting real media proportions, date span, size skew, and visual traits."""
    profile = build_folder_profile(items, volume=volume)
    zh = output_lang == "zh-CN"
    mg_stats: dict[str, dict[str, Any]] = profile["media_groups"]
    traits: dict[str, Any] = profile["traits"]
    total_items = int(profile["total_items"])
    total_human = str(profile["total_size_human"])

    rules: list[StrategyRule] = []
    groups: list[MediaGroupSummary] = []
    rationale_bits: list[str] = []

    if total_items == 0:
        rules = [
            StrategyRule(
                id="rule_video_default",
                name="视频素材归档" if zh else "Video Assets",
                media_kinds=["video"],
                dimension="time",
                target_folder_template="视频素材/{YYYY-MM}" if zh else "Videos/{YYYY-MM}",
                reason="按年月归类视频素材" if zh else "Group videos by year-month",
            ),
            StrategyRule(
                id="rule_image_default",
                name="图片素材归档" if zh else "Image Assets",
                media_kinds=["photo", "raw"],
                dimension="content_kind",
                target_folder_template="图片素材/{Subcategory}/{YYYY-MM}" if zh else "Images/{Subcategory}/{YYYY-MM}",
                reason="按内容与时间归类图片" if zh else "Group images by content and month",
            ),
            StrategyRule(
                id="rule_doc_default",
                name="文档资料归档" if zh else "Documents",
                media_kinds=["document"],
                dimension="content_kind",
                target_folder_template="文档资料/{Subcategory}" if zh else "Documents/{Subcategory}",
                reason="按用途归类文档" if zh else "Group documents by purpose",
            ),
            StrategyRule(
                id="rule_design_default",
                name="设计资源归档" if zh else "Design Resources",
                media_kinds=["design"],
                dimension="content_kind",
                target_folder_template="设计素材/{Subcategory}" if zh else "Design/{Subcategory}",
                reason="按设计素材类型归类" if zh else "Group design assets by kind",
            ),
            StrategyRule(
                id="rule_audio_default",
                name="音频素材归档" if zh else "Audio Assets",
                media_kinds=["audio"],
                dimension="content_kind",
                target_folder_template="音频素材/{Subcategory}" if zh else "Audio/{Subcategory}",
                reason="按音频类型归类" if zh else "Group audio by kind",
            ),
        ]
        groups = [
            MediaGroupSummary(
                media_group="video",
                count=0,
                total_bytes=0,
                dimension_label="按年月时间" if zh else "By Year-Month",
                folder_pattern="视频素材/{YYYY-MM}" if zh else "Videos/{YYYY-MM}",
                rationale="默认视频按拍摄/修改年月分目录" if zh else "Default chronological grouping for videos",
            ),
            MediaGroupSummary(
                media_group="image",
                count=0,
                total_bytes=0,
                dimension_label="按内容+时间" if zh else "By Content & Month",
                folder_pattern="图片素材/{Subcategory}/{YYYY-MM}" if zh else "Images/{Subcategory}/{YYYY-MM}",
                rationale="默认图片按内容主题与年月归档" if zh else "Default topic + month grouping for images",
            ),
            MediaGroupSummary(
                media_group="document",
                count=0,
                total_bytes=0,
                dimension_label="按内容主题" if zh else "By Topic",
                folder_pattern="文档资料/{Subcategory}" if zh else "Documents/{Subcategory}",
                rationale="默认文档按子类别清晰收纳" if zh else "Default topic grouping for documents",
            ),
        ]
        strat = ClassificationStrategy(
            title="标准离线整理策略" if zh else "Standard Offline Strategy",
            summary="当前尚未扫描到文件，提供通用分大类整理模板。" if zh else "No files scanned yet; providing a clean default multi-media strategy.",
            rationale="按视频、图片、文档、设计、音频大类清晰分区，默认不重命名且原地整理。" if zh else "Separates major media types cleanly without renaming files by default.",
            source="heuristic",
            recommend_rename=False,
            recommend_archive_mode="in_place",
            groups=groups,
            rules=rules,
            fallback_folder="其他未归类" if zh else "Other_Unsorted",
            max_depth=max(1, min(4, int(max_depth or 2))),
            merge_scatter_threshold=max(1, min(20, int(merge_scatter_threshold or 3))),
            media_content_first_naming=bool(media_content_first_naming),
        )
        strat = _clamp_strategy_rules(strat)
        return _apply_heuristic_instruction(strat, instruction, profile, output_lang) if instruction.strip() else strat

    # High-priority cross-media finance/invoice/contract rule if invoices/contracts detected
    if traits.get("invoice_like_count", 0) > 0:
        rules.append(
            StrategyRule(
                id="rule_finance_invoices",
                name="财务发票与合同" if zh else "Invoices & Contracts",
                media_kinds=["document", "photo"],
                dimension="content_kind",
                match_keywords=["发票", "票据", "收据", "报销", "合同", "协议", "invoice", "receipt", "contract", "fapiao"],
                match_tags=["发票", "财务", "合同", "票据", "invoice", "receipt", "contract"],
                target_folder_template="财务与资料/发票合同/{YYYY}" if zh else "Finance_Docs/Invoices_Contracts/{YYYY}",
                reason="发票、收据与合同跨格式集中按年份归档，方便报销审计" if zh else "Consolidate PDF & photo invoices/contracts by year for easy accounting.",
            )
        )
        rationale_bits.append(
            f"检测到 {traits['invoice_like_count']} 份发票/合同相关文件，优先集中归入年份财务夹"
            if zh
            else f"Detected {traits['invoice_like_count']} invoice/contract files; consolidated by year."
        )

    # 1. Video group
    if "video" in mg_stats:
        vs = mg_stats["video"]
        v_large = vs["size_buckets"].get(">500MB", 0)
        v_small = vs["count"] - v_large
        v_orients = vs["orientations"]
        has_portrait = v_orients.get("portrait", 0) > 0
        has_landscape = v_orients.get("landscape", 0) > 0 or v_orients.get("ultrawide", 0) > 0
        has_4k = vs["resolutions"].get("4K+", 0) > 0
        multi_time = vs["year_count"] >= 2 or vs["month_count"] >= 3

        if v_large > 0 and v_small > 0:
            large_tmpl = "视频素材/大体积原片(500MB以上)/{YYYY}" if zh else "Videos/Large_Footage_Over500MB/{YYYY}"
            small_tmpl = (
                "视频素材/常规片段/{YYYY-MM}" if (zh and multi_time)
                else ("视频素材/常规片段/{Subcategory}" if zh else ("Videos/Standard_Clips/{YYYY-MM}" if multi_time else "Videos/Standard_Clips/{Subcategory}"))
            )
            rules.append(
                StrategyRule(
                    id="rule_video_large",
                    name="大体积视频原片 (>500MB)" if zh else "Large Video Footage (>500MB)",
                    media_kinds=["video"],
                    dimension="size",
                    min_size_mb=500.0,
                    target_folder_template=large_tmpl,
                    reason="超过 500MB 的大原片单独分流，便于外盘冷备与剪辑检索" if zh else "Separate >500MB master footage for archival and editing performance.",
                )
            )
            if has_portrait:
                rules.append(
                    StrategyRule(
                        id="rule_video_portrait",
                        name="竖屏短视频" if zh else "Vertical Short Clips",
                        media_kinds=["video"],
                        dimension="orientation",
                        max_size_mb=500.0,
                        orientation="portrait",
                        target_folder_template="视频素材/竖屏短视频/{YYYY-MM}" if zh else "Videos/Vertical_Clips/{YYYY-MM}",
                        reason="竖屏片段单独归类，方便短视频剪辑复用" if zh else "Group vertical clips separately for short-form editing.",
                    )
                )
            rules.append(
                StrategyRule(
                    id="rule_video_regular",
                    name="常规视频片段" if zh else "Standard Video Clips",
                    media_kinds=["video"],
                    dimension="mixed" if multi_time else "size",
                    max_size_mb=500.0,
                    target_folder_template=small_tmpl,
                    reason="500MB 以内常规片段按时间/用途整理" if zh else "Organize standard clips <=500MB chronologically.",
                )
            )
            dim_lbl = "按体积大小 + 时间" if zh else "By Size + Date"
            pat = f"{large_tmpl} / {small_tmpl}"
            v_rat = (
                f"共 {vs['count']} 个视频（{_fmt_bytes_human(vs['total_bytes'])}），含 {v_large} 个 >500MB 大体积原片，按体积分层避免大文件与零碎短片混杂。"
                if zh
                else f"{vs['count']} videos ({_fmt_bytes_human(vs['total_bytes'])}) with {v_large} large (>500MB) files; split by size tier."
            )
        elif has_portrait and has_landscape:
            rules.append(
                StrategyRule(
                    id="rule_video_portrait",
                    name="竖屏视频素材" if zh else "Vertical Videos",
                    media_kinds=["video"],
                    dimension="orientation",
                    orientation="portrait",
                    target_folder_template="视频素材/竖屏/{YYYY-MM}" if zh else "Videos/Portrait/{YYYY-MM}",
                    reason="竖屏素材独立归档" if zh else "Group portrait videos separately.",
                )
            )
            rules.append(
                StrategyRule(
                    id="rule_video_landscape",
                    name="横屏视频素材" if zh else "Landscape Videos",
                    media_kinds=["video"],
                    dimension="orientation",
                    target_folder_template="视频素材/横屏/{YYYY-MM}" if zh else "Videos/Landscape/{YYYY-MM}",
                    reason="横屏视频按年月归档" if zh else "Group landscape videos by month.",
                )
            )
            dim_lbl = "按横竖屏 + 年月" if zh else "By Orientation + Date"
            pat = "视频素材/{Orientation}/{YYYY-MM}" if zh else "Videos/{Orientation}/{YYYY-MM}"
            v_rat = (
                f"共 {vs['count']} 个视频，同时包含横屏与竖屏素材，按画幅方向分流后再按年月归纳。"
                if zh
                else f"{vs['count']} videos mixing landscape and portrait orientations; split by orientation and month."
            )
        elif has_4k and vs["count"] >= 3:
            rules.append(
                StrategyRule(
                    id="rule_video_res",
                    name="视频按清晰度与时间归档" if zh else "Videos by Resolution & Date",
                    media_kinds=["video"],
                    dimension="resolution",
                    target_folder_template="视频素材/{Resolution}/{YYYY-MM}" if zh else "Videos/{Resolution}/{YYYY-MM}",
                    reason="检测到 4K 高清视频，按清晰度等级与年月整理" if zh else "4K footage detected; group by resolution tier and month.",
                )
            )
            dim_lbl = "按清晰度 + 年月" if zh else "By Resolution + Date"
            pat = "视频素材/{Resolution}/{YYYY-MM}" if zh else "Videos/{Resolution}/{YYYY-MM}"
            v_rat = (
                f"共 {vs['count']} 个视频，含 4K 高清原片，按清晰度分层便于剪辑挑选。"
                if zh
                else f"{vs['count']} videos including 4K footage; grouped by resolution tier."
            )
        elif multi_time:
            tmpl = "视频素材/{YYYY}/{YYYY-MM}" if vs["year_count"] >= 2 else "视频素材/{YYYY-MM}"
            if not zh:
                tmpl = "Videos/{YYYY}/{YYYY-MM}" if vs["year_count"] >= 2 else "Videos/{YYYY-MM}"
            rules.append(
                StrategyRule(
                    id="rule_video_time",
                    name="视频按拍摄时间归档" if zh else "Videos by Date",
                    media_kinds=["video"],
                    dimension="time",
                    target_folder_template=tmpl,
                    reason="时间跨度较广，按时间轴顺序整理最清晰" if zh else "Spans multiple periods; chronological layout is clearest.",
                )
            )
            dim_lbl = "按拍摄/修改时间" if zh else "By Date"
            pat = tmpl
            v_rat = (
                f"共 {vs['count']} 个视频（跨越 {vs['month_count']} 个月份），按时间维度整理最直观。"
                if zh
                else f"{vs['count']} videos across {vs['month_count']} months; organized chronologically."
            )
        else:
            tmpl = "视频素材/{Subcategory}" if zh else "Videos/{Subcategory}"
            rules.append(
                StrategyRule(
                    id="rule_video_kind",
                    name="视频按内容分类" if zh else "Videos by Content",
                    media_kinds=["video"],
                    dimension="content_kind",
                    target_folder_template=tmpl,
                    reason="按视频内容用途扁平分类" if zh else "Organize videos cleanly by content subcategory.",
                )
            )
            dim_lbl = "按内容主题" if zh else "By Content"
            pat = tmpl
            v_rat = (
                f"共 {vs['count']} 个视频（{_fmt_bytes_human(vs['total_bytes'])}），时间集中，直接按内容分类最易查找。"
                if zh
                else f"{vs['count']} videos ({_fmt_bytes_human(vs['total_bytes'])}); grouped by content topic."
            )

        groups.append(
            MediaGroupSummary(
                media_group="video",
                count=vs["count"],
                total_bytes=vs["total_bytes"],
                dimension_label=dim_lbl,
                folder_pattern=pat,
                rationale=v_rat,
            )
        )
        rationale_bits.append(v_rat)

    # 2. Image group
    if "image" in mg_stats:
        ims = mg_stats["image"]
        has_alpha = ims["alpha_count"] > 0
        has_raw = traits.get("raw_count", 0) > 0
        has_screenshots = traits.get("screenshot_like_count", 0) > 0
        multi_time = ims["year_count"] >= 2 or ims["month_count"] >= 3
        pats: list[str] = []

        if has_alpha:
            a_tmpl = "图片素材/免扣透明素材" if zh else "Images/Transparent_Cutouts"
            rules.append(
                StrategyRule(
                    id="rule_image_alpha",
                    name="免扣透明通道素材" if zh else "Transparent Alpha Cutouts",
                    media_kinds=["photo", "raw"],
                    dimension="alpha",
                    has_alpha=True,
                    target_folder_template=a_tmpl,
                    reason="含透明背景通道，单独收纳为免扣设计素材" if zh else "Isolate images with alpha channel for design reuse.",
                )
            )
            pats.append(a_tmpl)

        if has_raw:
            r_tmpl = "图片素材/RAW原片/{YYYY-MM}" if zh else "Images/RAW_Originals/{YYYY-MM}"
            rules.append(
                StrategyRule(
                    id="rule_image_raw",
                    name="相机 RAW 原片" if zh else "Camera RAW Originals",
                    media_kinds=["raw"],
                    dimension="time",
                    target_folder_template=r_tmpl,
                    reason="相机 RAW 原片独立归档，避免与成片混放" if zh else "Separate camera RAW originals from processed images.",
                )
            )
            pats.append(r_tmpl)

        if has_screenshots:
            s_tmpl = "图片素材/截图与录屏/{YYYY-MM}" if zh else "Images/Screenshots/{YYYY-MM}"
            rules.append(
                StrategyRule(
                    id="rule_image_screenshots",
                    name="屏幕截图" if zh else "Screenshots",
                    media_kinds=["photo"],
                    dimension="content_kind",
                    match_keywords=["screenshot", "screen shot", "屏幕截图", "截屏", "截图", "snip"],
                    match_tags=["截图", "screenshots", "screenshot"],
                    target_folder_template=s_tmpl,
                    reason="截图信息时效性强，按年月单独整理" if zh else "Group screenshots by month separately from photos.",
                )
            )
            pats.append(s_tmpl)

        base_img_tmpl = (
            "图片素材/{Subcategory}/{YYYY-MM}" if (zh and multi_time)
            else ("图片素材/{Subcategory}" if zh else ("Images/{Subcategory}/{YYYY-MM}" if multi_time else "Images/{Subcategory}"))
        )
        rules.append(
            StrategyRule(
                id="rule_image_general",
                name="图片按主题归档" if zh else "Images by Topic",
                media_kinds=["photo", "raw"],
                dimension="mixed" if multi_time else "content_kind",
                target_folder_template=base_img_tmpl,
                reason="其余图片按识别主题" + ("与年月" if multi_time else "") + "清晰归档"
                if zh
                else "Organize remaining images by recognized content" + (" and month." if multi_time else "."),
            )
        )
        pats.append(base_img_tmpl)

        trait_notes: list[str] = []
        if has_alpha:
            trait_notes.append(f"{ims['alpha_count']} 张透明免扣图" if zh else f"{ims['alpha_count']} transparent cutouts")
        if has_raw:
            trait_notes.append(f"{traits['raw_count']} 张 RAW 原片" if zh else f"{traits['raw_count']} RAW originals")
        if has_screenshots:
            trait_notes.append(f"{traits['screenshot_like_count']} 张截图" if zh else f"{traits['screenshot_like_count']} screenshots")

        dim_lbl = (
            "按透明通道 + 内容主题" + (" + 年月" if multi_time else "")
            if (zh and has_alpha)
            else (("按内容主题 + 年月" if multi_time else "按内容主题") if zh else ("By Alpha + Topic" if has_alpha else ("By Topic + Date" if multi_time else "By Topic")))
        )
        i_rat = (
            f"共 {ims['count']} 张图片（{_fmt_bytes_human(ims['total_bytes'])}）"
            + (f"，含 {'、'.join(trait_notes)}，优先按特征分流再按内容归纳。" if trait_notes else "，按内容主题清晰归档。")
            if zh
            else f"{ims['count']} images ({_fmt_bytes_human(ims['total_bytes'])})"
            + (f" including {', '.join(trait_notes)}; separated by visual traits and topic." if trait_notes else "; grouped by content topic.")
        )
        groups.append(
            MediaGroupSummary(
                media_group="image",
                count=ims["count"],
                total_bytes=ims["total_bytes"],
                dimension_label=dim_lbl,
                folder_pattern=" / ".join(pats[:2]),
                rationale=i_rat,
            )
        )
        rationale_bits.append(i_rat)

    # 3. Document group
    if "document" in mg_stats:
        ds = mg_stats["document"]
        multi_year = ds["year_count"] >= 2
        doc_tmpl = (
            "文档资料/{Subcategory}/{YYYY}" if (zh and multi_year)
            else ("文档资料/{Subcategory}" if zh else ("Documents/{Subcategory}/{YYYY}" if multi_year else "Documents/{Subcategory}"))
        )
        rules.append(
            StrategyRule(
                id="rule_doc_general",
                name="文档资料按用途分类" if zh else "Documents by Purpose",
                media_kinds=["document"],
                dimension="mixed" if multi_year else "content_kind",
                target_folder_template=doc_tmpl,
                reason="文档按用途子类别归纳" + ("并按年份分层" if multi_year else "")
                if zh
                else "Organize documents by subcategory" + (" and year." if multi_year else "."),
            )
        )
        d_rat = (
            f"共 {ds['count']} 份文档（{_fmt_bytes_human(ds['total_bytes'])}），按业务用途分夹"
            + ("并按年份归档。" if multi_year else "，扁平清晰便于检索。")
            if zh
            else f"{ds['count']} documents ({_fmt_bytes_human(ds['total_bytes'])}); grouped by document purpose"
            + (" and year." if multi_year else ".")
        )
        groups.append(
            MediaGroupSummary(
                media_group="document",
                count=ds["count"],
                total_bytes=ds["total_bytes"],
                dimension_label=("按用途 + 年份" if multi_year else "按用途主题") if zh else ("By Purpose + Year" if multi_year else "By Purpose"),
                folder_pattern=doc_tmpl,
                rationale=d_rat,
            )
        )
        rationale_bits.append(d_rat)

    # 4. Design group
    if "design" in mg_stats:
        des = mg_stats["design"]
        rules.append(
            StrategyRule(
                id="rule_design_fonts",
                name="字体文件" if zh else "Fonts",
                media_kinds=["design"],
                dimension="content_kind",
                match_exts=[".ttf", ".otf", ".woff", ".woff2", ".ttc"],
                target_folder_template="设计素材/字体" if zh else "Design/Fonts",
                reason="字体按专用目录集中存放" if zh else "Keep font files together.",
            )
        )
        rules.append(
            StrategyRule(
                id="rule_design_luts",
                name="调色 LUT 预设" if zh else "Color LUTs",
                media_kinds=["design"],
                dimension="content_kind",
                match_exts=[".cube", ".3dl", ".look"],
                target_folder_template="设计素材/调色LUT" if zh else "Design/LUTs",
                reason="调色预设集中存放" if zh else "Keep LUT presets together.",
            )
        )
        des_tmpl = "设计素材/{Subcategory}" if zh else "Design/{Subcategory}"
        rules.append(
            StrategyRule(
                id="rule_design_general",
                name="设计源文件与素材" if zh else "Design Assets",
                media_kinds=["design"],
                dimension="content_kind",
                target_folder_template=des_tmpl,
                reason="按设计素材子类整理" if zh else "Group remaining design files by subcategory.",
            )
        )
        des_rat = (
            f"共 {des['count']} 个设计资源（{_fmt_bytes_human(des['total_bytes'])}），按字体/LUT/源文件清晰分离。"
            if zh
            else f"{des['count']} design assets ({_fmt_bytes_human(des['total_bytes'])}); split by fonts, LUTs, and source files."
        )
        groups.append(
            MediaGroupSummary(
                media_group="design",
                count=des["count"],
                total_bytes=des["total_bytes"],
                dimension_label="按素材类型" if zh else "By Asset Type",
                folder_pattern=des_tmpl,
                rationale=des_rat,
            )
        )

    # 5. Audio group
    if "audio" in mg_stats:
        aus = mg_stats["audio"]
        au_tmpl = "音频素材/{Subcategory}" if zh else "Audio/{Subcategory}"
        rules.append(
            StrategyRule(
                id="rule_audio_general",
                name="音频素材分类" if zh else "Audio Assets",
                media_kinds=["audio"],
                dimension="content_kind",
                target_folder_template=au_tmpl,
                reason="音乐、音效与语音按子类别分离" if zh else "Separate music, SFX, and voice recordings.",
            )
        )
        groups.append(
            MediaGroupSummary(
                media_group="audio",
                count=aus["count"],
                total_bytes=aus["total_bytes"],
                dimension_label="按音频用途" if zh else "By Audio Type",
                folder_pattern=au_tmpl,
                rationale=f"共 {aus['count']} 个音频文件（{_fmt_bytes_human(aus['total_bytes'])}），按音乐/音效/人声分类。"
                if zh
                else f"{aus['count']} audio files ({_fmt_bytes_human(aus['total_bytes'])}); split by music/SFX/voice.",
            )
        )

    # 6. Other group (ebooks, code_data, archive_installer, other)
    if "other" in mg_stats:
        ots = mg_stats["other"]
        rules.append(
            StrategyRule(
                id="rule_other_archives",
                name="压缩包与安装包" if zh else "Archives & Installers",
                media_kinds=["archive_installer"],
                dimension="content_kind",
                target_folder_template="软件与压缩包/{Subcategory}" if zh else "Archives_Installers/{Subcategory}",
                reason="安装包与压缩包集中管理" if zh else "Group archives and installers separately.",
            )
        )
        rules.append(
            StrategyRule(
                id="rule_other_code",
                name="代码与数据集" if zh else "Code & Data",
                media_kinds=["code_data"],
                dimension="content_kind",
                target_folder_template="代码与数据/{Subcategory}" if zh else "Code_Data/{Subcategory}",
                reason="脚本与结构化数据独立收纳" if zh else "Group scripts and datasets cleanly.",
            )
        )
        rules.append(
            StrategyRule(
                id="rule_other_ebooks",
                name="电子书与漫画" if zh else "Ebooks",
                media_kinds=["ebook"],
                dimension="content_kind",
                target_folder_template="电子书/{Subcategory}" if zh else "Ebooks/{Subcategory}",
                reason="电子书独立归档" if zh else "Group ebooks together.",
            )
        )
        groups.append(
            MediaGroupSummary(
                media_group="other",
                count=ots["count"],
                total_bytes=ots["total_bytes"],
                dimension_label="按文件类别" if zh else "By File Kind",
                folder_pattern="软件与压缩包 / 代码与数据 / 电子书" if zh else "Archives / Code_Data / Ebooks",
                rationale=f"共 {ots['count']} 个其他文件（{_fmt_bytes_human(ots['total_bytes'])}），按压缩包/代码/电子书分别收纳。"
                if zh
                else f"{ots['count']} other files ({_fmt_bytes_human(ots['total_bytes'])}); separated by file kind.",
            )
        )

    dominant_grp = max(mg_stats.keys(), key=lambda g: mg_stats[g]["count"])
    dom_zh, dom_en = _MEDIA_GROUP_LABELS[dominant_grp]  # type: ignore[index]
    vol_label = str((volume or {}).get("label") or "").strip()
    vol_prefix = f"[{vol_label}] " if vol_label else ""

    title = (
        f"{vol_prefix}智能启发式定制方案（以{dom_zh}为主）"
        if zh
        else f"{vol_prefix}Adaptive Heuristic Plan ({dom_en}-Focused)"
    )
    summary = (
        f"共分析 {total_items} 个文件（{total_human}），涵盖 {len(groups)} 个媒体大类，生成 {len(rules)} 条可执行归档规则。"
        if zh
        else f"Analyzed {total_items} files ({total_human}) across {len(groups)} media groups with {len(rules)} routing rules."
    )
    rationale = " ".join(rationale_bits) if rationale_bits else summary

    strategy = ClassificationStrategy(
        title=title,
        summary=summary,
        rationale=rationale,
        source="heuristic",
        generated_at=utc_now_iso(),
        model_used="",
        user_instructions=[],
        recommend_rename=False,
        recommend_archive_mode="in_place",
        groups=groups,
        rules=rules,
        fallback_folder="其他未归类" if zh else "Other_Unsorted",
        max_depth=max(1, min(4, int(max_depth or 2))),
        merge_scatter_threshold=max(1, min(20, int(merge_scatter_threshold or 3))),
        media_content_first_naming=bool(media_content_first_naming),
    )
    strategy = _clamp_strategy_rules(strategy)
    if instruction.strip():
        return _apply_heuristic_instruction(strategy, instruction, profile, output_lang)
    return strategy


def _build_strategy_system_prompt(
    output_lang: Language,
    *,
    is_refinement: bool = False,
    max_depth: int = 2,
    merge_scatter_threshold: int = 3,
    media_content_first_naming: bool = True,
) -> str:
    lang_desc = "Simplified Chinese (简体中文)" if output_lang == "zh-CN" else "concise English"
    task_desc = (
        "Revise the existing ClassificationStrategy JSON minimally according to the user's natural-language instruction."
        if is_refinement
        else "Design a tailored, practical ClassificationStrategy JSON based strictly on the folder's real media profile."
    )
    depth = max(1, min(4, int(max_depth or 2)))
    scatter = max(1, min(20, int(merge_scatter_threshold or 3)))
    naming_hint = (
        "For photos and videos, whenever rename_template is set, ALWAYS place the canonical content tag FIRST and date LAST (e.g. {PrimaryTag}_{Stem}_{YYYY}{MM}{DD}), never date-first."
        if media_content_first_naming
        else "Follow the user's requested rename ordering."
    )
    return (
        f"You are Zhengli's offline local file-organization strategist (Qwen4). {task_desc}\n"
        f"Return ONLY ONE valid raw JSON object (no markdown fences, no commentary). Write human-readable text in {lang_desc}.\n"
        "Supported path template tokens: {YYYY}, {YYYY-MM}, {Quarter}, {SizeTier}, {Orientation}, {Resolution}, {Ext}, {Category}, {Subcategory}, {PrimaryTag}, {Parent}, {Stem}.\n"
        "Constraints:\n"
        "1. Every target_folder_template must be Windows NTFS safe (no < > : \" | ? * characters; use words like 500MB以上 / Over500MB instead of >500MB).\n"
        f"2. Strictly obey folder depth max_depth <= {depth} segments! NEVER create deeply nested over-fragmented folders; merge sparse/scattered files (<{scatter} items) under their parent media folder.\n"
        "3. Use canonical, deduplicated content tags (e.g. '会议' instead of '多人会议/会场/会议室', '海边' instead of '海滩/海岸/大海').\n"
        f"4. {naming_hint}\n"
        "5. Put specific rules (e.g. invoices, transparent cutouts, large >500MB videos, vertical clips) BEFORE general catch-all media rules.\n"
        "6. media_kinds uses Zhengli values: video, photo, raw, document, design, audio, ebook, code_data, archive_installer, other (empty list [] matches all kinds).\n"
        "7. dimension is one of: content_kind, time, size, resolution, orientation, alpha, mixed.\n"
        "8. Keep recommend_rename=false and recommend_archive_mode='in_place' unless the user explicitly asks otherwise.\n"
        "9. Provide one MediaGroupSummary entry for each present media_group in ['video','image','document','design','audio','other'].\n"
        "Exact JSON Schema:\n"
        f'{{"title":"","summary":"","rationale":"","recommend_rename":false,"recommend_archive_mode":"in_place","fallback_folder":"其他未归类","max_depth":{depth},"merge_scatter_threshold":{scatter},"media_content_first_naming":{str(bool(media_content_first_naming)).lower()},'
        '"groups":[{"media_group":"video","label_zh":"视频素材","label_en":"Videos","count":0,"total_bytes":0,"dimension_label":"","folder_pattern":"","rationale":""}],'
        '"rules":[{"id":"r1","name":"","media_kinds":["video"],"dimension":"size","match_keywords":[],"match_tags":[],"match_exts":[],'
        '"min_size_mb":null,"max_size_mb":null,"has_alpha":null,"orientation":null,"target_folder_template":"视频素材/{PrimaryTag}","rename_template":"","reason":""}]}'
    )


def parse_strategy_json(
    raw_text: str,
    *,
    default_source: StrategySource = "qwen4",
) -> ClassificationStrategy:
    """Robustly strip <think> tags & code fences, extract balanced JSON, and validate ClassificationStrategy."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text or "").strip()
    if "<think>" in cleaned.lower():
        # Handle unclosed <think> followed by JSON object if model omitted closing tag
        idx = cleaned.find("{")
        if idx != -1:
            cleaned = cleaned[idx:]

    candidate = cleaned
    fence_match = CODE_FENCE_RE.search(cleaned)
    if fence_match:
        candidate = fence_match.group(1).strip()
    elif not (cleaned.startswith("{") and cleaned.endswith("}")):
        extracted = _extract_balanced_json(cleaned)
        if extracted:
            candidate = extracted

    data = json.loads(candidate)
    if not isinstance(data, dict):
        raise ValueError("Strategy JSON output must be an object.")
    if "strategy" in data and isinstance(data["strategy"], dict) and "rules" not in data:
        data = data["strategy"]

    data = dict(data)
    data["source"] = default_source
    parsed = ClassificationStrategy.model_validate(data)
    if not parsed.rules:
        raise ValueError("Strategy must contain at least one executable StrategyRule.")
    return parsed


def _hydrate_strategy_groups(
    strategy: ClassificationStrategy,
    profile: dict[str, Any],
    output_lang: Language,
) -> ClassificationStrategy:
    """Ensure group counts/total_bytes match actual folder profile and every present media group has a summary card."""
    mg_stats: dict[str, dict[str, Any]] = profile.get("media_groups") or {}
    by_group: dict[MediaGroup, MediaGroupSummary] = {}
    for g in strategy.groups:
        if g.media_group not in by_group:
            by_group[g.media_group] = g

    hydrated: list[MediaGroupSummary] = []
    for grp in _MEDIA_GROUP_ORDER:
        stats = mg_stats.get(grp)
        existing = by_group.get(grp)
        if stats:
            if existing is not None:
                existing.count = int(stats["count"])
                existing.total_bytes = int(stats["total_bytes"])
                hydrated.append(existing)
            else:
                matching_rules = [
                    r for r in strategy.rules
                    if not r.media_kinds or grp in {_media_group_for_kind(k) for k in r.media_kinds}
                ]
                pat = matching_rules[0].target_folder_template if matching_rules else strategy.fallback_folder
                dim = matching_rules[0].dimension if matching_rules else "content_kind"
                zh = output_lang == "zh-CN"
                hydrated.append(
                    MediaGroupSummary(
                        media_group=grp,
                        count=int(stats["count"]),
                        total_bytes=int(stats["total_bytes"]),
                        dimension_label=dim,
                        folder_pattern=pat,
                        rationale=(
                            f"共 {stats['count']} 项，按 {pat} 归档。"
                            if zh
                            else f"{stats['count']} items routed to {pat}."
                        ),
                    )
                )
        elif existing is not None and not mg_stats:
            hydrated.append(existing)

    strategy.groups = hydrated
    return strategy


def _extract_memory_strategy(volume: dict[str, Any] | None) -> ClassificationStrategy | None:
    if not isinstance(volume, dict) or not volume:
        return None
    raw = volume.get("active_strategy")
    if not raw and volume.get("active_strategy_json"):
        try:
            raw = json.loads(str(volume["active_strategy_json"]))
        except Exception:
            raw = None
    if not isinstance(raw, dict) or not raw:
        return None
    if not raw.get("rules") and not raw.get("title"):
        return None
    try:
        strat = ClassificationStrategy.model_validate(raw)
        strat.source = "memory"
        return strat
    except Exception:
        return None


def propose_strategy(
    items: list[dict[str, Any]],
    settings: AppSettings,
    taxonomy: TaxonomyConfig,
    *,
    volume: dict[str, Any] | None = None,
    ai_client: LocalAIClient | None = None,
    use_ai: bool = True,
    force_new: bool = False,
    max_depth: int = 2,
    merge_scatter_threshold: int = 3,
    media_content_first_naming: bool = True,
) -> ClassificationStrategy:
    """Propose a custom ClassificationStrategy: disk memory -> Qwen4 dynamic JSON -> offline heuristic fallback."""
    output_lang: Language = getattr(settings, "output_language", "zh-CN")
    eff_depth = max(1, min(4, int(max_depth or 2)))
    eff_scatter = max(1, min(20, int(merge_scatter_threshold or 3)))
    eff_content_first = bool(media_content_first_naming)

    if not force_new:
        mem_strat = _extract_memory_strategy(volume)
        if mem_strat is not None:
            if items:
                profile = build_folder_profile(items, volume=volume)
                mem_strat = _hydrate_strategy_groups(mem_strat, profile, output_lang)
            return _clamp_strategy_rules(mem_strat)

    if not use_ai:
        return build_heuristic_strategy(
            items,
            output_lang=output_lang,
            volume=volume,
            max_depth=eff_depth,
            merge_scatter_threshold=eff_scatter,
            media_content_first_naming=eff_content_first,
        )

    profile = build_folder_profile(items, volume=volume)
    system_prompt = _build_strategy_system_prompt(
        output_lang,
        is_refinement=False,
        max_depth=eff_depth,
        merge_scatter_threshold=eff_scatter,
        media_content_first_naming=eff_content_first,
    )
    tax_cats = [f"{c.id}({c.label(output_lang)})" for c in taxonomy.categories[:10]]
    user_payload = {
        "output_language": output_lang,
        "taxonomy_preset": getattr(taxonomy, "preset", "general"),
        "taxonomy_categories": tax_cats,
        "constraints": {
            "max_depth": eff_depth,
            "merge_scatter_threshold": eff_scatter,
            "media_content_first_naming": eff_content_first,
        },
        "folder_profile": profile,
    }
    user_prompt = json.dumps(user_payload, ensure_ascii=False, separators=(",", ":"))

    owned_client = ai_client is None
    client = ai_client or LocalAIClient(settings)
    try:
        model = (
            client._pick_model(has_images=False)
            if hasattr(client, "_pick_model")
            else (settings.ai_text_model.strip() or settings.ai_model.strip() or "Qwen4-35B-A3B")
        )
        raw = client._call_raw(system_prompt, user_prompt, [], model, max_tokens=1400)
        parsed = parse_strategy_json(raw, default_source="qwen4")
        parsed.source = "qwen4"
        parsed.model_used = model
        parsed.generated_at = utc_now_iso()
        parsed.max_depth = eff_depth
        parsed.merge_scatter_threshold = eff_scatter
        parsed.media_content_first_naming = eff_content_first
        parsed = _clamp_strategy_rules(parsed)
        return _hydrate_strategy_groups(parsed, profile, output_lang)
    except Exception:
        return build_heuristic_strategy(
            items,
            output_lang=output_lang,
            volume=volume,
            max_depth=eff_depth,
            merge_scatter_threshold=eff_scatter,
            media_content_first_naming=eff_content_first,
        )
    finally:
        if owned_client:
            try:
                client.close()
            except Exception:
                pass


def _detect_instruction_scope(instr_lower: str) -> list[str]:
    """Detect whether the user's instruction targets specific media kinds, or [] for all."""
    scopes: list[str] = []
    if any(k in instr_lower for k in ("视频", "录像", "片段", "video", "clip", "footage")):
        scopes.append("video")
    if any(k in instr_lower for k in ("图片", "照片", "图像", "photo", "image", "picture")):
        scopes.extend(["photo", "raw"])
    if any(k in instr_lower for k in ("文档", "资料", "pdf", "doc", "document")):
        scopes.append("document")
    if any(k in instr_lower for k in ("音频", "音乐", "音效", "audio", "music")):
        scopes.append("audio")
    if any(k in instr_lower for k in ("设计", "字体", "psd", "design")):
        scopes.append("design")
    return scopes


def _rule_in_scope(rule: StrategyRule, scope_kinds: list[str]) -> bool:
    if not scope_kinds:
        return True
    if not rule.media_kinds:
        return False
    expanded = _expand_media_kinds(rule.media_kinds)
    return any(k in expanded for k in scope_kinds)


def _strip_date_tokens(template: str) -> str:
    stripped = _DATE_TOKEN_STRIP_RE.sub("", template)
    return _clean_template(stripped, template)


def _apply_heuristic_instruction(
    base: ClassificationStrategy,
    instruction: str,
    profile: dict[str, Any],
    output_lang: Language,
) -> ClassificationStrategy:
    """Apply deterministic NL refinement tweaks offline when Strata/Qwen4 is unavailable or disabled."""
    zh = output_lang == "zh-CN"
    instr = instruction.strip()
    instr_l = instr.lower()
    strat = base.model_copy(deep=True)
    if instr and (not strat.user_instructions or strat.user_instructions[-1] != instr):
        strat.user_instructions.append(instr)

    scope_kinds = _detect_instruction_scope(instr_l)
    applied_notes: list[str] = []

    # 1. Rename toggle
    if any(k in instr_l for k in ("不要重命名", "不重命名", "关闭重命名", "取消重命名", "保留原名", "disable rename", "no rename", "keep original")):
        strat.recommend_rename = False
        applied_notes.append("保持原文件名不重命名" if zh else "Disabled automatic renaming")
    elif any(k in instr_l for k in ("开启重命名", "启用重命名", "智能重命名", "自动重命名", "重命名", "enable rename", "rename files")):
        strat.recommend_rename = True
        applied_notes.append("推荐开启智能重命名" if zh else "Enabled smart renaming")

    # 2. Archive mode hints
    if any(k in instr_l for k in ("仅标注", "不移动", "tag only", "tag_only")):
        strat.recommend_archive_mode = "tag_only"
        applied_notes.append("切换为仅标注不移动" if zh else "Switched mode to tag_only")
    elif any(k in instr_l for k in ("复制", "copy_new", "copy to")):
        strat.recommend_archive_mode = "copy_new"
        applied_notes.append("切换为复制到新目录" if zh else "Switched mode to copy_new")
    elif any(k in instr_l for k in ("移到新", "移至新", "move_new", "move to new")):
        strat.recommend_archive_mode = "move_new"
        applied_notes.append("切换为移动到新目录" if zh else "Switched mode to move_new")
    elif any(k in instr_l for k in ("原地整理", "原地", "in_place", "in place")):
        strat.recommend_archive_mode = "in_place"
        applied_notes.append("切换为原地整理" if zh else "Switched mode to in_place")

    # 3. Dedicated invoice / contract / finance folder
    if any(k in instr_l for k in ("发票", "合同", "票据", "财务", "invoice", "contract", "receipt", "finance")):
        custom_folder = ""
        m_zh = _CUSTOM_DEST_ZH_RE.search(instr)
        if m_zh:
            custom_folder = m_zh.group(1).strip().rstrip("里中内")
        else:
            m_en = _CUSTOM_DEST_EN_RE.search(instr)
            if m_en:
                custom_folder = m_en.group(1).strip()
        if not custom_folder or custom_folder in ("同一个", "一起", "一起放"):
            custom_folder = "财务归档/发票合同" if zh else "Finance/Invoices_Contracts"
        elif custom_folder.startswith("同一个"):
            custom_folder = custom_folder[len("同一个") :].strip() or ("财务夹" if zh else "Finance")
        # Remove any prior finance rule to avoid duplicates
        strat.rules = [r for r in strat.rules if r.id != "rule_finance_invoices" and "finance" not in r.id]
        finance_rule = StrategyRule(
            id="rule_finance_custom",
            name="发票与合同合并归档" if zh else "Merged Invoices & Contracts",
            media_kinds=[],
            dimension="content_kind",
            match_keywords=["发票", "合同", "协议", "票据", "收据", "报销", "账单", "invoice", "contract", "receipt", "fapiao"],
            match_tags=["发票", "合同", "财务", "票据", "invoice", "contract", "receipt"],
            target_folder_template=_clean_template(custom_folder, "财务夹" if zh else "Finance"),
            reason=f"按用户指令「{instr}」合并全部发票与合同" if zh else f"Merged invoices & contracts per instruction: {instr}",
        )
        strat.rules.insert(0, finance_rule)
        applied_notes.append(f"发票与合同统一合并至「{finance_rule.target_folder_template}」" if zh else f"Merged invoices & contracts into {finance_rule.target_folder_template}")

    # 4. Size split (按大小 / 按体积 / MB / GB)
    size_match = _SIZE_SPLIT_RE.search(instr)
    wants_size = bool(size_match) or any(
        k in instr_l for k in ("按大小", "按体积", "大素材", "小片段", "by size", "size split", "large files")
    )
    if wants_size:
        threshold_mb = 500.0 if ("video" in scope_kinds or not scope_kinds) else 100.0
        if size_match:
            val = float(size_match.group(1))
            unit = size_match.group(2).lower()
            if unit in ("gb", "g"):
                threshold_mb = val * 1024.0
            elif unit == "tb":
                threshold_mb = val * 1024.0 * 1024.0
            elif unit == "kb":
                threshold_mb = max(0.01, val / 1024.0)
            else:
                threshold_mb = val
        thresh_label = _fmt_mb_label(threshold_mb)
        target_kinds = scope_kinds or ["video"]
        grp = _media_group_for_kind(target_kinds[0])
        lbl_zh, lbl_en = _MEDIA_GROUP_LABELS[grp]
        root_name = lbl_zh if zh else lbl_en

        # Keep non-overlapping rules, replace rules for target_kinds
        preserved = [r for r in strat.rules if not _rule_in_scope(r, target_kinds)]
        large_tmpl = (
            f"{root_name}/大素材({thresh_label}以上)/{{YYYY}}"
            if zh
            else f"{root_name}/Large_Over{thresh_label}/{{YYYY}}"
        )
        small_tmpl = (
            f"{root_name}/小片段({thresh_label}以内)/{{YYYY-MM}}"
            if zh
            else f"{root_name}/Small_Under{thresh_label}/{{YYYY-MM}}"
        )
        size_rules = [
            StrategyRule(
                id=f"rule_{grp}_size_large",
                name=f"{root_name}大体积(>{thresh_label})" if zh else f"Large {root_name} (>{thresh_label})",
                media_kinds=target_kinds,
                dimension="size",
                min_size_mb=threshold_mb,
                max_size_mb=None,
                target_folder_template=large_tmpl,
                reason=f"大于 {thresh_label} 的大文件独立分流" if zh else f"Files >= {thresh_label}",
            ),
            StrategyRule(
                id=f"rule_{grp}_size_small",
                name=f"{root_name}小体积(<={thresh_label})" if zh else f"Small {root_name} (<={thresh_label})",
                media_kinds=target_kinds,
                dimension="size",
                min_size_mb=None,
                max_size_mb=threshold_mb,
                target_folder_template=small_tmpl,
                reason=f"{thresh_label} 以内常规文件独立分流" if zh else f"Files <= {thresh_label}",
            ),
        ]
        # Keep custom/finance rules at front, then size rules, then others
        front = [r for r in preserved if not r.media_kinds]
        rest = [r for r in preserved if r.media_kinds]
        strat.rules = [*front, *size_rules, *rest]
        applied_notes.append(
            f"{root_name}改按 {thresh_label} 上下分流为大素材与小片段"
            if zh
            else f"Split {root_name} at {thresh_label} into large and small folders"
        )

    # 5. Strip year/date (flatten)
    wants_flatten = any(
        k in instr_l
        for k in (
            "不按年",
            "不要按年",
            "取消年",
            "去掉年",
            "不按时间",
            "不要时间",
            "扁平",
            "flatten",
            "no year",
            "without year",
            "remove year",
            "no date",
        )
    )
    if wants_flatten:
        for r in strat.rules:
            if _rule_in_scope(r, scope_kinds):
                r.target_folder_template = _strip_date_tokens(r.target_folder_template)
                if r.dimension == "time":
                    r.dimension = "content_kind"
        applied_notes.append("移除年份/时间层级，改为扁平结构" if zh else "Removed year/date hierarchy for a flatter structure")

    # 6. Add / enforce date grouping (only if not flattening)
    wants_time = (not wants_flatten) and any(
        k in instr_l
        for k in (
            "按时间",
            "按年月",
            "按月份",
            "按月分",
            "按年份",
            "按年分",
            "按季度",
            "by year",
            "by month",
            "by date",
            "chronological",
            "quarter",
        )
    )
    if wants_time:
        if any(k in instr_l for k in ("季度", "quarter")):
            token = "{YYYY}/{Quarter}"
        elif any(k in instr_l for k in ("年月", "月份", "按月", "month", "yyyy-mm")):
            token = "{YYYY-MM}"
        elif any(k in instr_l for k in ("年份", "按年", "year")):
            token = "{YYYY}"
        else:
            token = "{YYYY-MM}"
        for r in strat.rules:
            if _rule_in_scope(r, scope_kinds):
                stripped = _strip_date_tokens(r.target_folder_template)
                r.target_folder_template = _clean_template(f"{stripped}/{token}", token)
                r.dimension = "time" if r.dimension == "content_kind" else "mixed"
        applied_notes.append(f"加入时间层级 {token}" if zh else f"Added date grouping {token}")

    # 7. Orientation split
    if any(k in instr_l for k in ("横竖屏", "按画幅", "横屏", "竖屏", "orientation", "portrait", "landscape")):
        target_vis = scope_kinds or ["video", "photo", "raw"]
        for r in strat.rules:
            if _rule_in_scope(r, target_vis) and "{Orientation}" not in r.target_folder_template:
                r.target_folder_template = _clean_template(f"{r.target_folder_template}/{{Orientation}}", r.target_folder_template)
                r.dimension = "orientation"
        applied_notes.append("加入横竖屏画幅分层 ({Orientation})" if zh else "Added orientation split ({Orientation})")

    # 8. Resolution / 4K split
    if any(k in instr_l for k in ("清晰度", "分辨率", "4k", "resolution")):
        target_vis = scope_kinds or ["video", "photo", "raw"]
        for r in strat.rules:
            if _rule_in_scope(r, target_vis) and "{Resolution}" not in r.target_folder_template:
                r.target_folder_template = _clean_template(f"{r.target_folder_template}/{{Resolution}}", r.target_folder_template)
                r.dimension = "resolution"
        applied_notes.append("加入清晰度分层 ({Resolution})" if zh else "Added resolution tier split ({Resolution})")

    # 9. Transparent / alpha cutouts rule
    if any(k in instr_l for k in ("透明", "免扣", "抠图", "alpha", "transparent", "cutout")):
        if not any(r.has_alpha is True for r in strat.rules):
            strat.rules.insert(
                0,
                StrategyRule(
                    id="rule_alpha_custom",
                    name="免扣透明素材" if zh else "Transparent Cutouts",
                    media_kinds=["photo", "raw"],
                    dimension="alpha",
                    has_alpha=True,
                    target_folder_template="图片素材/免扣透明" if zh else "Images/Transparent_Cutouts",
                    reason="按用户要求单独提取透明通道图片" if zh else "Isolate transparent images per user instruction.",
                ),
            )
            applied_notes.append("单独提取透明免扣图片" if zh else "Isolated transparent alpha cutouts")

    # 10. Extension grouping
    if any(k in instr_l for k in ("按格式", "按后缀", "按扩展名", "by ext", "by format")):
        for r in strat.rules:
            if _rule_in_scope(r, scope_kinds) and "{Ext}" not in r.target_folder_template:
                r.target_folder_template = _clean_template(f"{r.target_folder_template}/{{Ext}}", r.target_folder_template)
        applied_notes.append("加入文件格式层级 ({Ext})" if zh else "Added file extension level ({Ext})")

    # Sync MediaGroupSummary folder patterns & dimensions with updated rules
    for g in strat.groups:
        grp_rules = [
            r for r in strat.rules
            if r.media_kinds and g.media_group in {_media_group_for_kind(k) for k in r.media_kinds}
        ]
        if grp_rules:
            g.folder_pattern = " / ".join(dict.fromkeys(r.target_folder_template for r in grp_rules[:2]))
            dims = list(dict.fromkeys(r.dimension for r in grp_rules))
            if dims:
                g.dimension_label = " + ".join(dims)

    note_text = "；".join(applied_notes) if applied_notes else (f"已记录微调指令：{instr}" if zh else f"Recorded refinement: {instr}")
    strat.source = "heuristic"
    strat.generated_at = utc_now_iso()
    strat.summary = f"{strat.summary}（微调：{note_text}）" if zh else f"{strat.summary} (Refined: {note_text})"
    strat.rationale = f"{strat.rationale}\n[微调更新] {note_text}" if zh else f"{strat.rationale}\n[Refined] {note_text}"
    strat = _clamp_strategy_rules(strat)
    return _hydrate_strategy_groups(strat, profile, output_lang)


def refine_strategy(
    current: ClassificationStrategy | dict[str, Any],
    instruction: str,
    items: list[dict[str, Any]],
    settings: AppSettings,
    taxonomy: TaxonomyConfig,
    *,
    ai_client: LocalAIClient | None = None,
    use_ai: bool = True,
) -> ClassificationStrategy:
    """Minimally refine an existing ClassificationStrategy via 1-sentence natural-language instruction."""
    base = (
        current.model_copy(deep=True)
        if isinstance(current, ClassificationStrategy)
        else ClassificationStrategy.model_validate(current)
    )
    instr = (instruction or "").strip()
    if not instr:
        return base

    output_lang: Language = getattr(settings, "output_language", "zh-CN")
    profile = build_folder_profile(items)
    new_instructions = list(base.user_instructions)
    if not new_instructions or new_instructions[-1] != instr:
        new_instructions.append(instr)

    if not use_ai:
        return _apply_heuristic_instruction(base, instr, profile, output_lang)

    compact_profile = {**profile, "samples": (profile.get("samples") or [])[:12]}
    system_prompt = _build_strategy_system_prompt(
        output_lang,
        is_refinement=True,
        max_depth=base.max_depth,
        merge_scatter_threshold=base.merge_scatter_threshold,
        media_content_first_naming=base.media_content_first_naming,
    )
    user_payload = {
        "output_language": output_lang,
        "taxonomy_preset": getattr(taxonomy, "preset", "general"),
        "current_strategy": base.model_dump(mode="json"),
        "folder_profile": compact_profile,
        "user_instruction": instr,
    }
    user_prompt = json.dumps(user_payload, ensure_ascii=False, separators=(",", ":"))

    owned_client = ai_client is None
    client = ai_client or LocalAIClient(settings)
    try:
        model = (
            client._pick_model(has_images=False)
            if hasattr(client, "_pick_model")
            else (settings.ai_text_model.strip() or settings.ai_model.strip() or "Qwen4-35B-A3B")
        )
        raw = client._call_raw(system_prompt, user_prompt, [], model, max_tokens=1400)
        parsed = parse_strategy_json(raw, default_source="qwen4")
        parsed.source = "qwen4"
        parsed.model_used = model
        parsed.generated_at = utc_now_iso()
        parsed.user_instructions = new_instructions
        parsed.preset_id = parsed.preset_id or base.preset_id
        parsed.max_depth = base.max_depth
        parsed.merge_scatter_threshold = base.merge_scatter_threshold
        parsed.media_content_first_naming = base.media_content_first_naming
        parsed = _clamp_strategy_rules(parsed)
        return _hydrate_strategy_groups(parsed, profile, output_lang)
    except Exception:
        return _apply_heuristic_instruction(base, instr, profile, output_lang)
    finally:
        if owned_client:
            try:
                client.close()
            except Exception:
                pass


def _rule_matches_item(rule: StrategyRule, item: dict[str, Any]) -> bool:
    """Evaluate a single StrategyRule against a catalog file item dict."""
    if rule.media_kinds:
        item_mk = str(item.get("media_kind") or "other").strip().lower()
        allowed = _expand_media_kinds(rule.media_kinds)
        if item_mk not in allowed:
            return False

    if rule.match_exts:
        item_ext = normalize_ext(str(item.get("ext") or Path(str(item.get("original_name") or "")).suffix))
        allowed_exts = {normalize_ext(e) for e in rule.match_exts if normalize_ext(e)}
        if item_ext not in allowed_exts:
            return False

    size_mb = float(item.get("size_bytes") or 0) / (1024.0 * 1024.0)
    if rule.min_size_mb is not None and size_mb < rule.min_size_mb:
        return False
    if rule.max_size_mb is not None and size_mb > rule.max_size_mb:
        return False

    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    if rule.has_alpha is not None:
        if bool(meta.get("has_alpha", False)) != rule.has_alpha:
            return False

    if rule.orientation:
        item_orient = _item_orientation(item)
        if item_orient != rule.orientation:
            return False

    if rule.match_keywords or rule.match_tags:
        raw_item_tags = [str(t).strip() for t in (item.get("tags") or []) if str(t).strip()]
        norm_zh = normalize_tags(raw_item_tags, lang="zh-CN", max_tags=12)
        norm_en = normalize_tags(raw_item_tags, lang="en", max_tags=12)
        item_tags_l = {t.lower() for t in [*raw_item_tags, *norm_zh, *norm_en] if t}
        haystack = " ".join(
            [
                str(item.get("original_name") or ""),
                str(item.get("caption") or ""),
                str(item.get("ocr_text") or ""),
                str(item.get("doc_snippet") or ""),
                str(item.get("category_id") or ""),
                str(item.get("subcategory_id") or ""),
                " ".join(item_tags_l),
            ]
        ).lower()
        kw_hit = any(kw.lower() in haystack for kw in rule.match_keywords if kw.strip())
        tag_hit = any(
            (tg.lower() in item_tags_l or tg.lower() in haystack)
            for tg in rule.match_tags
            if tg.strip()
        )
        if not (kw_hit or tag_hit):
            return False

    return True


def _resolve_in_place_base(items: list[dict[str, Any]], source_dir: str, fallback: Path) -> Path:
    if source_dir and source_dir.strip():
        return Path(source_dir.strip())
    parents = [
        str(Path(str(it.get("source_path") or it.get("current_path"))).parent)
        for it in items
        if it.get("source_path") or it.get("current_path")
    ]
    if not parents:
        return fallback
    try:
        return Path(os.path.commonpath(parents))
    except ValueError:
        return Path(parents[0])


def apply_strategy_to_items(
    strategy: ClassificationStrategy | dict[str, Any],
    items: list[dict[str, Any]],
    taxonomy: TaxonomyConfig,
    dest_root: Path,
    *,
    output_lang: Language = "zh-CN",
    rename_enabled: bool = False,
    archive_mode: str = "in_place",
    source_dir: str = "",
    stats_out: dict[str, int] | None = None,
) -> tuple[list[tuple[str, dict[str, Any]]], list[dict[str, str]]]:
    """Evaluate strategy.rules for each item and compute DB bulk patches + rename preview list.

    Supports archive_mode:
      - 'in_place': organize under source_dir (or items' common root), planned_action='move'
      - 'move_new': organize under dest_root, planned_action='move'
      - 'copy_new': organize under dest_root, planned_action='copy'
      - 'tag_only': keep destination_path == current_path, planned_action='tag_only', no rename
    """
    strat = (
        strategy.model_copy(deep=True)
        if isinstance(strategy, ClassificationStrategy)
        else ClassificationStrategy.model_validate(strategy)
    )
    strat = _clamp_strategy_rules(strat)
    mode = (archive_mode or "in_place").strip().lower()
    if mode not in ("in_place", "move_new", "copy_new", "tag_only"):
        mode = "in_place"

    if mode == "in_place":
        base_dir = _resolve_in_place_base(items, source_dir, Path(dest_root))
        planned_action = "move"
    elif mode == "move_new":
        base_dir = Path(dest_root)
        planned_action = "move"
    elif mode == "copy_new":
        base_dir = Path(dest_root)
        planned_action = "copy"
    else:
        base_dir = Path(dest_root)
        planned_action = "tag_only"

    effective_rename = False if mode == "tag_only" else bool(rename_enabled)
    scatter_threshold = max(1, min(20, int(strat.merge_scatter_threshold or 3)))

    db_patches: list[tuple[str, dict[str, Any]]] = []
    rename_previews: list[dict[str, str]] = []
    preview_idx_by_id: dict[str, int] = {}
    rel_folders_by_idx: list[tuple[str, ...]] = []

    for item in items:
        item_id = str(item["id"])
        original_name = str(item.get("original_name") or Path(str(item.get("source_path") or "")).name)
        src_path = str(item.get("current_path") or item.get("source_path") or "")
        ext = normalize_ext(str(item.get("ext") or Path(original_name).suffix))
        meta = dict(item.get("metadata") or {})
        media_kind = str(item.get("media_kind") or "other").strip().lower()

        raw_tags = [str(t).strip() for t in (item.get("tags") or []) if str(t).strip()]
        norm_tags = normalize_tags(raw_tags, lang=output_lang, max_tags=5) if raw_tags else []
        item_for_match = {**item, "tags": norm_tags} if norm_tags else item
        primary_tag = pick_primary_content_tag(item_for_match, lang=output_lang)
        effective_tags = (
            [primary_tag, *[t for t in norm_tags if t.lower() != primary_tag.lower()]]
            if primary_tag
            else norm_tags
        )

        matched_rule: StrategyRule | None = None
        for rule in strat.rules:
            if _rule_matches_item(rule, item):
                matched_rule = rule
                break

        raw_tmpl = (
            matched_rule.target_folder_template
            if matched_rule is not None
            else (strat.fallback_folder or ("其他未归类" if output_lang == "zh-CN" else "Other_Unsorted"))
        )
        # Support {YYYY-MM-DD} shorthand and guarantee clamped depth
        template_str = _clamp_template_depth(
            raw_tmpl.replace("{YYYY-MM-DD}", "{YYYY}-{MM}-{DD}"),
            strat.max_depth,
            strat.fallback_folder,
        )

        if mode == "tag_only":
            dst_path = Path(src_path) if src_path else (base_dir / original_name)
        else:
            # Ensure orientation & resolution tokens are available even when metadata omitted them
            render_meta = dict(meta)
            if not render_meta.get("orientation"):
                inferred_orient = _item_orientation(item)
                if inferred_orient:
                    render_meta["orientation"] = inferred_orient
            if not render_meta.get("resolution_tier"):
                inferred_res = _item_resolution_tier(item)
                if inferred_res:
                    render_meta["resolution_tier"] = inferred_res

            rename_tmpl_override: str | None = None
            suggested_fn = str(item.get("suggested_filename") or "").strip()
            use_content_first = (
                effective_rename
                and strat.media_content_first_naming
                and not item.get("is_project_dir")
                and media_kind in ("photo", "raw", "video")
                and not (matched_rule is not None and matched_rule.rename_template.strip())
            )
            if effective_rename:
                if matched_rule is not None and matched_rule.rename_template.strip():
                    rename_tmpl_override = matched_rule.rename_template.strip().replace(
                        "{YYYY-MM-DD}", "{YYYY}-{MM}-{DD}"
                    )
                elif use_content_first:
                    suggested_fn = Path(
                        _build_content_first_filename(
                            item_for_match,
                            primary_tag,
                            _item_datetime(item),
                            ext,
                            output_lang=output_lang,
                        )
                    ).stem
                elif not suggested_fn and not item.get("is_project_dir"):
                    stem = Path(original_name).stem
                    if _DATE_PREFIX_RE.match(stem):
                        rename_tmpl_override = "{Subcategory}_{Stem}"
                    else:
                        rename_tmpl_override = "{YYYY}-{MM}-{DD}_{Stem}"

            dst_path = render_destination_path(
                base_dir,
                taxonomy,
                item.get("category_id"),
                item.get("subcategory_id"),
                original_name,
                ext,
                lang=output_lang,
                captured_at=item.get("captured_at"),
                mtime_ns=item.get("mtime_ns"),
                suggested_filename=suggested_fn if effective_rename else None,
                force_rename=effective_rename,
                metadata=render_meta,
                is_project_dir=bool(item.get("is_project_dir")),
                tags=effective_tags or None,
                source_path=str(item.get("source_path") or src_path),
                size_bytes=item.get("size_bytes"),
                duration_sec=item.get("duration_sec"),
                media_kind=item.get("media_kind"),
                template_override=template_str,
                rename_template_override=rename_tmpl_override if effective_rename else None,
            )

        meta["strategy_id"] = strat.id
        meta["strategy_archive_mode"] = mode
        if matched_rule is not None:
            meta["strategy_rule_id"] = matched_rule.id
            meta["strategy_rule_name"] = matched_rule.name
            meta["strategy_dimension"] = matched_rule.dimension
            meta["strategy_template"] = matched_rule.target_folder_template
            meta["strategy_reason"] = matched_rule.reason
        else:
            meta["strategy_rule_id"] = ""
            meta["strategy_rule_name"] = "fallback"
            meta["strategy_dimension"] = "fallback"
            meta["strategy_template"] = strat.fallback_folder
            meta["strategy_reason"] = ""

        patch: dict[str, Any] = {
            "destination_path": str(dst_path),
            "planned_action": planned_action,
            "rename_enabled": effective_rename,
            "metadata": meta,
        }
        if raw_tags and norm_tags:
            patch["tags"] = norm_tags[:5]

        db_patches.append((item_id, patch))
        if mode == "tag_only":
            rel_folders_by_idx.append(())
        else:
            try:
                rel_p = dst_path.parent.relative_to(base_dir)
                rel_folders_by_idx.append(tuple(p for p in rel_p.parts if p and p != "."))
            except ValueError:
                rel_folders_by_idx.append(())

        if effective_rename and dst_path.name != original_name:
            preview_idx_by_id[item_id] = len(rename_previews)
            rename_previews.append(
                {
                    "id": item_id,
                    "original_name": original_name,
                    "new_name": dst_path.name,
                    "source_path": src_path,
                    "destination_path": str(dst_path),
                }
            )

    # Anti-scatter folding: fold leaf folders at depth >= 2 with < merge_scatter_threshold items up to parent top-level media group.
    merged_scatter_folders = 0
    merged_scatter_items = 0
    if mode != "tag_only" and scatter_threshold > 1 and db_patches:
        folder_counts = collections.Counter(rel for rel in rel_folders_by_idx if rel)
        all_folders = list(folder_counts.keys())
        non_leaf: set[tuple[str, ...]] = set()
        for f in all_folders:
            for d in range(1, len(f)):
                non_leaf.add(f[:d])

        fold_targets: dict[tuple[str, ...], tuple[str, ...]] = {}
        for rel, cnt in folder_counts.items():
            if len(rel) >= 2 and cnt < scatter_threshold and rel not in non_leaf:
                fold_targets[rel] = (rel[0],)

        if fold_targets:
            merged_scatter_folders = len(fold_targets)
            for idx, (item_id, patch) in enumerate(db_patches):
                old_rel = rel_folders_by_idx[idx]
                new_rel = fold_targets.get(old_rel)
                if new_rel is None:
                    continue
                old_dst = Path(patch["destination_path"])
                new_dst = base_dir.joinpath(*new_rel) / old_dst.name
                patch["destination_path"] = str(new_dst)
                patch["metadata"]["scatter_merged"] = True
                patch["metadata"]["scatter_from_folder"] = "/".join(old_rel)
                rel_folders_by_idx[idx] = new_rel
                merged_scatter_items += 1
                pv_idx = preview_idx_by_id.get(item_id)
                if pv_idx is not None:
                    rename_previews[pv_idx]["destination_path"] = str(new_dst)

    final_folders = {rel for rel in rel_folders_by_idx if rel}
    folder_stats = {
        "total_folders": len(final_folders) if mode != "tag_only" else 0,
        "max_depth": max((len(rel) for rel in final_folders), default=0) if mode != "tag_only" else 0,
        "merged_scatter_folders": merged_scatter_folders,
        "merged_scatter_items": merged_scatter_items,
    }
    if stats_out is not None:
        stats_out.clear()
        stats_out.update(folder_stats)

    return db_patches, rename_previews


def apply_strategy_with_stats(
    strategy: ClassificationStrategy | dict[str, Any],
    items: list[dict[str, Any]],
    taxonomy: TaxonomyConfig,
    dest_root: Path,
    *,
    output_lang: Language = "zh-CN",
    rename_enabled: bool = False,
    archive_mode: str = "in_place",
    source_dir: str = "",
) -> dict[str, Any]:
    """Companion helper returning patches, rename_previews, and folder_stats in one dict."""
    folder_stats: dict[str, int] = {}
    patches, rename_previews = apply_strategy_to_items(
        strategy,
        items,
        taxonomy,
        dest_root,
        output_lang=output_lang,
        rename_enabled=rename_enabled,
        archive_mode=archive_mode,
        source_dir=source_dir,
        stats_out=folder_stats,
    )
    return {
        "patches": patches,
        "rename_previews": rename_previews,
        "folder_stats": folder_stats,
    }
