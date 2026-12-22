"""Non-destructive extractors for photos, RAW, videos, docs, scanned PDFs, design, audio, ebooks, and archives."""

from __future__ import annotations

import base64
import colorsys
import hashlib
import io
import json
import math
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image, ImageDraw, ImageFilter, ImageOps, ImageStat

from zhengli.config import AppSettings
from zhengli.extractors.fast_ocr import get_local_ocr_status, run_local_ocr
from zhengli.scanner.walker import ScannedUnit
from zhengli.utils import normalize_ext, to_long_path

# Register HEIC/HEIF/AVIF opener safely when pillow-heif is available.
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HAS_HEIF = True
except Exception:
    HAS_HEIF = False

try:
    import imagehash

    HAS_IMAGEHASH = True
except Exception:
    HAS_IMAGEHASH = False

try:
    import rawpy

    HAS_RAWPY = True
except Exception:
    HAS_RAWPY = False

try:
    import pypdf

    HAS_PYPDF = True
except Exception:
    HAS_PYPDF = False

try:
    import pypdfium2 as pdfium

    HAS_PDFIUM = True
except Exception:
    HAS_PDFIUM = False

try:
    import psd_tools

    HAS_PSD = True
except Exception:
    HAS_PSD = False

try:
    import resvg_py

    HAS_RESVG = True
except Exception:
    HAS_RESVG = False

try:
    import docx as python_docx

    HAS_DOCX = True
except Exception:
    HAS_DOCX = False

try:
    import openpyxl

    HAS_OPENPYXL = True
except Exception:
    HAS_OPENPYXL = False

try:
    import pptx as python_pptx

    HAS_PPTX = True
except Exception:
    HAS_PPTX = False

try:
    import mutagen

    HAS_MUTAGEN = True
except Exception:
    HAS_MUTAGEN = False

try:
    import py7zr

    HAS_PY7ZR = True
except Exception:
    HAS_PY7ZR = False

try:
    from ebooklib import ITEM_COVER, ITEM_DOCUMENT, epub

    HAS_EBOOKLIB = True
except Exception:
    HAS_EBOOKLIB = False

EXIF_TAG_MAP = {v: k for k, v in ExifTags.TAGS.items()}
IMAGE_RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS


@dataclass
class ExtractedContent:
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None
    captured_at: str | None = None
    phash: str = ""
    dhash: str = ""
    thumb_relpath: str = ""
    vlm_images_b64: list[str] = field(default_factory=list)
    used_image_dim: int = 0
    doc_snippet: str = ""
    ocr_text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def check_extractor_capabilities() -> dict[str, Any]:
    """Report installed Python libraries and external CLI utilities."""
    return {
        "ffmpeg": shutil.which("ffmpeg") or "",
        "ffprobe": shutil.which("ffprobe") or "",
        "tar_bsdtar": shutil.which("tar") or "",
        "seven_zip_cli": shutil.which("7z") or "",
        "unrar_cli": shutil.which("unrar") or "",
        "pillow_heif": HAS_HEIF,
        "imagehash": HAS_IMAGEHASH,
        "rawpy": HAS_RAWPY,
        "pypdf": HAS_PYPDF,
        "pypdfium2": HAS_PDFIUM,
        "psd_tools": HAS_PSD,
        "resvg_py": HAS_RESVG,
        "python_docx": HAS_DOCX,
        "openpyxl": HAS_OPENPYXL,
        "python_pptx": HAS_PPTX,
        "mutagen": HAS_MUTAGEN,
        "py7zr": HAS_PY7ZR,
        "ebooklib": HAS_EBOOKLIB,
        "local_ocr": get_local_ocr_status(),
    }


def _to_rgb(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA", "PA"):
        bg = Image.new("RGB", img.size, (245, 245, 245))
        alpha = img.convert("RGBA")
        bg.paste(alpha, mask=alpha.split()[-1])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _encode_jpeg_b64(img: Image.Image, max_dim: int, quality: int = 82) -> str:
    rgb = _to_rgb(img)
    copy = rgb.copy()
    copy.thumbnail((max_dim, max_dim), IMAGE_RESAMPLE)
    buf = io.BytesIO()
    copy.save(buf, format="JPEG", quality=quality, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _save_thumbnail(img: Image.Image, thumbs_dir: Path, cache_key: str, thumb_dim: int) -> str:
    digest = hashlib.blake2b(cache_key.encode("utf-8", errors="ignore"), digest_size=12).hexdigest()
    sub = digest[:2]
    rel = f"{sub}/{digest}.jpg"
    out_path = thumbs_dir / sub / f"{digest}.jpg"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rgb = _to_rgb(img)
    copy = rgb.copy()
    copy.thumbnail((thumb_dim, thumb_dim), IMAGE_RESAMPLE)
    copy.save(out_path, format="JPEG", quality=80, optimize=True)
    return rel


def _compute_image_hashes(img: Image.Image) -> tuple[str, str]:
    if not HAS_IMAGEHASH:
        return "", ""
    try:
        rgb = _to_rgb(img)
        return str(imagehash.phash(rgb)), str(imagehash.dhash(rgb))
    except Exception:
        return "", ""


def _read_exif(img: Image.Image) -> tuple[dict[str, Any], str | None]:
    meta: dict[str, Any] = {}
    captured_at: str | None = None
    try:
        exif = img.getexif()
        if not exif:
            return meta, None
        for tag_name in ("Make", "Model", "Software", "DateTimeOriginal", "DateTimeDigitized", "DateTime"):
            tag_id = EXIF_TAG_MAP.get(tag_name)
            if tag_id and tag_id in exif:
                val = exif.get(tag_id)
                if isinstance(val, bytes):
                    val = val.decode("utf-8", errors="ignore")
                text = str(val).strip().strip("\x00")
                if text:
                    meta[tag_name.lower()] = text[:120]
        # Check nested Exif SubIFD (0x8769) for DateTimeOriginal
        if hasattr(exif, "get_ifd"):
            try:
                sub_ifd = exif.get_ifd(0x8769)
                dto_id = EXIF_TAG_MAP.get("DateTimeOriginal")
                if dto_id and dto_id in sub_ifd:
                    val = str(sub_ifd[dto_id]).strip().strip("\x00")
                    if val:
                        meta["datetimeoriginal"] = val[:64]
            except Exception:
                pass
            try:
                gps_ifd = exif.get_ifd(0x8825)
                if gps_ifd:
                    meta["has_gps"] = True
            except Exception:
                pass
        captured_at = (
            meta.get("datetimeoriginal")
            or meta.get("datetimedigitized")
            or meta.get("datetime")
        )
    except Exception:
        pass
    return meta, captured_at


def _read_text_file(path: Path, max_chars: int) -> str:
    raw = b""
    with open(to_long_path(path), "rb") as f:
        raw = f.read(max_chars * 4)
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            text = raw.decode(enc)
            return text[:max_chars].strip()
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore")[:max_chars].strip()


def _format_ts(sec: float) -> str:
    total = max(0, int(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


_TEXT_HEAVY_IMAGE_HINTS = (
    "screenshot",
    "screen shot",
    "屏幕截图",
    "截屏",
    "snip",
    "capture",
    "wx_camera",
    "wechat",
    "微信",
    "qq",
    "chat",
    "聊天",
    "receipt",
    "invoice",
    "bill",
    "发票",
    "小票",
    "账单",
    "收据",
    "凭证",
    "报销",
    "订单",
    "order",
    "ticket",
    "机票",
    "车票",
    "身份证",
    "护照",
    "驾照",
    "银行卡",
    "证件",
    "idcard",
    "passport",
    "license",
    "whiteboard",
    "白板",
    "slide",
    "ppt",
    "note",
    "笔记",
    "合同",
    "contract",
    "scan",
    "扫描",
    "doc",
    "文档",
    "表格",
    "poster",
    "海报",
    "banner",
    "ui",
    "mockup",
    "wireframe",
)


def _should_run_local_ocr_on_photo(
    unit: ScannedUnit,
    width: int | None,
    height: int | None,
    meta: dict[str, Any],
) -> bool:
    """Heuristically detect text-bearing photos/screenshots/receipts/docs for zero-VRAM local OCR."""
    if not width or not height or max(width, height) < 200 or min(width, height) < 120:
        return False
    name_l = unit.original_name.lower()
    if any(tok in name_l for tok in _TEXT_HEAVY_IMAGE_HINTS):
        return True
    # Transparent icons/cutouts are rarely text documents unless filename says so.
    if meta.get("has_alpha") and float(meta.get("alpha_ratio") or 0.0) > 0.15:
        return False
    has_camera_exif = bool(meta.get("make") or meta.get("model"))
    # PNG / WebP / BMP without camera EXIF are overwhelmingly screenshots, UI captures, or exported docs.
    if not has_camera_exif and unit.ext in {".png", ".webp", ".bmp"} and max(width, height) >= 480:
        return True
    aspect = float(meta.get("aspect_ratio") or (width / max(1, height)))
    dom_color = str(meta.get("dominant_color") or "")
    # Portrait receipt / A4 / phone-screenshot aspect ratio
    if 0.35 <= aspect <= 0.82 and (not has_camera_exif or dom_color in ("white", "gray")):
        return True
    # Bright white/gray document/slide scan without camera EXIF
    if not has_camera_exif and dom_color in ("white", "gray") and max(width, height) >= 600:
        return True
    return False


def _pick_vlm_image_spec(
    unit: ScannedUnit,
    settings: AppSettings,
    *,
    is_contact_sheet: bool = False,
    dim_override: int | None = None,
    quality_override: int | None = None,
) -> tuple[int, int]:
    """Choose (max_dim, jpeg_quality) balancing speed on compact assets against fine-text legibility."""
    hi_dim = int(settings.max_image_dim)
    if dim_override is not None:
        return max(256, int(dim_override)), int(quality_override or 84)
    profile = getattr(settings, "analysis_profile", "fast")
    if profile == "deep" or is_contact_sheet or unit.ext == ".pdf":
        return hi_dim, int(quality_override or 84)
    name_l = unit.original_name.lower()
    if any(tok in name_l for tok in _TEXT_HEAVY_IMAGE_HINTS):
        return hi_dim, int(quality_override or 84)
    fast_dim = min(hi_dim, int(getattr(settings, "fast_image_dim", 640)))
    if profile == "balanced":
        return min(hi_dim, max(fast_dim, 768)), int(quality_override or 80)
    return fast_dim, int(quality_override or 78)


def _compute_dimension_facets(width: int | None, height: int | None) -> dict[str, Any]:
    if not width or not height or width <= 0 or height <= 0:
        return {}
    ratio = width / height
    if ratio >= 2.1:
        orientation = "ultrawide"
    elif ratio > 1.15:
        orientation = "landscape"
    elif ratio < 0.87:
        orientation = "portrait"
    else:
        orientation = "square"
    long_side = max(width, height)
    if long_side >= 3840:
        tier = "4K+"
    elif long_side >= 2560:
        tier = "2K"
    elif long_side >= 1280:
        tier = "HD"
    elif long_side <= 256:
        tier = "icon"
    else:
        tier = "SD"
    return {
        "aspect_ratio": round(ratio, 2),
        "orientation": orientation,
        "resolution_tier": tier,
    }


def _detect_alpha(img: Image.Image) -> tuple[bool, float]:
    has_channel = img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)
    if not has_channel:
        return False, 0.0
    try:
        rgba = img.convert("RGBA")
        rgba.thumbnail((64, 64))
        alpha_ch = rgba.getchannel("A")
        alpha_bytes = list(alpha_ch.get_flattened_data() if hasattr(alpha_ch, "get_flattened_data") else alpha_ch.getdata())
        if not alpha_bytes:
            return False, 0.0
        transparent = sum(1 for a in alpha_bytes if a < 245)
        if transparent == 0:
            return False, 0.0
        return True, round(transparent / len(alpha_bytes), 2)
    except Exception:
        return False, 0.0


def _classify_hsv_bucket(h: float, s: float, v: float) -> str:
    if v < 0.16:
        return "black"
    if s < 0.14:
        return "white" if v > 0.84 else "gray"
    deg = h * 360.0
    if deg < 15 or deg >= 345:
        return "pink" if (v > 0.72 and s < 0.55) else "red"
    if deg < 42:
        return "brown" if v < 0.52 else "orange"
    if deg < 68:
        return "yellow"
    if deg < 162:
        return "green"
    if deg < 200:
        return "cyan"
    if deg < 258:
        return "blue"
    if deg < 305:
        return "purple"
    return "pink"


def _dominant_color_name(img: Image.Image) -> str:
    try:
        rgba = img.convert("RGBA")
        rgba.thumbnail((32, 32))
        counts: Counter[str] = Counter()
        pixels = rgba.get_flattened_data() if hasattr(rgba, "get_flattened_data") else rgba.getdata()
        for r, g, b, a in pixels:
            if a < 128:
                continue
            h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            bucket = _classify_hsv_bucket(h, s, v)
            # Slight weight boost for chromatic hues so colorful subjects on white/gray keep useful hue hints.
            counts[bucket] += 2 if bucket not in ("black", "white", "gray") else 1
        if not counts:
            return ""
        return counts.most_common(1)[0][0]
    except Exception:
        return ""


def _extract_visual_facets(img: Image.Image, width: int | None, height: int | None) -> dict[str, Any]:
    """Extract fast (~0.2 ms) zero-LLM creative asset facets: aspect, orientation, resolution tier, alpha, color."""
    facets = _compute_dimension_facets(width, height)
    has_alpha, alpha_ratio = _detect_alpha(img)
    if has_alpha:
        facets["has_alpha"] = True
        facets["alpha_ratio"] = alpha_ratio
    else:
        facets["has_alpha"] = False
    color = _dominant_color_name(img)
    if color:
        facets["dominant_color"] = color
    return facets


def _extract_photo(
    unit: ScannedUnit,
    settings: AppSettings,
    thumbs_dir: Path,
    cache_key: str,
    *,
    dim_override: int | None = None,
    quality_override: int | None = None,
    skip_vlm_encode: bool = False,
) -> ExtractedContent:
    out = ExtractedContent()
    vlm_dim, vlm_q = _pick_vlm_image_spec(
        unit, settings, dim_override=dim_override, quality_override=quality_override
    )
    with Image.open(to_long_path(unit.path)) as raw_img:
        if getattr(raw_img, "is_animated", False):
            out.metadata["animated"] = True
            out.metadata["n_frames"] = getattr(raw_img, "n_frames", 1)
            raw_img.seek(0)
        exif_meta, captured_at = _read_exif(raw_img)
        img = ImageOps.exif_transpose(raw_img)
        out.width, out.height = img.size
        out.captured_at = captured_at
        out.metadata.update(exif_meta)
        out.metadata["format"] = raw_img.format or unit.ext.lstrip(".").upper()
        out.metadata.update(_extract_visual_facets(img, out.width, out.height))
        out.phash, out.dhash = _compute_image_hashes(img)
        out.thumb_relpath = _save_thumbnail(img, thumbs_dir, cache_key, settings.thumb_dim)
        if getattr(settings, "enable_local_ocr", True) and _should_run_local_ocr_on_photo(
            unit, out.width, out.height, out.metadata
        ):
            ocr_text = run_local_ocr(img)
            if ocr_text:
                out.ocr_text = ocr_text
                out.metadata["local_ocr_chars"] = len("".join(ocr_text.split()))
        if not skip_vlm_encode:
            out.vlm_images_b64.append(_encode_jpeg_b64(img, vlm_dim, quality=vlm_q))
            out.used_image_dim = min(vlm_dim, max(out.width or vlm_dim, out.height or vlm_dim))
    return out


def _extract_raw(
    unit: ScannedUnit,
    settings: AppSettings,
    thumbs_dir: Path,
    cache_key: str,
    *,
    dim_override: int | None = None,
    quality_override: int | None = None,
    skip_vlm_encode: bool = False,
) -> ExtractedContent:
    out = ExtractedContent()
    out.metadata["is_raw"] = True
    vlm_dim, vlm_q = _pick_vlm_image_spec(
        unit, settings, dim_override=dim_override, quality_override=quality_override
    )

    def _populate_raw_image(img: Image.Image, source_label: str) -> ExtractedContent:
        out.width, out.height = img.size
        out.metadata["preview_source"] = source_label
        out.metadata.update(_extract_visual_facets(img, out.width, out.height))
        out.phash, out.dhash = _compute_image_hashes(img)
        out.thumb_relpath = _save_thumbnail(img, thumbs_dir, cache_key, settings.thumb_dim)
        if not skip_vlm_encode:
            out.vlm_images_b64.append(_encode_jpeg_b64(img, vlm_dim, quality=vlm_q))
            out.used_image_dim = min(vlm_dim, max(out.width or vlm_dim, out.height or vlm_dim))
        return out

    # Prefer companion JPG sidecar if paired — instant & includes full EXIF.
    companion_jpg = next(
        (Path(s) for s in unit.sidecars if normalize_ext(Path(s).suffix) in {".jpg", ".jpeg", ".heic"} and os.path.exists(s)),
        None,
    )
    if companion_jpg is not None:
        try:
            with Image.open(to_long_path(companion_jpg)) as raw_img:
                exif_meta, captured_at = _read_exif(raw_img)
                img = ImageOps.exif_transpose(raw_img)
                out.captured_at = captured_at
                out.metadata.update(exif_meta)
                return _populate_raw_image(img, "sidecar_jpg")
        except Exception as exc:
            out.warnings.append(f"Sidecar JPG fallback failed: {exc}")

    if HAS_RAWPY:
        try:
            with rawpy.imread(to_long_path(unit.path)) as raw:
                try:
                    thumb = raw.extract_thumb()
                    if thumb.format == rawpy.ThumbFormat.JPEG:
                        with Image.open(io.BytesIO(thumb.data)) as tim:
                            exif_meta, captured_at = _read_exif(tim)
                            img = ImageOps.exif_transpose(tim)
                            out.captured_at = captured_at
                            out.metadata.update(exif_meta)
                            return _populate_raw_image(img, "raw_embedded_jpeg")
                    elif thumb.format == rawpy.ThumbFormat.BITMAP:
                        return _populate_raw_image(Image.fromarray(thumb.data), "raw_embedded_bitmap")
                except Exception:
                    rgb = raw.postprocess(half_size=True, use_camera_wb=True, no_auto_bright=True)
                    return _populate_raw_image(Image.fromarray(rgb), "raw_postprocess_half")
        except Exception as exc:
            out.warnings.append(f"rawpy failed: {exc}")

    # Last-resort Pillow open (works on some DNG/TIFF-based RAWs)
    try:
        return _extract_photo(
            unit,
            settings,
            thumbs_dir,
            cache_key,
            dim_override=dim_override,
            quality_override=quality_override,
            skip_vlm_encode=skip_vlm_encode,
        )
    except Exception as exc:
        out.warnings.append(f"RAW preview unavailable: {exc}")
        return out


def _is_nearly_blank_tile(img: Image.Image) -> bool:
    """Detect solid-color background padding tile (#141418) when ffmpeg produced fewer frames than grid slots."""
    try:
        small = img.convert("RGB")
        small.thumbnail((24, 24))
        extrema = small.getextrema()
        return all((hi - lo) <= 6 for lo, hi in extrema)
    except Exception:
        return False


_HWACCEL_LOCK = threading.Lock()
_HWACCEL_CACHE: dict[str, list[str]] = {}


def _probe_ffmpeg_hwaccel(ffmpeg_bin: str) -> list[str]:
    """Probe and memoize Windows D3D11VA hardware decode flags per ffmpeg binary."""
    if not ffmpeg_bin:
        return []
    with _HWACCEL_LOCK:
        cached = _HWACCEL_CACHE.get(ffmpeg_bin)
    if cached is not None:
        return list(cached)

    flags: list[str] = []
    if os.name == "nt":
        creationflags = subprocess.CREATE_NO_WINDOW
        try:
            res = subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-hwaccels"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=5,
                creationflags=creationflags,
            )
            if res.returncode == 0 and res.stdout:
                hw_tokens = {
                    line.strip().lower()
                    for line in res.stdout.splitlines()
                    if line.strip() and not line.strip().lower().startswith("hardware")
                }
                if "d3d11va" in hw_tokens:
                    flags = ["-hwaccel", "d3d11va"]
        except Exception:
            flags = []

    with _HWACCEL_LOCK:
        _HWACCEL_CACHE[ffmpeg_bin] = flags
    return list(flags)


def _image_sharpness_score(img: Image.Image) -> float:
    """Fast edge-variance sharpness proxy in pure Pillow (<0.5ms on a thumbnail tile)."""
    try:
        gray = img.convert("L")
        gray.thumbnail((160, 160), IMAGE_RESAMPLE)
        edges = gray.filter(ImageFilter.FIND_EDGES)
        return float(ImageStat.Stat(edges).var[0])
    except Exception:
        return 0.0


def _extract_video_single_pass(
    ffmpeg: str,
    unit: ScannedUnit,
    dur: float,
    timestamps: list[float],
    width: int | None,
    height: int | None,
    creationflags: int,
    *,
    return_tiles: bool = False,
    tile_w: int = 340,
) -> tuple[Any, ...] | None:
    """Single-pass zero-temp-file ffmpeg contact sheet extraction piped via stdout (`pipe:1`).

    Tries cached hardware decode (`-hwaccel d3d11va` on Windows when available) first,
    then automatically retries pure CPU decode if ffmpeg exits non-zero.
    Returns `(contact_sheet_or_single_img, representative_tile_img, keyframes_count)` by default,
    or a 4-tuple appending un-annotated keyframe `tiles: list[Image.Image]` when `return_tiles=True`.
    """
    hw_flags = _probe_ffmpeg_hwaccel(ffmpeg)
    attempts: list[list[str]] = [hw_flags, []] if hw_flags else [[]]

    def _run_attempts(build_cmd: Any, timeout: int) -> bytes | None:
        for flags in attempts:
            cmd = build_cmd(flags)
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=creationflags)
                if res.returncode == 0 and res.stdout:
                    return res.stdout
            except Exception:
                continue
        return None

    n_frames = len(timestamps)
    if n_frames <= 1:
        def _single_cmd(flags: list[str]) -> list[str]:
            return [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                *flags,
                "-ss",
                str(timestamps[0] if timestamps else 0.0),
                "-i",
                str(unit.path),
                "-frames:v",
                "1",
                "-vf",
                f"scale='min({max(320, int(tile_w))},iw)':-2",
                "-q:v",
                "4",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ]

        stdout = _run_attempts(_single_cmd, timeout=15)
        if stdout:
            try:
                with Image.open(io.BytesIO(stdout)) as im:
                    rgb = _to_rgb(im).copy()
                    if return_tiles:
                        return rgb, rgb, 1, [rgb.copy()]
                    return rgb, rgb, 1
            except Exception:
                return None
        return None

    cols = 3 if n_frames >= 5 else 2
    rows = math.ceil(n_frames / cols)
    eff_tile_w = max(240, min(480, int(tile_w)))
    eff_tile_w -= eff_tile_w % 2
    tile_h = max(160, min(360, int(eff_tile_w * ((height or 180) / max(1, width or 320)))))
    tile_h -= tile_h % 2  # keep even for ffmpeg filters
    pad = 8

    if dur < 30.0:
        # Short clips: single-pass decode + fps + tile directly to stdout (uses -skip_frame nokey for 8-30s).
        fps_rate = max(0.05, n_frames / max(0.5, dur))
        vf = (
            f"fps={fps_rate:.4f},"
            f"scale={eff_tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
            f"pad={eff_tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=0x141418,"
            f"tile={cols}x{rows}:padding={pad}:margin={pad}:color=0x141418"
        )

        def _short_cmd(flags: list[str]) -> list[str]:
            cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", *flags]
            if dur >= 8.0:
                cmd.extend(["-skip_frame", "nokey"])
            cmd.extend(
                [
                    "-i",
                    str(unit.path),
                    "-vf",
                    vf,
                    "-frames:v",
                    "1",
                    "-q:v",
                    "4",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "pipe:1",
                ]
            )
            return cmd

        build_cmd = _short_cmd
    else:
        # >=30s clips: O(1) constant-time multi-seek (-noaccurate_seek -ss <ts> -t 0.15 -i) + trim + concat + tile!
        fc_parts: list[str] = []
        labels: list[str] = []
        for i in range(len(timestamps)):
            fc_parts.append(
                f"[{i}:v]trim=end_frame=1,setpts=PTS-STARTPTS,"
                f"scale={eff_tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
                f"pad={eff_tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=0x141418[v{i}]"
            )
            labels.append(f"[v{i}]")
        fc_parts.append(
            f"{''.join(labels)}concat=n={n_frames}:v=1:a=0,"
            f"tile={cols}x{rows}:padding={pad}:margin={pad}:color=0x141418[out]"
        )
        filter_complex = ";".join(fc_parts)

        def _long_cmd(flags: list[str]) -> list[str]:
            cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
            for ts in timestamps:
                cmd.extend([*flags, "-noaccurate_seek", "-ss", str(ts), "-t", "0.15", "-i", str(unit.path)])
            cmd.extend(
                [
                    "-filter_complex",
                    filter_complex,
                    "-map",
                    "[out]",
                    "-frames:v",
                    "1",
                    "-q:v",
                    "4",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "pipe:1",
                ]
            )
            return cmd

        build_cmd = _long_cmd

    stdout = _run_attempts(build_cmd, timeout=25)
    if not stdout:
        return None
    try:
        with Image.open(io.BytesIO(stdout)) as raw_sheet:
            sheet = _to_rgb(raw_sheet).copy()
    except Exception:
        return None

    # Crop raw un-annotated tiles cleanly before drawing timestamp overlays.
    def _crop_tile(idx: int) -> Image.Image | None:
        r, c = divmod(idx, cols)
        x0 = pad + c * (eff_tile_w + pad)
        y0 = pad + r * (tile_h + pad)
        if x0 + eff_tile_w <= sheet.width and y0 + tile_h <= sheet.height:
            return sheet.crop((x0, y0, x0 + eff_tile_w, y0 + tile_h))
        return None

    raw_tiles: list[Image.Image] = []
    for idx in range(n_frames):
        cropped = _crop_tile(idx)
        if cropped is not None:
            raw_tiles.append(cropped)

    tile0 = raw_tiles[0] if raw_tiles else None
    tile1 = raw_tiles[1] if len(raw_tiles) >= 2 else None
    rep_img: Image.Image
    if tile1 is not None and not _is_nearly_blank_tile(tile1):
        rep_img = tile1
    elif tile0 is not None:
        rep_img = tile0
    else:
        rep_img = sheet

    # Overlay crisp timestamp labels onto the contact sheet in Pillow (<1ms).
    draw = ImageDraw.Draw(sheet)
    for idx, ts in enumerate(timestamps):
        r, c = divmod(idx, cols)
        x0 = pad + c * (eff_tile_w + pad)
        y0 = pad + r * (tile_h + pad)
        if x0 + 40 < sheet.width and y0 + 24 < sheet.height:
            label = _format_ts(ts)
            draw.rectangle([x0 + 4, y0 + 4, x0 + 10 + len(label) * 7, y0 + 20], fill=(0, 0, 0))
            draw.text((x0 + 7, y0 + 6), label, fill=(255, 255, 255))

    if return_tiles:
        return sheet, rep_img, n_frames, (raw_tiles if raw_tiles else [rep_img])
    return sheet, rep_img, n_frames


def _probe_video_metadata(
    ffprobe: str,
    path: Path,
    creationflags: int,
) -> tuple[int | None, int | None, float | None, str | None, dict[str, Any]]:
    """Run ffprobe once and return `(width, height, duration_sec, captured_at, metadata)`."""
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None
    captured_at: str | None = None
    meta: dict[str, Any] = {}
    try:
        probe = subprocess.run(
            [
                ffprobe,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=20,
            creationflags=creationflags,
        )
        if probe.returncode == 0 and probe.stdout:
            info = json.loads(probe.stdout)
            fmt = info.get("format", {}) or {}
            if fmt.get("duration"):
                try:
                    duration_sec = round(float(fmt["duration"]), 2)
                except ValueError:
                    pass
            tags = fmt.get("tags", {}) or {}
            ct = tags.get("creation_time") or tags.get("DATE")
            if ct:
                captured_at = str(ct)
            meta["format_name"] = fmt.get("format_name", "")
            if fmt.get("bit_rate"):
                try:
                    meta["bit_rate"] = int(float(fmt["bit_rate"]))
                except ValueError:
                    pass

            streams = info.get("streams", []) or []
            audio_count = 0
            sub_count = 0
            for st in streams:
                ctype = st.get("codec_type")
                if ctype == "video" and width is None:
                    width = st.get("width")
                    height = st.get("height")
                    meta["video_codec"] = st.get("codec_name", "")
                    r_fps = st.get("avg_frame_rate") or st.get("r_frame_rate") or ""
                    if "/" in r_fps:
                        num, den = r_fps.split("/", 1)
                        try:
                            if float(den) > 0:
                                meta["fps"] = round(float(num) / float(den), 2)
                        except ValueError:
                            pass
                    if width and height:
                        meta.update(_compute_dimension_facets(width, height))
                elif ctype == "audio":
                    audio_count += 1
                elif ctype == "subtitle":
                    sub_count += 1
            meta["audio_streams"] = audio_count
            meta["subtitle_streams"] = sub_count
    except Exception:
        pass
    return width, height, duration_sec, captured_at, meta


def _build_video_spec_tags(
    width: int | None,
    height: int | None,
    duration_sec: float | None,
    metadata: dict[str, Any],
) -> list[str]:
    """Derive concise objective video spec tags (appended after semantic content tags)."""
    specs: list[str] = []
    tier = str(metadata.get("resolution_tier") or "")
    if not tier and width and height:
        tier = str(_compute_dimension_facets(width, height).get("resolution_tier") or "")
    if tier == "4K+":
        specs.append("4K")
    elif tier == "2K":
        specs.append("2K")

    orient = str(metadata.get("orientation") or "")
    if not orient and width and height:
        orient = str(_compute_dimension_facets(width, height).get("orientation") or "")
    if orient == "portrait":
        specs.append("竖屏")
    elif orient == "landscape":
        specs.append("横屏")

    fps = metadata.get("fps")
    if isinstance(fps, (int, float)) and fps >= 50:
        specs.append("60fps" if fps <= 90 else f"{int(round(fps))}fps")

    dur = float(duration_sec or 0.0)
    if dur >= 600:
        specs.append("长视频")
    elif 0 < dur <= 60:
        specs.append("短视频")

    if metadata.get("audio_streams") == 0:
        specs.append("静音素材")
    return specs


def _extract_video_tiles_fallback(
    ffmpeg: str,
    path: Path,
    timestamps: list[float],
    tile_w: int,
    creationflags: int,
) -> list[tuple[float, Image.Image]]:
    """Fallback per-timestamp ffmpeg seek piped directly via stdout (zero temp files)."""
    frames: list[tuple[float, Image.Image]] = []
    eff_w = max(240, min(480, int(tile_w)))
    for ts in timestamps:
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            str(ts),
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"scale='min({eff_w},iw)':-2",
            "-q:v",
            "4",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "pipe:1",
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=15, creationflags=creationflags)
            if res.returncode == 0 and res.stdout:
                with Image.open(io.BytesIO(res.stdout)) as fim:
                    frames.append((ts, _to_rgb(fim).copy()))
        except Exception:
            continue
    return frames


def extract_video_content_bundle(
    path: Path,
    *,
    thumbs_dir: Path | None = None,
    cache_key: str = "",
    max_frames: int = 4,
    thumb_dim: int = 384,
    build_storyboard: bool = False,
    storyboard_dim: int = 1024,
) -> dict[str, Any]:
    """Extract multi-frame un-annotated video keyframes, metadata, thumbnail, and optional storyboard."""
    empty: dict[str, Any] = {
        "ok": False,
        "frames": [],
        "rep_image": None,
        "thumb_relpath": "",
        "storyboard_b64": "",
        "width": None,
        "height": None,
        "duration_sec": None,
        "captured_at": None,
        "metadata": {},
        "spec_tags": [],
    }
    if not path.exists() or not path.is_file():
        return empty
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg:
        return empty

    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None
    captured_at: str | None = None
    meta: dict[str, Any] = {}
    if ffprobe:
        width, height, duration_sec, captured_at, meta = _probe_video_metadata(
            ffprobe, path, creationflags
        )

    dur = float(duration_sec or 0.0)
    n_req = max(1, int(max_frames))
    if dur <= 1.2:
        timestamps = [0.0]
    elif dur <= 2.0:
        n_short = min(2, n_req)
        timestamps = [round(dur * 0.25, 2)] if n_short == 1 else [round(dur * 0.25, 2), round(dur * 0.75, 2)]
    elif n_req >= 6:
        ratios = [0.08, 0.25, 0.42, 0.60, 0.77, 0.90]
        timestamps = [round(dur * r, 2) for r in ratios[:n_req]]
    elif n_req == 4:
        timestamps = [round(dur * r, 2) for r in (0.12, 0.36, 0.62, 0.85)]
    elif n_req == 1:
        timestamps = [round(dur * 0.25, 2)]
    else:
        timestamps = [round(dur * (0.10 + 0.80 * (i / max(1, n_req - 1))), 2) for i in range(n_req)]

    try:
        st = path.stat()
        size_bytes = st.st_size
        mtime_ns = st.st_mtime_ns
    except OSError:
        size_bytes = 0
        mtime_ns = 0

    unit = ScannedUnit(
        path=path,
        original_name=path.name,
        ext=normalize_ext(path.suffix),
        media_kind="video",
        size_bytes=size_bytes,
        mtime_ns=mtime_ns,
    )
    eff_tile_w = max(320, min(480, int(thumb_dim)))
    fast_vid = _extract_video_single_pass(
        ffmpeg,
        unit,
        dur,
        timestamps,
        width,
        height,
        creationflags,
        return_tiles=True,
        tile_w=eff_tile_w,
    )

    sheet: Image.Image | None = None
    tiles: list[Image.Image] = []
    if fast_vid is not None:
        sheet, _rep_default, n_sampled, raw_tiles = fast_vid
        tiles = list(raw_tiles or [])
        meta["keyframes_sampled"] = n_sampled
        meta["video_extract_mode"] = "single_pass"
    else:
        fb_pairs = _extract_video_tiles_fallback(ffmpeg, path, timestamps, eff_tile_w, creationflags)
        if fb_pairs:
            tiles = [im for _ts, im in fb_pairs]
            meta["keyframes_sampled"] = len(tiles)
            meta["video_extract_mode"] = "fallback_seek"
            if build_storyboard:
                cols = 3 if len(fb_pairs) >= 5 else 2
                rows = math.ceil(len(fb_pairs) / cols)
                sw, sh = fb_pairs[0][1].size
                tw = 340
                th = max(160, min(360, int(tw * (sh / max(1, sw)))))
                pad = 8
                sheet = Image.new("RGB", (cols * tw + (cols + 1) * pad, rows * th + (rows + 1) * pad), (20, 20, 24))
                draw = ImageDraw.Draw(sheet)
                for idx, (ts, fim) in enumerate(fb_pairs):
                    r, c = divmod(idx, cols)
                    x0 = pad + c * (tw + pad)
                    y0 = pad + r * (th + pad)
                    fitted = ImageOps.contain(fim, (tw, th), IMAGE_RESAMPLE)
                    sheet.paste(fitted, (x0 + (tw - fitted.width) // 2, y0 + (th - fitted.height) // 2))
                    label = _format_ts(ts)
                    draw.rectangle([x0 + 4, y0 + 4, x0 + 10 + len(label) * 7, y0 + 20], fill=(0, 0, 0))
                    draw.text((x0 + 7, y0 + 6), label, fill=(255, 255, 255))

    if not tiles:
        return {**empty, "width": width, "height": height, "duration_sec": duration_sec, "captured_at": captured_at, "metadata": meta}

    # Filter blank padding tiles (keep >= 1 tile even for flat solid-color clips).
    non_blank = [t for t in tiles if not _is_nearly_blank_tile(t)]
    clean_tiles = non_blank if non_blank else [tiles[0]]

    rep_image = max(clean_tiles, key=_image_sharpness_score)
    dom = _dominant_color_name(rep_image)
    if dom:
        meta["dominant_color"] = dom

    thumb_relpath = ""
    if thumbs_dir is not None:
        eff_key = cache_key or f"{path}|{size_bytes}|{mtime_ns}"
        try:
            thumb_relpath = _save_thumbnail(rep_image, thumbs_dir, eff_key, thumb_dim)
        except Exception:
            thumb_relpath = ""

    storyboard_b64 = ""
    if build_storyboard:
        sb_img = sheet if sheet is not None else rep_image
        storyboard_b64 = _encode_jpeg_b64(sb_img, storyboard_dim, quality=84)

    spec_tags = _build_video_spec_tags(width, height, duration_sec, meta)
    return {
        "ok": True,
        "frames": clean_tiles,
        "rep_image": rep_image,
        "thumb_relpath": thumb_relpath,
        "storyboard_b64": storyboard_b64,
        "width": width,
        "height": height,
        "duration_sec": duration_sec,
        "captured_at": captured_at,
        "metadata": meta,
        "spec_tags": spec_tags,
    }


def _extract_video(
    unit: ScannedUnit,
    settings: AppSettings,
    thumbs_dir: Path,
    cache_key: str,
    *,
    skip_vlm_encode: bool = False,
) -> ExtractedContent:
    out = ExtractedContent()
    ffprobe = shutil.which("ffprobe")
    ffmpeg = shutil.which("ffmpeg")
    if not ffprobe:
        out.warnings.append("ffprobe not found on PATH")
        return out

    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        probe = subprocess.run(
            [
                ffprobe,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(unit.path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=20,
            creationflags=creationflags,
        )
        if probe.returncode == 0 and probe.stdout:
            info = json.loads(probe.stdout)
            fmt = info.get("format", {})
            if fmt.get("duration"):
                try:
                    out.duration_sec = round(float(fmt["duration"]), 2)
                except ValueError:
                    pass
            tags = fmt.get("tags", {}) or {}
            ct = tags.get("creation_time") or tags.get("DATE")
            if ct:
                out.captured_at = str(ct)
            out.metadata["format_name"] = fmt.get("format_name", "")
            if fmt.get("bit_rate"):
                out.metadata["bit_rate"] = int(float(fmt["bit_rate"]))

            streams = info.get("streams", []) or []
            audio_count = 0
            sub_count = 0
            for st in streams:
                ctype = st.get("codec_type")
                if ctype == "video" and out.width is None:
                    out.width = st.get("width")
                    out.height = st.get("height")
                    out.metadata["video_codec"] = st.get("codec_name", "")
                    r_fps = st.get("avg_frame_rate") or st.get("r_frame_rate") or ""
                    if "/" in r_fps:
                        num, den = r_fps.split("/", 1)
                        try:
                            if float(den) > 0:
                                out.metadata["fps"] = round(float(num) / float(den), 2)
                        except ValueError:
                            pass
                    if out.width and out.height:
                        out.metadata.update(_compute_dimension_facets(out.width, out.height))
                elif ctype == "audio":
                    audio_count += 1
                elif ctype == "subtitle":
                    sub_count += 1
            out.metadata["audio_streams"] = audio_count
            out.metadata["subtitle_streams"] = sub_count
    except Exception as exc:
        out.warnings.append(f"ffprobe error: {exc}")

    if not ffmpeg:
        out.warnings.append("ffmpeg not found on PATH")
        return out

    dur = out.duration_sec or 0.0
    n_frames = settings.video_keyframes
    if dur <= 1.5:
        timestamps = [0.0]
    elif dur < 8.0:
        n_use = min(n_frames, 3)
        timestamps = [round(dur * (i + 0.5) / n_use, 2) for i in range(n_use)]
    else:
        timestamps = [
            round(dur * (0.06 + 0.88 * (i / max(1, n_frames - 1))), 2)
            for i in range(n_frames)
        ]

    # Fast single-pass ffmpeg contact sheet piped to stdout (3.8x-5.8x faster, zero temp files).
    fast_vid = _extract_video_single_pass(
        ffmpeg, unit, dur, timestamps, out.width, out.height, creationflags
    )
    if fast_vid is not None:
        sheet, rep_img, n_sampled = fast_vid
        dom = _dominant_color_name(rep_img)
        if dom:
            out.metadata["dominant_color"] = dom
        out.thumb_relpath = _save_thumbnail(rep_img, thumbs_dir, cache_key, settings.thumb_dim)
        out.phash, out.dhash = _compute_image_hashes(rep_img)
        out.metadata["keyframes_sampled"] = n_sampled
        out.metadata["video_extract_mode"] = "single_pass"
        if not skip_vlm_encode:
            sheet_dim, sheet_q = _pick_vlm_image_spec(
                unit, settings, is_contact_sheet=(n_sampled > 1)
            )
            out.vlm_images_b64.append(_encode_jpeg_b64(sheet, sheet_dim, quality=sheet_q))
            out.used_image_dim = sheet_dim
        return out

    # Safe fallback: legacy per-timestamp extraction when single-pass filtergraph fails on unusual containers.
    frames: list[tuple[float, Image.Image]] = []
    with tempfile.TemporaryDirectory(prefix="zhengli_vid_") as tmpdir:
        for idx, ts in enumerate(timestamps):
            frame_file = Path(tmpdir) / f"f_{idx}.jpg"
            cmd = [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                str(ts),
                "-i",
                str(unit.path),
                "-frames:v",
                "1",
                "-vf",
                "scale='min(480,iw)':-2",
                "-q:v",
                "4",
                "-y",
                str(frame_file),
            ]
            try:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=15,
                    creationflags=creationflags,
                )
                if res.returncode == 0 and frame_file.exists():
                    with Image.open(frame_file) as fim:
                        frames.append((ts, _to_rgb(fim).copy()))
            except Exception:
                continue

    if not frames:
        out.warnings.append("Could not extract video keyframes")
        return out

    # Pick representative thumbnail (~2nd frame or 1st)
    rep_img = frames[min(1, len(frames) - 1)][1]
    dom = _dominant_color_name(rep_img)
    if dom:
        out.metadata["dominant_color"] = dom
    out.thumb_relpath = _save_thumbnail(rep_img, thumbs_dir, cache_key, settings.thumb_dim)
    out.phash, out.dhash = _compute_image_hashes(rep_img)

    if len(frames) == 1:
        if not skip_vlm_encode:
            vlm_dim, vlm_q = _pick_vlm_image_spec(unit, settings)
            out.vlm_images_b64.append(_encode_jpeg_b64(frames[0][1], vlm_dim, quality=vlm_q))
            out.used_image_dim = vlm_dim
        return out

    # Build a clean timestamped contact sheet (1 VLM inference sees whole clip).
    cols = 3 if len(frames) >= 5 else 2
    rows = math.ceil(len(frames) / cols)
    tile_w = 340
    sample_w, sample_h = frames[0][1].size
    tile_h = max(160, min(360, int(tile_w * (sample_h / max(1, sample_w)))))
    pad = 8
    sheet = Image.new("RGB", (cols * tile_w + (cols + 1) * pad, rows * tile_h + (rows + 1) * pad), (20, 20, 24))
    draw = ImageDraw.Draw(sheet)

    for idx, (ts, fim) in enumerate(frames):
        r, c = divmod(idx, cols)
        x0 = pad + c * (tile_w + pad)
        y0 = pad + r * (tile_h + pad)
        fitted = ImageOps.contain(fim, (tile_w, tile_h), IMAGE_RESAMPLE)
        ox = x0 + (tile_w - fitted.width) // 2
        oy = y0 + (tile_h - fitted.height) // 2
        sheet.paste(fitted, (ox, oy))
        label = _format_ts(ts)
        draw.rectangle([x0 + 4, y0 + 4, x0 + 10 + len(label) * 7, y0 + 20], fill=(0, 0, 0))
        draw.text((x0 + 7, y0 + 6), label, fill=(255, 255, 255))

    out.metadata["keyframes_sampled"] = len(frames)
    if not skip_vlm_encode:
        sheet_dim, sheet_q = _pick_vlm_image_spec(unit, settings, is_contact_sheet=True)
        out.vlm_images_b64.append(_encode_jpeg_b64(sheet, sheet_dim, quality=sheet_q))
        out.used_image_dim = sheet_dim
    return out


def _render_pdf_pages(path: Path, max_pages: int, scale: float = 1.5) -> list[Image.Image]:
    if not HAS_PDFIUM:
        return []
    images: list[Image.Image] = []
    doc = pdfium.PdfDocument(str(path))
    try:
        total = min(len(doc), max_pages)
        for i in range(total):
            page = doc[i]
            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil()
            images.append(_to_rgb(pil_img).copy())
            page.close()
    finally:
        doc.close()
    return images


def _extract_document(
    unit: ScannedUnit,
    settings: AppSettings,
    thumbs_dir: Path,
    cache_key: str,
    *,
    skip_vlm_encode: bool = False,
) -> ExtractedContent:
    out = ExtractedContent()
    ext = unit.ext
    max_chars = settings.doc_text_chars

    if ext == ".pdf":
        text_parts: list[str] = []
        if HAS_PYPDF:
            try:
                reader = pypdf.PdfReader(to_long_path(unit.path))
                out.metadata["pages"] = len(reader.pages)
                out.metadata["encrypted"] = bool(reader.is_encrypted)
                if not reader.is_encrypted:
                    meta = reader.metadata
                    if meta:
                        if getattr(meta, "title", None):
                            out.metadata["title"] = str(meta.title)[:200]
                        if getattr(meta, "author", None):
                            out.metadata["author"] = str(meta.author)[:120]
                    for page in reader.pages[:6]:
                        txt = (page.extract_text() or "").strip()
                        if txt:
                            text_parts.append(txt)
                        if sum(len(p) for p in text_parts) >= max_chars:
                            break
            except Exception as exc:
                out.warnings.append(f"pypdf error: {exc}")

        combined = "\n\n".join(text_parts).strip()
        meaningful_len = len("".join(combined.split()))
        is_scanned = meaningful_len < 80 and not out.metadata.get("encrypted", False)
        out.metadata["is_scanned_pdf"] = is_scanned
        out.doc_snippet = combined[:max_chars]

        if HAS_PDFIUM and not out.metadata.get("encrypted", False):
            try:
                pages_to_render = settings.scanned_pdf_pages if is_scanned else 1
                rendered = _render_pdf_pages(unit.path, pages_to_render, scale=1.4 if is_scanned else 0.9)
                if rendered:
                    out.thumb_relpath = _save_thumbnail(rendered[0], thumbs_dir, cache_key, settings.thumb_dim)
                    if is_scanned:
                        if getattr(settings, "enable_local_ocr", True):
                            ocr_pages: list[str] = []
                            for pimg in rendered:
                                page_txt = run_local_ocr(pimg)
                                if page_txt:
                                    ocr_pages.append(page_txt)
                            if ocr_pages:
                                out.ocr_text = "\n\n".join(ocr_pages)[:4000]
                                out.metadata["local_ocr_chars"] = len("".join(out.ocr_text.split()))
                        if not skip_vlm_encode:
                            for pimg in rendered:
                                out.vlm_images_b64.append(_encode_jpeg_b64(pimg, settings.max_image_dim))
            except Exception as exc:
                out.warnings.append(f"pdfium render error: {exc}")
        return out

    if ext == ".docx" and HAS_DOCX:
        doc = python_docx.Document(to_long_path(unit.path))
        props = doc.core_properties
        if props.title:
            out.metadata["title"] = props.title[:200]
        if props.author:
            out.metadata["author"] = props.author[:120]
        parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables[:3]:
            for row in table.rows[:10]:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        out.doc_snippet = "\n".join(parts)[:max_chars]
        return out

    if ext in {".xlsx", ".xlsm"} and HAS_OPENPYXL:
        wb = openpyxl.load_workbook(to_long_path(unit.path), read_only=True, data_only=True)
        try:
            out.metadata["sheets"] = wb.sheetnames[:20]
            lines = [f"Sheets: {', '.join(wb.sheetnames[:15])}"]
            for sname in wb.sheetnames[:3]:
                ws = wb[sname]
                lines.append(f"\n[{sname}]")
                for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
                    if r_idx >= 15:
                        break
                    vals = [str(v)[:50] for v in row[:12] if v is not None]
                    if vals:
                        lines.append(" | ".join(vals))
            out.doc_snippet = "\n".join(lines)[:max_chars]
        finally:
            wb.close()
        return out

    if ext == ".pptx" and HAS_PPTX:
        prs = python_pptx.Presentation(to_long_path(unit.path))
        out.metadata["slides"] = len(prs.slides)
        lines: list[str] = []
        for idx, slide in enumerate(prs.slides):
            if idx >= 15:
                break
            stexts = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
                    stexts.append(shape.text_frame.text.strip())
            if stexts:
                lines.append(f"[Slide {idx + 1}] " + " / ".join(stexts))
        out.doc_snippet = "\n".join(lines)[:max_chars]
        return out

    if ext in {".txt", ".md", ".rtf", ".csv", ".tsv"}:
        out.doc_snippet = _read_text_file(unit.path, max_chars)
        return out

    out.metadata["note"] = f"Binary legacy document ({ext}); filename & metadata only"
    return out


def _extract_design(
    unit: ScannedUnit,
    settings: AppSettings,
    thumbs_dir: Path,
    cache_key: str,
    *,
    skip_vlm_encode: bool = False,
) -> ExtractedContent:
    out = ExtractedContent()
    ext = unit.ext

    if ext in {".psd", ".psb"} and HAS_PSD:
        vlm_dim, vlm_q = _pick_vlm_image_spec(unit, settings)
        psd = psd_tools.PSDImage.open(to_long_path(unit.path))
        out.width, out.height = psd.size
        out.metadata["layers"] = len(list(psd))
        img = psd.composite()
        if img is not None:
            out.metadata.update(_extract_visual_facets(img, out.width, out.height))
            out.phash, out.dhash = _compute_image_hashes(img)
            out.thumb_relpath = _save_thumbnail(img, thumbs_dir, cache_key, settings.thumb_dim)
            if not skip_vlm_encode:
                out.vlm_images_b64.append(_encode_jpeg_b64(img, vlm_dim, quality=vlm_q))
                out.used_image_dim = min(vlm_dim, max(out.width or vlm_dim, out.height or vlm_dim))
        return out

    if ext == ".ai" and HAS_PDFIUM:
        # Illustrator files saved with PDF compatibility render cleanly via pdfium.
        try:
            pages = _render_pdf_pages(unit.path, 1, scale=1.2)
            if pages:
                out.width, out.height = pages[0].size
                out.thumb_relpath = _save_thumbnail(pages[0], thumbs_dir, cache_key, settings.thumb_dim)
                if not skip_vlm_encode:
                    out.vlm_images_b64.append(_encode_jpeg_b64(pages[0], settings.max_image_dim))
                return out
        except Exception as exc:
            out.warnings.append(f"AI PDF preview unavailable: {exc}")

    if ext == ".svg":
        svg_text = _read_text_file(unit.path, 60000)
        out.doc_snippet = svg_text[: min(1200, settings.doc_text_chars)]
        if HAS_RESVG and svg_text:
            try:
                png_bytes = resvg_py.svg_to_bytes(svg_string=svg_text, width=min(768, settings.max_image_dim))
                with Image.open(io.BytesIO(png_bytes)) as sim:
                    vlm_dim, vlm_q = _pick_vlm_image_spec(unit, settings)
                    out.width, out.height = sim.size
                    out.metadata.update(_extract_visual_facets(sim, out.width, out.height))
                    out.phash, out.dhash = _compute_image_hashes(sim)
                    out.thumb_relpath = _save_thumbnail(sim, thumbs_dir, cache_key, settings.thumb_dim)
                    if not skip_vlm_encode:
                        out.vlm_images_b64.append(_encode_jpeg_b64(sim, vlm_dim, quality=vlm_q))
                        out.used_image_dim = vlm_dim
            except Exception as exc:
                out.warnings.append(f"SVG rasterize skipped: {exc}")
        return out

    if ext in {".cube", ".3dl"}:
        out.doc_snippet = _read_text_file(unit.path, 600)
        out.metadata["asset_type"] = "lut"
        return out

    if ext in {".ttf", ".otf", ".woff", ".woff2"}:
        out.metadata["asset_type"] = "font"
        return out

    if ext in {".blend", ".obj", ".fbx", ".glb", ".gltf", ".c4d"}:
        out.metadata["asset_type"] = "3d_model"
        return out

    return out


def _extract_audio(unit: ScannedUnit) -> ExtractedContent:
    out = ExtractedContent()
    if not HAS_MUTAGEN:
        return out
    audio = mutagen.File(to_long_path(unit.path), easy=True)
    if audio is None:
        return out
    info = getattr(audio, "info", None)
    if info is not None:
        if getattr(info, "length", None):
            out.duration_sec = round(float(info.length), 2)
        if getattr(info, "bitrate", None):
            out.metadata["bitrate"] = int(info.bitrate)
        if getattr(info, "sample_rate", None):
            out.metadata["sample_rate"] = int(info.sample_rate)
        if getattr(info, "channels", None):
            out.metadata["channels"] = int(info.channels)
    for key in ("title", "artist", "album", "genre", "date", "albumartist"):
        val = audio.get(key)
        if val:
            out.metadata[key] = ", ".join(str(x) for x in val)[:200]
    lines = [f"{k}: {v}" for k, v in out.metadata.items()]
    if out.duration_sec is not None:
        lines.append(f"duration: {_format_ts(out.duration_sec)}")
    out.doc_snippet = "\n".join(lines)
    return out


def _extract_ebook(
    unit: ScannedUnit,
    settings: AppSettings,
    thumbs_dir: Path,
    cache_key: str,
    *,
    skip_vlm_encode: bool = False,
) -> ExtractedContent:
    out = ExtractedContent()
    ext = unit.ext
    if ext == ".epub" and HAS_EBOOKLIB:
        book = epub.read_epub(to_long_path(unit.path), options={"ignore_ncx": True})
        for field_name in ("title", "creator", "language", "publisher", "description"):
            vals = book.get_metadata("DC", field_name)
            if vals:
                out.metadata[field_name] = str(vals[0][0])[:300]
        snippets: list[str] = []
        for item in book.get_items_of_type(ITEM_DOCUMENT):
            raw_html = item.get_content().decode("utf-8", errors="ignore")
            # Strip HTML tags quickly without heavy dependency
            import re

            plain = re.sub(r"<[^>]+>", " ", raw_html)
            plain = re.sub(r"\s+", " ", plain).strip()
            if plain:
                snippets.append(plain)
            if sum(len(s) for s in snippets) >= settings.doc_text_chars:
                break
        out.doc_snippet = "\n".join(snippets)[: settings.doc_text_chars]
        for cover in book.get_items_of_type(ITEM_COVER):
            try:
                with Image.open(io.BytesIO(cover.get_content())) as cim:
                    out.thumb_relpath = _save_thumbnail(cim, thumbs_dir, cache_key, settings.thumb_dim)
                    break
            except Exception:
                pass
        return out

    if ext == ".cbz":
        with zipfile.ZipFile(to_long_path(unit.path), "r") as zf:
            imgs = sorted(
                n for n in zf.namelist()
                if normalize_ext(Path(n).suffix) in {".jpg", ".jpeg", ".png", ".webp"}
            )
            out.metadata["pages"] = len(imgs)
            out.doc_snippet = f"Comic archive ({len(imgs)} images): " + ", ".join(imgs[:10])
            if imgs:
                try:
                    data = zf.read(imgs[0])
                    with Image.open(io.BytesIO(data)) as cim:
                        out.thumb_relpath = _save_thumbnail(cim, thumbs_dir, cache_key, settings.thumb_dim)
                        if not skip_vlm_encode:
                            out.vlm_images_b64.append(_encode_jpeg_b64(cim, settings.max_image_dim))
                except Exception:
                    pass
    return out


def _summarize_archive_members(names: list[str], max_chars: int) -> tuple[dict[str, Any], str]:
    files = [n for n in names if not n.endswith("/")]
    ext_counts = Counter(normalize_ext(Path(n).suffix) or "(no ext)" for n in files)
    top_exts = ext_counts.most_common(12)
    meta = {
        "member_count": len(files),
        "top_extensions": dict(top_exts),
    }
    ext_line = ", ".join(f"{cnt} {ext}" for ext, cnt in top_exts)
    sample = "\n".join(files[:45])
    snippet = f"Archive contents ({len(files)} files; extensions: {ext_line}):\n{sample}"
    return meta, snippet[:max_chars]


def _extract_archive_installer(unit: ScannedUnit, settings: AppSettings) -> ExtractedContent:
    out = ExtractedContent()
    ext = unit.ext

    if ext == ".zip":
        with zipfile.ZipFile(to_long_path(unit.path), "r") as zf:
            infos = zf.infolist()
            out.metadata["encrypted"] = any(bool(i.flag_bits & 0x1) for i in infos[:50])
            meta, snippet = _summarize_archive_members([i.filename for i in infos[:2000]], settings.doc_text_chars)
            out.metadata.update(meta)
            out.doc_snippet = snippet
        return out

    if ext == ".7z" and HAS_PY7ZR:
        try:
            with py7zr.SevenZipFile(to_long_path(unit.path), mode="r") as zf:
                names = zf.getnames()[:2000]
            meta, snippet = _summarize_archive_members(names, settings.doc_text_chars)
            out.metadata.update(meta)
            out.doc_snippet = snippet
        except Exception as exc:
            if "password" in str(exc).lower() or "encrypt" in str(exc).lower():
                out.metadata["encrypted"] = True
                out.doc_snippet = "Encrypted 7z archive (listing skipped)."
            else:
                out.warnings.append(f"7z list failed: {exc}")
        return out

    if ext in {".rar", ".cbr"}:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        # Non-destructive listing via external bsdtar (ships with Windows 11), 7z, or unrar.
        tar_bin = shutil.which("tar")
        seven_bin = shutil.which("7z")
        unrar_bin = shutil.which("unrar")
        cmd: list[str] | None = None
        if unrar_bin:
            cmd = [unrar_bin, "lb", "-p-", str(unit.path)]
        elif tar_bin:
            cmd = [tar_bin, "-tf", str(unit.path)]
        elif seven_bin:
            cmd = [seven_bin, "l", "-ba", "-slt", "-p", str(unit.path)]
        if cmd:
            try:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=10,
                    creationflags=creationflags,
                )
                if res.returncode == 0 and res.stdout.strip():
                    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()][:2000]
                    if seven_bin and cmd[0] == seven_bin:
                        lines = [ln.split("Path = ", 1)[1] for ln in lines if ln.startswith("Path = ")]
                    meta, snippet = _summarize_archive_members(lines, settings.doc_text_chars)
                    out.metadata.update(meta)
                    out.doc_snippet = snippet
                else:
                    out.warnings.append("RAR listing unavailable (encrypted or unsupported header)")
            except Exception as exc:
                out.warnings.append(f"RAR list error: {exc}")
        else:
            out.warnings.append("No RAR listing tool found (tar/7z/unrar); falling back to filename")
        return out

    if ext in {".tar", ".gz", ".tgz", ".bz2", ".xz"}:
        try:
            with tarfile.open(to_long_path(unit.path), mode="r:*") as tf:
                names = [m.name for m in tf.getmembers()[:1000] if m.isfile()]
            meta, snippet = _summarize_archive_members(names, settings.doc_text_chars)
            out.metadata.update(meta)
            out.doc_snippet = snippet
        except Exception as exc:
            out.warnings.append(f"tar list skipped: {exc}")
        return out

    if ext in {".exe", ".msi", ".msix", ".apk", ".dmg"}:
        out.metadata["installer"] = True
    elif ext in {".iso", ".img"}:
        out.metadata["disk_image"] = True
    return out


def _extract_code_data(unit: ScannedUnit, settings: AppSettings) -> ExtractedContent:
    out = ExtractedContent()
    ext = unit.ext
    if ext == ".ipynb":
        try:
            nb = json.loads(_read_text_file(unit.path, 200000))
            cells = nb.get("cells", [])
            out.metadata["cell_count"] = len(cells)
            lines = []
            for idx, cell in enumerate(cells[:12]):
                ctype = cell.get("cell_type", "code")
                src = "".join(cell.get("source", []))[:400].strip()
                if src:
                    lines.append(f"[{idx + 1}:{ctype}]\n{src}")
            out.doc_snippet = "\n\n".join(lines)[: settings.doc_text_chars]
            return out
        except Exception as exc:
            out.warnings.append(f"ipynb parse skipped: {exc}")
            return out
    if ext in {".sqlite", ".db", ".parquet"}:
        out.metadata["binary_dataset"] = True
        return out
    out.doc_snippet = _read_text_file(unit.path, settings.doc_text_chars)
    return out


def _extract_project_dir(unit: ScannedUnit, settings: AppSettings) -> ExtractedContent:
    out = ExtractedContent()
    out.metadata["project_marker"] = unit.project_marker
    try:
        entries = sorted(e.name for e in os.scandir(to_long_path(unit.path)))[:60]
    except OSError:
        entries = []
    parts = [f"Project folder (marker: {unit.project_marker})", "Top-level entries: " + ", ".join(entries)]
    for readme in ("README.md", "readme.md", "README.txt"):
        rp = unit.path / readme
        if rp.exists() and rp.is_file():
            try:
                parts.append("\nREADME preview:\n" + _read_text_file(rp, 1500))
            except Exception:
                pass
            break
    out.doc_snippet = "\n".join(parts)[: settings.doc_text_chars]
    return out


def extract_unit(
    unit: ScannedUnit,
    settings: AppSettings,
    thumbs_dir: Path,
    *,
    cache_key: str | None = None,
    image_dim_override: int | None = None,
    jpeg_quality_override: int | None = None,
    skip_vlm_encode: bool = False,
) -> ExtractedContent:
    """Dispatch non-destructive content & preview extraction safely for any scanned unit."""
    key = cache_key or f"{unit.path}|{unit.size_bytes}|{unit.mtime_ns}"
    try:
        if unit.is_project_dir:
            return _extract_project_dir(unit, settings)
        if unit.media_kind == "photo":
            return _extract_photo(
                unit,
                settings,
                thumbs_dir,
                key,
                dim_override=image_dim_override,
                quality_override=jpeg_quality_override,
                skip_vlm_encode=skip_vlm_encode,
            )
        if unit.media_kind == "raw":
            return _extract_raw(
                unit,
                settings,
                thumbs_dir,
                key,
                dim_override=image_dim_override,
                quality_override=jpeg_quality_override,
                skip_vlm_encode=skip_vlm_encode,
            )
        if unit.media_kind == "video":
            return _extract_video(
                unit, settings, thumbs_dir, key, skip_vlm_encode=skip_vlm_encode
            )
        if unit.media_kind == "document":
            return _extract_document(
                unit, settings, thumbs_dir, key, skip_vlm_encode=skip_vlm_encode
            )
        if unit.media_kind == "design":
            return _extract_design(
                unit, settings, thumbs_dir, key, skip_vlm_encode=skip_vlm_encode
            )
        if unit.media_kind == "audio":
            return _extract_audio(unit)
        if unit.media_kind == "ebook":
            return _extract_ebook(
                unit, settings, thumbs_dir, key, skip_vlm_encode=skip_vlm_encode
            )
        if unit.media_kind == "archive_installer":
            return _extract_archive_installer(unit, settings)
        if unit.media_kind == "code_data":
            return _extract_code_data(unit, settings)
        return ExtractedContent()
    except Exception as exc:
        out = ExtractedContent()
        out.warnings.append(f"Extraction error ({unit.media_kind}): {exc}")
        return out


def render_preview_jpeg(
    path: Path,
    media_kind: str,
    ext: str,
    sidecars: list[str] | None = None,
    max_dim: int = 1600,
) -> bytes | None:
    """Render an on-demand high-resolution JPEG preview without altering the source file."""
    if not path.exists() or not path.is_file():
        return None
    norm_ext = normalize_ext(ext or path.suffix)

    def _to_bytes(img: Image.Image) -> bytes:
        rgb = _to_rgb(img)
        copy = rgb.copy()
        copy.thumbnail((max_dim, max_dim), IMAGE_RESAMPLE)
        buf = io.BytesIO()
        copy.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue()

    try:
        if media_kind == "video":
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                return None
            ffprobe = shutil.which("ffprobe")
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            seek_ts: float | None = None
            if ffprobe:
                _w, _h, dur_sec, _ct, _meta = _probe_video_metadata(ffprobe, path, creationflags)
                if dur_sec is not None:
                    seek_ts = round(dur_sec * 0.25, 2) if dur_sec >= 0.8 else 0.0
            ts_candidates = [seek_ts, 0.0] if (seek_ts is not None and seek_ts > 0.0) else ([0.0] if seek_ts == 0.0 else [0.5, 0.0])
            hw_flags = _probe_ffmpeg_hwaccel(ffmpeg)
            flag_attempts: list[list[str]] = [hw_flags, []] if hw_flags else [[]]
            for ts in ts_candidates:
                for flags in flag_attempts:
                    cmd = [
                        ffmpeg,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        *flags,
                        "-ss",
                        str(ts),
                        "-i",
                        str(path),
                        "-frames:v",
                        "1",
                        "-vf",
                        f"scale='min({max(128, int(max_dim))},iw)':-2",
                        "-q:v",
                        "3",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "pipe:1",
                    ]
                    try:
                        res = subprocess.run(cmd, capture_output=True, timeout=15, creationflags=creationflags)
                        if res.returncode == 0 and res.stdout:
                            with Image.open(io.BytesIO(res.stdout)) as vim:
                                return _to_bytes(vim)
                    except Exception:
                        continue
            return None
        if media_kind == "photo":
            with Image.open(to_long_path(path)) as raw_img:
                if getattr(raw_img, "is_animated", False):
                    raw_img.seek(0)
                return _to_bytes(ImageOps.exif_transpose(raw_img))
        if media_kind == "raw":
            for sc in sidecars or []:
                scp = Path(sc)
                if normalize_ext(scp.suffix) in {".jpg", ".jpeg", ".heic"} and scp.exists():
                    with Image.open(to_long_path(scp)) as cim:
                        return _to_bytes(ImageOps.exif_transpose(cim))
            if HAS_RAWPY:
                with rawpy.imread(to_long_path(path)) as raw:
                    try:
                        thumb = raw.extract_thumb()
                        if thumb.format == rawpy.ThumbFormat.JPEG:
                            with Image.open(io.BytesIO(thumb.data)) as tim:
                                return _to_bytes(ImageOps.exif_transpose(tim))
                        if thumb.format == rawpy.ThumbFormat.BITMAP:
                            return _to_bytes(Image.fromarray(thumb.data))
                    except Exception:
                        rgb = raw.postprocess(half_size=True, use_camera_wb=True, no_auto_bright=True)
                        return _to_bytes(Image.fromarray(rgb))
        if norm_ext in {".pdf", ".ai"} and HAS_PDFIUM:
            pages = _render_pdf_pages(path, 1, scale=2.0)
            if pages:
                return _to_bytes(pages[0])
        if norm_ext in {".psd", ".psb"} and HAS_PSD:
            psd = psd_tools.PSDImage.open(to_long_path(path))
            comp = psd.composite()
            if comp is not None:
                return _to_bytes(comp)
        if norm_ext == ".svg" and HAS_RESVG:
            svg_text = _read_text_file(path, 120000)
            png_bytes = resvg_py.svg_to_bytes(svg_string=svg_text, width=min(1280, max_dim))
            with Image.open(io.BytesIO(png_bytes)) as sim:
                return _to_bytes(sim)
    except Exception:
        return None
    return None
