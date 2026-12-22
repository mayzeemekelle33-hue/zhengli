"""Modular visual tagging interface with 2x2 grid VLM batching (v0.8)."""

from __future__ import annotations

import asyncio
import base64
import io
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from PIL import Image, ImageDraw, ImageFont, ImageOps

from zhengli.ai.tag_normalizer import normalize_tags
from zhengli.extractors.pipeline import (
    ExtractedContent,
    extract_video_content_bundle,
    render_preview_jpeg,
)
from zhengli.scanner.walker import ScannedUnit, classify_media_kind
from zhengli.taxonomy import TaxonomyConfig
from zhengli.utils import normalize_ext, to_long_path

if TYPE_CHECKING:
    from zhengli.ai.client import LocalAIClient
    from zhengli.config import AppSettings

IMAGE_RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS
_GRID_BG = (24, 24, 28)
_PLACEHOLDER_BG = (42, 44, 52)


@dataclass
class VisualTagResult:
    item_id: str
    category_id: str = "other"
    subcategory_id: str = "misc"
    caption: str = ""
    tags: list[str] = field(default_factory=list)
    confidence: float = 0.0
    sensitive: bool = False
    sensitive_reason: str = ""
    provider: str = "grid_vlm"
    suggested_filename: str = ""
    thumb_relpath: str = ""
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None
    captured_at: str | None = None
    metadata_patch: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class VisualTagger(Protocol):
    name: str
    supports_semantic_search: bool

    async def tag_batch(
        self,
        items: list[dict[str, Any]],
        *,
        taxonomy: TaxonomyConfig,
        lang: str = "zh-CN",
    ) -> list[VisualTagResult]: ...


def _to_rgb_safe(img: Image.Image) -> Image.Image:
    """Convert any Pillow image mode to RGB without calling deprecated getdata()."""
    if img.mode in ("RGBA", "LA", "PA"):
        bg = Image.new("RGB", img.size, (240, 240, 244))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _load_badge_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _open_tile_image(source: Path | bytes | None) -> Image.Image | None:
    if source is None:
        return None
    try:
        if isinstance(source, (bytes, bytearray)):
            with Image.open(io.BytesIO(source)) as im:
                if getattr(im, "is_animated", False):
                    im.seek(0)
                return _to_rgb_safe(ImageOps.exif_transpose(im)).copy()
        path = Path(source)
        lp = to_long_path(path)
        if not os.path.isfile(lp):
            return None
        with Image.open(lp) as im:
            if getattr(im, "is_animated", False):
                im.seek(0)
            return _to_rgb_safe(ImageOps.exif_transpose(im)).copy()
    except Exception:
        return None


def _draw_slot_badge(draw: ImageDraw.ImageDraw, x0: int, y0: int, slot_num: int, cell_size: int) -> None:
    label = f"[{slot_num}]"
    pad = max(6, cell_size // 64)
    font_size = max(18, cell_size // 18)
    font = _load_badge_font(font_size)
    bbox = draw.textbbox((0, 0), label, font=font)
    tw = max(1, bbox[2] - bbox[0])
    th = max(1, bbox[3] - bbox[1])
    bx0 = x0 + pad
    by0 = y0 + pad
    bx1 = bx0 + tw + pad * 2
    by1 = by0 + th + pad * 2
    draw.rectangle([bx0, by0, bx1, by1], fill=(12, 12, 16), outline=(255, 255, 255), width=2)
    draw.text((bx0 + pad - bbox[0], by0 + pad - bbox[1]), label, fill=(255, 255, 255), font=font)


def _draw_placeholder_tile(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    cell_size: int,
) -> None:
    draw.rectangle([x0 + 2, y0 + 2, x0 + cell_size - 3, y0 + cell_size - 3], fill=_PLACEHOLDER_BG)
    font = _load_badge_font(max(16, cell_size // 20))
    text = "NO PREVIEW"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    draw.text(
        (x0 + (cell_size - tw) // 2, y0 + (cell_size - th) // 2),
        text,
        fill=(180, 184, 196),
        font=font,
    )


def build_2x2_contact_sheet(
    image_paths_or_bytes: list[Path | bytes],
    cell_size: int = 512,
) -> str:
    """Stitch up to 4 images into a labeled 2x2 JPEG contact sheet and return base64 string."""
    safe_cell = max(128, int(cell_size))
    canvas_size = safe_cell * 2
    canvas = Image.new("RGB", (canvas_size, canvas_size), _GRID_BG)
    draw = ImageDraw.Draw(canvas)

    sources = list(image_paths_or_bytes or [])[:4]
    for idx, src in enumerate(sources):
        row, col = divmod(idx, 2)
        x0 = col * safe_cell
        y0 = row * safe_cell
        tile = _open_tile_image(src)
        if tile is None:
            _draw_placeholder_tile(canvas, draw, x0, y0, safe_cell)
        else:
            inner = max(64, safe_cell - 4)
            fitted = ImageOps.contain(tile, (inner, inner), IMAGE_RESAMPLE)
            ox = x0 + (safe_cell - fitted.width) // 2
            oy = y0 + (safe_cell - fitted.height) // 2
            canvas.paste(fitted, (ox, oy))
        _draw_slot_badge(draw, x0, y0, idx + 1, safe_cell)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=84, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _encode_single_source_b64(source: Path | bytes | None, max_dim: int = 1024) -> str:
    img = _open_tile_image(source)
    if img is None:
        return ""
    img.thumbnail((max_dim, max_dim), IMAGE_RESAMPLE)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=84, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class VideoStoryboardVlmTagger:
    """Deep per-video VLM tagger using a 6-frame chronological timestamped storyboard."""

    name = "video_storyboard_vlm"
    supports_semantic_search = False

    def __init__(
        self,
        client: LocalAIClient,
        *,
        data_dir: Path | None = None,
        storyboard_dim: int = 1024,
        settings: AppSettings | None = None,
    ) -> None:
        self.client = client
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.storyboard_dim = max(512, int(storyboard_dim))
        self.settings = settings or getattr(client, "settings", None)

    async def tag_batch(
        self,
        items: list[dict[str, Any]],
        *,
        taxonomy: TaxonomyConfig,
        lang: str = "zh-CN",
    ) -> list[VisualTagResult]:
        if not items:
            return []
        thumbs_dir = (self.data_dir / "thumbnails") if self.data_dir is not None else None
        out: list[VisualTagResult] = []
        for item in items:
            iid = str(item.get("id") or item.get("item_id") or "")
            src_str = str(item.get("current_path") or item.get("source_path") or "").strip()
            src_path = Path(src_str) if src_str else None
            ext = normalize_ext(str(item.get("ext") or (src_path.suffix if src_path else "")))
            orig_name = str(item.get("original_name") or (src_path.name if src_path else "video"))
            if src_path is None or not os.path.isfile(to_long_path(src_path)):
                out.append(VisualTagResult(item_id=iid, provider="fallback"))
                continue

            cache_key = f"{src_str}|{int(item.get('size_bytes') or 0)}|{int(item.get('mtime_ns') or 0)}"
            bundle = await asyncio.to_thread(
                extract_video_content_bundle,
                src_path,
                thumbs_dir=thumbs_dir,
                cache_key=cache_key,
                max_frames=6,
                thumb_dim=384,
                build_storyboard=True,
                storyboard_dim=self.storyboard_dim,
            )
            b64 = str(bundle.get("storyboard_b64") or "")
            meta_patch = dict(bundle.get("metadata") or {})
            spec_tags = list(bundle.get("spec_tags") or [])
            if not bundle.get("ok") or not b64:
                out.append(
                    VisualTagResult(
                        item_id=iid,
                        thumb_relpath=str(bundle.get("thumb_relpath") or ""),
                        width=bundle.get("width"),
                        height=bundle.get("height"),
                        duration_sec=bundle.get("duration_sec"),
                        captured_at=bundle.get("captured_at"),
                        metadata_patch=meta_patch,
                        provider="fallback",
                    )
                )
                continue

            item_meta = {
                "name": orig_name,
                "ext": ext,
                "duration_sec": bundle.get("duration_sec") or item.get("duration_sec"),
                "width": bundle.get("width") or item.get("width"),
                "height": bundle.get("height") or item.get("height"),
                "fps": meta_patch.get("fps"),
                "captured_at": bundle.get("captured_at") or item.get("captured_at"),
                "parent": src_path.parent.name,
                "spec_tags": spec_tags,
            }
            try:
                parsed = await self.client.classify_video_storyboard(
                    b64,
                    item_meta,
                    taxonomy=taxonomy,
                    lang=lang,
                )
            except Exception:
                parsed = {}

            if not parsed:
                out.append(
                    VisualTagResult(
                        item_id=iid,
                        tags=normalize_tags(spec_tags, lang=lang, max_tags=5),
                        thumb_relpath=str(bundle.get("thumb_relpath") or ""),
                        width=bundle.get("width"),
                        height=bundle.get("height"),
                        duration_sec=bundle.get("duration_sec"),
                        captured_at=bundle.get("captured_at"),
                        metadata_patch=meta_patch,
                        provider="fallback",
                    )
                )
                continue

            cat, sub = taxonomy.resolve(
                str(parsed.get("category_id") or "other"),
                str(parsed.get("subcategory_id") or "misc"),
            )
            sensitive = bool(parsed.get("sensitive")) or taxonomy.is_sensitive_pair(cat.id, sub.id)
            content_tags = normalize_tags(
                list(parsed.get("tags") or []),
                lang=lang,
                max_tags=4,
            )
            final_tags = list(content_tags)
            seen_low = {t.lower() for t in final_tags}
            for st in spec_tags:
                if st.lower() not in seen_low and len(final_tags) < 5:
                    seen_low.add(st.lower())
                    final_tags.append(st)
            sugg = str(parsed.get("suggested_filename") or "").strip()
            if sugg and ext and sugg.lower().endswith(ext.lower()):
                sugg = sugg[: -len(ext)].strip(" ._-")
            out.append(
                VisualTagResult(
                    item_id=iid,
                    category_id=cat.id,
                    subcategory_id=sub.id,
                    caption=str(parsed.get("caption") or "")[:600],
                    tags=final_tags,
                    confidence=float(parsed.get("confidence") or 0.0),
                    sensitive=sensitive,
                    sensitive_reason=str(parsed.get("sensitive_reason") or "")
                    or ("Sensitive category" if sensitive else ""),
                    provider=self.name,
                    suggested_filename=sugg[:80],
                    thumb_relpath=str(bundle.get("thumb_relpath") or ""),
                    width=bundle.get("width"),
                    height=bundle.get("height"),
                    duration_sec=bundle.get("duration_sec"),
                    captured_at=bundle.get("captured_at"),
                    metadata_patch=meta_patch,
                )
            )
        return out


class GridVlmVisualTagger:
    """Batch up to 4 images/thumbnails into a single 2x2 contact sheet VLM request."""

    name = "grid_vlm"
    supports_semantic_search = False

    def __init__(
        self,
        client: LocalAIClient,
        *,
        data_dir: Path | None = None,
        cell_size: int = 512,
        low_conf_threshold: float = 0.65,
        settings: AppSettings | None = None,
    ) -> None:
        self.client = client
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.cell_size = max(128, int(cell_size))
        self.low_conf_threshold = float(low_conf_threshold)
        self.settings = settings or getattr(client, "settings", None)

    def _resolve_thumb_path(self, item: dict[str, Any]) -> Path | None:
        rel = str(item.get("thumb_relpath") or "").strip()
        if not rel or self.data_dir is None:
            return None
        for candidate in (self.data_dir / "thumbnails" / rel, self.data_dir / rel):
            if os.path.isfile(to_long_path(candidate)):
                return candidate
        return None

    def _resolve_visual_source(self, item: dict[str, Any]) -> Path | bytes | None:
        raw_bytes = item.get("image_bytes")
        if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
            return bytes(raw_bytes)

        src_str = str(item.get("current_path") or item.get("source_path") or "").strip()
        src_path = Path(src_str) if src_str else None
        ext = normalize_ext(str(item.get("ext") or (src_path.suffix if src_path else "")))
        media_kind = str(item.get("media_kind") or classify_media_kind(ext))
        thumb_path = self._resolve_thumb_path(item)

        if media_kind == "video":
            if thumb_path is not None:
                return thumb_path
            if src_path is not None and os.path.isfile(to_long_path(src_path)):
                rendered = render_preview_jpeg(
                    src_path,
                    "video",
                    ext,
                    item.get("sidecars") if isinstance(item.get("sidecars"), list) else None,
                    max_dim=self.cell_size,
                )
                if rendered:
                    return rendered
            return None

        if media_kind in ("raw", "design") or ext == ".pdf":
            if thumb_path is not None:
                return thumb_path
            if src_path is not None and os.path.isfile(to_long_path(src_path)):
                rendered = render_preview_jpeg(
                    src_path,
                    media_kind,
                    ext,
                    item.get("sidecars") if isinstance(item.get("sidecars"), list) else None,
                    max_dim=self.cell_size,
                )
                if rendered:
                    return rendered
            return src_path if (src_path is not None and os.path.isfile(to_long_path(src_path))) else None

        if src_path is not None and os.path.isfile(to_long_path(src_path)):
            return src_path
        return thumb_path

    def _build_unit_and_extracted(
        self,
        item: dict[str, Any],
        source: Path | bytes | None,
    ) -> tuple[ScannedUnit, ExtractedContent]:
        src_str = str(item.get("current_path") or item.get("source_path") or item.get("original_name") or "item")
        src_path = Path(src_str)
        orig_name = str(item.get("original_name") or src_path.name or "item")
        ext = normalize_ext(str(item.get("ext") or src_path.suffix))
        media_kind = str(item.get("media_kind") or classify_media_kind(ext))
        unit = ScannedUnit(
            path=src_path,
            original_name=orig_name,
            ext=ext,
            media_kind=media_kind,  # type: ignore[arg-type]
            size_bytes=int(item.get("size_bytes") or 0),
            mtime_ns=int(item.get("mtime_ns") or 0),
            is_project_dir=bool(item.get("is_project_dir", False)),
            sidecars=list(item.get("sidecars") or []) if isinstance(item.get("sidecars"), list) else [],
        )
        max_dim = int(getattr(self.settings, "max_image_dim", 1024)) if self.settings else 1024
        b64 = _encode_single_source_b64(source, max_dim=max_dim)
        extracted = ExtractedContent(
            width=item.get("width"),
            height=item.get("height"),
            duration_sec=item.get("duration_sec"),
            captured_at=item.get("captured_at"),
            thumb_relpath=str(item.get("thumb_relpath") or ""),
            vlm_images_b64=[b64] if b64 else [],
            used_image_dim=max_dim if b64 else 0,
            doc_snippet=str(item.get("doc_snippet") or ""),
            ocr_text=str(item.get("ocr_text") or ""),
            metadata=dict(item.get("metadata") or {}) if isinstance(item.get("metadata"), dict) else {},
        )
        return unit, extracted

    async def _fallback_single(
        self,
        item: dict[str, Any],
        source: Path | bytes | None,
        taxonomy: TaxonomyConfig,
        prior_row: dict[str, Any] | None = None,
    ) -> VisualTagResult:
        from zhengli.ai.client import fallback_classify

        item_id = str(item.get("id") or item.get("item_id") or "")
        unit, extracted = self._build_unit_and_extracted(item, source)
        try:
            out, _model, _by = await asyncio.to_thread(
                self.client.classify,
                unit,
                extracted,
                taxonomy,
            )
            cat, sub = taxonomy.resolve(out.category_id, out.subcategory_id)
            sensitive = bool(out.sensitive) or taxonomy.is_sensitive_pair(cat.id, sub.id)
            return VisualTagResult(
                item_id=item_id,
                category_id=cat.id,
                subcategory_id=sub.id,
                caption=out.caption,
                tags=list(out.tags),
                confidence=float(out.confidence),
                sensitive=sensitive,
                sensitive_reason=out.sensitive_reason or ("Sensitive category" if sensitive else ""),
                provider=self.name,
            )
        except Exception as exc:
            if prior_row is not None:
                cat, sub = taxonomy.resolve(
                    str(prior_row.get("category_id") or "other"),
                    str(prior_row.get("subcategory_id") or "misc"),
                )
                sensitive = bool(prior_row.get("sensitive")) or taxonomy.is_sensitive_pair(cat.id, sub.id)
                return VisualTagResult(
                    item_id=item_id,
                    category_id=cat.id,
                    subcategory_id=sub.id,
                    caption=str(prior_row.get("caption") or ""),
                    tags=list(prior_row.get("tags") or []),
                    confidence=float(prior_row.get("confidence") or 0.0),
                    sensitive=sensitive,
                    sensitive_reason=str(prior_row.get("sensitive_reason") or ""),
                    provider=self.name,
                )
            fb = fallback_classify(unit, extracted, reason=f"Visual tag fallback: {exc}", taxonomy=taxonomy)
            cat, sub = taxonomy.resolve(fb.category_id, fb.subcategory_id)
            return VisualTagResult(
                item_id=item_id,
                category_id=cat.id,
                subcategory_id=sub.id,
                caption=fb.caption,
                tags=list(fb.tags),
                confidence=float(fb.confidence),
                sensitive=bool(fb.sensitive) or taxonomy.is_sensitive_pair(cat.id, sub.id),
                sensitive_reason=fb.sensitive_reason,
                provider="fallback",
            )

    async def tag_batch(
        self,
        items: list[dict[str, Any]],
        *,
        taxonomy: TaxonomyConfig,
        lang: str = "zh-CN",
    ) -> list[VisualTagResult]:
        if not items:
            return []

        video_items: list[dict[str, Any]] = []
        image_items: list[dict[str, Any]] = []
        for item in items:
            ext = normalize_ext(str(item.get("ext") or Path(str(item.get("source_path") or "")).suffix))
            mk = str(item.get("media_kind") or classify_media_kind(ext)).lower()
            if mk == "video":
                video_items.append(item)
            else:
                image_items.append(item)

        by_id: dict[str, VisualTagResult] = {}
        if video_items:
            vid_tagger = VideoStoryboardVlmTagger(
                self.client,
                data_dir=self.data_dir,
                settings=self.settings,
            )
            for vres in await vid_tagger.tag_batch(video_items, taxonomy=taxonomy, lang=lang):
                by_id[vres.item_id] = vres

        for start in range(0, len(image_items), 4):
            chunk = image_items[start : start + 4]
            sources: list[Path | bytes] = []
            raw_sources: list[Path | bytes | None] = []
            slots: list[dict[str, Any]] = []
            for idx, item in enumerate(chunk):
                src = self._resolve_visual_source(item)
                raw_sources.append(src)
                sources.append(src if src is not None else b"")
                src_path = Path(str(item.get("current_path") or item.get("source_path") or ""))
                slots.append(
                    {
                        "slot": idx + 1,
                        "item_id": str(item.get("id") or item.get("item_id") or ""),
                        "name": str(item.get("original_name") or src_path.name or f"item_{idx + 1}"),
                        "ext": normalize_ext(str(item.get("ext") or src_path.suffix)),
                        "media_kind": str(item.get("media_kind") or classify_media_kind(src_path.suffix)),
                        "size_bytes": int(item.get("size_bytes") or 0),
                        "width": item.get("width"),
                        "height": item.get("height"),
                        "parent": src_path.parent.name if str(src_path) else "",
                    }
                )

            grid_b64 = build_2x2_contact_sheet(sources, cell_size=self.cell_size)
            by_slot: dict[int, dict[str, Any]] = {}
            try:
                parsed_rows = await self.client.classify_visual_grid(
                    grid_b64,
                    slots,
                    taxonomy=taxonomy,
                    lang=lang,
                )
                for row in parsed_rows or []:
                    if not isinstance(row, dict):
                        continue
                    raw_slot = row.get("slot")
                    if isinstance(raw_slot, int) and 1 <= raw_slot <= len(chunk):
                        by_slot[raw_slot] = row
            except Exception:
                by_slot = {}

            for idx, item in enumerate(chunk):
                slot_num = idx + 1
                item_id = str(item.get("id") or item.get("item_id") or "")
                row = by_slot.get(slot_num)
                if row is not None:
                    try:
                        conf = float(row.get("confidence", 0.0))
                    except (TypeError, ValueError):
                        conf = 0.0
                    if conf >= self.low_conf_threshold:
                        cat, sub = taxonomy.resolve(
                            str(row.get("category_id") or "other"),
                            str(row.get("subcategory_id") or "misc"),
                        )
                        sensitive = bool(row.get("sensitive")) or taxonomy.is_sensitive_pair(cat.id, sub.id)
                        by_id[item_id] = VisualTagResult(
                            item_id=item_id,
                            category_id=cat.id,
                            subcategory_id=sub.id,
                            caption=str(row.get("caption") or "")[:600],
                            tags=[str(t).strip()[:32] for t in (row.get("tags") or []) if str(t).strip()][:10],
                            confidence=max(0.0, min(1.0, round(conf, 3))),
                            sensitive=sensitive,
                            sensitive_reason=str(row.get("sensitive_reason") or "")
                            or ("Sensitive category" if sensitive else ""),
                            provider=self.name,
                        )
                        continue
                # Missing slot or low confidence (< 0.65): fall back to single-item classify ONLY for this item.
                by_id[item_id] = await self._fallback_single(
                    item, raw_sources[idx], taxonomy, prior_row=row
                )

        ordered: list[VisualTagResult] = []
        for item in items:
            iid = str(item.get("id") or item.get("item_id") or "")
            if iid in by_id:
                ordered.append(by_id[iid])
            else:
                ordered.append(VisualTagResult(item_id=iid, provider="fallback"))
        return ordered


class SiglipOnnxVisualTagger:
    """Millisecond zero-shot visual tagger backed by SigLIP2 Multilingual ONNX."""

    name = "siglip_onnx"
    supports_semantic_search = True

    def __init__(
        self,
        semantic_engine: Any,
        *,
        data_dir: Path | None = None,
        batch_size: int = 16,
    ) -> None:
        self.semantic_engine = semantic_engine
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.batch_size = max(1, int(batch_size))

    def _resolve_thumb_path(self, item: dict[str, Any]) -> Path | None:
        rel = str(item.get("thumb_relpath") or "").strip()
        if not rel or self.data_dir is None:
            return None
        for candidate in (self.data_dir / "thumbnails" / rel, self.data_dir / rel):
            if os.path.isfile(to_long_path(candidate)):
                return candidate
        return None

    def _resolve_visual_source(self, item: dict[str, Any]) -> Path | bytes | None:
        raw_bytes = item.get("image_bytes")
        if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
            return bytes(raw_bytes)
        src_str = str(item.get("current_path") or item.get("source_path") or "").strip()
        src_path = Path(src_str) if src_str else None
        ext = normalize_ext(str(item.get("ext") or (src_path.suffix if src_path else "")))
        media_kind = str(item.get("media_kind") or classify_media_kind(ext))
        thumb_path = self._resolve_thumb_path(item)
        if media_kind == "video" or media_kind in ("raw", "design") or ext == ".pdf":
            if thumb_path is not None:
                return thumb_path
            if src_path is not None and os.path.isfile(to_long_path(src_path)):
                rendered = render_preview_jpeg(
                    src_path,
                    media_kind,
                    ext,
                    item.get("sidecars") if isinstance(item.get("sidecars"), list) else None,
                    max_dim=384,
                )
                if rendered:
                    return rendered
            return src_path if (media_kind != "video" and src_path is not None and os.path.isfile(to_long_path(src_path))) else None
        if src_path is not None and os.path.isfile(to_long_path(src_path)):
            return src_path
        return thumb_path

    async def tag_batch_with_embeddings(
        self,
        items: list[dict[str, Any]],
        *,
        taxonomy: TaxonomyConfig,
        lang: str = "zh-CN",
    ) -> tuple[list[VisualTagResult], dict[str, bytes]]:
        if not items:
            return [], {}
        thumbs_dir = (self.data_dir / "thumbnails") if self.data_dir is not None else None
        results_by_id: dict[str, VisualTagResult] = {}
        emb_by_id: dict[str, bytes] = {}
        valid_items: list[dict[str, Any]] = []
        valid_sources: list[Path | bytes] = []
        missing_ids: list[str] = []

        for item in items:
            iid = str(item.get("id") or item.get("item_id") or "")
            src_str = str(item.get("current_path") or item.get("source_path") or "").strip()
            src_path = Path(src_str) if src_str else None
            ext = normalize_ext(str(item.get("ext") or (src_path.suffix if src_path else "")))
            mk = str(item.get("media_kind") or classify_media_kind(ext)).lower()

            if mk == "video":
                if src_path is not None and os.path.isfile(to_long_path(src_path)):
                    cache_key = f"{src_str}|{int(item.get('size_bytes') or 0)}|{int(item.get('mtime_ns') or 0)}"
                    bundle = await asyncio.to_thread(
                        extract_video_content_bundle,
                        src_path,
                        thumbs_dir=thumbs_dir,
                        cache_key=cache_key,
                        max_frames=4,
                        thumb_dim=384,
                        build_storyboard=False,
                    )
                    frames = list(bundle.get("frames") or [])
                    if bundle.get("ok") and frames:
                        pred = await asyncio.to_thread(
                            self.semantic_engine.classify_video_frames,
                            frames,
                            taxonomy,
                            lang=lang,
                            spec_tags=list(bundle.get("spec_tags") or []),
                            captured_at=bundle.get("captured_at") or item.get("captured_at"),
                            mtime_ns=int(item.get("mtime_ns") or 0),
                            original_name=str(item.get("original_name") or src_path.name),
                        )
                        cat, sub = taxonomy.resolve(
                            str(pred.get("category_id") or "other"),
                            str(pred.get("subcategory_id") or "misc"),
                        )
                        sensitive = bool(pred.get("sensitive")) or taxonomy.is_sensitive_pair(cat.id, sub.id)
                        results_by_id[iid] = VisualTagResult(
                            item_id=iid,
                            category_id=cat.id,
                            subcategory_id=sub.id,
                            caption=str(pred.get("caption") or ""),
                            tags=list(pred.get("tags") or []),
                            confidence=float(pred.get("confidence") or 0.0),
                            sensitive=sensitive,
                            sensitive_reason=str(pred.get("sensitive_reason") or ("Sensitive category" if sensitive else "")),
                            provider=self.name,
                            suggested_filename=str(pred.get("suggested_filename") or ""),
                            thumb_relpath=str(bundle.get("thumb_relpath") or ""),
                            width=bundle.get("width"),
                            height=bundle.get("height"),
                            duration_sec=bundle.get("duration_sec"),
                            captured_at=bundle.get("captured_at"),
                            metadata_patch=dict(bundle.get("metadata") or {}),
                        )
                        vec = pred.get("embedding")
                        if vec is not None:
                            emb_by_id[iid] = vec.astype("float32").tobytes()
                        continue
                # Fallback to pre-existing thumbnail/bytes if video file cannot be decoded right now.
                thumb_fb = self._resolve_thumb_path(item)
                raw_bytes = item.get("image_bytes")
                if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
                    valid_items.append(item)
                    valid_sources.append(bytes(raw_bytes))
                elif thumb_fb is not None:
                    valid_items.append(item)
                    valid_sources.append(thumb_fb)
                else:
                    missing_ids.append(iid)
                continue

            src = self._resolve_visual_source(item)
            if src is None:
                missing_ids.append(iid)
                continue
            valid_items.append(item)
            valid_sources.append(src)

        if valid_sources:
            vecs = await asyncio.to_thread(
                self.semantic_engine.encode_images,
                valid_sources,
                batch_size=self.batch_size,
            )
            preds = await asyncio.to_thread(
                self.semantic_engine.zero_shot_classify_embeddings,
                vecs,
                taxonomy,
                lang=lang,
            )
            for item, vec, pred in zip(valid_items, vecs, preds):
                iid = str(item.get("id") or item.get("item_id") or "")
                cat, sub = taxonomy.resolve(
                    str(pred.get("category_id") or "other"),
                    str(pred.get("subcategory_id") or "misc"),
                )
                sensitive = bool(pred.get("sensitive")) or taxonomy.is_sensitive_pair(cat.id, sub.id)
                results_by_id[iid] = VisualTagResult(
                    item_id=iid,
                    category_id=cat.id,
                    subcategory_id=sub.id,
                    caption=str(pred.get("caption") or ""),
                    tags=list(pred.get("tags") or []),
                    confidence=float(pred.get("confidence") or 0.0),
                    sensitive=sensitive,
                    sensitive_reason=str(pred.get("sensitive_reason") or ("Sensitive category" if sensitive else "")),
                    provider=self.name,
                )
                emb_by_id[iid] = vec.astype("float32").tobytes()

        ordered: list[VisualTagResult] = []
        for item in items:
            iid = str(item.get("id") or item.get("item_id") or "")
            if iid in results_by_id:
                ordered.append(results_by_id[iid])
            elif iid in missing_ids:
                ordered.append(VisualTagResult(item_id=iid, provider="fallback"))
        return ordered, emb_by_id

    async def tag_batch(
        self,
        items: list[dict[str, Any]],
        *,
        taxonomy: TaxonomyConfig,
        lang: str = "zh-CN",
    ) -> list[VisualTagResult]:
        res, _embs = await self.tag_batch_with_embeddings(items, taxonomy=taxonomy, lang=lang)
        return res


def get_visual_tagger(
    settings: AppSettings,
    client: LocalAIClient,
    *,
    data_dir: Path | None = None,
    semantic_engine: Any = None,
) -> VisualTagger:
    """Factory returning the configured VisualTagger backend (SigLIP2 ONNX or 2x2 Grid VLM)."""
    backend = str(getattr(settings, "visual_tagger_backend", "siglip_onnx") or "siglip_onnx").strip().lower()
    if (
        backend == "siglip_onnx"
        and semantic_engine is not None
        and getattr(settings, "semantic_enabled", True)
        and semantic_engine.is_model_ready("siglip2")
    ):
        return SiglipOnnxVisualTagger(semantic_engine, data_dir=data_dir)
    return GridVlmVisualTagger(client, data_dir=data_dir, settings=settings)
