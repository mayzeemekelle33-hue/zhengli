"""Bilingual semantic concept deduplication and tag normalization for Zhengli."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Each entry maps canonical zh-CN label -> (canonical en label, variant tuple).
# Exact match runs before substring match so compound variants like "会议办公" or
# "证件票据" resolve to their designated canonical family first.
CONCEPT_FAMILIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "会议": (
        "meeting",
        (
            "会议",
            "多人会议",
            "会场",
            "会议室",
            "开会",
            "例会",
            "研讨会",
            "发布会",
            "峰会",
            "座谈会",
            "讨论会",
            "视频会议",
            "会议演讲",
            "meeting",
            "meetings",
            "meetings_talks",
            "conference",
            "seminar",
            "summit",
            "webinar",
        ),
    ),
    "海边": (
        "beach",
        (
            "海边",
            "海滩",
            "海岸",
            "大海",
            "海洋",
            "海景",
            "沙滩",
            "beach",
            "ocean",
            "sea",
            "coast",
            "seaside",
            "shoreline",
        ),
    ),
    "人像": (
        "portrait",
        (
            "人像",
            "人物",
            "肖像",
            "单人照",
            "自拍",
            "头像",
            "人像人物",
            "portrait",
            "portraits",
            "person",
            "people",
            "selfie",
            "headshot",
        ),
    ),
    "合影": (
        "group",
        (
            "合影",
            "合照",
            "集体照",
            "聚会",
            "团建",
            "聚会合影",
            "活动聚会",
            "group",
            "group_photo",
            "gathering",
            "reunion",
        ),
    ),
    "风景": (
        "landscape",
        (
            "风景",
            "风光",
            "自然风光",
            "山水",
            "景色",
            "外景",
            "风景旅行",
            "landscape",
            "landscapes",
            "scenery",
            "nature",
            "vista",
        ),
    ),
    "夜景": (
        "night",
        (
            "夜景",
            "夜晚",
            "夜间",
            "城市夜景",
            "灯光",
            "night",
            "nightscape",
            "neon",
        ),
    ),
    "航拍": (
        "aerial",
        (
            "航拍",
            "无人机",
            "俯拍",
            "空拍",
            "aerial",
            "drone",
        ),
    ),
    "美食": (
        "food",
        (
            "美食",
            "食物",
            "菜品",
            "餐饮",
            "料理",
            "晚餐",
            "午餐",
            "早餐",
            "咖啡",
            "甜点",
            "food",
            "meal",
            "dish",
            "cuisine",
            "dining",
        ),
    ),
    "发票": (
        "invoice",
        (
            "发票",
            "电子发票",
            "报销发票",
            "增值税发票",
            "票据",
            "收据",
            "账单",
            "小票",
            "票据发票",
            "财务发票",
            "invoice",
            "invoices",
            "receipt",
            "receipts",
            "receipts_invoices",
            "finance_invoices",
            "fapiao",
            "bill",
        ),
    ),
    "合同": (
        "contract",
        (
            "合同",
            "协议",
            "保密协议",
            "租赁合同",
            "采购合同",
            "合约",
            "合同协议",
            "contract",
            "contracts",
            "agreement",
            "nda",
            "lease",
        ),
    ),
    "演示文稿": (
        "presentation",
        (
            "演示文稿",
            "幻灯片",
            "汇报材料",
            "课件",
            "ppt",
            "pptx",
            "presentation",
            "slides",
            "deck",
            "keynote",
        ),
    ),
    "表格台账": (
        "spreadsheet",
        (
            "表格",
            "报表",
            "台账",
            "数据表",
            "清单",
            "明细表",
            "表格图表",
            "表格数据",
            "spreadsheet",
            "spreadsheets",
            "table",
            "chart",
        ),
    ),
    "截图": (
        "screenshot",
        (
            "截图",
            "屏幕截图",
            "截屏",
            "聊天截图",
            "文档截图",
            "screenshot",
            "screenshots",
            "snip",
            "screen_capture",
        ),
    ),
    "证件": (
        "certificate",
        (
            "证件",
            "身份证",
            "护照",
            "执照",
            "证书",
            "证件票据",
            "证件证书",
            "id_card",
            "idcard",
            "ids_certificates",
            "certificate",
            "passport",
            "license",
        ),
    ),
    "产品": (
        "product",
        (
            "产品",
            "商品",
            "产品白底",
            "主图",
            "实物图",
            "物品产品",
            "product",
            "products",
            "products_objects",
            "packshot",
        ),
    ),
    "海报": (
        "poster",
        (
            "海报",
            "电商海报",
            "宣传图",
            "宣传海报",
            "横幅",
            "banner",
            "poster",
            "flyer",
        ),
    ),
    "插画": (
        "illustration",
        (
            "插画",
            "插画漫画",
            "动漫",
            "二次元",
            "漫画",
            "原画",
            "手绘",
            "插画艺术",
            "illustration",
            "art_illustrations",
            "anime",
            "manga",
            "artwork",
        ),
    ),
    "3D渲染": (
        "render_3d",
        (
            "3d",
            "3d渲染",
            "建模",
            "cgi",
            "render_3d",
            "blender",
            "c4d",
            "models_3d",
        ),
    ),
    "办公": (
        "office",
        (
            "办公",
            "会议办公",
            "职场",
            "工位",
            "办公室",
            "工作区",
            "office",
            "workplace",
            "workspace",
        ),
    ),
    "旅行": (
        "travel",
        (
            "旅行",
            "旅游",
            "旅行度假",
            "度假",
            "出游",
            "打卡",
            "景点",
            "旅行风光",
            "travel",
            "vacation",
            "trip",
        ),
    ),
    "宠物": (
        "pet",
        (
            "宠物",
            "宠物动物",
            "小猫",
            "小狗",
            "猫咪",
            "狗狗",
            "动物",
            "pet",
            "pets",
            "pets_animals",
            "animal",
            "animals",
            "cat",
            "dog",
        ),
    ),
    "建筑": (
        "architecture",
        (
            "建筑",
            "城市建筑",
            "高楼",
            "街道",
            "街景",
            "城市",
            "建筑街拍",
            "architecture",
            "architecture_street",
            "street",
            "building",
            "cityscape",
        ),
    ),
    "教育学习": (
        "study",
        (
            "笔记",
            "学习笔记",
            "学习资料",
            "课程",
            "教材",
            "教程",
            "讲义",
            "复习",
            "notes",
            "study_notes",
            "tutorial",
            "study",
            "course",
            "lecture",
        ),
    ),
    "设计素材": (
        "design_asset",
        (
            "图标",
            "免扣",
            "贴图",
            "纹理",
            "模板",
            "包装设计",
            "文字排版",
            "ui界面",
            "ui",
            "icon",
            "icons",
            "template",
            "mockup",
            "texture",
            "cutout",
            "vectors_icons",
            "textures_stock",
            "design_inspiration",
        ),
    ),
    "汽车交通": (
        "vehicle",
        (
            "汽车",
            "汽车交通",
            "车辆",
            "交通",
            "飞机",
            "高铁",
            "vehicle",
            "car",
            "airplane",
            "train",
        ),
    ),
    "运动健身": (
        "sports",
        (
            "运动",
            "运动健身",
            "健身",
            "跑步",
            "球类",
            "sports",
            "fitness",
            "gym",
            "running",
        ),
    ),
    "婚礼庆典": (
        "celebration",
        (
            "婚礼",
            "婚礼庆典",
            "庆典",
            "晚会",
            "典礼",
            "wedding",
            "celebration",
            "ceremony",
            "party",
            "events",
        ),
    ),
    "户外": (
        "outdoor",
        (
            "户外",
            "室外",
            "outdoor",
            "outdoors",
        ),
    ),
    "室内": (
        "interior",
        (
            "室内",
            "房间",
            "interior",
            "indoor",
            "room",
        ),
    ),
    "天空": (
        "sky",
        (
            "天空",
            "天空云彩",
            "云彩",
            "白云",
            "蓝天",
            "sky",
            "cloud",
            "clouds",
        ),
    ),
    "日落": (
        "sunset",
        (
            "日落",
            "日出",
            "晚霞",
            "朝霞",
            "夕阳",
            "落日",
            "sunset",
            "sunrise",
        ),
    ),
    "山脉": (
        "mountain",
        (
            "山脉",
            "森林",
            "树林",
            "公园",
            "雪山",
            "mountain",
            "mountains",
            "forest",
            "park",
            "woods",
        ),
    ),
    "财务": (
        "finance",
        (
            "财务",
            "报销",
            "预算",
            "结算",
            "审计",
            "finance",
            "budget",
            "accounting",
            "audit",
        ),
    ),
    "音频配乐": (
        "audio_music",
        (
            "音乐",
            "配乐",
            "音效",
            "播客",
            "录音",
            "歌曲",
            "music",
            "bgm",
            "sfx",
            "podcast",
            "voice_podcasts",
        ),
    ),
    "代码数据": (
        "code",
        (
            "代码",
            "脚本",
            "源码",
            "编程",
            "数据集",
            "script",
            "scripts",
            "code",
            "dataset",
            "datasets",
        ),
    ),
    "录屏": (
        "screen_recording",
        (
            "录屏",
            "屏幕录制",
            "软件演示",
            "操作演示",
            "电脑屏幕",
            "screen_recording",
            "screen recording",
            "screencast",
            "demo",
        ),
    ),
    "游戏": (
        "gaming",
        (
            "游戏",
            "电竞",
            "实况",
            "游戏画面",
            "gaming",
            "gameplay",
            "game",
            "esports",
        ),
    ),
    "访谈": (
        "interview",
        (
            "访谈",
            "采访",
            "对话",
            "对谈",
            "人物专访",
            "interview",
            "talk_show",
            "qa",
        ),
    ),
    "演讲": (
        "speech",
        (
            "演讲",
            "分享会",
            "公开课",
            "主题演讲",
            "路演",
            "speech",
            "talk",
            "presentation_talk",
            "keynote_talk",
        ),
    ),
    "演出": (
        "performance",
        (
            "演出",
            "演唱会",
            "舞台",
            "音乐会",
            "舞蹈",
            "表演",
            "livehouse",
            "concert",
            "performance",
            "stage",
            "dance",
        ),
    ),
    "Vlog": (
        "vlog",
        (
            "vlog",
            "日常记录",
            "日常拍摄",
            "生活记录",
            "随拍",
            "探店",
            "daily_vlog",
        ),
    ),
    "延时": (
        "timelapse",
        (
            "延时",
            "延时摄影",
            "缩时",
            "升格",
            "慢动作",
            "timelapse",
            "hyperlapse",
            "slow_motion",
            "slowmo",
        ),
    ),
    "开箱": (
        "unboxing",
        (
            "开箱",
            "测评",
            "评测",
            "体验",
            "产品评测",
            "unboxing",
            "review",
            "hands_on",
        ),
    ),
    "活动": (
        "event",
        (
            "活动",
            "展会",
            "年会",
            "发布会现场",
            "展览",
            "现场记录",
            "event",
            "exhibition",
            "expo",
            "conference_event",
        ),
    ),
    "家居": (
        "home",
        (
            "家居",
            "居家",
            "装修",
            "客厅",
            "厨房",
            "卧室",
            "家装",
            "home",
            "living_room",
            "kitchen",
        ),
    ),
    "亲子": (
        "family",
        (
            "亲子",
            "儿童",
            "宝宝",
            "孩子",
            "育儿",
            "家庭",
            "family",
            "kids",
            "baby",
            "children",
        ),
    ),
    "科技": (
        "tech",
        (
            "科技",
            "数码",
            "电子数码",
            "手机",
            "电脑",
            "相机",
            "硬件",
            "tech",
            "gadget",
            "electronics",
            "hardware",
        ),
    ),
}

_EXACT_TO_CANONICAL: dict[str, str] = {}
_SUBSTRING_RULES: list[tuple[str, str]] = []

for _zh_canon, (_en_canon, _variants) in CONCEPT_FAMILIES.items():
    _EXACT_TO_CANONICAL[_zh_canon.lower()] = _zh_canon
    _EXACT_TO_CANONICAL[_en_canon.lower()] = _zh_canon
    for _v in _variants:
        _vl = _v.strip().lower()
        if not _vl:
            continue
        _EXACT_TO_CANONICAL[_vl] = _zh_canon
        # Avoid matching tiny ASCII abbreviations inside unrelated English words
        is_ascii = _vl.isascii()
        if is_ascii and len(_vl) < 4:
            continue
        if not is_ascii and len(_vl) < 2:
            continue
        _SUBSTRING_RULES.append((_vl, _zh_canon))

# Longest variant first prevents short generic substrings from shadowing specific phrases.
_SUBSTRING_RULES.sort(key=lambda pair: len(pair[0]), reverse=True)

_NOISE_TAGS: frozenset[str] = frozenset(
    {
        "",
        "other",
        "misc",
        "file",
        "files",
        "pending",
        "fast_tag",
        "unknown",
        "none",
        "null",
        "n/a",
        "photo",
        "photos",
        "image",
        "images",
        "video",
        "videos",
        "document",
        "documents",
        "doc",
        "docs",
        "design",
        "audio",
        "ebook",
        "ebooks",
        "code_data",
        "archive_installer",
        "archives_installers",
        "rule",
        "asset_rule",
        "general",
        "default",
        "unclassified",
        "unsorted",
        "其他",
        "未分类",
        "未归类",
        "通用",
        "默认",
        "文件",
        "待确认",
        # Bare common file extensions often emitted by Pass 3A fast tagging
        "mp4",
        "mov",
        "mkv",
        "avi",
        "webm",
        "m4v",
        "flv",
        "wmv",
        "jpg",
        "jpeg",
        "png",
        "webp",
        "heic",
        "heif",
        "gif",
        "bmp",
        "tif",
        "tiff",
        "avif",
        "pdf",
        "docx",
        "xlsx",
        "txt",
        "md",
        "csv",
        "zip",
        "7z",
        "rar",
        "tar",
        "gz",
        "exe",
        "msi",
        "mp3",
        "wav",
        "flac",
        "m4a",
        "aac",
        "ogg",
        "psd",
        "ai",
        "svg",
    }
)

_TECH_TAG_EXACT: frozenset[str] = frozenset(
    {
        "4k",
        "4k+",
        "2k",
        "8k",
        "hd",
        "sd",
        "fhd",
        "uhd",
        "1080p",
        "720p",
        "2160p",
        "4320p",
        "30fps",
        "60fps",
        "120fps",
        "24fps",
        "hdr",
        "raw",
        "log",
        "alpha",
        "transparent",
        "透明背景",
        "横屏",
        "竖屏",
        "方形",
        "超宽屏",
        "portrait_orient",
        "landscape_orient",
        "ultrawide",
        "vertical",
        "horizontal",
        "animated",
        "动态",
        "超大文件",
        "大文件",
        "中型文件",
        "huge-1gb+",
        "large-100mb+",
        "medium-10mb+",
    }
)

_TECH_TAG_RE = re.compile(
    r"^(?:\d{1,2}k\+?|(?:\d{3,4})p|(?:\d{2,3})fps|hdr\d*|raw|dng|cr[23]|nef|arw)$",
    re.IGNORECASE,
)
_PUNCT_EDGE_RE = re.compile(r"^[\s\-_.,;:!?/\\|()\[\]{}<>'\"`~#@%^&*+=，。；：！？（）【】「」『』、]+|[\s\-_.,;:!?/\\|()\[\]{}<>'\"`~#@%^&*+=，。；：！？（）【】「」『』、]+$")
_DATE_NOISE_RE = re.compile(r"(?:^|[\s_\-.])(?:19|20)\d{2}[-_.]?(?:0[1-9]|1[0-2])[-_.]?(?:0[1-9]|[12]\d|3[01])(?:$|[\s_\-.])")
_CAMERA_STEM_RE = re.compile(r"^(?:img|dsc|dji|vid|mov|pxl|sam|wp|wx_camera|c\d{2}|screenshot)[_\-\s]*\d+$", re.IGNORECASE)
_GENERIC_CAMERA_STEM_RE = re.compile(
    r"^(?:"
    r"(?:img|vid|dji|dsc[f_]?|mov|mvi|pxl|sam|wp|gx|gh|wx_camera)[_\-\s]*[0-9a-z_\-]*\d+"
    r"|c\d{4,}(?:[_\-][0-9a-z]+)?"
    r"|rpreplay[_\-].*"
    r"|screen[\s_\-]*recording.*"
    r"|(?:19|20)\d{2}[\-_.]?(?:0[1-9]|1[0-2])[\-_.]?(?:0[1-9]|[12]\d|3[01])(?:[\-_\sT.]?\d{2}[\-_:.]?\d{2}[\-_:.]?\d{2})?(?:[_\-]\d+)?"
    r"|\d{6,}"
    r")$",
    re.IGNORECASE,
)
_PURE_NUM_RE = re.compile(r"^\d+$")
_ONLY_ASCII_SHORT_RE = re.compile(r"^[a-z0-9]$", re.IGNORECASE)


def is_generic_camera_stem(stem: str) -> bool:
    """Return True for raw camera, drone, screen-recorder, or timestamp-only filenames."""
    s = str(stem or "").strip()
    if not s:
        return True
    if _CAMERA_STEM_RE.match(s):
        return True
    return bool(_GENERIC_CAMERA_STEM_RE.match(s))


def _canonical_label(zh_canon: str, lang: str) -> str:
    if lang.lower().startswith("en"):
        en_canon = CONCEPT_FAMILIES[zh_canon][0]
        return en_canon
    return zh_canon


def _is_tech_tag(tag: str) -> bool:
    tl = tag.strip().lower()
    if not tl:
        return False
    # Treat 4K/2K/60fps/RAW/HDR/orientation/size tags as technical rather than primary semantic content
    if tl in _TECH_TAG_EXACT:
        return True
    return bool(_TECH_TAG_RE.match(tl))


def _strip_tag_noise(raw: str) -> str:
    cleaned = _PUNCT_EDGE_RE.sub("", str(raw or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def _map_to_canonical(tag: str) -> str | None:
    """Return canonical zh-CN concept key if matched, else None."""
    tl = tag.lower()
    if tl in _EXACT_TO_CANONICAL:
        return _EXACT_TO_CANONICAL[tl]
    for variant, canon in _SUBSTRING_RULES:
        if variant.isascii():
            # Word-boundary check so e.g. 'meeting_notes' matches 'meeting' without false positives
            if re.search(rf"(?<![a-z0-9]){re.escape(variant)}(?![a-z0-9])", tl):
                return canon
        elif variant in tl:
            return canon
    return None


def _is_noise_tag(cleaned: str) -> bool:
    if not cleaned:
        return True
    tl = cleaned.lower()
    if tl in _NOISE_TAGS:
        return True
    if _PURE_NUM_RE.match(tl):
        return True
    if _ONLY_ASCII_SHORT_RE.match(tl):
        return True
    if tl.startswith(".") and tl.lstrip(".") in _NOISE_TAGS:
        return True
    return False


def _collapse_substring_duplicates(tags: list[str]) -> list[str]:
    """Collapse redundant non-family substring duplicates keeping the concise form."""
    if len(tags) <= 1:
        return tags
    kept: list[str] = []
    # Check shorter tags first so "项目" wins over "项目资料" while keeping original priority order
    ordered_by_len = sorted(tags, key=lambda t: (len(t), tags.index(t)))
    accepted_set: set[str] = set()
    for cand in ordered_by_len:
        cand_l = cand.lower()
        shadowed = False
        if len(cand_l) >= 2:
            for existing in accepted_set:
                if existing == cand_l or len(existing) < 2:
                    continue
                if existing.isascii() != cand_l.isascii():
                    continue
                if existing.isascii():
                    # Avoid collapsing distinct English words unless token boundary matches
                    if re.search(rf"(?<![a-z0-9]){re.escape(existing)}(?![a-z0-9])", cand_l):
                        shadowed = True
                        break
                elif existing in cand_l:
                    shadowed = True
                    break
        if not shadowed:
            accepted_set.add(cand_l)
    for t in tags:
        if t.lower() in accepted_set and t.lower() not in {k.lower() for k in kept}:
            kept.append(t)
    return kept


def normalize_tags(
    tags: list[str] | tuple[str, ...] | None,
    *,
    lang: str = "zh-CN",
    max_tags: int = 5,
) -> list[str]:
    """Deduplicate, map bilingual concept synonyms, strip noise, and prioritize semantic tags."""
    if not tags or max_tags <= 0:
        return []

    semantic: list[str] = []
    technical: list[str] = []
    seen_sem: set[str] = set()
    seen_tech: set[str] = set()

    for raw in tags:
        cleaned = _strip_tag_noise(str(raw))
        if _is_noise_tag(cleaned):
            continue

        # Preserve standalone technical specs before concept matching (e.g., 4K, 2K, 60fps, RAW)
        if _is_tech_tag(cleaned):
            norm_tech = cleaned.upper() if cleaned.lower() in {"4k", "4k+", "2k", "8k", "hd", "sd", "fhd", "uhd", "hdr", "raw"} else cleaned
            key = norm_tech.lower()
            if key not in seen_tech:
                seen_tech.add(key)
                technical.append(norm_tech)
            continue

        canon_zh = _map_to_canonical(cleaned)
        if canon_zh is not None:
            mapped = _canonical_label(canon_zh, lang)
            key = mapped.lower()
            if key not in seen_sem:
                seen_sem.add(key)
                semantic.append(mapped)
        else:
            key = cleaned.lower()
            if key not in seen_sem:
                seen_sem.add(key)
                semantic.append(cleaned[:24])

    semantic = _collapse_substring_duplicates(semantic)

    # Always prioritize semantic content tags over technical spec tags when capping at max_tags.
    combined: list[str] = []
    seen_final: set[str] = set()
    for t in [*semantic, *technical]:
        tl = t.lower()
        if tl in seen_final:
            continue
        seen_final.add(tl)
        combined.append(t)
        if len(combined) >= max_tags:
            break
    return combined


def pick_primary_content_tag(
    item: dict[str, Any],
    *,
    lang: str = "zh-CN",
) -> str:
    """Return the single best canonical content label for folder grouping and content-first naming."""
    raw_tags = item.get("tags") or []
    if isinstance(raw_tags, (list, tuple)):
        norm = normalize_tags(list(raw_tags), lang=lang, max_tags=8)
        for tg in norm:
            if not _is_tech_tag(tg) and not _is_noise_tag(tg):
                return tg

    # Fall back to concept detection in caption, original filename (sans camera/date boilerplate), ocr, subcategory
    orig_name = str(item.get("original_name") or Path(str(item.get("source_path") or "")).name)
    stem = Path(orig_name).stem
    stem_clean = _DATE_NOISE_RE.sub(" ", stem)
    if _CAMERA_STEM_RE.match(stem.strip()):
        stem_clean = ""

    probe_fields = [
        str(item.get("caption") or ""),
        stem_clean,
        str(item.get("subcategory_id") or "").replace("_", " "),
        str(item.get("ocr_text") or "")[:160],
    ]
    for text in probe_fields:
        text_s = _strip_tag_noise(text)
        if not text_s:
            continue
        # Scan longest concept variants first for best semantic specificity
        tl = text_s.lower()
        canon_zh = _map_to_canonical(tl)
        if canon_zh is not None:
            return _canonical_label(canon_zh, lang)

    sub_id = str(item.get("subcategory_id") or "").strip().lower()
    if sub_id and not _is_noise_tag(sub_id):
        _sub_fallbacks: dict[str, tuple[str, str]] = {
            "short_videos": ("短视频", "short_video"),
            "screen_recordings": ("录屏", "screen_recording"),
            "personal_clips": ("日常拍摄", "daily_clip"),
            "b_roll_footage": ("空镜素材", "b_roll"),
            "b_roll": ("空镜素材", "b_roll"),
            "gaming": ("游戏", "gaming"),
            "movies_shows": ("影视", "movie"),
            "work_reports": ("汇报", "report"),
            "proposals_reports": ("汇报", "report"),
            "manuals": ("手册", "manual"),
            "manuals_specs": ("手册", "manual"),
            "resumes": ("简历", "resume"),
            "wallpapers": ("壁纸", "wallpaper"),
            "memes_stickers": ("表情包", "meme"),
            "source_files": ("源文件", "source"),
            "fonts": ("字体", "font"),
            "luts": ("调色", "lut"),
            "personal_sensitive": ("敏感资料", "sensitive"),
            "raw_footage": ("实拍原片", "raw_footage"),
            "product_videos": ("产品", "product"),
            "product_shots": ("产品", "product"),
            "scene_refs": ("风景", "landscape"),
            "portraits_models": ("人像", "portrait"),
            "posters_graphics": ("海报", "poster"),
            "illustrations_ai": ("插画", "illustration"),
            "ui_mockups": ("设计素材", "design_asset"),
            "cutouts_icons": ("设计素材", "design_asset"),
            "receipts_ids": ("证件", "certificate"),
        }
        fb = _sub_fallbacks.get(sub_id)
        if fb is not None:
            return fb[1] if lang.lower().startswith("en") else fb[0]

    return ""
