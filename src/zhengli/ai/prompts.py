"""Bilingual structured JSON prompts and resilient response parser for local VLMs."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from zhengli.extractors.pipeline import ExtractedContent
from zhengli.scanner.walker import ScannedUnit
from zhengli.taxonomy import Language, TaxonomyConfig

AnalysisProfile = Literal["fast", "balanced", "deep"]
THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class ClassificationOutput(BaseModel):
    category_id: str = "other"
    subcategory_id: str = "misc"
    proposed_subcategory: str = ""
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    caption: str = ""
    ocr_text: str = ""
    tags: list[str] = Field(default_factory=list)
    suggested_filename: str = ""
    sensitive: bool = False
    sensitive_reason: str = ""
    reasoning: str = ""

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp_confidence(cls, v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return 0.5
        if f > 1.0 and f <= 100.0:
            f = f / 100.0
        return max(0.0, min(1.0, round(f, 3)))

    @field_validator("tags", mode="before")
    @classmethod
    def _norm_tags(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            items = [t.strip() for t in re.split(r"[,，;；、]+", v) if t.strip()]
        elif isinstance(v, list):
            items = [str(t).strip() for t in v if str(t).strip()]
        else:
            items = []
        seen: set[str] = set()
        deduped: list[str] = []
        for item in items:
            key = item.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(item[:32])
            if len(deduped) >= 10:
                break
        return deduped

    @field_validator(
        "category_id",
        "subcategory_id",
        "proposed_subcategory",
        "caption",
        "ocr_text",
        "suggested_filename",
        "sensitive_reason",
        "reasoning",
        mode="before",
    )
    @classmethod
    def _none_to_str(cls, v: Any) -> str:
        if v is None:
            return ""
        return str(v).strip()


def build_system_prompt(
    taxonomy: TaxonomyConfig,
    output_lang: Language = "zh-CN",
    analysis_profile: AnalysisProfile = "fast",
) -> str:
    """Build a strictly static, byte-identical system prompt to maximize Strata KV prefix caching."""
    lang_instruction = (
        "Write caption, tags, proposed_subcategory, reasoning, and suggested_filename in Simplified Chinese (简体中文). "
        "Keep ocr_text in the exact original visible language."
        if output_lang == "zh-CN"
        else "Write caption, tags, proposed_subcategory, reasoning, and suggested_filename in concise English. "
        "Keep ocr_text in the exact original visible language."
    )
    is_asset = getattr(taxonomy, "preset", "general") == "asset_library"
    role_line = (
        "You are an accurate offline creative resource & media asset classifier (资源素材分类器)."
        if is_asset
        else "You are an accurate offline file organization and multimodal image classifier."
    )
    tag_rule = (
        "4. tags: 4-7 concise retrieval tags covering subject, visual style (e.g. 写实/3D/扁平/极简/赛博/复古), lighting/mood, and usage role (e.g. 背景/免扣/贴图/空镜/参考图)."
        if is_asset
        else "4. tags: 3-6 concise descriptive search tags."
    )
    if analysis_profile == "fast":
        lang_tag = "Simplified Chinese" if output_lang == "zh-CN" else "English"
        tag_hint = "4-6 tags(subject,style,mood,role)" if is_asset else "3-5 tags"
        return (
            f"Offline {'creative asset' if is_asset else 'file'} classifier. Return ONE raw JSON object only. "
            f"Use {lang_tag} for text fields; keep ocr_text verbatim only when text identifies the file.\n"
            "Taxonomy (category_id: subcategory_id(label), [S]=sensitive):\n"
            f"{taxonomy.to_prompt_text(output_lang, compact=True)}\n"
            "Rules: Pick exact category_id (left of ':') and subcategory_id (right of ':') on the SAME line; "
            "use Asset traits (has_alpha->cutouts/overlays, orientation, tier); "
            "sensitive=true for IDs/passports/bank cards/medical/tax/NSFW; "
            f"{tag_hint}; caption<=35 chars; reasoning=\"\"; proposed_subcategory=\"\" unless clearly missing topic; "
            "suggested_filename=stem without ext.\n"
            'Schema:{"category_id":"","subcategory_id":"","proposed_subcategory":"","confidence":0.9,'
            '"caption":"","ocr_text":"","tags":[],"suggested_filename":"","sensitive":false,"sensitive_reason":"","reasoning":""}'
        )
    if analysis_profile == "balanced":
        schema_block = (
            '{"category_id":"","subcategory_id":"","proposed_subcategory":"","confidence":0.9,'
            '"caption":"1-2 concise sentences","ocr_text":"up to 300 chars if text-bearing, else empty",'
            '"tags":["t1","t2","t3","t4","t5"],'
            '"suggested_filename":"YYYY-MM-DD_or_topic_stem","sensitive":false,"sensitive_reason":"","reasoning":"brief reason"}'
        )
        verbosity_rule = "6. Be concise; include ocr_text up to 300 chars for text-bearing images/docs."
    else:
        schema_block = (
            "{\n"
            '  "category_id": "string",\n'
            '  "subcategory_id": "string",\n'
            '  "proposed_subcategory": "",\n'
            '  "confidence": 0.90,\n'
            '  "caption": "1-2 sentence description of actual content, style, and usage",\n'
            '  "ocr_text": "key visible text copied verbatim (up to 600 chars, empty if none)",\n'
            '  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5"],\n'
            '  "suggested_filename": "short_descriptive_stem_without_ext",\n'
            '  "sensitive": false,\n'
            '  "sensitive_reason": "",\n'
            '  "reasoning": "brief explanation of why this category fits"\n'
            "}"
        )
        verbosity_rule = "6. Extract key ocr_text thoroughly (up to 600 chars) and explain briefly in reasoning."

    return (
        f"{role_line}\n"
        "Return ONLY one valid JSON object (no markdown fences, no prose outside JSON).\n"
        f"{lang_instruction}\n\n"
        "Allowed taxonomy (exact ASCII category_id and subcategory_id from the SAME line):\n"
        f"{taxonomy.to_prompt_text(output_lang)}\n\n"
        "Rules:\n"
        "1. Pick the single best (category_id, subcategory_id) from the SAME line aligned with media_kind. "
        "Respect visual hints like has_alpha=true (often cutouts_icons/overlays), aspect/orientation, and resolution_tier.\n"
        "2. Set proposed_subcategory (2-12 chars) ONLY if no existing subcategory fits a recurring topic; else \"\".\n"
        "3. Set sensitive=true for ID cards (身份证), passports (护照), driver licenses, bank cards, tax IDs, medical/lab reports, or explicit/NSFW content.\n"
        f"{tag_rule}\n"
        "5. suggested_filename: clean stem WITHOUT extension (prefix YYYY-MM-DD only when date is known or relevant). "
        "Confidence 0.0-1.0 (>=0.85 only with clear visual/text evidence; <=0.65 when ambiguous or metadata-only). "
        "For video contact sheets, synthesize all timestamped tiles.\n"
        f"{verbosity_rule}\n\n"
        f"JSON schema:\n{schema_block}"
    )


def _format_unit_facts(
    unit: ScannedUnit,
    extracted: ExtractedContent,
    *,
    snippet_limit: int = 3500,
    compact: bool = False,
) -> str:
    facts = [
        f"File: {unit.original_name} | ext: {unit.ext or ('dir' if unit.is_project_dir else 'none')} | kind: {unit.media_kind} | bytes: {unit.size_bytes} | parent: {unit.path.parent.name}"
    ]
    if unit.sidecars:
        facts.append("Sidecars: " + ", ".join(s.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for s in unit.sidecars))
    meta = extracted.metadata or {}
    visual_bits: list[str] = []
    if extracted.width and extracted.height:
        visual_bits.append(f"{extracted.width}x{extracted.height}")
    if meta.get("resolution_tier"):
        visual_bits.append(str(meta["resolution_tier"]))
    if meta.get("orientation"):
        visual_bits.append(str(meta["orientation"]))
    if meta.get("aspect_ratio"):
        visual_bits.append(f"ar={meta['aspect_ratio']}")
    if meta.get("has_alpha"):
        visual_bits.append(f"has_alpha=true(transparent={meta.get('alpha_ratio', '')})")
    if meta.get("dominant_color"):
        visual_bits.append(f"color={meta['dominant_color']}")
    if extracted.duration_sec is not None:
        visual_bits.append(f"dur={extracted.duration_sec}s")
    if visual_bits:
        facts.append("Asset traits: " + ", ".join(visual_bits))
    if extracted.captured_at:
        facts.append(f"Timestamp: {extracted.captured_at}")
    if meta:
        slim = {
            k: v
            for k, v in meta.items()
            if k not in ("orientation", "aspect_ratio", "resolution_tier", "has_alpha", "alpha_ratio", "dominant_color")
        }
        if slim:
            facts.append("Meta: " + json.dumps(slim, ensure_ascii=False)[: (360 if compact else 900)])
    if extracted.vlm_images_b64:
        if unit.media_kind == "video":
            facts.append("Visual: timestamped video keyframe contact sheet.")
        elif unit.ext == ".pdf":
            facts.append(f"Visual: {len(extracted.vlm_images_b64)} rendered PDF page(s).")
        else:
            facts.append(f"Visual: {len(extracted.vlm_images_b64)} preview image(s).")
    if extracted.doc_snippet:
        facts.append(f"Sample:\n{extracted.doc_snippet[:snippet_limit]}")
    return "\n".join(facts)


def build_messages(
    unit: ScannedUnit,
    extracted: ExtractedContent,
    taxonomy: TaxonomyConfig,
    output_lang: Language = "zh-CN",
    analysis_profile: AnalysisProfile = "fast",
) -> tuple[str, str]:
    """Build (system_prompt, user_prompt) for local VLM/LLM JSON classification."""
    system_prompt = build_system_prompt(taxonomy, output_lang=output_lang, analysis_profile=analysis_profile)
    snippet_cap = 1600 if analysis_profile == "fast" else (2600 if analysis_profile == "balanced" else 3500)
    user_prompt = _format_unit_facts(unit, extracted, snippet_limit=snippet_cap, compact=(analysis_profile == "fast"))
    return system_prompt, user_prompt


def build_batch_text_messages(
    entries: list[tuple[str, ScannedUnit, ExtractedContent]],
    taxonomy: TaxonomyConfig,
    output_lang: Language = "zh-CN",
) -> tuple[str, str]:
    """Build static system prompt + compact multi-item user prompt for batched text/metadata-only classification."""
    lang_note = (
        "Write caption, tags (3-6 retrieval tags), and suggested_filename in Simplified Chinese (简体中文)."
        if output_lang == "zh-CN"
        else "Write caption, tags (3-6 retrieval tags), and suggested_filename in concise English."
    )
    sample_cat = taxonomy.categories[0] if taxonomy.categories else None
    ex_cat = sample_cat.id if sample_cat else "docs_copy"
    ex_sub = sample_cat.subcategories[0].id if (sample_cat and sample_cat.subcategories) else "notes_prompts"
    system_prompt = (
        "Offline asset classifier for a batch of text/metadata-only files.\n"
        f'Return ONLY valid JSON: {{"items":[{{"id":"0","category_id":"{ex_cat}","subcategory_id":"{ex_sub}","confidence":0.85,'
        '"caption":"","tags":[],"suggested_filename":"stem_without_ext","sensitive":false,"sensitive_reason":""}]}\n'
        "Include EVERY item id once. Put the token LEFT of ':' into category_id and the token RIGHT of ':' (from the same line) into subcategory_id.\n"
        f"{lang_note} suggested_filename must NOT include the file extension.\n"
        "Set sensitive=true for IDs, passports, bank cards, tax IDs, medical reports, or credentials.\n"
        f"Taxonomy:\n{taxonomy.to_prompt_text(output_lang, compact=True)}"
    )
    blocks: list[str] = []
    for item_key, unit, extracted in entries:
        body = _format_unit_facts(unit, extracted, snippet_limit=700, compact=True)
        blocks.append(f"[ITEM id={item_key}]\n{body}")
    return system_prompt, "\n\n".join(blocks)


def parse_batch_classification_json(
    raw_text: str,
    taxonomy: TaxonomyConfig,
) -> dict[str, ClassificationOutput]:
    """Parse batched JSON object `{"items": [...]}` into a map keyed by string item id."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text or "").strip()
    candidate = cleaned
    fence_match = CODE_FENCE_RE.search(cleaned)
    if fence_match:
        candidate = fence_match.group(1).strip()
    elif not (cleaned.startswith("{") and cleaned.endswith("}")):
        extracted = _extract_balanced_json(cleaned)
        if extracted:
            candidate = extracted

    data = json.loads(candidate)
    rows = data.get("items") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("Batch model JSON output must contain an 'items' list.")

    results: dict[str, ClassificationOutput] = {}
    for row in rows:
        if not isinstance(row, dict) or "id" not in row:
            continue
        key = str(row["id"]).strip()
        if not key:
            continue
        try:
            parsed = ClassificationOutput.model_validate(row)
        except Exception:
            continue
        cat, sub = taxonomy.resolve(parsed.category_id, parsed.subcategory_id)
        parsed.category_id = cat.id
        parsed.subcategory_id = sub.id
        if taxonomy.is_sensitive_pair(cat.id, sub.id):
            parsed.sensitive = True
            if not parsed.sensitive_reason:
                parsed.sensitive_reason = "Sensitive category"
        parsed.ocr_text = parsed.ocr_text[:2000]
        parsed.caption = parsed.caption[:600]
        parsed.reasoning = parsed.reasoning[:400]
        results[key] = parsed
    return results


def _extract_balanced_json(text: str) -> str | None:
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
    return None


def parse_classification_json(raw_text: str, taxonomy: TaxonomyConfig) -> ClassificationOutput:
    """Parse raw model output (stripping think tags or code fences) and validate IDs."""
    cleaned = THINK_BLOCK_RE.sub("", raw_text or "").strip()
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
        raise ValueError("Model JSON output must be an object.")

    parsed = ClassificationOutput.model_validate(data)
    cat, sub = taxonomy.resolve(parsed.category_id, parsed.subcategory_id)
    parsed.category_id = cat.id
    parsed.subcategory_id = sub.id
    if taxonomy.is_sensitive_pair(cat.id, sub.id):
        parsed.sensitive = True
        if not parsed.sensitive_reason:
            parsed.sensitive_reason = "Sensitive category"
    parsed.ocr_text = parsed.ocr_text[:2000]
    parsed.caption = parsed.caption[:600]
    parsed.reasoning = parsed.reasoning[:400]
    return parsed


_GRID_FENCE_RE = re.compile(r"```(?:json)?\s*([\[{].*[\]}])\s*```", re.DOTALL | re.IGNORECASE)
_SLOT_INT_RE = re.compile(r"\d+")


def _extract_balanced_json_any(text: str) -> str | None:
    """Extract the first balanced JSON object `{...}` or array `[...]` from text."""
    obj_pos = text.find("{")
    arr_pos = text.find("[")
    if obj_pos == -1 and arr_pos == -1:
        return None
    if arr_pos != -1 and (obj_pos == -1 or arr_pos < obj_pos):
        start, open_ch, close_ch = arr_pos, "[", "]"
    else:
        start, open_ch, close_ch = obj_pos, "{", "}"
    depth = 0
    in_str = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return text[start : idx + 1]
    return None


def _norm_grid_tags(raw_tags: Any) -> list[str]:
    if isinstance(raw_tags, str):
        items = [t.strip() for t in re.split(r"[,，;；、]+", raw_tags) if t.strip()]
    elif isinstance(raw_tags, list):
        items = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        items = []
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            out.append(item[:32])
        if len(out) >= 10:
            break
    return out


def _norm_grid_conf(val: Any) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.0
    if 1.0 < f <= 100.0:
        f = f / 100.0
    return max(0.0, min(1.0, round(f, 3)))


def build_visual_grid_messages(
    grid_b64: str,
    slots: list[dict[str, Any]],
    taxonomy: TaxonomyConfig,
    lang: str = "zh-CN",
) -> list[dict[str, Any]]:
    """Build OpenAI-format multimodal messages for a labeled 2x2 contact sheet (slots 1..N)."""
    lang_note = (
        "Write caption, tags (3-6 descriptive tags), and sensitive_reason in Simplified Chinese (简体中文)."
        if lang == "zh-CN"
        else "Write caption, tags (3-6 descriptive tags), and sensitive_reason in concise English."
    )
    sample_cat = taxonomy.categories[0] if taxonomy.categories else None
    ex_cat = sample_cat.id if sample_cat else "photos"
    ex_sub = (
        sample_cat.subcategories[0].id
        if (sample_cat and sample_cat.subcategories)
        else "misc"
    )
    count = len(slots)
    system_prompt = (
        "Offline multimodal visual batch classifier. The image is a 2x2 contact sheet where each tile "
        "has a high-contrast [1], [2], [3], [4] badge in the top-left corner.\n"
        f"Classify slots 1 through {count} independently. Return ONLY valid JSON matching:\n"
        f'{{"items":[{{"slot":1,"category_id":"{ex_cat}","subcategory_id":"{ex_sub}",'
        '"caption":"","tags":[],"confidence":0.9,"sensitive":false,"sensitive_reason":""}]}\n'
        "Rules: Pick exact category_id (left of ':') and subcategory_id (right of ':') on the SAME line; "
        f"include EVERY slot 1..{count} once; {lang_note} "
        "Set sensitive=true for IDs/passports/bank cards/medical/tax/NSFW; "
        "caption<=35 chars; confidence 0.0-1.0 (<=0.60 if tile is blank, blurry, or ambiguous).\n"
        f"Taxonomy:\n{taxonomy.to_prompt_text('zh-CN' if lang == 'zh-CN' else 'en', compact=True)}"
    )
    lines = [f"Classify all {count} labeled tiles ([1]..[{count}]) in the attached 2x2 image:"]
    for idx, slot in enumerate(slots, start=1):
        s_num = slot.get("slot") or idx
        name = str(slot.get("name") or f"item_{s_num}")
        ext = str(slot.get("ext") or "")
        kind = str(slot.get("media_kind") or "")
        dims = (
            f"{slot['width']}x{slot['height']}"
            if slot.get("width") and slot.get("height")
            else ""
        )
        parent = str(slot.get("parent") or "")
        parts = [name]
        if ext:
            parts.append(f"ext={ext}")
        if kind:
            parts.append(f"kind={kind}")
        if dims:
            parts.append(dims)
        if parent:
            parts.append(f"parent={parent}")
        lines.append(f"[{s_num}] " + " | ".join(parts))

    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "\n".join(lines)},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{grid_b64}"},
                },
            ],
        },
    ]


def parse_visual_grid_response(raw: str, expected_count: int) -> list[dict[str, Any]]:
    """Parse 2x2 visual grid JSON (fenced, dict-wrapped, or bare list) mapped by slot 1..N."""
    if expected_count <= 0:
        return []
    cleaned = THINK_BLOCK_RE.sub("", raw or "").strip()
    if not cleaned:
        return []

    candidate = cleaned
    fence_match = _GRID_FENCE_RE.search(cleaned)
    if fence_match:
        candidate = fence_match.group(1).strip()
    elif not (
        (cleaned.startswith("{") and cleaned.endswith("}"))
        or (cleaned.startswith("[") and cleaned.endswith("]"))
    ):
        extracted = _extract_balanced_json_any(cleaned)
        if extracted:
            candidate = extracted

    try:
        data = json.loads(candidate)
    except Exception:
        return []

    if isinstance(data, dict):
        rows = data.get("items")
        if not isinstance(rows, list):
            rows = data.get("results")
        if not isinstance(rows, list):
            rows = data.get("slots")
        if not isinstance(rows, list):
            return []
    elif isinstance(data, list):
        rows = data
    else:
        return []

    dict_rows = [r for r in rows if isinstance(r, dict)]
    if not dict_rows:
        return []

    def _parse_slot_value(row: dict[str, Any]) -> int | None:
        for key in ("slot", "index", "id"):
            if key not in row or row[key] is None:
                continue
            val = row[key]
            if isinstance(val, bool):
                continue
            if isinstance(val, int):
                return val
            m = _SLOT_INT_RE.search(str(val))
            if m:
                return int(m.group(0))
        return None

    parsed_slots = [_parse_slot_value(r) for r in dict_rows]
    has_explicit_slots = any(s is not None for s in parsed_slots)
    zero_based = (
        has_explicit_slots
        and all(s is not None for s in parsed_slots)
        and 0 in parsed_slots
        and expected_count not in parsed_slots
    )

    mapped: dict[int, dict[str, Any]] = {}
    for order_idx, (row, raw_slot) in enumerate(zip(dict_rows, parsed_slots, strict=True), start=1):
        if has_explicit_slots and raw_slot is not None:
            slot_num = raw_slot + 1 if zero_based else raw_slot
        else:
            slot_num = order_idx
        if not (1 <= slot_num <= expected_count) or slot_num in mapped:
            continue
        mapped[slot_num] = {
            "slot": slot_num,
            "category_id": str(row.get("category_id") or "other").strip() or "other",
            "subcategory_id": str(row.get("subcategory_id") or "misc").strip() or "misc",
            "caption": str(row.get("caption") or "").strip()[:600],
            "tags": _norm_grid_tags(row.get("tags")),
            "confidence": _norm_grid_conf(row.get("confidence", 0.0)),
            "sensitive": bool(row.get("sensitive", False)),
            "sensitive_reason": str(row.get("sensitive_reason") or "").strip()[:200],
        }

    return [mapped[s] for s in sorted(mapped)]


def build_video_storyboard_messages(
    storyboard_b64: str,
    item_meta: dict[str, Any],
    taxonomy: TaxonomyConfig,
    lang: str = "zh-CN",
) -> list[dict[str, Any]]:
    """Build OpenAI-format multimodal messages for a chronological multi-frame video storyboard."""
    is_zh = lang == "zh-CN"
    lang_note = (
        "Write caption (<=40 chars), tags (3-5 concise Simplified Chinese content tags), suggested_filename, and sensitive_reason in Simplified Chinese (简体中文)."
        if is_zh
        else "Write caption (<=50 chars), tags (3-5 concise English content tags), suggested_filename, and sensitive_reason in English."
    )
    sample_cat = taxonomy.categories[0] if taxonomy.categories else None
    ex_cat = sample_cat.id if sample_cat else "videos"
    ex_sub = (
        sample_cat.subcategories[0].id
        if (sample_cat and sample_cat.subcategories)
        else "misc"
    )
    system_prompt = (
        "Offline multimodal video content analyzer. The attached image is a chronological storyboard "
        "contact sheet extracted from a single video clip, with timestamps labeled in the top-left of each frame.\n"
        "Synthesize ALL frames across the timeline and return ONLY valid JSON matching:\n"
        f'{{"category_id":"{ex_cat}","subcategory_id":"{ex_sub}","caption":"","tags":[],"suggested_filename":"","confidence":0.9,"sensitive":false,"sensitive_reason":""}}\n'
        "Rules:\n"
        "- Pick exact category_id (left of ':') and subcategory_id (right of ':') on the SAME line from Taxonomy.\n"
        "- Put core semantic CONTENT tags FIRST (subject, scene, activity, e.g. 航拍, 海边, 日落, 会议, 录屏, 美食); "
        "never emit bare file extensions (mp4/mov) or generic words (video/file/视频/文件).\n"
        "- Build suggested_filename (WITHOUT extension) as ContentTag_ConciseSummary_YYYYMMDD, stripping generic camera prefixes "
        "like DJI_0188, VID_2026..., C0012, IMG_1234, RPReplay_.\n"
        f"- {lang_note}\n"
        "- Set sensitive=true for IDs/passports/bank cards/medical/tax/NSFW; confidence 0.0-1.0.\n"
        f"Taxonomy:\n{taxonomy.to_prompt_text('zh-CN' if is_zh else 'en', compact=True)}"
    )
    name = str(item_meta.get("name") or item_meta.get("original_name") or "video")
    parts = [f"name={name}"]
    if item_meta.get("ext"):
        parts.append(f"ext={item_meta['ext']}")
    if item_meta.get("duration_sec"):
        parts.append(f"duration_sec={item_meta['duration_sec']}")
    if item_meta.get("width") and item_meta.get("height"):
        parts.append(f"resolution={item_meta['width']}x{item_meta['height']}")
    if item_meta.get("fps"):
        parts.append(f"fps={item_meta['fps']}")
    if item_meta.get("captured_at"):
        parts.append(f"captured_at={item_meta['captured_at']}")
    if item_meta.get("parent"):
        parts.append(f"parent={item_meta['parent']}")
    if item_meta.get("spec_tags"):
        specs = ", ".join(str(x) for x in item_meta["spec_tags"][:5] if x)
        if specs:
            parts.append(f"spec_tags={specs}")
    user_text = "Analyze this chronological video storyboard and classify its content:\n" + " | ".join(parts)

    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": user_text},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{storyboard_b64}"},
                },
            ],
        },
    ]


def parse_video_storyboard_response(raw: str) -> dict[str, Any]:
    """Parse JSON response from video storyboard VLM analysis."""
    cleaned = THINK_BLOCK_RE.sub("", raw or "").strip()
    if not cleaned:
        return {}
    candidate = cleaned
    fence_match = _GRID_FENCE_RE.search(cleaned)
    if fence_match:
        candidate = fence_match.group(1).strip()
    elif not (cleaned.startswith("{") and cleaned.endswith("}")):
        extracted = _extract_balanced_json_any(cleaned)
        if extracted:
            candidate = extracted
    try:
        data = json.loads(candidate)
    except Exception:
        return {}
    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        return {}
    raw_sugg = str(data.get("suggested_filename") or "").strip()
    raw_sugg = raw_sugg.replace("\\", "_").replace("/", "_").strip(" ._-")[:80]
    return {
        "category_id": str(data.get("category_id") or "other").strip() or "other",
        "subcategory_id": str(data.get("subcategory_id") or "misc").strip() or "misc",
        "caption": str(data.get("caption") or "").strip()[:600],
        "tags": _norm_grid_tags(data.get("tags")),
        "suggested_filename": raw_sugg,
        "confidence": _norm_grid_conf(data.get("confidence", 0.0)),
        "sensitive": bool(data.get("sensitive", False)),
        "sensitive_reason": str(data.get("sensitive_reason") or "").strip()[:200],
    }
