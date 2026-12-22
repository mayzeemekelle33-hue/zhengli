"""Shared path, hashing, Windows sanitization, and strict offline URL utilities."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

WINDOWS_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WHITESPACE_RE = re.compile(r"\s+")
MULTI_UNDERSCORE_RE = re.compile(r"[_-]{2,}")

WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

CHUNK_SIZE = 1024 * 1024  # 1 MiB
PARTIAL_HASH_BYTES = 64 * 1024  # 64 KiB head + 64 KiB tail


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def sanitize_path_segment(name: str, fallback: str = "unnamed", max_len: int = 80) -> str:
    """Sanitize a single folder or filename stem so it is safe on Windows NTFS."""
    cleaned = unicodedata.normalize("NFC", name or "").strip()
    cleaned = WINDOWS_ILLEGAL_RE.sub("_", cleaned)
    cleaned = WHITESPACE_RE.sub(" ", cleaned)
    cleaned = cleaned.rstrip(". ")
    cleaned = cleaned.lstrip(".")
    if not cleaned:
        cleaned = fallback

    # Guard against Windows reserved device names (with or without extensions).
    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(". _-") or fallback
    return cleaned


def sanitize_filename(name: str, ext: str, fallback: str = "file", max_stem_len: int = 90) -> str:
    """Sanitize a full filename preserving its normalized extension."""
    norm_ext = normalize_ext(ext)
    raw_stem = name
    if norm_ext and raw_stem.lower().endswith(norm_ext):
        raw_stem = raw_stem[: -len(norm_ext)]
    stem = sanitize_path_segment(raw_stem, fallback=fallback, max_len=max_stem_len)
    stem = stem.replace(" ", "_")
    stem = MULTI_UNDERSCORE_RE.sub("_", stem).strip("_-") or fallback
    if stem.upper() in WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"
    return f"{stem}{norm_ext}"


def slugify_id(label: str, fallback: str = "custom") -> str:
    """Turn a user or AI-proposed subcategory name into a clean lowercase slug ID."""
    text = unicodedata.normalize("NFKC", label or "").strip().lower()
    # Keep ASCII letters, digits, CJK Unified Ideographs, underscores, spaces.
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff_\-\s]", "", text)
    text = re.sub(r"[\s\-]+", "_", text).strip("_")
    return text[:48] if text else fallback


def normalize_ext(ext: str) -> str:
    """Return lowercase extension including leading dot, or empty string."""
    cleaned = (ext or "").strip().lower()
    if not cleaned:
        return ""
    return cleaned if cleaned.startswith(".") else f".{cleaned}"


def to_long_path(path: Path) -> str:
    """Apply the Windows extended-length path prefix when paths exceed 240 chars."""
    resolved = os.path.abspath(str(path))
    if os.name != "nt" or resolved.startswith("\\\\?\\") or len(resolved) < 240:
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


def is_same_volume(src: Path, dst: Path) -> bool:
    """Check whether two paths reside on the same Windows drive / POSIX filesystem."""
    if os.name == "nt":
        src_drive = os.path.splitdrive(os.path.abspath(str(src)))[0].lower()
        dst_drive = os.path.splitdrive(os.path.abspath(str(dst)))[0].lower()
        return bool(src_drive) and src_drive == dst_drive
    try:
        dst_probe = dst if dst.exists() else dst.parent
        while not dst_probe.exists() and dst_probe != dst_probe.parent:
            dst_probe = dst_probe.parent
        return os.stat(src).st_dev == os.stat(dst_probe).st_dev
    except OSError:
        return False


def is_subpath(child: Path, parent: Path) -> bool:
    """Return True if child is inside or equal to parent."""
    try:
        child_abs = Path(os.path.abspath(str(child)))
        parent_abs = Path(os.path.abspath(str(parent)))
        if os.name == "nt":
            c_norm = os.path.normcase(str(child_abs))
            p_norm = os.path.normcase(str(parent_abs))
            return c_norm == p_norm or c_norm.startswith(p_norm.rstrip("\\") + "\\")
        child_abs.relative_to(parent_abs)
        return True
    except ValueError:
        return False


def compute_partial_hash(path: Path, size_bytes: int | None = None) -> str:
    """Hash file size + first 64 KiB + last 64 KiB for fast duplicate pre-filtering."""
    lp = to_long_path(path)
    total = size_bytes if size_bytes is not None else os.path.getsize(lp)
    h = hashlib.blake2b(digest_size=16)
    h.update(str(total).encode("ascii"))
    with open(lp, "rb") as f:
        head = f.read(PARTIAL_HASH_BYTES)
        h.update(head)
        if total > PARTIAL_HASH_BYTES:
            f.seek(max(PARTIAL_HASH_BYTES, total - PARTIAL_HASH_BYTES))
            tail = f.read(PARTIAL_HASH_BYTES)
            h.update(tail)
    return h.hexdigest()


def compute_3point_partial_hash(
    path: Path,
    size_bytes: int | None = None,
    chunk_size: int = 65536,
) -> str:
    """Hash file size (8-byte LE) + whole file (<=3*chunk) or head/mid/tail chunks with blake2b-128."""
    lp = to_long_path(path)
    total = int(size_bytes) if size_bytes is not None else os.path.getsize(lp)
    step = max(1, int(chunk_size))
    h = hashlib.blake2b(digest_size=16)
    h.update(max(0, total).to_bytes(8, "little"))
    with open(lp, "rb") as f:
        if total <= step * 3:
            while chunk := f.read(CHUNK_SIZE):
                h.update(chunk)
        else:
            h.update(f.read(step))
            mid_offset = (total // 2) - (step // 2)
            f.seek(mid_offset)
            h.update(f.read(step))
            tail_offset = total - step
            f.seek(tail_offset)
            h.update(f.read(step))
    return "3p:" + h.hexdigest()


def compute_sha256(path: Path) -> str:
    """Compute the full SHA-256 hex digest of a file without modifying it."""
    lp = to_long_path(path)
    h = hashlib.sha256()
    with open(lp, "rb") as f:
        while chunk := f.read(CHUNK_SIZE):
            h.update(chunk)
    return h.hexdigest()


def validate_offline_url(url: str, allow_lan: bool = False) -> str:
    """Enforce strict offline-only local endpoint URLs (loopback by default).

    Raises ValueError if the URL points to a public or non-HTTP host.
    """
    raw = (url or "").strip().rstrip("/")
    if not raw:
        raise ValueError("Model API base URL cannot be empty.")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'. Use http or https.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Model API URL must include a hostname.")

    if host in ("localhost", "127.0.0.1", "::1"):
        return raw

    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        if allow_lan and host.endswith(".local"):
            return raw
        raise ValueError(
            f"Offline guardrail blocked remote host '{host}'. "
            "Only localhost/127.0.0.1/::1 is allowed (or enable allow_lan for private LAN IPs)."
        ) from exc

    if ip.is_loopback:
        return raw
    if allow_lan and (ip.is_private or ip.is_link_local):
        return raw

    raise ValueError(
        f"Offline guardrail blocked non-local IP '{host}'. "
        "Zhengli runs strictly offline without cloud API calls."
    )


def unique_destination_path(dst: Path, reserved: set[str] | None = None) -> Path:
    """Append _2, _3, ... before extension if dst already exists or is reserved."""
    reserved_norm = reserved if reserved is not None else set()

    def is_taken(candidate: Path) -> bool:
        key = os.path.normcase(os.path.abspath(str(candidate)))
        return key in reserved_norm or os.path.exists(to_long_path(candidate))

    if not is_taken(dst):
        reserved_norm.add(os.path.normcase(os.path.abspath(str(dst))))
        return dst

    stem = dst.stem
    suffix = dst.suffix
    parent = dst.parent
    counter = 2
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not is_taken(candidate):
            reserved_norm.add(os.path.normcase(os.path.abspath(str(candidate))))
            return candidate
        counter += 1


def parse_iso_datetime(value: str | None) -> datetime | None:
    """Best-effort parse for ISO / EXIF datetime strings."""
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    # EXIF format: YYYY:MM:DD HH:MM:SS
    if len(text) >= 10 and text[4] == ":" and text[7] == ":":
        text = text[:4] + "-" + text[5:7] + "-" + text[8:]
    for candidate in (text, text.replace("Z", "+00:00")):
        try:
            return datetime.fromisoformat(candidate)
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None


def is_generic_filename(stem: str) -> bool:
    """Heuristic detecting camera/screenshot/chat auto-generated filenames."""
    patterns = (
        r"^(IMG|DSC|DSCF|PXL|MVIMG|VID|MOV|MVI|DCIM)[_\-]?\d+",
        r"^(Screenshot|Screen Shot|屏幕截图|截屏|微信图片|QQ图片|WX|mmexport)",
        r"^\d{8}[_\-]\d{6}",
        r"^[0-9a-f]{16,}$",
        r"^(image|photo|video|document|file|untitled|未命名|新建.*)(\s*\(\d+\))?$",
    )
    return any(re.match(p, stem.strip(), re.IGNORECASE) for p in patterns)
