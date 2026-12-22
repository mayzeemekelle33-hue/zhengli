"""Zero-VRAM paginated document, spreadsheet, diff, and isolated visual readers."""

from __future__ import annotations

import base64
import csv
import difflib
import os
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from zhengli.ai.client import LocalAIClient
from zhengli.extractors.fast_ocr import run_local_ocr
from zhengli.extractors.pipeline import (
    _encode_jpeg_b64,
    _render_pdf_pages,
    render_preview_jpeg,
)
from zhengli.scanner.walker import classify_media_kind
from zhengli.utils import normalize_ext, to_long_path

try:
    from pypdf import PdfReader

    HAS_PYPDF = True
except ImportError:
    HAS_PYPDF = False

try:
    import docx

    HAS_DOCX = True
except ImportError:
    HAS_DOCX = False

try:
    from pptx import Presentation

    HAS_PPTX = True
except ImportError:
    HAS_PPTX = False

try:
    import openpyxl

    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False

try:
    import py7zr

    HAS_PY7ZR = True
except ImportError:
    HAS_PY7ZR = False

TEXT_LIKE_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".log",
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".xml",
        ".html",
        ".htm",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".css",
        ".scss",
        ".sql",
        ".sh",
        ".bat",
        ".ps1",
        ".go",
        ".rs",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
    }
)

_CURRENCY_CLEAN_RE = re.compile(r"[,，\s¥￥$€£]")


def decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_text_bounded(path: Path, *, max_bytes: int = 2 * 1024 * 1024) -> str:
    lp = to_long_path(path)
    size = os.path.getsize(lp)
    with open(lp, "rb") as f:
        raw = f.read(min(size, max_bytes))
    return decode_text_bytes(raw)


def _extract_docx_blocks(path: Path) -> list[str]:
    if not HAS_DOCX:
        return []
    doc = docx.Document(to_long_path(path))
    blocks: list[str] = []
    for para in doc.paragraphs:
        txt = para.text.strip()
        if txt:
            style_name = (para.style.name if para.style else "") or ""
            if "Heading" in style_name or "标题" in style_name:
                blocks.append(f"## {txt}")
            else:
                blocks.append(txt)
    for t_idx, table in enumerate(doc.tables, start=1):
        rows_md: list[str] = []
        for r_idx, row in enumerate(table.rows[:60]):
            cells = [c.text.replace("\n", " ").strip() for c in row.cells]
            rows_md.append("| " + " | ".join(cells) + " |")
            if r_idx == 0 and cells:
                rows_md.append("| " + " | ".join(["---"] * len(cells)) + " |")
        if rows_md:
            blocks.append(f"[表格 {t_idx}]\n" + "\n".join(rows_md))
    return blocks


def _extract_full_text_by_ext(path: Path, *, max_pages: int = 40) -> tuple[str, dict[str, Any]]:
    ext = normalize_ext(path.suffix)
    if ext == ".pdf" and HAS_PYPDF:
        reader = PdfReader(to_long_path(path))
        total_pages = len(reader.pages)
        parts: list[str] = []
        for idx in range(min(total_pages, max_pages)):
            txt = (reader.pages[idx].extract_text() or "").strip()
            parts.append(f"[第 {idx + 1} 页]\n{txt}")
        return "\n\n".join(parts), {"total_pages": total_pages}
    if ext == ".docx" and HAS_DOCX:
        blocks = _extract_docx_blocks(path)
        return "\n".join(blocks), {"total_blocks": len(blocks)}
    if ext == ".pptx" and HAS_PPTX:
        prs = Presentation(to_long_path(path))
        slides_txt: list[str] = []
        for s_idx, slide in enumerate(prs.slides, start=1):
            chunks: list[str] = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.text_frame:
                    t = shape.text_frame.text.strip()
                    if t:
                        chunks.append(t)
                if getattr(shape, "has_table", False) and shape.table:
                    for row in shape.table.rows[:30]:
                        chunks.append(" | ".join(c.text.strip() for c in row.cells))
            if getattr(slide, "has_notes_slide", False) and slide.notes_slide:
                notes = (slide.notes_slide.notes_text_frame.text or "").strip()
                if notes:
                    chunks.append(f"[备注] {notes}")
            slides_txt.append(f"[第 {s_idx} 页幻灯片]\n" + "\n".join(chunks))
        return "\n\n".join(slides_txt), {"total_slides": len(prs.slides)}
    if ext in {".xlsx", ".xlsm"} and HAS_OPENPYXL:
        wb = openpyxl.load_workbook(to_long_path(path), read_only=True, data_only=True)
        try:
            sheet_texts: list[str] = []
            for name in wb.sheetnames[:10]:
                ws = wb[name]
                rows_str: list[str] = [f"[Sheet: {name}]"]
                for r_i, row in enumerate(ws.iter_rows(values_only=True), start=1):
                    if r_i > 200:
                        rows_str.append("... (更多行请使用 query_spreadsheet)")
                        break
                    if any(v is not None and str(v).strip() for v in row):
                        rows_str.append(" | ".join("" if v is None else str(v) for v in row))
                sheet_texts.append("\n".join(rows_str))
            return "\n\n".join(sheet_texts), {"sheets": list(wb.sheetnames)}
        finally:
            wb.close()
    if ext in TEXT_LIKE_EXTS:
        txt = read_text_bounded(path)
        return txt, {"total_lines": len(txt.splitlines())}
    return "", {}


def read_document_file(
    path: Path,
    *,
    page_start: int = 1,
    page_end: int = 5,
    line_start: int = 1,
    line_end: int = 200,
    max_chars: int = 6000,
) -> dict[str, Any]:
    """Read paginated slices of PDF/Word/PPT/Archive/Text/Code without blowing context."""
    lp = to_long_path(path)
    if not os.path.isfile(lp):
        return {"ok": False, "error": f"不是有效文件或不存在：{path}"}

    ext = normalize_ext(path.suffix)
    p_start = max(1, int(page_start or 1))
    p_end = max(p_start, int(page_end or (p_start + 4)))
    l_start = max(1, int(line_start or 1))
    l_end = max(l_start, int(line_end or (l_start + 199)))
    budget = max(500, min(8000, int(max_chars or 6000)))

    if ext == ".pdf":
        if not HAS_PYPDF:
            return {"ok": False, "error": "当前环境缺少 pypdf，无法读取 PDF 文本。"}
        reader = PdfReader(lp)
        total = len(reader.pages)
        end_clamped = min(total, p_end)
        chunks: list[str] = []
        non_empty_chars = 0
        for idx in range(p_start - 1, end_clamped):
            txt = (reader.pages[idx].extract_text() or "").strip()
            non_empty_chars += len(txt)
            chunks.append(f"--- [第 {idx + 1}/{total} 页] ---\n{txt or '(该页未提取到文本图层)'}")
        joined = "\n\n".join(chunks)
        truncated = len(joined) > budget
        needs_ocr = non_empty_chars < 40 and total > 0
        out: dict[str, Any] = {
            "ok": True,
            "format": "pdf",
            "path": str(path),
            "total_pages": total,
            "page_start": p_start,
            "page_end": end_clamped,
            "truncated": truncated,
            "needs_visual_ocr": needs_ocr,
            "content": joined[:budget] + ("\n... [已按字符预算截断，请缩小 page_end]" if truncated else ""),
        }
        if needs_ocr:
            out["hint"] = f"该范围几乎无内嵌文字层，可能是扫描件/图片 PDF，可调用 inspect_visual(ref, page={p_start}) 视觉识别。"
        return out

    if ext == ".docx":
        if not HAS_DOCX:
            return {"ok": False, "error": "当前环境缺少 python-docx，无法读取 Word 文档。"}
        blocks = _extract_docx_blocks(path)
        total_blocks = len(blocks)
        # Allow line_start/line_end to paginate blocks too
        b_start = max(1, l_start) - 1
        b_end = min(total_blocks, max(b_start + 1, l_end))
        sliced = blocks[b_start:b_end]
        joined = "\n".join(f"[{i}] {b}" for i, b in enumerate(sliced, start=b_start + 1))
        truncated = len(joined) > budget
        return {
            "ok": True,
            "format": "docx",
            "path": str(path),
            "total_blocks": total_blocks,
            "block_start": b_start + 1,
            "block_end": b_end,
            "truncated": truncated,
            "content": joined[:budget] + ("\n... [已截断，可用 line_start/line_end 续读后续段落]" if truncated else ""),
        }

    if ext == ".pptx":
        if not HAS_PPTX:
            return {"ok": False, "error": "当前环境缺少 python-pptx，无法读取 PPT。"}
        prs = Presentation(lp)
        total_slides = len(prs.slides)
        end_clamped = min(total_slides, p_end)
        chunks = []
        for idx in range(p_start - 1, end_clamped):
            slide = prs.slides[idx]
            lines: list[str] = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.text_frame:
                    t = shape.text_frame.text.strip()
                    if t:
                        lines.append(t)
                if getattr(shape, "has_table", False) and shape.table:
                    for row in shape.table.rows[:30]:
                        lines.append(" | ".join(c.text.strip() for c in row.cells))
            if getattr(slide, "has_notes_slide", False) and slide.notes_slide:
                notes = (slide.notes_slide.notes_text_frame.text or "").strip()
                if notes:
                    lines.append(f"[演讲者备注] {notes}")
            chunks.append(f"--- [第 {idx + 1}/{total_slides} 页] ---\n" + ("\n".join(lines) or "(空白页或仅图片)"))
        joined = "\n\n".join(chunks)
        truncated = len(joined) > budget
        return {
            "ok": True,
            "format": "pptx",
            "path": str(path),
            "total_slides": total_slides,
            "page_start": p_start,
            "page_end": end_clamped,
            "truncated": truncated,
            "content": joined[:budget] + ("\n... [已截断]" if truncated else ""),
        }

    if ext == ".zip":
        entries: list[dict[str, Any]] = []
        with zipfile.ZipFile(lp, "r") as zf:
            infos = zf.infolist()
            total_entries = len(infos)
            for info in infos[:200]:
                if not info.is_dir():
                    entries.append({"name": info.filename, "size_bytes": info.file_size})
        return {
            "ok": True,
            "format": "zip",
            "path": str(path),
            "total_entries": total_entries,
            "shown": len(entries),
            "entries": entries,
        }

    if ext == ".7z" and HAS_PY7ZR:
        with py7zr.SevenZipFile(lp, mode="r") as zf:
            names = zf.getnames()
        return {
            "ok": True,
            "format": "7z",
            "path": str(path),
            "total_entries": len(names),
            "shown": min(len(names), 200),
            "entries": [{"name": n} for n in names[:200]],
        }

    if ext in {".xlsx", ".xlsm"}:
        return {
            "ok": True,
            "format": "spreadsheet",
            "path": str(path),
            "hint": "这是 Excel 表格文件，请优先使用 query_spreadsheet 工具以获得完整表头、筛选与精确 Sum/Avg/Count 统计结果。",
        }

    if ext in TEXT_LIKE_EXTS or classify_media_kind(ext) == "code_data":
        raw_txt = read_text_bounded(path)
        all_lines = raw_txt.splitlines()
        total_lines = len(all_lines)
        slice_lines = all_lines[l_start - 1 : min(total_lines, l_end)]
        numbered = "\n".join(f"{i}: {ln}" for i, ln in enumerate(slice_lines, start=l_start))
        truncated = len(numbered) > budget
        return {
            "ok": True,
            "format": "text",
            "path": str(path),
            "total_lines": total_lines,
            "line_start": l_start,
            "line_end": min(total_lines, l_end),
            "truncated": truncated,
            "content": numbered[:budget] + ("\n... [已截断，请缩小 line_end]" if truncated else ""),
        }

    kind = classify_media_kind(ext)
    return {
        "ok": True,
        "format": ext.lstrip(".") or kind,
        "media_kind": kind,
        "path": str(path),
        "size_bytes": os.path.getsize(lp),
        "hint": "该文件不是文本/文档格式；如为图片、设计稿或扫描件，可调用 inspect_visual；否则请用 get_file_details。",
    }


def _to_number(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    txt = str(val or "").strip()
    if not txt:
        return None
    is_pct = txt.endswith("%")
    if is_pct:
        txt = txt[:-1].strip()
    cleaned = _CURRENCY_CLEAN_RE.sub("", txt)
    if not cleaned:
        return None
    try:
        num = float(cleaned)
        return (num / 100.0) if is_pct else num
    except ValueError:
        return None


def _read_spreadsheet_table(
    path: Path,
    *,
    sheet: str | None = None,
) -> tuple[list[str], str, list[str], list[dict[str, Any]]]:
    ext = normalize_ext(path.suffix)
    lp = to_long_path(path)
    if ext in {".xlsx", ".xlsm"}:
        if not HAS_OPENPYXL:
            raise RuntimeError("当前环境缺少 openpyxl，无法解析 Excel 表格。")
        wb = openpyxl.load_workbook(lp, read_only=True, data_only=True)
        try:
            sheets = list(wb.sheetnames)
            if not sheets:
                return [], "", [], []
            target = sheet if (sheet and sheet in sheets) else sheets[0]
            ws = wb[target]
            raw_rows = list(ws.iter_rows(values_only=True))
        finally:
            wb.close()
    elif ext in {".csv", ".tsv"}:
        sheets = ["default"]
        target = "default"
        text = read_text_bounded(path, max_bytes=10 * 1024 * 1024)
        delim = "\t" if ext == ".tsv" else ","
        raw_rows = [tuple(r) for r in csv.reader(text.splitlines(), delimiter=delim)]
    else:
        raise RuntimeError(f"不支持的表格格式：{ext}（仅支持 .xlsx/.xlsm/.csv/.tsv）")

    # Find first non-empty row as header
    header_idx = -1
    for idx, row in enumerate(raw_rows):
        if any(cell is not None and str(cell).strip() != "" for cell in row):
            header_idx = idx
            break
    if header_idx < 0:
        return sheets, target, [], []

    raw_header = raw_rows[header_idx]
    headers: list[str] = []
    used_names: dict[str, int] = {}
    for col_i, cell in enumerate(raw_header):
        base = str(cell).strip() if cell is not None and str(cell).strip() else f"列_{col_i + 1}"
        cnt = used_names.get(base, 0) + 1
        used_names[base] = cnt
        headers.append(base if cnt == 1 else f"{base}_{cnt}")

    records: list[dict[str, Any]] = []
    for r in raw_rows[header_idx + 1 :]:
        if not any(cell is not None and str(cell).strip() != "" for cell in r):
            continue
        rec: dict[str, Any] = {}
        for col_i, h in enumerate(headers):
            val = r[col_i] if col_i < len(r) else None
            rec[h] = "" if val is None else (str(val) if hasattr(val, "isoformat") else val)
        records.append(rec)

    return sheets, target, headers, records


def _row_matches_filters(row: dict[str, Any], filters: dict[str, Any]) -> bool:
    for col, cond in filters.items():
        if col not in row:
            return False
        actual = row[col]
        actual_str = "" if actual is None else str(actual).strip()
        if isinstance(cond, dict):
            num_val = _to_number(actual)
            if "contains" in cond and str(cond["contains"]).lower() not in actual_str.lower():
                return False
            if "eq" in cond and actual_str.lower() != str(cond["eq"]).strip().lower():
                return False
            if "gte" in cond:
                if num_val is not None:
                    gt = _to_number(cond["gte"])
                    if gt is None or num_val < gt:
                        return False
                elif actual_str < str(cond["gte"]):
                    return False
            if "lte" in cond:
                if num_val is not None:
                    lt = _to_number(cond["lte"])
                    if lt is None or num_val > lt:
                        return False
                elif actual_str > str(cond["lte"]):
                    return False
        else:
            needle = str(cond or "").strip().lower()
            if needle and needle not in actual_str.lower():
                return False
    return True


def query_spreadsheet_file(
    path: Path,
    *,
    sheet: str | None = None,
    filters: dict[str, Any] | None = None,
    group_by: str | None = None,
    agg_col: str | None = None,
    agg_fn: str | None = None,
    row_start: int = 1,
    limit: int = 50,
) -> dict[str, Any]:
    """Deterministically inspect, filter, paginate, and aggregate Excel/CSV spreadsheets."""
    try:
        sheets, active_sheet, headers, records = _read_spreadsheet_table(path, sheet=sheet)
    except Exception as exc:
        return {"ok": False, "path": str(path), "error": str(exc)}

    filtered = (
        [r for r in records if _row_matches_filters(r, filters)]
        if isinstance(filters, dict) and filters
        else records
    )

    r_start = max(1, int(row_start or 1))
    r_lim = max(1, min(100, int(limit or 50)))
    preview = filtered[r_start - 1 : r_start - 1 + r_lim]

    aggregation: Any = None
    fn = (agg_fn or "").strip().lower() or ("sum" if agg_col else "")
    if group_by or agg_col or fn:
        if group_by and group_by not in headers:
            return {
                "ok": False,
                "path": str(path),
                "sheets": sheets,
                "sheet": active_sheet,
                "headers": headers,
                "error": f"分组列 '{group_by}' 不存在，可选列：{headers}",
            }
        if agg_col and agg_col not in headers:
            return {
                "ok": False,
                "path": str(path),
                "sheets": sheets,
                "sheet": active_sheet,
                "headers": headers,
                "error": f"聚合列 '{agg_col}' 不存在，可选列：{headers}",
            }

        def _agg_values(vals: list[Any]) -> dict[str, Any]:
            nums = [n for n in (_to_number(v) for v in vals) if n is not None]
            res: dict[str, Any] = {"row_count": len(vals), "numeric_count": len(nums)}
            if nums:
                s = round(sum(nums), 6)
                res["sum"] = int(s) if s == int(s) else round(s, 4)
                res["avg"] = round(sum(nums) / len(nums), 4)
                res["min"] = min(nums)
                res["max"] = max(nums)
            return res

        if group_by:
            buckets: dict[str, list[Any]] = defaultdict(list)
            for r in filtered:
                gk = str(r.get(group_by) or "(空)").strip() or "(空)"
                buckets[gk].append(r.get(agg_col) if agg_col else 1)
            grouped: list[dict[str, Any]] = []
            for gk, vals in buckets.items():
                entry = {"group": gk, **_agg_values(vals)}
                grouped.append(entry)
            sort_key = "sum" if (agg_col and any("sum" in x for x in grouped)) else "row_count"
            grouped.sort(key=lambda x: float(x.get(sort_key) or 0), reverse=True)
            aggregation = {
                "group_by": group_by,
                "agg_col": agg_col or "",
                "groups": grouped[:100],
                "total_groups": len(grouped),
            }
        else:
            vals = [r.get(agg_col) if agg_col else 1 for r in filtered]
            aggregation = {"agg_col": agg_col or "", **_agg_values(vals)}

    return {
        "ok": True,
        "path": str(path),
        "sheets": sheets,
        "sheet": active_sheet,
        "headers": headers,
        "total_rows": len(records),
        "matched_rows": len(filtered),
        "row_start": r_start,
        "rows": preview,
        "aggregation": aggregation,
    }


def search_inside_candidate_files(
    query: str,
    candidates: list[tuple[str, Path]],
    *,
    is_regex: bool = False,
    max_matches: int = 30,
    max_files: int = 25,
) -> dict[str, Any]:
    """Search exact text or regex inside full documents on disk."""
    pattern_txt = (query or "").strip()
    if not pattern_txt:
        return {"ok": False, "error": "搜索关键词不能为空。"}

    try:
        regex = (
            re.compile(pattern_txt, re.IGNORECASE)
            if is_regex
            else re.compile(re.escape(pattern_txt), re.IGNORECASE)
        )
    except re.error as exc:
        return {"ok": False, "error": f"正则表达式语法错误：{exc}"}

    matches: list[dict[str, Any]] = []
    scanned = 0
    for ref, path in candidates[:max_files]:
        lp = to_long_path(path)
        if not os.path.isfile(lp):
            continue
        try:
            if os.path.getsize(lp) > 25 * 1024 * 1024:
                continue
        except OSError:
            continue
        scanned += 1
        try:
            full_text, _meta = _extract_full_text_by_ext(path, max_pages=60)
        except Exception:
            continue
        if not full_text:
            continue

        for line_no, line in enumerate(full_text.splitlines(), start=1):
            if regex.search(line):
                matches.append(
                    {
                        "ref": ref,
                        "path": str(path),
                        "name": path.name,
                        "line_or_section": line_no,
                        "snippet": line.strip()[:240],
                    }
                )
                if len(matches) >= max_matches:
                    return {
                        "ok": True,
                        "scanned_files": scanned,
                        "truncated": True,
                        "matches": matches,
                    }

    return {
        "ok": True,
        "scanned_files": scanned,
        "truncated": False,
        "matches": matches,
    }


def compare_two_documents(
    path_a: Path,
    path_b: Path,
    *,
    max_chars: int = 6000,
) -> dict[str, Any]:
    """Compare two text/MD/DOCX/PDF/code files and return structured unified diff."""
    try:
        txt_a, meta_a = _extract_full_text_by_ext(path_a, max_pages=50)
        txt_b, meta_b = _extract_full_text_by_ext(path_b, max_pages=50)
    except Exception as exc:
        return {"ok": False, "error": f"读取对比文档失败：{exc}"}

    if not txt_a and not txt_b:
        return {"ok": False, "error": "两份文件均无法提取可对比的文本内容。"}

    lines_a = txt_a.splitlines()
    lines_b = txt_b.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            lines_a,
            lines_b,
            fromfile=path_a.name,
            tofile=path_b.name,
            lineterm="",
            n=2,
        )
    )
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    diff_text = "\n".join(diff_lines)
    budget = max(500, min(8000, int(max_chars or 6000)))
    truncated = len(diff_text) > budget
    return {
        "ok": True,
        "file_a": str(path_a),
        "file_b": str(path_b),
        "meta_a": meta_a,
        "meta_b": meta_b,
        "identical": len(diff_lines) == 0,
        "added_lines": added,
        "removed_lines": removed,
        "truncated": truncated,
        "diff": diff_text[:budget] + ("\n... [差异过多，已按字符预算截断]" if truncated else ""),
    }


def inspect_visual_file(
    client: LocalAIClient,
    path: Path,
    question: str,
    *,
    page: int | None = None,
    sidecars: list[str] | None = None,
) -> dict[str, Any]:
    """Render an image / design asset / PDF page cleanly and invoke single-turn VLM."""
    ext = normalize_ext(path.suffix)
    kind = classify_media_kind(ext)
    img_b64 = ""
    ocr_hint = ""

    if ext == ".pdf":
        pages = _render_pdf_pages(path, max(1, int(page or 1)), scale=2.0)
        idx = max(0, (int(page or 1)) - 1)
        if idx < len(pages):
            target_img = pages[idx]
            img_b64 = _encode_jpeg_b64(target_img, max_dim=1280, quality=85)
            try:
                ocr_hint = run_local_ocr(target_img, timeout_sec=5.0)
            except Exception:
                ocr_hint = ""
    else:
        jpeg_bytes = render_preview_jpeg(
            path,
            kind,
            ext,
            sidecars=sidecars,
            max_dim=1280,
        )
        if jpeg_bytes:
            img_b64 = base64.b64encode(jpeg_bytes).decode("ascii")
            try:
                ocr_hint = run_local_ocr(path, timeout_sec=5.0)
            except Exception:
                ocr_hint = ""

    if not img_b64:
        return {"ok": False, "path": str(path), "error": "无法为该文件渲染视觉图像（可能格式不支持或文件损坏）。"}

    answer = client.chat_single_visual(question, img_b64, ocr_hint=ocr_hint)
    return {
        "ok": True,
        "path": str(path),
        "page": page,
        "ocr_hint": ocr_hint[:1000] if ocr_hint else "",
        "visual_answer": answer,
    }
