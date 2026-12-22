"""Offline YAML/JSON Rulebook v2 import/export and curated starter rule packs."""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from zhengli.engine.rules import (
    VALID_ACTION_MODES,
    VALID_CONFLICT_POLICIES,
    VALID_GROUP_OPS,
    VALID_OPERATORS,
    _get_rule_actions,
    _get_rule_spec,
)
from zhengli.taxonomy import TaxonomyConfig, default_taxonomy, resolve_preset_target

RULEBOOK_SCHEMA_VERSION = 2


def _clean_rule_for_export(rule: dict[str, Any]) -> dict[str, Any]:
    spec = _get_rule_spec(rule)
    actions = _get_rule_actions(rule)
    out: dict[str, Any] = {
        "name": str(rule.get("name") or "").strip() or "Unnamed Rule",
        "priority": int(rule.get("priority", 100)),
        "enabled": bool(rule.get("enabled", True)),
        "stop_on_match": bool(rule.get("stop_on_match", True)),
        "conflict_policy": str(rule.get("conflict_policy") or "rename_new"),
        "category_id": str(rule.get("category_id") or ""),
        "subcategory_id": str(rule.get("subcategory_id") or ""),
        "sensitive": bool(rule.get("sensitive", False)),
    }
    if rule.get("rename_enabled") is not None:
        out["rename_enabled"] = bool(rule["rename_enabled"])
    for key in ("ext_pattern", "name_regex", "source_glob", "keyword"):
        val = (rule.get(key) or "").strip()
        if val:
            out[key] = val
    for key in ("min_size_bytes", "max_size_bytes"):
        if rule.get(key) is not None:
            out[key] = int(rule[key])
    if spec:
        out["spec"] = spec
    if actions:
        out["actions"] = actions
    return out


def export_rulebook(rules: list[dict[str, Any]], fmt: str = "yaml") -> str:
    """Serialize a list of rules into portable YAML or JSON Rulebook v2 format."""
    norm_fmt = (fmt or "yaml").strip().lower()
    if norm_fmt not in ("yaml", "yml", "json"):
        raise ValueError(f"Unsupported rulebook format: {fmt!r}. Expected 'yaml' or 'json'.")

    payload = {
        "version": RULEBOOK_SCHEMA_VERSION,
        "rules": [_clean_rule_for_export(r) for r in (rules or [])],
    }
    if norm_fmt == "json":
        return json.dumps(payload, ensure_ascii=False, indent=2)
    return yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, default_flow_style=False)


def _validate_when_node(node: Any, path: str) -> dict[str, Any]:
    if not isinstance(node, dict):
        raise ValueError(f"Invalid condition at {path}: expected mapping.")
    op = str(node.get("op") or "").strip().lower()
    if op in VALID_GROUP_OPS or "conditions" in node:
        if op not in VALID_GROUP_OPS:
            raise ValueError(f"Invalid group operator {op!r} at {path}. Allowed: {sorted(VALID_GROUP_OPS)}")
        conds = node.get("conditions")
        if not isinstance(conds, list) or not conds:
            raise ValueError(f"Condition group at {path} must contain a non-empty 'conditions' list.")
        norm_op = {"and": "all", "or": "any", "not": "none"}.get(op, op)
        return {
            "op": norm_op,
            "conditions": [_validate_when_node(c, f"{path}.conditions[{i}]") for i, c in enumerate(conds)],
        }

    field_name = str(node.get("field") or "").strip()
    if not field_name:
        raise ValueError(f"Leaf condition at {path} is missing 'field'.")
    if op not in VALID_OPERATORS:
        raise ValueError(f"Invalid operator {op!r} at {path}. Allowed: {sorted(VALID_OPERATORS)}")
    val = node.get("value")
    if op == "regex":
        if not isinstance(val, str) or not val:
            raise ValueError(f"Regex condition at {path} requires a non-empty string 'value'.")
        try:
            re.compile(val)
        except re.error as exc:
            raise ValueError(f"Invalid regex at {path}: {exc}") from exc
    cleaned: dict[str, Any] = {"field": field_name, "op": op}
    if "value" in node:
        cleaned["value"] = val
    return cleaned


def _validate_and_normalize_rule(raw: Any, idx: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"Rule #{idx + 1} must be an object/mapping.")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError(f"Rule #{idx + 1} is missing a non-empty 'name'.")

    try:
        priority = int(raw.get("priority", 100))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Rule {name!r} has invalid 'priority'.") from exc

    name_regex = str(raw.get("name_regex") or "").strip()
    if name_regex:
        try:
            re.compile(name_regex)
        except re.error as exc:
            raise ValueError(f"Rule {name!r} has invalid 'name_regex': {exc}") from exc

    min_sz = raw.get("min_size_bytes")
    max_sz = raw.get("max_size_bytes")
    if min_sz is not None:
        min_sz = int(min_sz)
        if min_sz < 0:
            raise ValueError(f"Rule {name!r} has negative 'min_size_bytes'.")
    if max_sz is not None:
        max_sz = int(max_sz)
        if max_sz < 0:
            raise ValueError(f"Rule {name!r} has negative 'max_size_bytes'.")

    spec = _get_rule_spec(raw)
    cleaned_spec: dict[str, Any] = {}
    if spec:
        if "when" in spec and spec["when"] is not None:
            cleaned_spec["when"] = _validate_when_node(spec["when"], f"rules[{idx}].spec.when")
        for k, v in spec.items():
            if k != "when":
                cleaned_spec[k] = v

    actions = _get_rule_actions(raw)
    cleaned_actions: dict[str, Any] = {}
    if actions:
        if "action_mode" in actions and actions["action_mode"]:
            am = str(actions["action_mode"]).strip().lower()
            if am not in VALID_ACTION_MODES:
                raise ValueError(
                    f"Rule {name!r} has invalid action_mode {am!r}. Allowed: {sorted(VALID_ACTION_MODES)}"
                )
            cleaned_actions["action_mode"] = am
        if "dest_template" in actions and actions["dest_template"]:
            cleaned_actions["dest_template"] = str(actions["dest_template"]).strip()
        if "rename_template" in actions and actions["rename_template"]:
            cleaned_actions["rename_template"] = str(actions["rename_template"]).strip()
        if "add_tags" in actions and actions["add_tags"] is not None:
            raw_tags = actions["add_tags"]
            if isinstance(raw_tags, str):
                raw_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
            elif not isinstance(raw_tags, list):
                raise ValueError(f"Rule {name!r} has invalid 'actions.add_tags' (expected list).")
            cleaned_actions["add_tags"] = [str(t).strip() for t in raw_tags if str(t).strip()]
        if "skip_ai" in actions:
            cleaned_actions["skip_ai"] = bool(actions["skip_ai"])
        if "continue_matching" in actions:
            cleaned_actions["continue_matching"] = bool(actions["continue_matching"])
        if "conflict_policy" in actions and actions["conflict_policy"]:
            acp = str(actions["conflict_policy"]).strip().lower()
            if acp not in VALID_CONFLICT_POLICIES:
                raise ValueError(f"Rule {name!r} has invalid actions.conflict_policy {acp!r}.")
            cleaned_actions["conflict_policy"] = acp

    conflict_policy = str(raw.get("conflict_policy") or cleaned_actions.get("conflict_policy") or "rename_new").strip().lower()
    if conflict_policy not in VALID_CONFLICT_POLICIES:
        raise ValueError(
            f"Rule {name!r} has invalid conflict_policy {conflict_policy!r}. Allowed: {sorted(VALID_CONFLICT_POLICIES)}"
        )

    rename_enabled = raw.get("rename_enabled")
    if rename_enabled is not None:
        rename_enabled = bool(rename_enabled)

    return {
        "name": name,
        "priority": priority,
        "enabled": bool(raw.get("enabled", True)),
        "ext_pattern": str(raw.get("ext_pattern") or "").strip(),
        "name_regex": name_regex,
        "source_glob": str(raw.get("source_glob") or "").strip(),
        "keyword": str(raw.get("keyword") or "").strip(),
        "min_size_bytes": min_sz,
        "max_size_bytes": max_sz,
        "category_id": str(raw.get("category_id") or "").strip(),
        "subcategory_id": str(raw.get("subcategory_id") or "").strip(),
        "sensitive": bool(raw.get("sensitive", False)),
        "rename_enabled": rename_enabled,
        "spec": cleaned_spec,
        "actions": cleaned_actions,
        "stop_on_match": bool(raw.get("stop_on_match", True)),
        "conflict_policy": conflict_policy,
    }


def import_rulebook(content: str, fmt: str = "auto") -> list[dict[str, Any]]:
    """Parse and validate a YAML or JSON Rulebook v2 document strictly offline."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Rulebook content cannot be empty.")

    norm_fmt = (fmt or "auto").strip().lower()
    if norm_fmt not in ("auto", "yaml", "yml", "json"):
        raise ValueError(f"Unsupported format {fmt!r}. Expected 'auto', 'yaml', or 'json'.")

    text = content.strip()
    parsed: Any
    if norm_fmt == "json" or (norm_fmt == "auto" and text[:1] in ("{", "[")):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            if norm_fmt == "json":
                raise ValueError(f"Invalid JSON rulebook: {exc}") from exc
            try:
                parsed = yaml.safe_load(text)
            except yaml.YAMLError as yexc:
                raise ValueError(f"Invalid YAML/JSON rulebook: {yexc}") from yexc
    else:
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML rulebook: {exc}") from exc

    if isinstance(parsed, dict):
        raw_rules = parsed.get("rules")
        if not isinstance(raw_rules, list):
            raise ValueError("Rulebook object must contain a 'rules' list.")
    elif isinstance(parsed, list):
        raw_rules = parsed
    else:
        raise ValueError("Rulebook root must be a YAML/JSON object with 'rules' or a list of rules.")

    return [_validate_and_normalize_rule(item, idx) for idx, item in enumerate(raw_rules)]


def list_rule_packs() -> list[dict[str, Any]]:
    """Return bilingual metadata for built-in starter rule packs."""
    return [
        {
            "id": "systematic_disk",
            "label_zh": "系统化整盘整理包",
            "label_en": "Systematic Disk Pack",
            "description_zh": "覆盖字体、LUT、3D 模型、安装包、镜像、截图、电子书与归档压缩包的零 Token 确定性路由。",
            "description_en": "Zero-token deterministic routes for fonts, LUTs, 3D models, installers, ISOs, screenshots, ebooks, and archives.",
            "rule_count": 7,
        },
        {
            "id": "creative_assets",
            "label_zh": "创意素材库 (DAM) 规则包",
            "label_en": "Creative Assets Pack",
            "description_zh": "自动识别透明免扣 PNG、4K 高清壁纸、竖屏视频、短音效 SFX、分层 PSD/矢量与相机 RAW 照片。",
            "description_en": "Routes transparent PNG cutouts, 4K+ wallpapers, vertical videos, short SFX, PSD/vector sources, and camera RAW files.",
            "rule_count": 6,
        },
        {
            "id": "documents_ocr",
            "label_zh": "文档与发票 OCR 规则包",
            "label_en": "Documents & OCR Pack",
            "description_zh": "结合文件名与本地 OCR/文档文本自动归档发票票据、合同协议、证件敏感文件与电子表格。",
            "description_en": "Matches invoices/fapiao, contracts/NDAs, sensitive IDs, bank/tax records, and spreadsheets via filename + local OCR.",
            "rule_count": 5,
        },
        {
            "id": "downloads_cleanup",
            "label_zh": "下载目录深度清理包",
            "label_en": "Downloads Cleanup Pack",
            "description_zh": "专为杂乱 Downloads 目录设计：清理安装包、大体积陈旧下载 (>90天)、压缩包与临时截图。",
            "description_en": "Tames messy Downloads folders: separates installers, large stale files (>90d), archive bundles, and screenshots.",
            "rule_count": 5,
        },
    ]


def get_rule_pack(pack_id: str, taxonomy: TaxonomyConfig | None = None) -> list[dict[str, Any]]:
    """Return a starter pack of Rulebook v2 rules mapped to the active taxonomy."""
    key = (pack_id or "").strip().lower()
    tax = taxonomy or default_taxonomy()

    def _pick(candidates: list[tuple[str, str]], fallback: tuple[str, str]) -> tuple[str, str]:
        hit = resolve_preset_target(tax, candidates)
        if hit is not None:
            return hit
        cat, sub = tax.resolve(fallback[0], fallback[1])
        return cat.id, sub.id

    if key == "systematic_disk":
        fonts = _pick([("resources", "fonts"), ("design_resources", "fonts"), ("jd_40_creative", "fonts"), ("design", "fonts")], ("design", "fonts"))
        luts = _pick([("resources", "luts"), ("design_resources", "luts"), ("jd_40_creative", "luts"), ("design", "luts")], ("design", "luts"))
        models3d = _pick([("resources", "models_3d"), ("design_resources", "models_3d"), ("jd_40_creative", "models_3d"), ("design", "models_3d")], ("design", "models_3d"))
        installers = _pick([("archive", "installers"), ("code_packages", "installers"), ("jd_50_knowledge", "installers"), ("archives_installers", "installers")], ("archives_installers", "installers"))
        disks = _pick([("archive", "disk_images"), ("code_packages", "disk_images"), ("jd_50_knowledge", "disk_images"), ("archives_installers", "disk_images")], ("archives_installers", "disk_images"))
        ebooks = _pick([("resources", "ebooks"), ("code_packages", "ebooks"), ("jd_50_knowledge", "ebooks"), ("ebooks", "books")], ("ebooks", "books"))
        shots = _pick([("areas", "screenshots"), ("images", "screenshots"), ("jd_30_media", "screenshots"), ("photos", "screenshots")], ("photos", "screenshots"))
        return [
            {
                "name": "Pack: Fonts -> Fonts",
                "priority": 10,
                "enabled": True,
                "category_id": fonts[0],
                "subcategory_id": fonts[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".ttf", ".otf", ".woff", ".woff2", ".ttc"]}},
                "actions": {"add_tags": ["字体", "font"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "skip",
            },
            {
                "name": "Pack: Color LUTs -> LUTs",
                "priority": 11,
                "enabled": True,
                "category_id": luts[0],
                "subcategory_id": luts[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".cube", ".3dl", ".look"]}},
                "actions": {"add_tags": ["LUT", "调色"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Pack: 3D Assets -> 3D Models",
                "priority": 12,
                "enabled": True,
                "category_id": models3d[0],
                "subcategory_id": models3d[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".blend", ".fbx", ".obj", ".glb", ".gltf", ".c4d", ".stl"]}},
                "actions": {"add_tags": ["3D模型"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Pack: Software Installers",
                "priority": 13,
                "enabled": True,
                "category_id": installers[0],
                "subcategory_id": installers[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".exe", ".msi", ".msix", ".dmg", ".apk"]}},
                "actions": {"add_tags": ["安装包", "installer"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "keep_newer",
            },
            {
                "name": "Pack: Disk Images (ISO/IMG)",
                "priority": 14,
                "enabled": True,
                "category_id": disks[0],
                "subcategory_id": disks[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".iso", ".img", ".vhd", ".vhdx"]}},
                "actions": {"add_tags": ["系统镜像"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "skip",
            },
            {
                "name": "Pack: Ebooks & Comics",
                "priority": 15,
                "enabled": True,
                "category_id": ebooks[0],
                "subcategory_id": ebooks[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".epub", ".mobi", ".azw3", ".cbz", ".cbr"]}},
                "actions": {"add_tags": ["电子书"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Pack: Desktop & Mobile Screenshots",
                "priority": 20,
                "enabled": True,
                "category_id": shots[0],
                "subcategory_id": shots[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "ext", "op": "in", "value": [".png", ".jpg", ".jpeg", ".webp"]},
                            {"field": "name", "op": "regex", "value": r"(screenshot|screen[\s_\-]?shot|屏幕截图|截屏|snipaste|wx_camera)"},
                        ],
                    }
                },
                "actions": {"add_tags": ["截图"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
        ]

    if key == "creative_assets":
        cutouts = _pick(
            [("images", "png_cutouts"), ("images", "cutouts_icons"), ("resources", "cutouts_icons"), ("jd_40_creative", "source_files"), ("photos", "textures_stock")],
            ("photos", "textures_stock"),
        )
        wallpapers = _pick([("images", "wallpapers"), ("resources", "wallpapers"), ("jd_30_media", "wallpapers"), ("photos", "wallpapers")], ("photos", "wallpapers"))
        vert_vid = _pick([("video_assets", "vertical_clips"), ("resources", "b_roll_footage"), ("jd_30_media", "b_roll_footage"), ("videos", "short_videos")], ("videos", "short_videos"))
        sfx = _pick([("audio_assets", "sfx"), ("resources", "sfx"), ("jd_30_media", "sfx"), ("audio", "sfx")], ("audio", "sfx"))
        psd = _pick([("design_resources", "psd_layered"), ("projects", "working_sources"), ("jd_40_creative", "source_files"), ("design", "source_files")], ("design", "source_files"))
        raw_photo = _pick([("areas", "personal_photos"), ("images", "scene_refs"), ("jd_30_media", "camera_photos"), ("photos", "travel_landscapes")], ("photos", "travel_landscapes"))
        return [
            {
                "name": "Creative: Transparent PNG Cutouts",
                "priority": 15,
                "enabled": True,
                "category_id": cutouts[0],
                "subcategory_id": cutouts[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "ext", "op": "in", "value": [".png", ".webp"]},
                            {"field": "has_alpha", "op": "eq", "value": True},
                        ],
                    }
                },
                "actions": {"add_tags": ["免扣", "透明通道"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Creative: 4K+ Landscape Wallpapers",
                "priority": 16,
                "enabled": True,
                "category_id": wallpapers[0],
                "subcategory_id": wallpapers[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "media_kind", "op": "eq", "value": "photo"},
                            {"field": "width", "op": "gte", "value": 3840},
                            {"field": "orientation", "op": "in", "value": ["landscape", "ultrawide"]},
                            {"field": "exif_model", "op": "not_exists"},
                        ],
                    }
                },
                "actions": {"add_tags": ["4K", "壁纸"], "dest_template": "{Category}/{Subpath}/{Orientation}/{Resolution}"},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Creative: Vertical Short Clips",
                "priority": 17,
                "enabled": True,
                "category_id": vert_vid[0],
                "subcategory_id": vert_vid[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "media_kind", "op": "eq", "value": "video"},
                            {"field": "orientation", "op": "eq", "value": "portrait"},
                            {"field": "duration_sec", "op": "lte", "value": 90},
                        ],
                    }
                },
                "actions": {"add_tags": ["竖屏", "短视频"]},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Creative: Short Sound Effects (<= 6s)",
                "priority": 18,
                "enabled": True,
                "category_id": sfx[0],
                "subcategory_id": sfx[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "media_kind", "op": "eq", "value": "audio"},
                            {"field": "duration_sec", "op": "gt", "value": 0},
                            {"field": "duration_sec", "op": "lte", "value": 6},
                        ],
                    }
                },
                "actions": {"add_tags": ["SFX", "音效"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Creative: Layered PSD/PSB Sources",
                "priority": 19,
                "enabled": True,
                "category_id": psd[0],
                "subcategory_id": psd[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".psd", ".psb"]}},
                "actions": {"add_tags": ["PSD", "源文件"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Creative: Camera RAW Originals by Camera Model",
                "priority": 20,
                "enabled": True,
                "category_id": raw_photo[0],
                "subcategory_id": raw_photo[1],
                "spec": {"when": {"field": "is_raw", "op": "eq", "value": True}},
                "actions": {"add_tags": ["RAW"], "dest_template": "{Category}/{Subpath}/{YYYY}/{Camera}"},
                "stop_on_match": True,
                "conflict_policy": "skip",
            },
        ]

    if key == "documents_ocr":
        invoices = _pick([("areas", "invoices_receipts"), ("docs_copy", "invoices_finance"), ("jd_10_admin", "finance_invoices"), ("documents", "finance_invoices")], ("documents", "finance_invoices"))
        contracts = _pick([("projects", "contracts_quotes"), ("docs_copy", "contracts_quotes"), ("jd_10_admin", "contracts"), ("documents", "contracts")], ("documents", "contracts"))
        ids_doc = _pick([("areas", "ids_certificates"), ("docs_copy", "personal_sensitive"), ("jd_10_admin", "ids_certificates"), ("documents", "personal_sensitive")], ("documents", "personal_sensitive"))
        bank_tax = _pick([("areas", "bank_tax"), ("jd_10_admin", "bank_tax"), ("docs_copy", "invoices_finance"), ("documents", "finance_invoices")], ("documents", "finance_invoices"))
        sheets = _pick([("areas", "spreadsheets_budgets"), ("docs_copy", "spreadsheets"), ("jd_10_admin", "spreadsheets"), ("documents", "spreadsheets")], ("documents", "spreadsheets"))
        return [
            {
                "name": "OCR: Electronic Invoices & Receipts",
                "priority": 12,
                "enabled": True,
                "category_id": invoices[0],
                "subcategory_id": invoices[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "ext", "op": "in", "value": [".pdf", ".jpg", ".jpeg", ".png", ".webp"]},
                            {
                                "op": "any",
                                "conditions": [
                                    {"field": "name", "op": "regex", "value": r"(?P<ym>20\d{2}[-_]?\d{2})?.*(发票|小票|收据|invoice|receipt)"},
                                    {"field": "ocr_text", "op": "any_words", "value": ["电子发票", "增值税", "价税合计", "发票号码", "Tax Invoice", "Receipt"]},
                                    {"field": "doc_snippet", "op": "any_words", "value": ["电子发票", "增值税", "价税合计", "发票代码", "Invoice Number"]},
                                ],
                            },
                        ],
                    }
                },
                "actions": {"add_tags": ["发票", "财务"], "dest_template": "{Category}/{Subpath}/{YYYY}/{Quarter}"},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "OCR: Contracts & NDAs",
                "priority": 13,
                "enabled": True,
                "category_id": contracts[0],
                "subcategory_id": contracts[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "ext", "op": "in", "value": [".pdf", ".doc", ".docx"]},
                            {
                                "op": "any",
                                "conditions": [
                                    {"field": "name", "op": "any_words", "value": ["合同", "协议", "NDA", "contract", "agreement", "报价单"]},
                                    {"field": "doc_snippet", "op": "all_words", "value": ["甲方", "乙方"]},
                                ],
                            },
                        ],
                    }
                },
                "actions": {"add_tags": ["合同", "法务"]},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "OCR: Sensitive IDs & Certificates",
                "priority": 10,
                "enabled": True,
                "category_id": ids_doc[0],
                "subcategory_id": ids_doc[1],
                "sensitive": True,
                "spec": {
                    "when": {
                        "op": "any",
                        "conditions": [
                            {"field": "name", "op": "any_words", "value": ["身份证", "护照", "驾照", "户口本", "passport", "idcard"]},
                            {"field": "ocr_text", "op": "any_words", "value": ["公民身份号码", "居民身份证", "中华人民共和国护照", "PASSPORT"]},
                        ],
                    }
                },
                "actions": {"add_tags": ["敏感", "证件"]},
                "stop_on_match": True,
                "conflict_policy": "skip",
            },
            {
                "name": "OCR: Bank Statements & Tax Filings",
                "priority": 14,
                "enabled": True,
                "category_id": bank_tax[0],
                "subcategory_id": bank_tax[1],
                "sensitive": True,
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "ext", "op": "in", "value": [".pdf", ".xlsx", ".csv"]},
                            {
                                "op": "any",
                                "conditions": [
                                    {"field": "name", "op": "any_words", "value": ["对账单", "银行流水", "完税证明", "个税", "statement", "tax"]},
                                    {"field": "doc_snippet", "op": "any_words", "value": ["交易明细", "银行回单", "个人所得税"]},
                                ],
                            },
                        ],
                    }
                },
                "actions": {"add_tags": ["银行", "税务"]},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Docs: Excel Spreadsheets & Budgets",
                "priority": 22,
                "enabled": True,
                "category_id": sheets[0],
                "subcategory_id": sheets[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".xlsx", ".xls", ".ods"]}},
                "actions": {"add_tags": ["表格"]},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
        ]

    if key == "downloads_cleanup":
        installers = _pick([("archive", "installers"), ("code_packages", "installers"), ("jd_50_knowledge", "installers"), ("archives_installers", "installers")], ("archives_installers", "installers"))
        disks = _pick([("archive", "disk_images"), ("code_packages", "disk_images"), ("jd_50_knowledge", "disk_images"), ("archives_installers", "disk_images")], ("archives_installers", "disk_images"))
        archives = _pick([("archive", "archives"), ("code_packages", "asset_archives"), ("jd_50_knowledge", "archives"), ("archives_installers", "archives")], ("archives_installers", "archives"))
        stale = _pick([("archive", "stale_downloads"), ("archive", "archives"), ("jd_50_knowledge", "archives"), ("other", "misc")], ("other", "misc"))
        shots = _pick([("areas", "screenshots"), ("images", "screenshots"), ("jd_30_media", "screenshots"), ("photos", "screenshots")], ("photos", "screenshots"))
        return [
            {
                "name": "Downloads: Windows & Mac Installers",
                "priority": 10,
                "enabled": True,
                "category_id": installers[0],
                "subcategory_id": installers[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".exe", ".msi", ".msix", ".dmg", ".pkg", ".apk"]}},
                "actions": {"add_tags": ["下载清理", "安装包"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "keep_newer",
            },
            {
                "name": "Downloads: Large Disk Images",
                "priority": 11,
                "enabled": True,
                "category_id": disks[0],
                "subcategory_id": disks[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".iso", ".img"]}},
                "actions": {"add_tags": ["下载清理", "镜像"], "skip_ai": True},
                "stop_on_match": True,
                "conflict_policy": "skip",
            },
            {
                "name": "Downloads: Large Stale Files (>90d & >=100MB)",
                "priority": 12,
                "enabled": True,
                "category_id": stale[0],
                "subcategory_id": stale[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "age_days", "op": "gte", "value": 90},
                            {"field": "size_bytes", "op": "gte", "value": 100 * 1024 * 1024},
                        ],
                    }
                },
                "actions": {"add_tags": ["大文件", "陈旧归档"], "dest_template": "{Category}/{Subpath}/{YYYY}/{SizeTier}"},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Downloads: Archive Bundles (ZIP/7Z/RAR)",
                "priority": 15,
                "enabled": True,
                "category_id": archives[0],
                "subcategory_id": archives[1],
                "spec": {"when": {"field": "ext", "op": "in", "value": [".zip", ".7z", ".rar", ".tar", ".gz", ".tgz"]}},
                "actions": {"add_tags": ["压缩包"]},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
            {
                "name": "Downloads: Temporary Screenshots",
                "priority": 18,
                "enabled": True,
                "category_id": shots[0],
                "subcategory_id": shots[1],
                "spec": {
                    "when": {
                        "op": "all",
                        "conditions": [
                            {"field": "ext", "op": "in", "value": [".png", ".jpg", ".jpeg"]},
                            {"field": "name", "op": "regex", "value": r"^(screenshot|screen[\s_\-]?shot|屏幕截图|截屏|微信图片)"},
                        ],
                    }
                },
                "actions": {"add_tags": ["截图"]},
                "stop_on_match": True,
                "conflict_policy": "rename_new",
            },
        ]

    allowed = ", ".join(p["id"] for p in list_rule_packs())
    raise ValueError(f"Unknown rule pack: {pack_id!r}. Allowed: {allowed}")
