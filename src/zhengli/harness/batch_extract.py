"""Deterministic Map-Reduce batch structured extraction over local documents and images."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Any

from zhengli.extractors.fast_ocr import run_local_ocr
from zhengli.harness.readers import (
    _extract_full_text_by_ext,
    _to_number,
    inspect_visual_file,
    read_text_bounded,
)
from zhengli.utils import normalize_ext, to_long_path

_EXTRACT_SYSTEM_PROMPT = (
    "你是精准的结构化资料提取器。根据给定单份文件的文本内容（或视觉描述），"
    "严格按指定字段名输出唯一一个合法 JSON 对象（缺失的字段填 null 或空字符串），严禁编造原文中不存在的数值或信息。"
)


def _parse_json_object(raw: str) -> dict[str, Any]:
    txt = (raw or "").strip()
    if not txt:
        return {}
    m = re.search(r"\{.*\}", txt, re.DOTALL)
    if m:
        txt = m.group(0)
    try:
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _heuristic_extract_fields(text: str, fields: list[str]) -> dict[str, Any]:
    """Deterministic regex fallback for offline key:value extraction."""
    out: dict[str, Any] = {}
    for f in fields:
        pat = re.compile(rf"{re.escape(f)}\s*[:：=]\s*([^\n\r,;]+)", re.IGNORECASE)
        m = pat.search(text or "")
        out[f] = m.group(1).strip() if m else None
    return out


def batch_extract_structured_files(
    refs: list[str],
    fields: list[str],
    instruction: str,
    ctx: Any,
    *,
    max_files: int = 30,
    use_vision: bool = False,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Extract requested fields across up to 30 files with zero-VRAM first + Python numeric totals."""
    clean_refs = [str(r or "").strip() for r in refs if str(r or "").strip()][: max(1, min(30, int(max_files)))]
    clean_fields = [str(f or "").strip() for f in fields if str(f or "").strip()][:20]
    if not clean_refs:
        return {"ok": False, "error": "refs 文件列表不能为空。"}
    if not clean_fields:
        return {"ok": False, "error": "fields 提取字段列表不能为空。"}

    total = len(clean_refs)
    rows: list[dict[str, Any]] = []
    skipped_sensitive: list[str] = []
    skipped_offline: list[str] = []
    errors: list[dict[str, str]] = []

    for idx, ref in enumerate(clean_refs, start=1):
        item, path, err = ctx.scope.resolve_ref(ref, require_exists_on_disk=True)
        label = str((item or {}).get("original_name") or (path.name if path else ref))
        if on_progress is not None:
            on_progress(idx, total, label)

        if err or path is None:
            if item and err and "离线" in err:
                skipped_offline.append(label)
            else:
                errors.append({"ref": ref, "error": err or "无法解析路径"})
            continue

        block = ctx.scope.check_sensitive_block(item=item, path=path)
        if block:
            ctx.record_sensitive_block(block)
            skipped_sensitive.append(label)
            continue

        lp = to_long_path(path)
        if not os.path.isfile(lp):
            errors.append({"ref": ref, "error": f"不是文件：{path}"})
            continue

        cite_idx = ctx.add_citation(ref=str((item or {}).get("id") or path), item=item, path=path)
        ext = normalize_ext(path.suffix)
        content_text = ""

        try:
            content_text, _meta = _extract_full_text_by_ext(path, max_pages=12)
        except Exception:
            content_text = ""

        if not content_text and ext in {".txt", ".md", ".csv", ".tsv", ".json", ".log"}:
            try:
                content_text = read_text_bounded(path, max_bytes=256 * 1024)
            except Exception:
                content_text = ""

        # Zero-VRAM OCR first for images or scanned PDFs; only fall back to isolated VLM when needed
        if len(content_text.strip()) < 30:
            ocr_txt = ""
            if ext not in {".pdf", ".docx", ".pptx", ".xlsx"}:
                try:
                    ocr_txt = run_local_ocr(path, timeout_sec=5.0)
                except Exception:
                    ocr_txt = ""
            if ocr_txt:
                content_text = f"[WinRT OCR 文本]\n{ocr_txt}"

            if (use_vision or len(content_text.strip()) < 25) and ext in {
                ".png",
                ".jpg",
                ".jpeg",
                ".webp",
                ".bmp",
                ".tif",
                ".tiff",
                ".pdf",
                ".heic",
            }:
                vis = inspect_visual_file(
                    ctx.client,
                    path,
                    f"请完整提取此文件中的以下信息：{', '.join(clean_fields)}。补充说明：{instruction}",
                    page=1 if ext == ".pdf" else None,
                    sidecars=item.get("sidecars") if item else None,
                )
                if vis.get("ok") and vis.get("visual_answer"):
                    content_text = (
                        (content_text + "\n\n" if content_text else "")
                        + f"[视觉模型识别结果]\n{vis['visual_answer']}"
                    )

        if not content_text.strip():
            errors.append({"ref": label, "error": "未能提取可分析文本或图像内容"})
            continue

        user_prompt = (
            f"文件名：{label}\n"
            f"任务说明：{instruction or '精准提取下列字段'}\n"
            f"必须提取字段（JSON key 必须完全一致）：{json.dumps(clean_fields, ensure_ascii=False)}\n\n"
            f"文件内容：\n{content_text[:4500]}"
        )
        extracted: dict[str, Any] = {}
        try:
            model = ctx.client._pick_model(has_images=False)
            raw_json = ctx.client._call_raw(_EXTRACT_SYSTEM_PROMPT, user_prompt, [], model, max_tokens=420)
            extracted = _parse_json_object(raw_json)
        except Exception:
            extracted = {}

        if not extracted:
            extracted = _heuristic_extract_fields(content_text, clean_fields)

        row: dict[str, Any] = {"cite": cite_idx, "file": label, "path": str(path)}
        for f in clean_fields:
            row[f] = extracted.get(f)
        rows.append(row)

    # Deterministic Python numeric aggregations across extracted columns
    numeric_summary: dict[str, dict[str, Any]] = {}
    for f in clean_fields:
        nums = [n for n in (_to_number(r.get(f)) for r in rows) if n is not None]
        if nums:
            total_sum = round(sum(nums), 6)
            numeric_summary[f] = {
                "numeric_count": len(nums),
                "sum": int(total_sum) if total_sum == int(total_sum) else round(total_sum, 4),
                "avg": round(sum(nums) / len(nums), 4),
                "min": min(nums),
                "max": max(nums),
            }

    return {
        "ok": True,
        "processed": len(rows),
        "total_requested": total,
        "fields": clean_fields,
        "rows": rows,
        "numeric_summary": numeric_summary,
        "skipped_sensitive": skipped_sensitive,
        "skipped_offline": skipped_offline,
        "errors": errors,
    }
