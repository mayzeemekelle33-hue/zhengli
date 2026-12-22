"""Deterministic classification rules engine (Rulebook v2 + legacy flat rules + L0 asset router)."""

from __future__ import annotations

import fnmatch
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from zhengli.extractors.pipeline import ExtractedContent
from zhengli.scanner.walker import ScannedUnit, classify_media_kind
from zhengli.taxonomy import Language, TaxonomyConfig, render_destination_path, resolve_preset_target
from zhengli.utils import normalize_ext, parse_iso_datetime

VALID_GROUP_OPS: frozenset[str] = frozenset({"all", "any", "none", "and", "or", "not"})
VALID_OPERATORS: frozenset[str] = frozenset(
    {
        "eq",
        "ne",
        "in",
        "not_in",
        "contains",
        "not_contains",
        "startswith",
        "endswith",
        "regex",
        "any_words",
        "all_words",
        "glob",
        "gt",
        "gte",
        "lt",
        "lte",
        "exists",
        "not_exists",
    }
)
VALID_CONFLICT_POLICIES: frozenset[str] = frozenset(
    {"rename_new", "skip", "keep_newer", "keep_larger"}
)
VALID_ACTION_MODES: frozenset[str] = frozenset(
    {"move", "copy", "skip", "quarantine", "trash"}
)

_FIELD_ALIASES: dict[str, str] = {
    "original_name": "name",
    "filename": "name",
    "source_path": "path",
    "parent_dir": "parent",
    "size": "size_bytes",
    "doc_text": "doc_snippet",
    "content": "doc_snippet",
    "text": "keyword",
    "any_text": "keyword",
    "duration": "duration_sec",
    "aspect": "aspect_ratio",
    "exif.make": "exif_make",
    "exif.model": "exif_model",
    "exif.camera": "exif_model",
    "camera": "exif_model",
    "exif.has_gps": "has_gps",
    "archive_members": "archive_member_exts",
    "top_extensions": "archive_member_exts",
}

PRE_EXTRACT_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "stem",
        "ext",
        "path",
        "parent",
        "size_bytes",
        "size_mb",
        "age_days",
        "media_kind",
        "is_project_dir",
        "has_sidecars",
        "mtime_year",
    }
)

EXTRACTION_DEPENDENT_FIELDS: frozenset[str] = frozenset(
    {
        "ocr_text",
        "doc_snippet",
        "keyword",
        "width",
        "height",
        "orientation",
        "resolution_tier",
        "aspect_ratio",
        "has_alpha",
        "alpha_ratio",
        "dominant_color",
        "duration_sec",
        "exif_make",
        "exif_model",
        "has_gps",
        "has_exif",
        "archive_member_exts",
        "pages",
        "is_raw",
        "animated",
        "is_scanned_pdf",
        "encrypted",
        "captured_year",
        "layers",
        "sheets",
        "slides",
        "bitrate",
        "fps",
    }
)

KNOWN_FIELDS: frozenset[str] = PRE_EXTRACT_FIELDS | EXTRACTION_DEPENDENT_FIELDS


@dataclass
class RuleEvaluation:
    matched_rules: list[dict[str, Any]]
    category_id: str | None
    subcategory_id: str | None
    tags: list[str]
    sensitive: bool
    rename_enabled: bool | None
    dest_template: str | None
    rename_template: str | None
    action_mode: str | None
    conflict_policy: str
    captures: dict[str, str]
    reasoning: str
    requires_extraction: bool
    clause_trace: list[dict[str, Any]] = field(default_factory=list)


def _normalize_field(field_name: str) -> str:
    raw = (field_name or "").strip().lower()
    return _FIELD_ALIASES.get(raw, raw)


def _parse_exts(pattern: str) -> set[str]:
    parts = [p.strip() for p in re.split(r"[,;\s]+", pattern or "") if p.strip()]
    return {normalize_ext(p) for p in parts}


def _parse_json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, TypeError):
            pass
    return {}


def _get_rule_spec(rule: dict[str, Any]) -> dict[str, Any]:
    spec = _parse_json_dict(rule.get("spec"))
    if not spec and rule.get("spec_json"):
        spec = _parse_json_dict(rule.get("spec_json"))
    if not spec and isinstance(rule.get("when"), dict):
        spec = {"when": rule["when"]}
    return spec


def _get_rule_actions(rule: dict[str, Any]) -> dict[str, Any]:
    actions = _parse_json_dict(rule.get("actions"))
    if not actions and rule.get("actions_json"):
        actions = _parse_json_dict(rule.get("actions_json"))
    return actions


def _iter_when_fields(node: Any) -> list[str]:
    if not isinstance(node, dict):
        return []
    op = str(node.get("op") or "").strip().lower()
    if op in VALID_GROUP_OPS or "conditions" in node:
        fields: list[str] = []
        for child in node.get("conditions") or []:
            fields.extend(_iter_when_fields(child))
        return fields
    f = node.get("field")
    return [_normalize_field(str(f))] if f else []


def rule_needs_extraction(rule: dict[str, Any]) -> bool:
    """Return True ONLY if rule depends on extracted content, OCR, media facets, EXIF, or archive members."""
    if (rule.get("keyword") or "").strip():
        return True
    spec = _get_rule_spec(rule)
    when = spec.get("when")
    if isinstance(when, dict):
        for field_name in _iter_when_fields(when):
            if field_name in EXTRACTION_DEPENDENT_FIELDS:
                return True
    return False


def _legacy_clauses(rule: dict[str, Any]) -> list[dict[str, Any]]:
    clauses: list[dict[str, Any]] = []
    ext_pat = (rule.get("ext_pattern") or "").strip()
    if ext_pat:
        clauses.append({"field": "ext", "op": "in", "value": sorted(_parse_exts(ext_pat))})
    name_regex = (rule.get("name_regex") or "").strip()
    if name_regex:
        clauses.append({"field": "name", "op": "regex", "value": name_regex})
    source_glob = (rule.get("source_glob") or "").strip()
    if source_glob:
        clauses.append({"field": "path", "op": "glob", "value": source_glob})
    keyword = (rule.get("keyword") or "").strip()
    if keyword:
        clauses.append({"field": "keyword", "op": "contains", "value": keyword})
    min_sz = rule.get("min_size_bytes")
    if min_sz is not None:
        clauses.append({"field": "size_bytes", "op": "gte", "value": int(min_sz)})
    max_sz = rule.get("max_size_bytes")
    if max_sz is not None:
        clauses.append({"field": "size_bytes", "op": "lte", "value": int(max_sz)})
    return clauses


def _build_field_context(
    unit: ScannedUnit,
    *,
    extracted: ExtractedContent | None = None,
    doc_snippet: str = "",
    ocr_text: str = "",
    now_ts: float | None = None,
) -> dict[str, Any]:
    now = now_ts if now_ts is not None else time.time()
    meta = dict(extracted.metadata) if (extracted and isinstance(extracted.metadata, dict)) else {}
    eff_doc = doc_snippet or (extracted.doc_snippet if extracted else "") or ""
    eff_ocr = (
        ocr_text
        or (getattr(extracted, "ocr_text", "") if extracted else "")
        or str(meta.get("ocr_text") or "")
    )
    mtime_sec = (unit.mtime_ns / 1e9) if unit.mtime_ns else 0.0
    age_days = max(0.0, (now - mtime_sec) / 86400.0) if mtime_sec > 0 else 0.0
    mtime_year: int | None = None
    if mtime_sec > 0:
        try:
            mtime_year = datetime.fromtimestamp(mtime_sec).year
        except (OSError, OverflowError, ValueError):
            mtime_year = None

    raw_top_exts = meta.get("top_extensions")
    archive_exts: list[str] = []
    if isinstance(raw_top_exts, dict):
        archive_exts = [normalize_ext(str(k)) for k in raw_top_exts.keys() if str(k).strip()]
    elif isinstance(raw_top_exts, (list, tuple, set)):
        archive_exts = [normalize_ext(str(k)) for k in raw_top_exts if str(k).strip()]

    captured_year: int | None = None
    if extracted and extracted.captured_at:
        dt = parse_iso_datetime(extracted.captured_at)
        if dt is not None:
            captured_year = dt.year

    exif_make = meta.get("make") or meta.get("exif_make")
    exif_model = meta.get("model") or meta.get("exif_model")
    has_gps: bool | None = None
    if extracted is not None:
        has_gps = bool(meta.get("has_gps", False))
    elif "has_gps" in meta:
        has_gps = bool(meta.get("has_gps"))

    has_exif: bool | None = None
    if extracted is not None:
        has_exif = bool(exif_make or exif_model or meta.get("datetimeoriginal") or meta.get("has_gps"))

    is_raw: bool = bool(meta.get("is_raw", False)) or unit.media_kind == "raw"

    return {
        "name": unit.original_name,
        "stem": Path(unit.original_name).stem,
        "ext": normalize_ext(unit.ext),
        "path": str(unit.path).replace("\\", "/"),
        "parent": unit.path.parent.name,
        "size_bytes": int(unit.size_bytes),
        "size_mb": round(unit.size_bytes / (1024 * 1024), 4),
        "age_days": round(age_days, 4),
        "media_kind": unit.media_kind,
        "is_project_dir": bool(unit.is_project_dir),
        "has_sidecars": bool(unit.sidecars),
        "mtime_year": mtime_year,
        "doc_snippet": eff_doc,
        "ocr_text": eff_ocr,
        "keyword": f"{unit.original_name}\n{eff_doc}\n{eff_ocr}".strip(),
        "width": extracted.width if extracted else None,
        "height": extracted.height if extracted else None,
        "orientation": meta.get("orientation"),
        "resolution_tier": meta.get("resolution_tier"),
        "aspect_ratio": meta.get("aspect_ratio"),
        "has_alpha": meta.get("has_alpha") if "has_alpha" in meta else None,
        "alpha_ratio": meta.get("alpha_ratio"),
        "dominant_color": meta.get("dominant_color"),
        "duration_sec": extracted.duration_sec if extracted else None,
        "exif_make": exif_make,
        "exif_model": exif_model,
        "has_gps": has_gps,
        "has_exif": has_exif,
        "archive_member_exts": archive_exts,
        "pages": meta.get("pages"),
        "is_raw": is_raw,
        "animated": bool(meta.get("animated", False)) if extracted is not None else None,
        "is_scanned_pdf": bool(meta.get("is_scanned_pdf", False)) if extracted is not None else None,
        "encrypted": bool(meta.get("encrypted", False)) if extracted is not None else None,
        "captured_year": captured_year,
        "layers": meta.get("layers"),
        "sheets": meta.get("sheets"),
        "slides": meta.get("slides"),
        "bitrate": meta.get("bitrate") or meta.get("bit_rate"),
        "fps": meta.get("fps"),
    }


def _coerce_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and val in (0, 1):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    return None


def _as_list(val: Any) -> list[Any]:
    if val is None:
        return []
    if isinstance(val, (list, tuple, set)):
        return list(val)
    if isinstance(val, str):
        return [p.strip() for p in re.split(r"[,;\n]+", val) if p.strip()]
    return [val]


def _as_words(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, (list, tuple, set)):
        return [str(v).strip() for v in val if str(v).strip()]
    if isinstance(val, str):
        return [p.strip() for p in re.split(r"[,;\n]+", val) if p.strip()]
    return [str(val)]


def _value_exists(actual: Any) -> bool:
    if actual is None:
        return False
    if isinstance(actual, bool):
        return actual
    if isinstance(actual, str):
        return bool(actual.strip())
    if isinstance(actual, (list, tuple, set, dict)):
        return len(actual) > 0
    return True


def _eval_leaf(
    clause: dict[str, Any],
    ctx: dict[str, Any],
    rule_name: str,
    trace: list[dict[str, Any]] | None,
) -> tuple[bool, dict[str, str]]:
    field_name = _normalize_field(str(clause.get("field") or ""))
    op = str(clause.get("op") or "eq").strip().lower()
    expected = clause.get("value")
    actual = ctx.get(field_name)
    captures: dict[str, str] = {}
    passed = False

    if op == "exists":
        passed = _value_exists(actual)
    elif op == "not_exists":
        passed = not _value_exists(actual)
    elif op in ("eq", "ne"):
        if actual is None:
            eq_res = expected is None
        elif field_name == "ext":
            eq_res = normalize_ext(str(actual)) == normalize_ext(str(expected or ""))
        elif isinstance(actual, bool) or isinstance(expected, bool):
            b_a = _coerce_bool(actual)
            b_e = _coerce_bool(expected)
            eq_res = (b_a is not None and b_e is not None and b_a == b_e)
        else:
            try:
                if isinstance(actual, (int, float)) and not isinstance(actual, bool):
                    eq_res = float(actual) == float(expected)
                else:
                    eq_res = str(actual).strip().lower() == str(expected or "").strip().lower()
            except (TypeError, ValueError):
                eq_res = str(actual).strip().lower() == str(expected or "").strip().lower()
        passed = eq_res if op == "eq" else (not eq_res)
    elif op in ("in", "not_in"):
        items = _as_list(expected)
        if field_name in ("ext", "archive_member_exts"):
            norm_expected = {normalize_ext(str(x)) for x in items if str(x).strip()}
            if isinstance(actual, (list, tuple, set)):
                norm_actual = {normalize_ext(str(x)) for x in actual if str(x).strip()}
                hit = bool(norm_actual & norm_expected)
            elif actual is None:
                hit = False
            else:
                hit = normalize_ext(str(actual)) in norm_expected
        else:
            norm_expected = {str(x).strip().lower() for x in items if str(x).strip()}
            if isinstance(actual, (list, tuple, set)):
                norm_actual = {str(x).strip().lower() for x in actual if str(x).strip()}
                hit = bool(norm_actual & norm_expected)
            elif actual is None:
                hit = False
            else:
                hit = str(actual).strip().lower() in norm_expected
        passed = hit if op == "in" else (not hit)
    elif op in ("contains", "not_contains"):
        if actual is None:
            hit = False
        elif isinstance(actual, (list, tuple, set)):
            if field_name == "archive_member_exts":
                target = normalize_ext(str(expected or ""))
                hit = target in {normalize_ext(str(x)) for x in actual}
            else:
                target = str(expected or "").strip().lower()
                hit = any(target in str(x).lower() for x in actual)
        else:
            needle = str(expected or "").lower()
            hit = bool(needle) and needle in str(actual).lower()
        passed = hit if op == "contains" else (not hit)
    elif op == "startswith":
        if actual is not None:
            s_act = str(actual).lower()
            prefixes = [str(p).lower() for p in _as_list(expected) if str(p)]
            passed = any(s_act.startswith(p) for p in prefixes)
    elif op == "endswith":
        if actual is not None:
            s_act = str(actual).lower()
            suffixes = [str(p).lower() for p in _as_list(expected) if str(p)]
            passed = any(s_act.endswith(p) for p in suffixes)
    elif op == "regex":
        if actual is not None and expected:
            try:
                m = re.search(str(expected), str(actual), re.IGNORECASE)
                if m is not None:
                    passed = True
                    for gk, gv in m.groupdict().items():
                        if gv is not None:
                            captures[gk] = gv
            except re.error:
                passed = False
    elif op == "any_words":
        if actual is not None:
            haystack = str(actual).lower()
            words = _as_words(expected)
            passed = any(w.lower() in haystack for w in words)
    elif op == "all_words":
        if actual is not None:
            haystack = str(actual).lower()
            words = _as_words(expected)
            passed = bool(words) and all(w.lower() in haystack for w in words)
    elif op == "glob":
        if actual is not None and expected:
            act_norm = str(actual).replace("\\", "/").lower()
            pats = [str(p).replace("\\", "/").lower() for p in _as_list(expected) if str(p).strip()]
            passed = any(fnmatch.fnmatch(act_norm, pat) for pat in pats)
    elif op in ("gt", "gte", "lt", "lte"):
        if actual is not None and not isinstance(actual, bool) and expected is not None:
            try:
                a_num = float(actual)
                e_num = float(expected)
                if op == "gt":
                    passed = a_num > e_num
                elif op == "gte":
                    passed = a_num >= e_num
                elif op == "lt":
                    passed = a_num < e_num
                else:
                    passed = a_num <= e_num
            except (TypeError, ValueError):
                passed = False

    if trace is not None:
        preview_actual = actual
        if isinstance(preview_actual, str) and len(preview_actual) > 120:
            preview_actual = preview_actual[:117] + "..."
        trace.append(
            {
                "rule": rule_name,
                "field": field_name,
                "op": op,
                "expected": expected,
                "actual": preview_actual,
                "passed": passed,
            }
        )
    return passed, captures


def _eval_node(
    node: dict[str, Any],
    ctx: dict[str, Any],
    rule_name: str,
    trace: list[dict[str, Any]] | None,
) -> tuple[bool, dict[str, str]]:
    if not isinstance(node, dict):
        return False, {}
    op = str(node.get("op") or "").strip().lower()
    if op in VALID_GROUP_OPS or "conditions" in node:
        children = node.get("conditions") or []
        if not isinstance(children, list) or not children:
            return False, {}
        norm_op = {"and": "all", "or": "any", "not": "none"}.get(op, op or "all")
        if norm_op == "all":
            merged: dict[str, str] = {}
            all_ok = True
            for child in children:
                ok, caps = _eval_node(child, ctx, rule_name, trace)
                if ok:
                    merged.update(caps)
                else:
                    all_ok = False
                    if trace is None:
                        return False, {}
            return all_ok, (merged if all_ok else {})
        if norm_op == "any":
            merged = {}
            any_ok = False
            for child in children:
                ok, caps = _eval_node(child, ctx, rule_name, trace)
                if ok:
                    any_ok = True
                    merged.update(caps)
                    if trace is None:
                        return True, merged
            return any_ok, (merged if any_ok else {})
        if norm_op == "none":
            any_ok = False
            for child in children:
                ok, _ = _eval_node(child, ctx, rule_name, trace)
                if ok:
                    any_ok = True
                    if trace is None:
                        return False, {}
            return (not any_ok), {}
        return False, {}

    return _eval_leaf(node, ctx, rule_name, trace)


def _evaluate_single_rule(
    rule: dict[str, Any],
    ctx: dict[str, Any],
    trace: list[dict[str, Any]] | None = None,
) -> tuple[bool, dict[str, str]]:
    if not rule.get("enabled", True):
        return False, {}
    rule_name = str(rule.get("name") or rule.get("id") or "Rule")
    clauses = _legacy_clauses(rule)
    spec = _get_rule_spec(rule)
    when = spec.get("when")
    root_children: list[dict[str, Any]] = list(clauses)
    if isinstance(when, dict) and when:
        root_children.append(when)
    if not root_children:
        return False, {}
    if len(root_children) == 1:
        return _eval_node(root_children[0], ctx, rule_name, trace)
    return _eval_node({"op": "all", "conditions": root_children}, ctx, rule_name, trace)


def match_rule(
    rule: dict[str, Any],
    unit: ScannedUnit,
    doc_snippet: str = "",
) -> bool:
    """Return True if all populated conditions in rule match the given unit."""
    ctx = _build_field_context(unit, doc_snippet=doc_snippet)
    matched, _ = _evaluate_single_rule(rule, ctx)
    return matched


def find_matching_rule(
    rules: list[dict[str, Any]],
    unit: ScannedUnit,
    doc_snippet: str = "",
) -> dict[str, Any] | None:
    """Return the highest-priority enabled rule matching unit, or None."""
    for rule in rules:
        if match_rule(rule, unit, doc_snippet=doc_snippet):
            return rule
    return None


def evaluate_rules(
    rules: list[dict[str, Any]],
    unit: ScannedUnit,
    *,
    extracted: ExtractedContent | None = None,
    doc_snippet: str = "",
    ocr_text: str = "",
    pre_extract_only: bool = False,
    now_ts: float | None = None,
    collect_trace: bool = False,
) -> RuleEvaluation | None:
    """Evaluate ordered Rulebook v2 rules with nested groups, fallthrough accumulation, and regex captures.

    When `pre_extract_only=True`, stops cleanly before the first enabled extraction-dependent rule
    so higher-priority content/OCR/media rules can never be shadowed by lower-priority fast rules.
    """
    if not rules:
        return None

    ordered = [
        r
        for _, r in sorted(
            enumerate(rules),
            key=lambda pair: (int(pair[1].get("priority", 100)), pair[0]),
        )
    ]

    ctx = _build_field_context(
        unit,
        extracted=extracted,
        doc_snippet=doc_snippet,
        ocr_text=ocr_text,
        now_ts=now_ts,
    )

    matched_rules: list[dict[str, Any]] = []
    category_id: str | None = None
    subcategory_id: str | None = None
    tags: list[str] = []
    seen_tags: set[str] = set()
    sensitive = False
    rename_enabled: bool | None = None
    dest_template: str | None = None
    rename_template: str | None = None
    action_mode: str | None = None
    conflict_policy = "rename_new"
    conflict_policy_set = False
    captures: dict[str, str] = {}
    requires_extraction = False
    all_traces: list[dict[str, Any]] = []

    for rule in ordered:
        if not rule.get("enabled", True):
            continue
        needs_ext = rule_needs_extraction(rule)
        if pre_extract_only and needs_ext:
            # Cannot safely finalize evaluation before extraction because this higher-priority
            # rule depends on extracted content/metadata; defer to Stage 1.
            return None

        rule_trace: list[dict[str, Any]] | None = [] if collect_trace else None
        matched, rule_caps = _evaluate_single_rule(rule, ctx, trace=rule_trace)
        if not matched:
            continue

        matched_rules.append(rule)
        if rule_trace:
            all_traces.extend(rule_trace)
        requires_extraction = requires_extraction or needs_ext
        if rule_caps:
            captures.update(rule_caps)

        actions = _get_rule_actions(rule)
        r_cat = (rule.get("category_id") or actions.get("category_id") or "").strip()
        r_sub = (rule.get("subcategory_id") or actions.get("subcategory_id") or "").strip()
        if r_cat and not category_id:
            category_id = r_cat
            subcategory_id = r_sub or subcategory_id
        elif r_sub and not subcategory_id:
            subcategory_id = r_sub

        if rule.get("sensitive") or actions.get("sensitive"):
            sensitive = True

        r_rename = rule.get("rename_enabled")
        if r_rename is None and "rename_enabled" in actions:
            r_rename = actions.get("rename_enabled")
        if r_rename is not None and rename_enabled is None:
            rename_enabled = bool(r_rename)

        raw_tags = actions.get("add_tags") or actions.get("tags") or []
        if isinstance(raw_tags, str):
            raw_tags = _as_list(raw_tags)
        for t in raw_tags:
            ts = str(t).strip()
            if ts and ts.lower() not in seen_tags:
                seen_tags.add(ts.lower())
                tags.append(ts)

        r_dest = (actions.get("dest_template") or "").strip()
        if r_dest and not dest_template:
            dest_template = r_dest

        r_rnt = (actions.get("rename_template") or "").strip()
        if r_rnt and not rename_template:
            rename_template = r_rnt

        r_act = str(actions.get("action_mode") or "").strip().lower()
        if r_act in VALID_ACTION_MODES and not action_mode:
            action_mode = r_act

        r_cp = str(rule.get("conflict_policy") or actions.get("conflict_policy") or "").strip().lower()
        if r_cp in VALID_CONFLICT_POLICIES and not conflict_policy_set:
            conflict_policy = r_cp
            if r_cp != "rename_new":
                conflict_policy_set = True

        stop_on_match = bool(rule.get("stop_on_match", True))
        if actions.get("continue_matching"):
            stop_on_match = False
        if stop_on_match:
            break

    if not matched_rules:
        return None

    rule_names = [str(r.get("name") or r.get("id") or "Rule") for r in matched_rules]
    reasoning = f"Matched rule(s): {' -> '.join(rule_names)}"
    return RuleEvaluation(
        matched_rules=matched_rules,
        category_id=category_id,
        subcategory_id=subcategory_id,
        tags=tags,
        sensitive=sensitive,
        rename_enabled=rename_enabled,
        dest_template=dest_template,
        rename_template=rename_template,
        action_mode=action_mode,
        conflict_policy=conflict_policy,
        captures=captures,
        reasoning=reasoning,
        requires_extraction=requires_extraction,
        clause_trace=all_traces,
    )


def _item_dict_to_unit_and_extracted(
    item: dict[str, Any],
) -> tuple[ScannedUnit, ExtractedContent, str, str]:
    src_str = str(item.get("source_path") or item.get("current_path") or item.get("original_name") or "file")
    src_path = Path(src_str)
    orig_name = str(item.get("original_name") or src_path.name or "file")
    ext = normalize_ext(str(item.get("ext") or Path(orig_name).suffix))
    media_kind = str(item.get("media_kind") or classify_media_kind(ext))
    size_bytes = int(item.get("size_bytes") or 0)
    mtime_ns = int(item.get("mtime_ns") or 0)
    sidecars = item.get("sidecars") if isinstance(item.get("sidecars"), list) else []

    unit = ScannedUnit(
        path=src_path,
        original_name=orig_name,
        ext=ext,
        media_kind=media_kind,  # type: ignore[arg-type]
        size_bytes=size_bytes,
        mtime_ns=mtime_ns,
        is_project_dir=bool(item.get("is_project_dir", False)),
        project_marker=str(item.get("project_marker") or ""),
        sidecars=[str(s) for s in sidecars],
    )

    meta = _parse_json_dict(item.get("metadata"))
    if not meta and item.get("metadata_json"):
        meta = _parse_json_dict(item.get("metadata_json"))
    doc_snip = str(item.get("doc_snippet") or "")
    ocr = str(item.get("ocr_text") or "")

    extracted = ExtractedContent(
        width=item.get("width"),
        height=item.get("height"),
        duration_sec=item.get("duration_sec"),
        captured_at=item.get("captured_at"),
        doc_snippet=doc_snip,
        metadata=meta,
    )
    return unit, extracted, doc_snip, ocr


def simulate_rule(
    rule_or_rules: dict[str, Any] | list[dict[str, Any]],
    item_dicts: list[dict[str, Any]],
    taxonomy: TaxonomyConfig,
    *,
    dest_root: str | Path,
    output_lang: Language = "zh-CN",
) -> dict[str, Any]:
    """Hazel-style read-only dry-run evaluating one or many rules against indexed file items."""
    rules_list = [rule_or_rules] if isinstance(rule_or_rules, dict) else list(rule_or_rules or [])
    dest_base = Path(dest_root) if dest_root else Path(".")
    matches: list[dict[str, Any]] = []

    for item in item_dicts:
        unit, extracted, doc_snip, ocr = _item_dict_to_unit_and_extracted(item)
        ev = evaluate_rules(
            rules_list,
            unit,
            extracted=extracted,
            doc_snippet=doc_snip,
            ocr_text=ocr,
            pre_extract_only=False,
            collect_trace=True,
        )
        if ev is None:
            continue

        cat_id = ev.category_id or item.get("category_id")
        sub_id = ev.subcategory_id or item.get("subcategory_id")
        existing_tags = item.get("tags") if isinstance(item.get("tags"), list) else []
        merged_tags = list(dict.fromkeys([*ev.tags, *(str(t) for t in existing_tags if str(t).strip())]))

        rendered_dst = render_destination_path(
            dest_base,
            taxonomy,
            cat_id,
            sub_id,
            unit.original_name,
            unit.ext,
            lang=output_lang,
            captured_at=extracted.captured_at,
            mtime_ns=unit.mtime_ns or None,
            suggested_filename=item.get("suggested_filename") or None,
            force_rename=ev.rename_enabled if ev.rename_enabled is not None else item.get("rename_enabled"),
            metadata=extracted.metadata,
            is_project_dir=unit.is_project_dir,
            captures=ev.captures,
            tags=merged_tags,
            source_path=str(unit.path),
            size_bytes=unit.size_bytes,
            duration_sec=extracted.duration_sec,
            media_kind=unit.media_kind,
            template_override=ev.dest_template,
            rename_template_override=ev.rename_template,
        )

        winning_rule = str(ev.matched_rules[0].get("name") or ev.matched_rules[0].get("id") or "Rule")
        matches.append(
            {
                "item_id": str(item.get("id") or ""),
                "original_name": unit.original_name,
                "source_path": str(unit.path),
                "destination_path": str(rendered_dst),
                "winning_rule": winning_rule,
                "matched_rules": [str(r.get("name") or r.get("id") or "Rule") for r in ev.matched_rules],
                "category_id": cat_id,
                "subcategory_id": sub_id,
                "tags": ev.tags,
                "captures": ev.captures,
                "action_mode": ev.action_mode,
                "conflict_policy": ev.conflict_policy,
                "clause_trace": ev.clause_trace,
            }
        )

    return {
        "total_tested": len(item_dicts),
        "matched_count": len(matches),
        "matches": matches,
    }


_BUILTIN_EXT_ROUTES: list[tuple[set[str], list[tuple[str, str]], float, str, list[str]]] = [
    (
        {".ttf", ".otf", ".woff", ".woff2", ".ttc", ".fon"},
        [("design_resources", "fonts"), ("design", "fonts"), ("resources", "fonts"), ("jd_40_creative", "fonts")],
        0.98,
        "Font asset",
        ["字体", "font"],
    ),
    (
        {".cube", ".3dl", ".look"},
        [("design_resources", "luts"), ("design", "luts"), ("resources", "luts"), ("jd_40_creative", "luts")],
        0.98,
        "Color grading LUT",
        ["调色", "LUT"],
    ),
    (
        {".abr", ".asl", ".atn", ".pat", ".grd", ".lrtemplate", ".ffx", ".prfpset", ".mogrt"},
        [("design_resources", "brushes_presets"), ("design", "source_files"), ("resources", "brushes_presets"), ("jd_40_creative", "brushes_presets")],
        0.96,
        "Creative brush/preset",
        ["预设", "笔刷"],
    ),
    (
        {".blend", ".fbx", ".obj", ".glb", ".gltf", ".c4d", ".max", ".ma", ".mb", ".stl", ".usdz"},
        [("design_resources", "models_3d"), ("design", "models_3d"), ("resources", "models_3d"), ("jd_40_creative", "models_3d")],
        0.97,
        "3D model asset",
        ["3D模型", "3d"],
    ),
    (
        {".exe", ".msi", ".msix", ".dmg", ".pkg", ".apk", ".deb", ".rpm"},
        [("code_packages", "installers"), ("archives_installers", "installers"), ("archive", "installers"), ("jd_50_knowledge", "installers")],
        0.98,
        "Software installer",
        ["安装包", "installer"],
    ),
    (
        {".iso", ".img", ".vhd", ".vhdx"},
        [("code_packages", "disk_images"), ("archives_installers", "disk_images"), ("archive", "disk_images"), ("jd_50_knowledge", "disk_images")],
        0.98,
        "Disk image",
        ["镜像", "disk_image"],
    ),
    (
        {".ipynb"},
        [("code_data", "notebooks"), ("jd_20_work", "notebooks"), ("code_packages", "scripts"), ("resources", "scripts")],
        0.95,
        "Jupyter notebook",
        ["notebook", "脚本"],
    ),
    (
        {".cbr"},
        [("ebooks", "comics"), ("code_packages", "ebooks"), ("resources", "ebooks"), ("jd_50_knowledge", "ebooks")],
        0.95,
        "Comic archive",
        ["漫画", "comic"],
    ),
]


def match_builtin_asset_rule(
    unit: ScannedUnit,
    extracted: ExtractedContent,
    taxonomy: TaxonomyConfig,
) -> dict[str, Any] | None:
    """L0 deterministic router (0 ms, zero tokens) for unambiguous binary/static resource files.

    Leaves genuine visual assets (photos, PNGs, videos, PSD/SVG/AI), documents, and archives to the VLM/LLM.
    """
    if unit.is_project_dir:
        return None
    ext = normalize_ext(unit.ext)
    for exts, candidates, conf, label, tags in _BUILTIN_EXT_ROUTES:
        if ext in exts:
            target = resolve_preset_target(taxonomy, candidates)
            if target is not None:
                return {
                    "name": f"L0: {label}",
                    "category_id": target[0],
                    "subcategory_id": target[1],
                    "confidence": conf,
                    "tags": [*tags, ext.lstrip(".")],
                    "reasoning": f"Auto asset router (L0): unambiguous extension {ext}",
                }

    # Ultra-short audio clips (<= 6.0 s) are reliably SFX/UI audio assets.
    if (
        unit.media_kind == "audio"
        and extracted.duration_sec is not None
        and 0 < extracted.duration_sec <= 6.0
    ):
        target = resolve_preset_target(
            taxonomy,
            [("audio_assets", "sfx"), ("audio", "sfx"), ("resources", "sfx"), ("jd_30_media", "sfx")],
        )
        if target is not None:
            return {
                "name": "L0: Short SFX audio",
                "category_id": target[0],
                "subcategory_id": target[1],
                "confidence": 0.94,
                "tags": ["音效", "SFX", ext.lstrip(".")] if ext else ["音效", "SFX"],
                "reasoning": f"Auto asset router (L0): short audio clip ({extracted.duration_sec}s <= 6s)",
            }

    return None


def preset_static_rules(taxonomy: TaxonomyConfig | None = None) -> list[dict[str, Any]]:
    """Optional fast deterministic rules users can seed with one click to skip LLM on static assets."""

    def _pick(candidates: list[tuple[str, str]], default_pair: tuple[str, str]) -> tuple[str, str]:
        if taxonomy is None:
            return default_pair
        return resolve_preset_target(taxonomy, candidates) or default_pair

    fonts = _pick(
        [("design_resources", "fonts"), ("design", "fonts"), ("resources", "fonts"), ("jd_40_creative", "fonts")],
        ("design", "fonts"),
    )
    luts = _pick(
        [("design_resources", "luts"), ("design", "luts"), ("resources", "luts"), ("jd_40_creative", "luts")],
        ("design", "luts"),
    )
    models3d = _pick(
        [("design_resources", "models_3d"), ("design", "models_3d"), ("resources", "models_3d"), ("jd_40_creative", "models_3d")],
        ("design", "models_3d"),
    )
    installers = _pick(
        [("code_packages", "installers"), ("archives_installers", "installers"), ("archive", "installers"), ("jd_50_knowledge", "installers")],
        ("archives_installers", "installers"),
    )
    disks = _pick(
        [("code_packages", "disk_images"), ("archives_installers", "disk_images"), ("archive", "disk_images"), ("jd_50_knowledge", "disk_images")],
        ("archives_installers", "disk_images"),
    )
    return [
        {
            "name": "Fonts -> Fonts",
            "priority": 10,
            "ext_pattern": ".ttf, .otf, .woff, .woff2, .ttc",
            "category_id": fonts[0],
            "subcategory_id": fonts[1],
        },
        {
            "name": "Color LUTs -> LUTs",
            "priority": 11,
            "ext_pattern": ".cube, .3dl, .look",
            "category_id": luts[0],
            "subcategory_id": luts[1],
        },
        {
            "name": "3D Models -> 3D",
            "priority": 12,
            "ext_pattern": ".blend, .fbx, .obj, .glb, .gltf, .c4d",
            "category_id": models3d[0],
            "subcategory_id": models3d[1],
        },
        {
            "name": "Installers -> Installers",
            "priority": 13,
            "ext_pattern": ".exe, .msi, .msix, .dmg, .apk",
            "category_id": installers[0],
            "subcategory_id": installers[1],
        },
        {
            "name": "Disk Images -> Disk_Images",
            "priority": 14,
            "ext_pattern": ".iso, .img",
            "category_id": disks[0],
            "subcategory_id": disks[1],
        },
    ]
