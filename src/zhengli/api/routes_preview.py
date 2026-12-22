"""Built-in universal file preview & HTTP Range media streaming routes (`/api`)."""

from __future__ import annotations

import codecs
import csv
import io
import math
import mimetypes
import os
import re
import zipfile
from collections.abc import Iterator
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse

from zhengli.utils import normalize_ext, to_long_path

_STREAM_CHUNK_SIZE = 256 * 1024  # 256 KiB
_MAX_TEXT_BYTES = 120 * 1024  # 120 KiB
_MAX_TEXT_LINES = 400
_MAX_CSV_BYTES = 4 * 1024 * 1024  # 4 MiB safety cap for CSV/TSV reading
_MAX_DOCX_BLOCKS = 250
_MAX_DOCX_TABLE_ROWS = 60
_MAX_DOCX_TABLE_COLS = 20
_MAX_SHEET_ROWS = 120
_MAX_SHEET_COLS = 30
_MAX_PPTX_SLIDES = 80
_MAX_PDF_PAGES = 3
_MAX_PDF_CHARS = 8000
_MAX_ZIP_ENTRIES = 80

_MIME_MAP: dict[str, str] = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/mp4",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".pdf": "application/pdf",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
}

_IMAGE_EXTS = frozenset(
    {
        ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff",
        ".heic", ".heif", ".svg", ".psd",
        ".cr2", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2",
    }
)
_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov", ".m4v", ".mkv", ".avi", ".wmv", ".flv"})
_NATIVE_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov", ".m4v"})
_AUDIO_EXTS = frozenset({".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus"})
_SPREADSHEET_EXTS = frozenset({".xlsx", ".xlsm", ".csv", ".tsv"})
_TEXT_EXTS = frozenset(
    {
        ".txt", ".md", ".markdown", ".json", ".yaml", ".yml", ".xml", ".toml",
        ".ini", ".cfg", ".log", ".py", ".ts", ".tsx", ".js", ".jsx", ".css",
        ".html", ".sql", ".sh", ".bat", ".ps1", ".c", ".cpp", ".h", ".java",
        ".go", ".rs",
    }
)

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)
_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*(\d+)", re.IGNORECASE)


def _resolve_item_path(item: dict[str, Any]) -> Path | None:
    """Return the first existing file path from current_path, falling back to source_path."""
    for key in ("current_path", "source_path"):
        raw = str(item.get(key) or "").strip()
        if not raw:
            continue
        candidate = Path(raw)
        try:
            if os.path.isfile(to_long_path(candidate)):
                return candidate
        except OSError:
            continue
    return None


def _safe_file_size(lp: str) -> int:
    try:
        return os.path.getsize(lp)
    except OSError:
        return 0


def _guess_mime_type(path: Path, ext: str) -> str:
    if ext in _MIME_MAP:
        return _MIME_MAP[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _parse_range_header(header_value: str, total: int) -> tuple[int, int] | None:
    """Parse a single HTTP Range header into inclusive (start, end), or None if unsatisfiable."""
    if total <= 0:
        return None
    match = _RANGE_RE.match(header_value.strip())
    if not match:
        return None
    start_str, end_str = match.group(1), match.group(2)
    if not start_str and not end_str:
        return None
    if not start_str:
        # Suffix range: bytes=-N
        suffix_len = int(end_str)
        if suffix_len <= 0:
            return None
        start = max(total - suffix_len, 0)
        return start, total - 1
    start = int(start_str)
    if start >= total:
        return None
    if not end_str:
        # Open range: bytes=start-
        return start, total - 1
    end = int(end_str)
    if start > end:
        return None
    return start, min(end, total - 1)


def _iter_file_range(lp: str, start: int, length: int) -> Iterator[bytes]:
    remaining = length
    with open(lp, "rb") as fh:
        if start > 0:
            fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(_STREAM_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def _decode_text_bytes(raw: bytes, *, partial: bool) -> str:
    """Decode bytes using UTF-8 (BOM-safe, handling truncated tails) with GB18030 fallback."""
    try:
        return codecs.getincrementaldecoder("utf-8-sig")().decode(raw, final=not partial)
    except UnicodeDecodeError:
        return raw.decode("gb18030", errors="replace")


def _cell_value(value: Any) -> str | int | float | bool | None:
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _docx_heading_level(style_name: str) -> str | None:
    name = (style_name or "").strip()
    if not name:
        return None
    lowered = name.lower()
    if lowered == "title":
        return "h1"
    if lowered == "subtitle":
        return "h3"
    m = _HEADING_STYLE_RE.match(name)
    if not m:
        return None
    lvl = int(m.group(1))
    if lvl <= 1:
        return "h1"
    if lvl == 2:
        return "h2"
    return "h3"


def _preview_docx(lp: str, item_id: str, name: str) -> dict[str, Any]:
    from docx import Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    blocks: list[dict[str, Any]] = []
    truncated = False

    with open(lp, "rb") as fh:
        doc = Document(fh)
        for child in doc.element.body.iterchildren():
            if isinstance(child, CT_P):
                para = Paragraph(child, doc)
                text = para.text.strip()
                if not text:
                    continue
                if len(blocks) >= _MAX_DOCX_BLOCKS:
                    truncated = True
                    break
                style_name = para.style.name if para.style is not None else ""
                heading_lvl = _docx_heading_level(style_name)
                if heading_lvl:
                    blocks.append({"type": "heading", "level": heading_lvl, "text": text})
                else:
                    blocks.append({"type": "paragraph", "level": "p", "text": text})
            elif isinstance(child, CT_Tbl):
                tbl = Table(child, doc)
                all_rows = tbl.rows
                if not all_rows:
                    continue
                if len(blocks) >= _MAX_DOCX_BLOCKS:
                    truncated = True
                    break
                if len(all_rows) > _MAX_DOCX_TABLE_ROWS:
                    truncated = True
                rows: list[list[str]] = []
                for row in all_rows[:_MAX_DOCX_TABLE_ROWS]:
                    cells = row.cells
                    if len(cells) > _MAX_DOCX_TABLE_COLS:
                        truncated = True
                    rows.append([cell.text.strip() for cell in cells[:_MAX_DOCX_TABLE_COLS]])
                blocks.append({"type": "table", "rows": rows})

    return {
        "kind": "docx",
        "exists": True,
        "item_id": item_id,
        "name": name,
        "blocks": blocks,
        "truncated": truncated,
    }


def _preview_xlsx(lp: str, item_id: str, name: str, sheet: str) -> dict[str, Any]:
    import openpyxl

    with open(lp, "rb") as fh:
        wb = openpyxl.load_workbook(fh, read_only=True, data_only=True)
        try:
            sheets = list(wb.sheetnames)
            if not sheets:
                return {
                    "kind": "spreadsheet",
                    "exists": True,
                    "item_id": item_id,
                    "name": name,
                    "sheets": [],
                    "active_sheet": "",
                    "columns": [],
                    "rows": [],
                    "total_rows": 0,
                    "truncated": False,
                }
            active_sheet = sheet if sheet and sheet in sheets else sheets[0]
            ws = wb[active_sheet]

            columns: list[str] = []
            rows: list[list[str | int | float | bool | None]] = []
            truncated = False
            has_header = False
            data_rows_seen = 0

            for row_idx, raw_row in enumerate(ws.iter_rows(values_only=True)):
                if len(raw_row) > _MAX_SHEET_COLS:
                    truncated = True
                sliced = raw_row[:_MAX_SHEET_COLS]
                if row_idx == 0:
                    has_header = True
                    columns = ["" if v is None else str(_cell_value(v)) for v in sliced]
                    continue
                data_rows_seen += 1
                if len(rows) < _MAX_SHEET_ROWS:
                    rows.append([_cell_value(v) for v in sliced])
                else:
                    truncated = True
                    break

            max_row = ws.max_row
            if has_header and isinstance(max_row, int) and max_row > 0:
                total_rows = max(data_rows_seen, max_row - 1)
            else:
                total_rows = data_rows_seen

            return {
                "kind": "spreadsheet",
                "exists": True,
                "item_id": item_id,
                "name": name,
                "sheets": sheets,
                "active_sheet": active_sheet,
                "columns": columns,
                "rows": rows,
                "total_rows": total_rows,
                "truncated": truncated,
            }
        finally:
            wb.close()


def _preview_delimited(path: Path, lp: str, item_id: str, name: str, ext: str) -> dict[str, Any]:
    file_size = _safe_file_size(lp)
    byte_truncated = file_size > _MAX_CSV_BYTES
    with open(lp, "rb") as fh:
        raw = fh.read(_MAX_CSV_BYTES)
    text = _decode_text_bytes(raw, partial=byte_truncated)
    delimiter = "\t" if ext == ".tsv" else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)

    columns: list[str] = []
    rows: list[list[str | int | float | bool | None]] = []
    truncated = byte_truncated
    total_rows = 0

    for row_idx, raw_row in enumerate(reader):
        if len(raw_row) > _MAX_SHEET_COLS:
            truncated = True
        sliced = raw_row[:_MAX_SHEET_COLS]
        if row_idx == 0:
            columns = sliced
            continue
        total_rows += 1
        if len(rows) < _MAX_SHEET_ROWS:
            rows.append(sliced)
        else:
            truncated = True

    sheet_name = path.stem or "Sheet1"
    return {
        "kind": "spreadsheet",
        "exists": True,
        "item_id": item_id,
        "name": name,
        "sheets": [sheet_name],
        "active_sheet": sheet_name,
        "columns": columns,
        "rows": rows,
        "total_rows": total_rows,
        "truncated": truncated,
    }


def _preview_pptx(lp: str, item_id: str, name: str) -> dict[str, Any]:
    from pptx import Presentation

    slides_out: list[dict[str, Any]] = []
    with open(lp, "rb") as fh:
        prs = Presentation(fh)
        total_slides = len(prs.slides)
        for idx, slide in enumerate(list(prs.slides)[:_MAX_PPTX_SLIDES], start=1):
            title_shape = slide.shapes.title
            title = ""
            if title_shape is not None and title_shape.has_text_frame:
                title = title_shape.text_frame.text.strip()

            texts: list[str] = []
            for shape in slide.shapes:
                if title_shape is not None and shape == title_shape:
                    continue
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        line = para.text.strip()
                        if line:
                            texts.append(line)
                elif shape.has_table:
                    for row in shape.table.rows:
                        line = " | ".join(cell.text.strip() for cell in row.cells).strip(" |")
                        if line:
                            texts.append(line)

            notes = ""
            if slide.has_notes_slide:
                notes_tf = slide.notes_slide.notes_text_frame
                if notes_tf is not None:
                    notes = notes_tf.text.strip()

            slides_out.append(
                {
                    "index": idx,
                    "title": title,
                    "texts": texts,
                    "notes": notes,
                }
            )

    return {
        "kind": "pptx",
        "exists": True,
        "item_id": item_id,
        "name": name,
        "slides": slides_out,
        "total_slides": total_slides,
        "truncated": total_slides > _MAX_PPTX_SLIDES,
    }


def _preview_pdf(lp: str, item_id: str, name: str) -> dict[str, Any]:
    page_count = 0
    text_preview = ""
    try:
        from pypdf import PdfReader

        with open(lp, "rb") as fh:
            reader = PdfReader(fh)
            if reader.is_encrypted:
                reader.decrypt("")
            page_count = len(reader.pages)
            parts: list[str] = []
            for page in reader.pages[:_MAX_PDF_PAGES]:
                chunk = (page.extract_text() or "").strip()
                if chunk:
                    parts.append(chunk)
            text_preview = "\n\n".join(parts)[:_MAX_PDF_CHARS]
    except Exception:
        pass

    return {
        "kind": "pdf",
        "exists": True,
        "item_id": item_id,
        "name": name,
        "media_url": f"/api/items/{item_id}/media",
        "page_count": page_count,
        "text_preview": text_preview,
    }


def _preview_text(lp: str, item_id: str, name: str, ext: str) -> dict[str, Any]:
    file_size = _safe_file_size(lp)
    byte_truncated = file_size > _MAX_TEXT_BYTES
    with open(lp, "rb") as fh:
        raw = fh.read(_MAX_TEXT_BYTES)
    decoded = _decode_text_bytes(raw, partial=byte_truncated)
    lines = decoded.splitlines()
    total_lines = len(lines)
    truncated = byte_truncated or total_lines > _MAX_TEXT_LINES
    return {
        "kind": "text",
        "exists": True,
        "item_id": item_id,
        "name": name,
        "format": ext.lstrip("."),
        "content": "\n".join(lines[:_MAX_TEXT_LINES]),
        "total_lines": total_lines,
        "truncated": truncated,
    }


def _preview_fallback(
    lp: str,
    item: dict[str, Any],
    item_id: str,
    name: str,
    ext: str,
    *,
    message: str | None = None,
) -> dict[str, Any]:
    entries: list[str] = []
    if ext == ".zip":
        try:
            with open(lp, "rb") as fh, zipfile.ZipFile(fh, "r") as zf:
                entries = zf.namelist()[:_MAX_ZIP_ENTRIES]
        except Exception:
            entries = []
    payload: dict[str, Any] = {
        "kind": "unsupported",
        "exists": True,
        "item_id": item_id,
        "name": name,
        "ext": ext,
        "size_bytes": _safe_file_size(lp) or int(item.get("size_bytes") or 0),
        "entries": entries,
    }
    if message:
        payload["message"] = message
    return payload


def build_preview_router() -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/items/{item_id}/media")
    def stream_item_media(request: Request, item_id: str) -> Response:
        db = request.app.state.db
        item = db.get_file_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        path = _resolve_item_path(item)
        if path is None:
            raise HTTPException(status_code=404, detail="File not found on disk")

        lp = to_long_path(path)
        try:
            total = os.path.getsize(lp)
        except OSError as exc:
            raise HTTPException(status_code=404, detail="File not found on disk") from exc

        ext = normalize_ext(path.suffix or str(item.get("ext") or ""))
        media_type = _guess_mime_type(path, ext)
        range_header = request.headers.get("range")

        if range_header:
            parsed = _parse_range_header(range_header, total)
            if parsed is None:
                return Response(
                    status_code=416,
                    headers={
                        "Content-Range": f"bytes */{total}",
                        "Accept-Ranges": "bytes",
                    },
                )
            start, end = parsed
            length = end - start + 1
            return StreamingResponse(
                _iter_file_range(lp, start, length),
                status_code=206,
                media_type=media_type,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{total}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(length),
                    "Content-Disposition": "inline",
                },
            )

        return StreamingResponse(
            _iter_file_range(lp, 0, total),
            status_code=200,
            media_type=media_type,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(total),
                "Content-Disposition": "inline",
            },
        )

    @router.get("/items/{item_id}/content-preview")
    def get_content_preview(
        request: Request,
        item_id: str,
        sheet: str = Query(default=""),
    ) -> dict[str, Any]:
        db = request.app.state.db
        item = db.get_file_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        name = str(item.get("original_name") or "")
        path = _resolve_item_path(item)
        if path is None:
            return {
                "kind": "unavailable",
                "exists": False,
                "item_id": item_id,
                "name": name,
                "message": "原文件当前不在线或已被移动",
            }

        if not name:
            name = path.name
        lp = to_long_path(path)
        ext = normalize_ext(path.suffix or str(item.get("ext") or ""))

        try:
            if ext == ".docx":
                return _preview_docx(lp, item_id, name)
            if ext in _SPREADSHEET_EXTS:
                if ext in (".xlsx", ".xlsm"):
                    return _preview_xlsx(lp, item_id, name, sheet)
                return _preview_delimited(path, lp, item_id, name, ext)
            if ext == ".pptx":
                return _preview_pptx(lp, item_id, name)
            if ext == ".pdf":
                return _preview_pdf(lp, item_id, name)
            if ext in _IMAGE_EXTS:
                return {
                    "kind": "image",
                    "exists": True,
                    "item_id": item_id,
                    "name": name,
                    "preview_url": f"/api/items/{item_id}/preview",
                    "media_url": f"/api/items/{item_id}/media",
                    "width": item.get("width"),
                    "height": item.get("height"),
                }
            if ext in _VIDEO_EXTS:
                return {
                    "kind": "video",
                    "exists": True,
                    "item_id": item_id,
                    "name": name,
                    "media_url": f"/api/items/{item_id}/media",
                    "poster_url": f"/api/items/{item_id}/preview",
                    "duration_sec": item.get("duration_sec"),
                    "width": item.get("width"),
                    "height": item.get("height"),
                    "playable_native": ext in _NATIVE_VIDEO_EXTS,
                }
            if ext in _AUDIO_EXTS:
                return {
                    "kind": "audio",
                    "exists": True,
                    "item_id": item_id,
                    "name": name,
                    "media_url": f"/api/items/{item_id}/media",
                    "duration_sec": item.get("duration_sec"),
                }
            if ext in _TEXT_EXTS:
                return _preview_text(lp, item_id, name, ext)
        except Exception as exc:
            return _preview_fallback(
                lp,
                item,
                item_id,
                name,
                ext,
                message=f"文件解析失败: {exc}",
            )

        return _preview_fallback(lp, item, item_id, name, ext)

    return router
