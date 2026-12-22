"""Bilingual (zh-CN / en) recursive category taxonomy, presets, and path template renderer."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from zhengli.utils import normalize_ext, parse_iso_datetime, sanitize_filename, sanitize_path_segment

Language = Literal["zh-CN", "en"]

_REGEX_TOKEN_RE = re.compile(r"\{Regex\.([A-Za-z0-9_]+)(?:\|([A-Za-z0-9_\-]+))?\}")


class SubcategoryDef(BaseModel):
    id: str
    label_zh: str
    label_en: str
    description: str = ""
    sensitive: bool = False
    rename_enabled: bool = False
    path_template: str | None = None
    code: str = ""
    keywords: list[str] = Field(default_factory=list)
    children: list[SubcategoryDef] = Field(default_factory=list)

    def label(self, lang: Language = "zh-CN") -> str:
        return self.label_zh if lang == "zh-CN" else self.label_en

    def iter_descendants(self) -> list[SubcategoryDef]:
        """Return self followed by all nested children in pre-order."""
        out: list[SubcategoryDef] = [self]
        for child in self.children:
            out.extend(child.iter_descendants())
        return out


SubcategoryDef.model_rebuild()


def _node_matches_token(node: SubcategoryDef, token: str, token_l: str) -> bool:
    if token_l in (node.id.lower(), node.label_zh.lower(), node.label_en.lower()):
        return True
    if node.code:
        code_l = node.code.lower()
        if token_l == code_l:
            return True
        if token_l in (
            f"{code_l} {node.label_zh.lower()}",
            f"{code_l} {node.label_en.lower()}",
            f"{code_l}_{node.label_zh.lower()}",
            f"{code_l}_{node.label_en.lower()}",
        ):
            return True
    return False


def _find_lineage_in_nodes(
    nodes: list[SubcategoryDef],
    token: str,
    token_l: str,
    *,
    exact_id_only: bool = False,
) -> list[SubcategoryDef] | None:
    for node in nodes:
        matched = (node.id == token) if exact_id_only else _node_matches_token(node, token, token_l)
        if matched:
            return [node]
    for node in nodes:
        if node.children:
            sub_lineage = _find_lineage_in_nodes(
                node.children, token, token_l, exact_id_only=exact_id_only
            )
            if sub_lineage is not None:
                return [node, *sub_lineage]
    return None


def iter_all_subcategories(cat: CategoryDef) -> list[SubcategoryDef]:
    """Return every subcategory node (including recursive children) under a category in pre-order."""
    result: list[SubcategoryDef] = []
    for sub in cat.subcategories:
        result.extend(sub.iter_descendants())
    return result


class CategoryDef(BaseModel):
    id: str
    label_zh: str
    label_en: str
    description: str = ""
    path_template: str = "{Category}/{Subcategory}"
    rename_enabled: bool = False
    sensitive: bool = False
    code: str = ""
    domain: str = ""
    subcategories: list[SubcategoryDef] = Field(default_factory=list)

    def label(self, lang: Language = "zh-CN") -> str:
        return self.label_zh if lang == "zh-CN" else self.label_en

    def get_subcategory(self, sub_id: str) -> SubcategoryDef | None:
        if not sub_id:
            return None
        lineage = _find_lineage_in_nodes(self.subcategories, sub_id, sub_id.lower(), exact_id_only=True)
        return lineage[-1] if lineage else None

    def get_subcategory_lineage(self, sub_id: str) -> list[SubcategoryDef]:
        if not sub_id:
            return []
        token = sub_id.strip()
        token_l = token.lower()
        lineage = _find_lineage_in_nodes(self.subcategories, token, token_l, exact_id_only=True)
        if lineage is not None:
            return lineage
        lineage = _find_lineage_in_nodes(self.subcategories, token, token_l, exact_id_only=False)
        return lineage or []

    def iter_all_subcategories(self) -> list[SubcategoryDef]:
        return iter_all_subcategories(self)


class SpecialFolders(BaseModel):
    needs_review_zh: str = "_待确认"
    needs_review_en: str = "_NeedsReview"
    duplicates_zh: str = "_重复文件"
    duplicates_en: str = "_Duplicates"

    def needs_review(self, lang: Language = "zh-CN") -> str:
        return self.needs_review_zh if lang == "zh-CN" else self.needs_review_en

    def duplicates(self, lang: Language = "zh-CN") -> str:
        return self.duplicates_zh if lang == "zh-CN" else self.duplicates_en


class TaxonomyConfig(BaseModel):
    version: int = 1
    preset: str = "general"
    categories: list[CategoryDef] = Field(default_factory=list)
    special: SpecialFolders = Field(default_factory=SpecialFolders)

    def get_category(self, cat_id: str) -> CategoryDef | None:
        for cat in self.categories:
            if cat.id == cat_id:
                return cat
        return None

    def iter_all_subcategories(self, cat: CategoryDef | None = None) -> list[SubcategoryDef]:
        """Return all subcategories recursively for a single category, or across all categories."""
        if cat is not None:
            return iter_all_subcategories(cat)
        out: list[SubcategoryDef] = []
        for c in self.categories:
            out.extend(iter_all_subcategories(c))
        return out

    def _match_token_in_cat(self, c: CategoryDef, token: str, token_l: str) -> SubcategoryDef | None:
        if not token:
            return None
        # Support nested slash paths in sub_id such as "finance_billing/invoices_receipts".
        candidates = [token]
        if "/" in token:
            parts = [p.strip() for p in token.split("/") if p.strip()]
            if parts:
                candidates = [parts[-1], *reversed(parts[:-1]), token]
        for cand in candidates:
            cand_l = cand.lower()
            lineage = _find_lineage_in_nodes(c.subcategories, cand, cand_l, exact_id_only=True)
            if lineage is not None:
                return lineage[-1]
        for cand in candidates:
            cand_l = cand.lower()
            lineage = _find_lineage_in_nodes(c.subcategories, cand, cand_l, exact_id_only=False)
            if lineage is not None:
                return lineage[-1]
        return None

    def _match_category(self, raw_cat: str, raw_cat_l: str) -> CategoryDef | None:
        if not raw_cat:
            return None
        cat = self.get_category(raw_cat)
        if cat is not None:
            return cat
        for c in self.categories:
            if raw_cat_l in (c.id.lower(), c.label_zh.lower(), c.label_en.lower()):
                return c
            if c.code and raw_cat_l == c.code.lower():
                return c
        return None

    def resolve(self, cat_id: str | None, sub_id: str | None) -> tuple[CategoryDef, SubcategoryDef]:
        """Resolve IDs (or localized labels/codes) recursively, rescuing cross-category matches."""
        raw_cat = (cat_id or "").strip()
        raw_sub = (sub_id or "").strip()
        # Handle slash-combined forms like "docs_copy/contracts_quotes" or "areas/finance_billing/invoices_receipts".
        if not raw_sub and "/" in raw_cat:
            parts = [p.strip() for p in raw_cat.split("/") if p.strip()]
            if len(parts) >= 2:
                raw_cat, raw_sub = parts[0], "/".join(parts[1:])
        raw_cat_l = raw_cat.lower()
        raw_sub_l = raw_sub.lower()

        cat = self._match_category(raw_cat, raw_cat_l)

        if cat is not None:
            sub = self._match_token_in_cat(cat, raw_sub, raw_sub_l)
            if sub is not None:
                return cat, sub

        # Rescue cross-category matches (e.g. documents + receipts_invoices -> photos/receipts_invoices)
        if raw_sub:
            for other_cat in self.categories:
                matched = self._match_token_in_cat(other_cat, raw_sub, raw_sub_l)
                if matched is not None:
                    return other_cat, matched

        # Rescue models that place a subcategory_id directly into category_id (leaving subcategory_id empty)
        if cat is None and raw_cat:
            for other_cat in self.categories:
                matched = self._match_token_in_cat(other_cat, raw_cat, raw_cat_l)
                if matched is not None:
                    return other_cat, matched

        if cat is None:
            cat = self.get_category("other") or self.categories[-1]
        if cat.subcategories:
            return cat, cat.subcategories[0]
        return cat, SubcategoryDef(id="general", label_zh="通用", label_en="General")

    def get_node_lineage(self, cat_id: str | None, sub_id: str | None) -> list[SubcategoryDef]:
        """Return [parent_sub, ..., leaf_sub] lineage for the resolved subcategory node."""
        cat, sub = self.resolve(cat_id, sub_id)
        lineage = cat.get_subcategory_lineage(sub.id)
        if lineage:
            return lineage
        return [sub]

    def is_sensitive_pair(self, cat_id: str | None, sub_id: str | None) -> bool:
        cat = self.get_category(cat_id or "")
        if not cat:
            return False
        if cat.sensitive:
            return True
        if sub_id:
            lineage = cat.get_subcategory_lineage(sub_id)
            if any(node.sensitive for node in lineage):
                return True
        return False

    def is_rename_enabled(self, cat_id: str | None, sub_id: str | None) -> bool:
        cat = self.get_category(cat_id or "")
        if not cat:
            return False
        if sub_id:
            lineage = cat.get_subcategory_lineage(sub_id)
            for node in reversed(lineage):
                if node.rename_enabled:
                    return True
        return cat.rename_enabled

    def to_prompt_text(self, lang: Language = "zh-CN", *, compact: bool = False) -> str:
        """Render a compact canonical ID + bilingual hint table (including nested children) for LLM prompts."""

        def _fmt_node(node: SubcategoryDef) -> str:
            tag = f"{node.id}({node.label(lang)})" if compact else f"{node.id} ({node.label(lang)})"
            if node.sensitive:
                tag += "[S]" if compact else " [SENSITIVE]"
            if node.children:
                child_sep = "," if compact else ", "
                child_str = child_sep.join(_fmt_node(c) for c in node.children)
                tag = f"{tag}[{child_str}]" if compact else f"{tag} [{child_str}]"
            return tag

        lines: list[str] = []
        for cat in self.categories:
            subs = [_fmt_node(sub) for sub in cat.subcategories]
            sep = "," if compact else ", "
            header = f"{cat.id}:" if compact else f"- {cat.id} ({cat.label(lang)}): "
            lines.append(header + sep.join(subs))
        return "\n".join(lines)


def default_taxonomy() -> TaxonomyConfig:
    """Return the approved bilingual taxonomy matching DESIGN.md Section 3.3."""
    return TaxonomyConfig(
        version=1,
        preset="general",
        categories=[
            CategoryDef(
                id="photos",
                label_zh="照片",
                label_en="Photos",
                description="Camera photos, RAW images, screenshots, visual web images, receipts",
                path_template="{Category}/{Subcategory}/{YYYY}/{YYYY-MM}",
                subcategories=[
                    SubcategoryDef(id="portraits", label_zh="人像人物", label_en="Portraits", description="People, selfies, group photos, portraits"),
                    SubcategoryDef(id="travel_landscapes", label_zh="风景旅行", label_en="Travel_Landscapes", description="Nature, mountains, beaches, scenery, trips"),
                    SubcategoryDef(id="food", label_zh="美食", label_en="Food", description="Meals, coffee, cooking, restaurants"),
                    SubcategoryDef(id="pets_animals", label_zh="宠物动物", label_en="Pets_Animals", description="Cats, dogs, wildlife, animals"),
                    SubcategoryDef(id="architecture_street", label_zh="建筑街拍", label_en="Architecture_Street", description="Cityscapes, buildings, interiors, street photography"),
                    SubcategoryDef(id="products_objects", label_zh="物品产品", label_en="Products_Objects", description="Gadgets, product shots, everyday items"),
                    SubcategoryDef(id="events", label_zh="活动聚会", label_en="Events", description="Weddings, concerts, parties, conferences"),
                    SubcategoryDef(id="screenshots", label_zh="截图", label_en="Screenshots", description="Desktop/mobile UI, chat logs, code, web screenshots", path_template="{Category}/{Subcategory}/{YYYY-MM}"),
                    SubcategoryDef(id="receipts_invoices", label_zh="票据发票", label_en="Receipts_Invoices", description="Shopping receipts, bills, fapiao, order screenshots", path_template="{Category}/{Subcategory}/{YYYY}"),
                    SubcategoryDef(id="ids_certificates", label_zh="证件证书", label_en="IDs_Certificates", description="ID cards, passports, driver licenses, bank cards, certificates", sensitive=True, path_template="{Category}/{Subcategory}"),
                    SubcategoryDef(id="notes_whiteboards_slides", label_zh="笔记白板PPT", label_en="Notes_Whiteboards_Slides", description="Handwritten notes, whiteboard photos, lecture slides"),
                    SubcategoryDef(id="memes_stickers", label_zh="表情包", label_en="Memes_Stickers", description="Funny memes, reaction images, chat stickers", path_template="{Category}/{Subcategory}"),
                    SubcategoryDef(id="wallpapers", label_zh="壁纸", label_en="Wallpapers", description="High-resolution desktop and phone wallpapers", path_template="{Category}/{Subcategory}"),
                    SubcategoryDef(id="art_illustrations", label_zh="插画艺术", label_en="Art_Illustrations", description="Digital art, anime, paintings, AI-generated art", path_template="{Category}/{Subcategory}"),
                    SubcategoryDef(id="design_inspiration", label_zh="设计灵感", label_en="Design_Inspiration", description="UI mockups, posters, typography, moodboard references", path_template="{Category}/{Subcategory}"),
                    SubcategoryDef(id="textures_stock", label_zh="贴图素材", label_en="Textures_Stock", description="Textures, overlays, backgrounds, stock elements", path_template="{Category}/{Subcategory}"),
                ],
            ),
            CategoryDef(
                id="videos",
                label_zh="视频",
                label_en="Videos",
                description="Recorded clips, screen recordings, films, tutorials, B-roll",
                path_template="{Category}/{Subcategory}/{YYYY}/{YYYY-MM}",
                subcategories=[
                    SubcategoryDef(id="personal_clips", label_zh="日常拍摄", label_en="Personal_Clips", description="Daily life camera and phone videos"),
                    SubcategoryDef(id="travel", label_zh="旅行风光", label_en="Travel", description="Trip vlogs, scenic shots, drone travel footage"),
                    SubcategoryDef(id="screen_recordings", label_zh="录屏教程", label_en="Screen_Recordings", description="Screen captures, software demos, coding tutorials"),
                    SubcategoryDef(id="meetings_talks", label_zh="会议演讲", label_en="Meetings_Talks", description="Video calls, lectures, interviews, webinars"),
                    SubcategoryDef(id="movies_shows", label_zh="影视动漫", label_en="Movies_Shows", description="Movies, TV episodes, anime, documentaries", path_template="{Category}/{Subcategory}"),
                    SubcategoryDef(id="short_videos", label_zh="短视频", label_en="Short_Videos", description="Vertical social reels, TikTok/Douyin clips"),
                    SubcategoryDef(id="b_roll_footage", label_zh="剪辑素材", label_en="B_Roll_Footage", description="Stock footage, transitions, editing B-roll", path_template="{Category}/{Subcategory}"),
                    SubcategoryDef(id="gaming", label_zh="游戏录像", label_en="Gaming", description="Gameplay captures, highlights, replays"),
                ],
            ),
            CategoryDef(
                id="documents",
                label_zh="文档",
                label_en="Documents",
                description="PDFs, Office documents, notes, contracts, invoices",
                path_template="{Category}/{Subcategory}",
                subcategories=[
                    SubcategoryDef(id="work_reports", label_zh="工作汇报", label_en="Work_Reports", description="Reports, proposals, plans, presentations"),
                    SubcategoryDef(id="contracts", label_zh="合同协议", label_en="Contracts", description="Contracts, NDAs, legal agreements"),
                    SubcategoryDef(id="finance_invoices", label_zh="财务发票", label_en="Finance_Invoices", description="PDF invoices, tax docs, bank statements, reimbursement", path_template="{Category}/{Subcategory}/{YYYY}"),
                    SubcategoryDef(id="study_notes", label_zh="学习资料", label_en="Study_Notes", description="Papers, courseware, notes, cheat sheets"),
                    SubcategoryDef(id="resumes", label_zh="简历求职", label_en="Resumes", description="CVs, cover letters, portfolio docs, offers"),
                    SubcategoryDef(id="manuals", label_zh="说明书", label_en="Manuals", description="Product manuals, technical guides, datasheets"),
                    SubcategoryDef(id="personal_sensitive", label_zh="个人证件医疗", label_en="Personal_Sensitive", description="ID scans, medical reports, tax IDs, sensitive personal records", sensitive=True),
                    SubcategoryDef(id="spreadsheets", label_zh="表格数据", label_en="Spreadsheets", description="Excel workbooks, budgets, trackers, CSV reports"),
                ],
            ),
            CategoryDef(
                id="design",
                label_zh="设计素材",
                label_en="Design",
                description="Creative source files, vectors, fonts, LUTs, 3D scenes",
                path_template="{Category}/{Subcategory}",
                subcategories=[
                    SubcategoryDef(id="source_files", label_zh="源文件", label_en="Source_Files", description="PSD, AI, Figma, layered editable designs"),
                    SubcategoryDef(id="vectors_icons", label_zh="矢量图标", label_en="Vectors_Icons", description="SVG icons, logos, vector illustrations"),
                    SubcategoryDef(id="fonts", label_zh="字体", label_en="Fonts", description="TTF, OTF, WOFF2 font files"),
                    SubcategoryDef(id="luts", label_zh="调色LUT", label_en="LUTs", description="CUBE, 3DL color grading presets"),
                    SubcategoryDef(id="models_3d", label_zh="3D模型", label_en="3D_Models", description="Blender, OBJ, FBX, GLB 3D files"),
                ],
            ),
            CategoryDef(
                id="audio",
                label_zh="音频",
                label_en="Audio",
                description="Music tracks, sound effects, podcasts, voice memos",
                path_template="{Category}/{Subcategory}",
                subcategories=[
                    SubcategoryDef(id="music", label_zh="音乐", label_en="Music", description="Songs, albums, instrumental tracks, BGM"),
                    SubcategoryDef(id="sfx", label_zh="音效", label_en="SFX", description="Short sound effects, UI sounds, foley"),
                    SubcategoryDef(id="voice_podcasts", label_zh="播客语音", label_en="Voice_Podcasts", description="Podcasts, voice memos, recordings, audiobooks"),
                ],
            ),
            CategoryDef(
                id="ebooks",
                label_zh="电子书",
                label_en="Ebooks",
                description="Digital books and comics",
                path_template="{Category}/{Subcategory}",
                subcategories=[
                    SubcategoryDef(id="books", label_zh="书籍", label_en="Books", description="EPUB, MOBI, AZW3 books"),
                    SubcategoryDef(id="comics", label_zh="漫画", label_en="Comics", description="CBZ, CBR manga and comics"),
                ],
            ),
            CategoryDef(
                id="code_data",
                label_zh="代码数据",
                label_en="Code_Data",
                description="Loose scripts, notebooks, datasets, structured data",
                path_template="{Category}/{Subcategory}",
                subcategories=[
                    SubcategoryDef(id="scripts", label_zh="脚本源码", label_en="Scripts", description="Standalone source code and utility scripts"),
                    SubcategoryDef(id="notebooks", label_zh="笔记本", label_en="Notebooks", description="Jupyter notebooks"),
                    SubcategoryDef(id="datasets", label_zh="数据集", label_en="Datasets", description="JSON, CSV, YAML, SQLite datasets and dumps"),
                ],
            ),
            CategoryDef(
                id="archives_installers",
                label_zh="压缩包与安装包",
                label_en="Archives_Installers",
                description="Compressed archives, Windows installers, disk images",
                path_template="{Category}/{Subcategory}",
                subcategories=[
                    SubcategoryDef(id="archives", label_zh="压缩包", label_en="Archives", description="ZIP, 7Z, RAR, TAR bundles"),
                    SubcategoryDef(id="installers", label_zh="安装包", label_en="Installers", description="EXE, MSI, DMG software installers"),
                    SubcategoryDef(id="disk_images", label_zh="系统镜像", label_en="Disk_Images", description="ISO, IMG disk images"),
                ],
            ),
            CategoryDef(
                id="other",
                label_zh="其他",
                label_en="Other",
                description="Uncategorized or unrecognized files",
                path_template="{Category}/{Subcategory}",
                subcategories=[
                    SubcategoryDef(id="misc", label_zh="未归类", label_en="Misc", description="General unrecognized files"),
                ],
            ),
        ],
    )


def asset_library_taxonomy() -> TaxonomyConfig:
    """Enhanced 3-level creative DAM resource & asset library taxonomy."""
    return TaxonomyConfig(
        version=3,
        preset="asset_library",
        categories=[
            CategoryDef(
                id="images",
                code="10",
                domain="Visual",
                label_zh="图像素材",
                label_en="Images",
                description="Reusable stock images, references, cutouts, textures, wallpapers, AI art",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="product_shots",
                        code="10.01",
                        label_zh="产品实拍与白底",
                        label_en="Product_Shots",
                        description="Clean product photography, studio packshots, e-commerce cutouts",
                        keywords=["product", "packshot", "产品", "白底"],
                        children=[
                            SubcategoryDef(id="product_packshots", code="10.01.01", label_zh="棚拍白底", label_en="Studio_Packshots", description="Clean white-background studio product shots"),
                            SubcategoryDef(id="product_lifestyle", code="10.01.02", label_zh="场景实拍", label_en="Lifestyle_Shots", description="In-context lifestyle product photography"),
                        ],
                    ),
                    SubcategoryDef(id="scene_refs", code="10.02", label_zh="场景与摄影参考", label_en="Scene_Refs", description="Landscapes, architecture, interiors, street, food, lighting mood references"),
                    SubcategoryDef(id="portraits_models", code="10.03", label_zh="人物与模特", label_en="Portraits_Models", description="Portraits, fashion models, hand/pose references, lifestyle people"),
                    SubcategoryDef(
                        id="textures_pbr",
                        code="10.04",
                        label_zh="纹理与贴图",
                        label_en="Textures_PBR",
                        description="Seamless textures, grain, paper, metal, wood, PBR albedo/normal/roughness maps",
                        keywords=["texture", "pbr", "normal", "roughness", "贴图", "纹理"],
                        children=[
                            SubcategoryDef(id="pbr_maps", code="10.04.01", label_zh="PBR材质贴图", label_en="PBR_Maps", description="Albedo, normal, roughness, displacement maps"),
                            SubcategoryDef(id="surface_overlays", code="10.04.02", label_zh="纸张与颗粒叠加", label_en="Surface_Overlays", description="Paper grain, scratches, dust, bokeh overlays"),
                        ],
                    ),
                    SubcategoryDef(id="backgrounds", code="10.05", label_zh="背景底图", label_en="Backgrounds", description="Gradients, abstract backdrops, bokeh, minimal studio backgrounds"),
                    SubcategoryDef(id="wallpapers", code="10.06", label_zh="壁纸", label_en="Wallpapers", description="High-resolution desktop, ultrawide, and mobile wallpapers"),
                    SubcategoryDef(id="illustrations_ai", code="10.07", label_zh="插画与AI生图", label_en="Illustrations_AI", description="Digital illustrations, concept art, 3D renders, anime, AI-generated imagery"),
                    SubcategoryDef(id="ui_mockups", code="10.08", label_zh="UI与网页灵感", label_en="UI_Mockups", description="App/web UI mockups, dashboards, wireframes, component inspiration"),
                    SubcategoryDef(id="posters_graphics", code="10.09", label_zh="海报与平面排版", label_en="Posters_Graphics", description="Posters, banners, covers, typography layouts, branding graphics"),
                    SubcategoryDef(
                        id="cutouts_icons",
                        code="10.10",
                        label_zh="免扣元素与图标",
                        label_en="Cutouts_Icons",
                        description="Transparent PNG cutouts, stickers, logos, UI icons, badges, overlay elements",
                        keywords=["png", "icon", "logo", "cutout", "免扣", "图标"],
                        children=[
                            SubcategoryDef(id="png_cutouts", code="10.10.01", label_zh="透明免扣素材", label_en="PNG_Cutouts", description="Alpha-transparent isolated objects and elements"),
                            SubcategoryDef(id="ui_icons_logos", code="10.10.02", label_zh="图标与Logo", label_en="UI_Icons_Logos", description="App icons, brand logos, badges, glyphs"),
                        ],
                    ),
                    SubcategoryDef(id="memes_stickers", code="10.11", label_zh="表情包与贴纸", label_en="Memes_Stickers", description="Funny memes, reaction images, animated GIF chat stickers"),
                    SubcategoryDef(id="screenshots", code="10.12", label_zh="截图参考", label_en="Screenshots", description="Desktop/mobile captures, chat logs, web/code reference screenshots", path_template="{Category}/{Subpath}/{YYYY-MM}"),
                    SubcategoryDef(id="receipts_ids", code="10.13", label_zh="票据与证件", label_en="Receipts_IDs", description="Receipts, invoices, bills, ID cards, passports, bank cards, certificates", sensitive=True),
                ],
            ),
            CategoryDef(
                id="video_assets",
                code="20",
                domain="Motion",
                label_zh="视频素材",
                label_en="Video_Assets",
                description="Stock B-roll, VFX overlays, green-screen clips, screen recordings, reels",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="b_roll", code="20.01", label_zh="空镜与B-Roll", label_en="B_Roll", description="Scenic, city, nature, motion establishing shots and editing B-roll"),
                    SubcategoryDef(id="product_videos", code="20.02", label_zh="产品展示", label_en="Product_Videos", description="Commercial product showcases, unboxing, studio turntable clips"),
                    SubcategoryDef(
                        id="vfx_overlays",
                        code="20.03",
                        label_zh="特效与转场叠加",
                        label_en="VFX_Overlays",
                        description="Particles, light leaks, smoke, fire, transitions, alpha/black-bg overlays",
                        children=[
                            SubcategoryDef(id="particles_light", code="20.03.01", label_zh="粒子与光效", label_en="Particles_Light", description="Light leaks, sparks, bokeh, lens flare overlays"),
                            SubcategoryDef(id="transitions_mattes", code="20.03.02", label_zh="转场与遮罩", label_en="Transitions_Mattes", description="Luma mattes, wipes, glitch transitions"),
                        ],
                    ),
                    SubcategoryDef(id="green_screen", code="20.04", label_zh="绿幕抠像", label_en="Green_Screen", description="Chroma-key green or blue screen footage for compositing"),
                    SubcategoryDef(id="tutorials_screen", code="20.05", label_zh="录屏教程", label_en="Tutorials_Screen", description="Software demos, tutorials, coding captures, webinar recordings"),
                    SubcategoryDef(id="social_refs", code="20.06", label_zh="短视频参考", label_en="Social_Refs", description="Edited social media reels, ads, motion reference clips"),
                    SubcategoryDef(id="vertical_clips", code="20.07", label_zh="竖屏实拍", label_en="Vertical_Clips", description="Raw portrait/9:16 mobile footage for vertical editing"),
                    SubcategoryDef(id="raw_footage", code="20.08", label_zh="实拍原片", label_en="Raw_Footage", description="Unedited camera, drone, vlog, and event raw video clips", path_template="{Category}/{Subpath}/{YYYY-MM}"),
                    SubcategoryDef(id="film_clips", code="20.09", label_zh="影视动漫片段", label_en="Film_Clips", description="Movies, TV episodes, anime cuts, documentary reference clips"),
                ],
            ),
            CategoryDef(
                id="audio_assets",
                code="30",
                domain="Audio",
                label_zh="音频素材",
                label_en="Audio_Assets",
                description="Background music, short sound effects, narration, ambient soundscapes",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="bgm_music", code="30.01", label_zh="背景音乐BGM", label_en="BGM_Music", description="Background tracks, instrumental loops, songs, soundtrack cues"),
                    SubcategoryDef(
                        id="sfx",
                        code="30.02",
                        label_zh="短音效SFX",
                        label_en="SFX",
                        description="Short hits, whooshes, UI clicks, transitions, foley sound effects",
                        children=[
                            SubcategoryDef(id="sfx_ui", code="30.02.01", label_zh="UI交互音效", label_en="SFX_UI", description="Clicks, notifications, chimes, interface sounds"),
                            SubcategoryDef(id="sfx_foley", code="30.02.02", label_zh="转场与拟音", label_en="SFX_Foley", description="Whooshes, impacts, risers, foley effects"),
                        ],
                    ),
                    SubcategoryDef(id="voice_narration", code="30.03", label_zh="人声旁白与播客", label_en="Voice_Narration", description="Voiceovers, dialogue, interviews, podcasts, voice memos"),
                    SubcategoryDef(id="ambience", code="30.04", label_zh="环境底噪", label_en="Ambience", description="Rain, wind, cafe, city traffic, room tone ambient audio"),
                ],
            ),
            CategoryDef(
                id="design_resources",
                code="40",
                domain="Design",
                label_zh="设计工程与资源",
                label_en="Design_Resources",
                description="Editable PSD/vector files, fonts, LUTs, 3D assets, brushes, slide templates",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="psd_layered", code="40.01", label_zh="PSD分层源文件", label_en="PSD_Layered", description="PSD, PSB, layered mockup and poster source files"),
                    SubcategoryDef(id="vectors", code="40.02", label_zh="矢量AI与SVG", label_en="Vectors", description="AI, SVG, EPS editable vector icons, logos, illustrations"),
                    SubcategoryDef(id="fonts", code="40.03", label_zh="字体库", label_en="Fonts", description="TTF, OTF, WOFF, WOFF2, TTC typeface files"),
                    SubcategoryDef(id="luts", code="40.04", label_zh="调色LUT", label_en="LUTs", description="CUBE, 3DL, LOOK color grading LUT presets"),
                    SubcategoryDef(id="models_3d", code="40.05", label_zh="3D模型与工程", label_en="Models_3D", description="Blender, FBX, OBJ, GLB, GLTF, C4D, STL, USDZ 3D files"),
                    SubcategoryDef(id="brushes_presets", code="40.06", label_zh="笔刷与软件预设", label_en="Brushes_Presets", description="ABR brushes, ASL styles, ATN actions, MOGRT/PRFPSET/FFX/XMP presets"),
                    SubcategoryDef(id="presentation_templates", code="40.07", label_zh="演示PPT模板", label_en="Presentation_Templates", description="PPTX/KEY slide decks, pitch templates, keynote themes"),
                ],
            ),
            CategoryDef(
                id="docs_copy",
                code="50",
                domain="Docs",
                label_zh="文档与文案",
                label_en="Docs_Copy",
                description="Proposals, scripts/prompts, contracts, invoices, manuals, spreadsheets",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="proposals_reports", code="50.01", label_zh="方案与汇报", label_en="Proposals_Reports", description="Creative briefs, decks, proposals, project reports, plans"),
                    SubcategoryDef(id="contracts_quotes", code="50.02", label_zh="合同与报价", label_en="Contracts_Quotes", description="Contracts, NDAs, licensing agreements, quotations"),
                    SubcategoryDef(id="invoices_finance", code="50.03", label_zh="发票与财务", label_en="Invoices_Finance", description="PDF invoices, receipts, reimbursement sheets, tax documents", path_template="{Category}/{Subpath}/{YYYY}"),
                    SubcategoryDef(id="manuals_specs", code="50.04", label_zh="手册与参数资料", label_en="Manuals_Specs", description="Brand guidelines, product manuals, technical specs, datasheets"),
                    SubcategoryDef(id="notes_prompts", code="50.05", label_zh="笔记与Prompt文案", label_en="Notes_Prompts", description="Copywriting, video scripts, AI prompts, markdown study notes"),
                    SubcategoryDef(id="spreadsheets", code="50.06", label_zh="表格与清单", label_en="Spreadsheets", description="Excel workbooks, shot lists, asset trackers, budgets"),
                    SubcategoryDef(id="personal_sensitive", code="50.07", label_zh="个人敏感文档", label_en="Personal_Sensitive", description="ID scans, medical reports, tax IDs, sensitive personal records", sensitive=True),
                ],
            ),
            CategoryDef(
                id="code_packages",
                code="60",
                domain="Packages",
                label_zh="开发与归档",
                label_en="Code_Packages",
                description="Scripts, configs/datasets, asset bundles, installers, disk images, ebooks",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="scripts", code="60.01", label_zh="代码脚本", label_en="Scripts", description="Standalone source scripts, notebooks, workflows, shaders"),
                    SubcategoryDef(id="datasets", code="60.02", label_zh="数据与配置", label_en="Datasets", description="JSON, CSV, YAML, ComfyUI workflow configs, datasets"),
                    SubcategoryDef(id="asset_archives", code="60.03", label_zh="素材压缩包", label_en="Asset_Archives", description="ZIP, 7Z, RAR, TAR resource packs and archives"),
                    SubcategoryDef(id="installers", code="60.04", label_zh="软件安装包", label_en="Installers", description="EXE, MSI, MSIX, DMG, APK software/plugin installers"),
                    SubcategoryDef(id="disk_images", code="60.05", label_zh="系统镜像", label_en="Disk_Images", description="ISO, IMG, VHD disk images"),
                    SubcategoryDef(id="ebooks", code="60.06", label_zh="电子书与漫画", label_en="Ebooks", description="EPUB, MOBI, CBZ, CBR digital books, artbooks, comics"),
                ],
            ),
            CategoryDef(
                id="other",
                code="99",
                domain="Other",
                label_zh="其他",
                label_en="Other",
                description="Uncategorized or unrecognized files",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="misc", code="99.01", label_zh="未归类", label_en="Misc", description="General unrecognized files"),
                ],
            ),
        ],
    )


def para_jd_taxonomy() -> TaxonomyConfig:
    """PARA x Johnny.Decimal 3-4 level systematic disk hierarchy (10 Projects, 20 Areas, 30 Resources, 40 Archive)."""
    return TaxonomyConfig(
        version=3,
        preset="para_jd",
        categories=[
            CategoryDef(
                id="projects",
                code="10",
                domain="Projects",
                label_zh="10_项目",
                label_en="10_Projects",
                description="Active goal-bound projects, proposals, client work, and deliverables",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="active_projects",
                        code="11",
                        label_zh="11_进行中项目",
                        label_en="11_Active_Projects",
                        description="Current active project workspaces and documents",
                        children=[
                            SubcategoryDef(
                                id="proposals_briefs",
                                code="11.01",
                                label_zh="11.01_方案与提案",
                                label_en="11.01_Proposals_Briefs",
                                description="Project briefs, proposals, roadmaps, pitch decks",
                                keywords=["proposal", "brief", "方案", "提案", "汇报"],
                            ),
                            SubcategoryDef(
                                id="deliverables",
                                code="11.02",
                                label_zh="11.02_交付成品",
                                label_en="11.02_Deliverables",
                                description="Final exports, approved releases, delivery packages",
                                keywords=["final", "release", "终稿", "交付"],
                            ),
                            SubcategoryDef(
                                id="working_sources",
                                code="11.03",
                                label_zh="11.03_工程源文件",
                                label_en="11.03_Working_Sources",
                                description="Editable PSD, AI, Figma, Blender, Premiere source files",
                                keywords=["psd", "ai", "fig", "source", "源文件"],
                            ),
                        ],
                    ),
                    SubcategoryDef(
                        id="client_collaboration",
                        code="12",
                        label_zh="12_客户与合作",
                        label_en="12_Client_Collaboration",
                        description="Client agreements, quotations, and meeting records",
                        children=[
                            SubcategoryDef(
                                id="contracts_quotes",
                                code="12.01",
                                label_zh="12.01_合同与报价",
                                label_en="12.01_Contracts_Quotes",
                                description="Contracts, NDAs, service agreements, quotes",
                                keywords=["contract", "nda", "quote", "合同", "协议", "报价"],
                            ),
                            SubcategoryDef(
                                id="meetings_minutes",
                                code="12.02",
                                label_zh="12.02_会议与纪要",
                                label_en="12.02_Meetings_Minutes",
                                description="Meeting recordings, slide decks, minutes",
                                keywords=["meeting", "minutes", "会议", "纪要"],
                            ),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="areas",
                code="20",
                domain="Areas",
                label_zh="20_领域",
                label_en="20_Areas",
                description="Ongoing life & business responsibilities: finance, personal IDs, personal media",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="finance_billing",
                        code="21",
                        label_zh="21_财务与票据",
                        label_en="21_Finance_Billing",
                        description="Invoices, receipts, bank statements, tax records, budgets",
                        children=[
                            SubcategoryDef(
                                id="invoices_receipts",
                                code="21.01",
                                label_zh="21.01_发票与小票",
                                label_en="21.01_Invoices_Receipts",
                                description="Electronic fapiao, VAT invoices, shopping receipts, reimbursement bills",
                                path_template="{Category}/{Subpath}/{YYYY}",
                                keywords=["发票", "电子发票", "小票", "收据", "税额", "invoice", "receipt"],
                            ),
                            SubcategoryDef(
                                id="bank_tax",
                                code="21.02",
                                label_zh="21.02_银行与税务",
                                label_en="21.02_Bank_Tax",
                                description="Bank statements, tax filings, payroll records",
                                sensitive=True,
                                path_template="{Category}/{Subpath}/{YYYY}",
                                keywords=["银行", "对账单", "个税", "税单", "bank", "tax", "statement"],
                            ),
                            SubcategoryDef(
                                id="spreadsheets_budgets",
                                code="21.03",
                                label_zh="21.03_预算与报表",
                                label_en="21.03_Budgets_Sheets",
                                description="Excel budgets, financial trackers, KPI sheets",
                                keywords=["预算", "报表", "budget", "tracker"],
                            ),
                        ],
                    ),
                    SubcategoryDef(
                        id="personal_admin",
                        code="22",
                        label_zh="22_个人与行政",
                        label_en="22_Personal_Admin",
                        description="Identity documents, medical records, career profiles",
                        children=[
                            SubcategoryDef(
                                id="ids_certificates",
                                code="22.01",
                                label_zh="22.01_证件与证书",
                                label_en="22.01_IDs_Certificates",
                                description="National IDs, passports, driver licenses, diplomas, certificates",
                                sensitive=True,
                                keywords=["身份证", "护照", "驾照", "证书", "passport", "license"],
                            ),
                            SubcategoryDef(
                                id="medical_insurance",
                                code="22.02",
                                label_zh="22.02_医疗与保险",
                                label_en="22.02_Medical_Insurance",
                                description="Medical checkups, prescriptions, insurance policies",
                                sensitive=True,
                                keywords=["体检", "病历", "保单", "medical", "insurance"],
                            ),
                            SubcategoryDef(
                                id="career_resumes",
                                code="22.03",
                                label_zh="22.03_简历与求职",
                                label_en="22.03_Career_Resumes",
                                description="CVs, resumes, portfolios, offer letters",
                                keywords=["简历", "求职", "resume", "cv", "offer"],
                            ),
                        ],
                    ),
                    SubcategoryDef(
                        id="life_media",
                        code="23",
                        label_zh="23_生活影像",
                        label_en="23_Life_Media",
                        description="Personal camera photos, travel videos, and daily screenshots",
                        children=[
                            SubcategoryDef(
                                id="personal_photos",
                                code="23.01",
                                label_zh="23.01_日常与旅行照片",
                                label_en="23.01_Personal_Photos",
                                description="Camera & phone photos, portraits, travel, pets, food",
                                path_template="{Category}/{Subpath}/{YYYY}/{YYYY-MM}",
                            ),
                            SubcategoryDef(
                                id="personal_videos",
                                code="23.02",
                                label_zh="23.02_日常与旅行视频",
                                label_en="23.02_Personal_Videos",
                                description="Personal recorded videos, travel vlogs, family clips",
                                path_template="{Category}/{Subpath}/{YYYY}/{YYYY-MM}",
                            ),
                            SubcategoryDef(
                                id="screenshots",
                                code="23.03",
                                label_zh="23.03_屏幕截图",
                                label_en="23.03_Screenshots",
                                description="Desktop/mobile screenshots, chat logs, screen captures",
                                path_template="{Category}/{Subpath}/{YYYY-MM}",
                                keywords=["screenshot", "截屏", "屏幕截图", "snip"],
                            ),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="resources",
                code="30",
                domain="Resources",
                label_zh="30_资源库",
                label_en="30_Resources",
                description="Reusable creative assets, audio/video stock, design tools, knowledge base",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="visual_assets",
                        code="31",
                        label_zh="31_视觉素材",
                        label_en="31_Visual_Assets",
                        description="Reusable imagery, product shots, textures, illustrations, icons",
                        children=[
                            SubcategoryDef(
                                id="product_shots",
                                code="31.01",
                                label_zh="31.01_产品实拍",
                                label_en="31.01_Product_Shots",
                                description="Studio packshots, e-commerce product photos, object photography",
                            ),
                            SubcategoryDef(
                                id="backgrounds_textures",
                                code="31.02",
                                label_zh="31.02_背景与纹理",
                                label_en="31.02_Backgrounds_Textures",
                                description="Seamless textures, PBR maps, studio backdrops, wallpapers",
                                children=[
                                    SubcategoryDef(id="pbr_textures", code="31.02.01", label_zh="PBR贴图", label_en="PBR_Textures", description="PBR normal/albedo/roughness maps"),
                                    SubcategoryDef(id="wallpapers", code="31.02.02", label_zh="高清壁纸", label_en="Wallpapers", description="Desktop & mobile wallpapers"),
                                ],
                            ),
                            SubcategoryDef(
                                id="illustrations_ai",
                                code="31.03",
                                label_zh="31.03_插画与AI生图",
                                label_en="31.03_Illustrations_AI",
                                description="Digital art, concept illustrations, AI-generated imagery",
                            ),
                            SubcategoryDef(
                                id="ui_inspiration",
                                code="31.04",
                                label_zh="31.04_UI与设计灵感",
                                label_en="31.04_UI_Inspiration",
                                description="UI mockups, posters, branding references, moodboards",
                            ),
                            SubcategoryDef(
                                id="cutouts_icons",
                                code="31.05",
                                label_zh="31.05_免扣元素与图标",
                                label_en="31.05_Cutouts_Icons",
                                description="Transparent PNG cutouts, vector icons, logos, stickers",
                            ),
                        ],
                    ),
                    SubcategoryDef(
                        id="av_assets",
                        code="32",
                        label_zh="32_音视频素材",
                        label_en="32_AV_Assets",
                        description="B-roll footage, VFX overlays, background music, and SFX",
                        children=[
                            SubcategoryDef(id="b_roll_footage", code="32.01", label_zh="32.01_空镜与剪辑素材", label_en="32.01_BRoll_Footage", description="Stock B-roll, establishing shots, editing clips"),
                            SubcategoryDef(id="vfx_overlays", code="32.02", label_zh="32.02_特效与绿幕", label_en="32.02_VFX_Overlays", description="Particles, light leaks, green-screen chroma clips"),
                            SubcategoryDef(id="bgm_music", code="32.03", label_zh="32.03_音乐BGM", label_en="32.03_BGM_Music", description="Music tracks, instrumental loops, podcasts"),
                            SubcategoryDef(id="sfx", code="32.04", label_zh="32.04_短音效SFX", label_en="32.04_SFX", description="Short sound effects, UI clicks, whooshes, foley"),
                        ],
                    ),
                    SubcategoryDef(
                        id="design_tools",
                        code="33",
                        label_zh="33_设计资源工具",
                        label_en="33_Design_Tools",
                        description="Fonts, LUTs, 3D models, brushes, software presets",
                        children=[
                            SubcategoryDef(id="fonts", code="33.01", label_zh="33.01_字体库", label_en="33.01_Fonts", description="TTF, OTF, WOFF, WOFF2, TTC font files"),
                            SubcategoryDef(id="luts", code="33.02", label_zh="33.02_调色LUT", label_en="33.02_LUTs", description="CUBE, 3DL, LOOK color grading LUTs"),
                            SubcategoryDef(id="models_3d", code="33.03", label_zh="33.03_3D模型", label_en="33.03_Models_3D", description="Blender, FBX, OBJ, GLB, C4D 3D assets"),
                            SubcategoryDef(id="brushes_presets", code="33.04", label_zh="33.04_笔刷与预设", label_en="33.04_Brushes_Presets", description="ABR brushes, ASL styles, MOGRT/PRFPSET/LR presets"),
                        ],
                    ),
                    SubcategoryDef(
                        id="knowledge_library",
                        code="34",
                        label_zh="34_知识与开发",
                        label_en="34_Knowledge_Dev",
                        description="Study notes, ebooks, manuals, standalone scripts, datasets",
                        children=[
                            SubcategoryDef(id="study_notes", code="34.01", label_zh="34.01_学习笔记与论文", label_en="34.01_Study_Notes", description="Research papers, notes, whiteboards, slides"),
                            SubcategoryDef(id="ebooks", code="34.02", label_zh="34.02_电子书与漫画", label_en="34.02_Ebooks_Comics", description="EPUB, MOBI, CBZ, CBR books and comics"),
                            SubcategoryDef(id="manuals", code="34.03", label_zh="34.03_手册与技术资料", label_en="34.03_Manuals_Guides", description="Product manuals, datasheets, API guides"),
                            SubcategoryDef(id="scripts", code="34.04", label_zh="34.04_脚本与代码", label_en="34.04_Scripts_Code", description="Standalone scripts, notebooks, workflows"),
                            SubcategoryDef(id="datasets", code="34.05", label_zh="34.05_数据与配置", label_en="34.05_Datasets_Configs", description="JSON, CSV, YAML, SQLite datasets and configs"),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="archive",
                code="40",
                domain="Archive",
                label_zh="40_归档",
                label_en="40_Archive",
                description="Software installers, disk images, compressed archives, inactive history",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="software_packages",
                        code="41",
                        label_zh="41_软件与压缩包",
                        label_en="41_Software_Packages",
                        description="Installers, OS images, compressed bundles",
                        children=[
                            SubcategoryDef(id="installers", code="41.01", label_zh="41.01_软件安装包", label_en="41.01_Installers", description="EXE, MSI, MSIX, DMG, APK installers"),
                            SubcategoryDef(id="disk_images", code="41.02", label_zh="41.02_系统镜像", label_en="41.02_Disk_Images", description="ISO, IMG, VHD disk images"),
                            SubcategoryDef(id="archives", code="41.03", label_zh="41.03_压缩包归档", label_en="41.03_Archives", description="ZIP, 7Z, RAR, TAR archive bundles"),
                        ],
                    ),
                    SubcategoryDef(
                        id="cold_archive",
                        code="42",
                        label_zh="42_历史冷归档",
                        label_en="42_Cold_Archive",
                        description="Completed projects and stale files archived by year",
                        path_template="{Category}/{Subpath}/{YYYY}",
                        children=[
                            SubcategoryDef(id="completed_projects", code="42.01", label_zh="42.01_已完结项目", label_en="42.01_Completed_Projects", description="Archived completed projects"),
                            SubcategoryDef(id="stale_downloads", code="42.02", label_zh="42.02_过期下载归档", label_en="42.02_Stale_Downloads", description="Old untouched downloads moved to cold storage"),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="other",
                code="99",
                domain="Archive",
                label_zh="99_其他",
                label_en="99_Other",
                description="Uncategorized or unrecognized files",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="misc", code="99.01", label_zh="99.01_未归类", label_en="99.01_Misc", description="General unrecognized files"),
                ],
            ),
        ],
    )


def johnny_decimal_taxonomy() -> TaxonomyConfig:
    """Classic Johnny.Decimal 10-59 numeric disk system (3-level structured hierarchy)."""
    return TaxonomyConfig(
        version=3,
        preset="johnny_decimal",
        categories=[
            CategoryDef(
                id="jd_10_admin",
                code="10-19",
                domain="Admin",
                label_zh="10-19_行政与财务",
                label_en="10-19_Admin_Finance",
                description="Finance, legal contracts, personal identity & career administration",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="jd_11_finance",
                        code="11",
                        label_zh="11_财务与票据",
                        label_en="11_Finance",
                        children=[
                            SubcategoryDef(id="finance_invoices", code="11.01", label_zh="11.01_发票与收据", label_en="11.01_Invoices", path_template="{Category}/{Subpath}/{YYYY}"),
                            SubcategoryDef(id="bank_tax", code="11.02", label_zh="11.02_银行与税务", label_en="11.02_Banking_Tax", sensitive=True, path_template="{Category}/{Subpath}/{YYYY}"),
                            SubcategoryDef(id="spreadsheets", code="11.03", label_zh="11.03_账目与表格", label_en="11.03_Budgets_Sheets"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_12_legal",
                        code="12",
                        label_zh="12_法律与合同",
                        label_en="12_Legal",
                        children=[
                            SubcategoryDef(id="contracts", code="12.01", label_zh="12.01_合同协议", label_en="12.01_Contracts"),
                            SubcategoryDef(id="licenses_certs", code="12.02", label_zh="12.02_授权与资质", label_en="12.02_Licenses_Certs"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_13_personal",
                        code="13",
                        label_zh="13_个人与证件",
                        label_en="13_Personal",
                        children=[
                            SubcategoryDef(id="ids_certificates", code="13.01", label_zh="13.01_证件与护照", label_en="13.01_IDs_Passports", sensitive=True),
                            SubcategoryDef(id="personal_sensitive", code="13.02", label_zh="13.02_医疗与隐私", label_en="13.02_Health_Private", sensitive=True),
                            SubcategoryDef(id="resumes", code="13.03", label_zh="13.03_简历与求职", label_en="13.03_Career_Resumes"),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="jd_20_work",
                code="20-29",
                domain="Work",
                label_zh="20-29_工作与项目",
                label_en="20-29_Work_Projects",
                description="Reports, decks, specifications, deliverables, and data workbooks",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="jd_21_docs",
                        code="21",
                        label_zh="21_方案与汇报",
                        label_en="21_Proposals_Reports",
                        children=[
                            SubcategoryDef(id="work_reports", code="21.01", label_zh="21.01_工作汇报", label_en="21.01_Work_Reports"),
                            SubcategoryDef(id="meetings_notes", code="21.02", label_zh="21.02_会议纪要", label_en="21.02_Meeting_Notes"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_22_delivery",
                        code="22",
                        label_zh="22_产品与交付",
                        label_en="22_Deliverables",
                        children=[
                            SubcategoryDef(id="manuals", code="22.01", label_zh="22.01_说明书与规范", label_en="22.01_Manuals_Specs"),
                            SubcategoryDef(id="deliverables", code="22.02", label_zh="22.02_项目交付", label_en="22.02_Final_Deliverables"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_23_data",
                        code="23",
                        label_zh="23_数据与研发",
                        label_en="23_Data_Engineering",
                        children=[
                            SubcategoryDef(id="scripts", code="23.01", label_zh="23.01_脚本源码", label_en="23.01_Scripts"),
                            SubcategoryDef(id="notebooks", code="23.02", label_zh="23.02_笔记本", label_en="23.02_Notebooks"),
                            SubcategoryDef(id="datasets", code="23.03", label_zh="23.03_数据集", label_en="23.03_Datasets"),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="jd_30_media",
                code="30-39",
                domain="Media",
                label_zh="30-39_媒体与影像",
                label_en="30-39_Media_Visuals",
                description="Photos, screenshots, videos, and audio libraries",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="jd_31_photos",
                        code="31",
                        label_zh="31_摄影与图片",
                        label_en="31_Photos",
                        children=[
                            SubcategoryDef(id="camera_photos", code="31.01", label_zh="31.01_实拍照片", label_en="31.01_Camera_Photos", path_template="{Category}/{Subpath}/{YYYY}/{YYYY-MM}"),
                            SubcategoryDef(id="screenshots", code="31.02", label_zh="31.02_截图", label_en="31.02_Screenshots", path_template="{Category}/{Subpath}/{YYYY-MM}"),
                            SubcategoryDef(id="wallpapers", code="31.03", label_zh="31.03_壁纸与插画", label_en="31.03_Wallpapers_Art"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_32_videos",
                        code="32",
                        label_zh="32_视频影像",
                        label_en="32_Videos",
                        children=[
                            SubcategoryDef(id="personal_clips", code="32.01", label_zh="32.01_日常视频", label_en="32.01_Personal_Clips", path_template="{Category}/{Subpath}/{YYYY}/{YYYY-MM}"),
                            SubcategoryDef(id="screen_recordings", code="32.02", label_zh="32.02_录屏教程", label_en="32.02_Screen_Recordings"),
                            SubcategoryDef(id="b_roll_footage", code="32.03", label_zh="32.03_剪辑素材", label_en="32.03_BRoll_Footage"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_33_audio",
                        code="33",
                        label_zh="33_音频与音乐",
                        label_en="33_Audio",
                        children=[
                            SubcategoryDef(id="music", code="33.01", label_zh="33.01_音乐BGM", label_en="33.01_Music"),
                            SubcategoryDef(id="sfx", code="33.02", label_zh="33.02_音效SFX", label_en="33.02_SFX"),
                            SubcategoryDef(id="voice_podcasts", code="33.03", label_zh="33.03_播客语音", label_en="33.03_Podcasts_Voice"),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="jd_40_creative",
                code="40-49",
                domain="Creative",
                label_zh="40-49_创意与设计",
                label_en="40-49_Creative_Design",
                description="Editable design source files, fonts, LUTs, 3D models, brushes",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="jd_41_sources",
                        code="41",
                        label_zh="41_设计工程",
                        label_en="41_Design_Sources",
                        children=[
                            SubcategoryDef(id="source_files", code="41.01", label_zh="41.01_PSD与矢量", label_en="41.01_PSD_Vectors"),
                            SubcategoryDef(id="models_3d", code="41.02", label_zh="41.02_3D模型", label_en="41.02_Models_3D"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_42_assets",
                        code="42",
                        label_zh="42_设计资源",
                        label_en="42_Design_Assets",
                        children=[
                            SubcategoryDef(id="fonts", code="42.01", label_zh="42.01_字体库", label_en="42.01_Fonts"),
                            SubcategoryDef(id="luts", code="42.02", label_zh="42.02_调色LUT", label_en="42.02_LUTs"),
                            SubcategoryDef(id="brushes_presets", code="42.03", label_zh="42.03_笔刷与预设", label_en="42.03_Brushes_Presets"),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="jd_50_knowledge",
                code="50-59",
                domain="Knowledge",
                label_zh="50-59_知识与归档",
                label_en="50-59_Knowledge_Archive",
                description="Study notes, ebooks, installers, disk images, compressed archives",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(
                        id="jd_51_learning",
                        code="51",
                        label_zh="51_学习与阅读",
                        label_en="51_Learning_Reading",
                        children=[
                            SubcategoryDef(id="study_notes", code="51.01", label_zh="51.01_学习笔记", label_en="51.01_Study_Notes"),
                            SubcategoryDef(id="ebooks", code="51.02", label_zh="51.02_电子书与漫画", label_en="51.02_Ebooks_Comics"),
                        ],
                    ),
                    SubcategoryDef(
                        id="jd_52_packages",
                        code="52",
                        label_zh="52_软件与归档",
                        label_en="52_Packages_Archives",
                        children=[
                            SubcategoryDef(id="installers", code="52.01", label_zh="52.01_软件安装包", label_en="52.01_Installers"),
                            SubcategoryDef(id="disk_images", code="52.02", label_zh="52.02_系统镜像", label_en="52.02_Disk_Images"),
                            SubcategoryDef(id="archives", code="52.03", label_zh="52.03_压缩包", label_en="52.03_Archives"),
                        ],
                    ),
                ],
            ),
            CategoryDef(
                id="other",
                code="90-99",
                domain="Other",
                label_zh="90-99_其他",
                label_en="90-99_Other",
                description="Uncategorized or unrecognized files",
                path_template="{Category}/{Subpath}",
                subcategories=[
                    SubcategoryDef(id="misc", code="99.01", label_zh="99.01_未归类", label_en="99.01_Misc", description="General unrecognized files"),
                ],
            ),
        ],
    )


TAXONOMY_PRESETS = {
    "para_jd": para_jd_taxonomy,
    "asset_library": asset_library_taxonomy,
    "johnny_decimal": johnny_decimal_taxonomy,
    "general": default_taxonomy,
}


def list_taxonomy_presets() -> list[dict[str, str]]:
    """Return bilingual metadata for every built-in taxonomy preset."""
    return [
        {
            "id": "para_jd",
            "label_zh": "PARA × Johnny.Decimal 系统盘架构",
            "label_en": "PARA × Johnny.Decimal Systematic Disk",
            "description_zh": "10 项目 / 20 领域 / 30 资源 / 40 归档，3-4 级编号目录骨架，适合整盘长期治理。",
            "description_en": "10 Projects / 20 Areas / 30 Resources / 40 Archive 3-4 level numbered disk skeleton.",
            "levels": "3-4",
        },
        {
            "id": "asset_library",
            "label_zh": "创意资源素材库 (DAM)",
            "label_en": "Creative Asset Library (DAM)",
            "description_zh": "面向设计、影视、AIGC 创作者的 3 级素材分类体系（支持贴图/免扣/特效/音效细分）。",
            "description_en": "3-level creative DAM hierarchy tailored for design, video, audio, and AIGC assets.",
            "levels": "3",
        },
        {
            "id": "johnny_decimal",
            "label_zh": "Johnny.Decimal 10-59 编号体系",
            "label_en": "Johnny.Decimal 10-59 Numeric System",
            "description_zh": "经典 10-59 两位编号分区（行政财务、工作项目、媒体影像、创意设计、知识归档）。",
            "description_en": "Classic 10-59 numeric area hierarchy with predictable two-digit codes.",
            "levels": "3",
        },
        {
            "id": "general",
            "label_zh": "通用个人文件整理",
            "label_en": "General Personal Organizer",
            "description_zh": "简洁直观的 2 级分类结构（照片、视频、文档、设计、音频、电子书、代码、压缩包）。",
            "description_en": "Clean 2-level general-purpose folder taxonomy for personal files.",
            "levels": "2",
        },
    ]


def get_taxonomy_preset(preset_id: str) -> TaxonomyConfig:
    """Build a fresh TaxonomyConfig for the requested built-in preset ID."""
    key = (preset_id or "").strip().lower()
    factory = TAXONOMY_PRESETS.get(key)
    if factory is None:
        raise ValueError(f"Unknown taxonomy preset: {preset_id!r}. Allowed: {', '.join(TAXONOMY_PRESETS)}")
    return factory()


def resolve_preset_target(
    taxonomy: TaxonomyConfig,
    candidates: list[tuple[str, str]],
) -> tuple[str, str] | None:
    """Return the first (category_id, subcategory_id) pair present in `taxonomy` (recursively), or None."""
    for cat_id, sub_id in candidates:
        cat = taxonomy.get_category(cat_id)
        if cat is not None and cat.get_subcategory(sub_id) is not None:
            return cat.id, sub_id
    for _cat_id, sub_id in candidates:
        for cat in taxonomy.categories:
            if cat.get_subcategory(sub_id) is not None:
                return cat.id, sub_id
    return None


def _size_tier_label(size_bytes: int | None, lang: Language) -> str:
    if size_bytes is None:
        return "通用" if lang == "zh-CN" else "Any"
    if size_bytes < 100 * 1024:
        return "微小" if lang == "zh-CN" else "Tiny"
    if size_bytes < 5 * 1024 * 1024:
        return "小型" if lang == "zh-CN" else "Small"
    if size_bytes < 50 * 1024 * 1024:
        return "中型" if lang == "zh-CN" else "Medium"
    if size_bytes < 500 * 1024 * 1024:
        return "大型" if lang == "zh-CN" else "Large"
    return "超大" if lang == "zh-CN" else "Huge"


def _duration_tier_label(duration_sec: float | None, lang: Language) -> str:
    if duration_sec is None:
        return "通用" if lang == "zh-CN" else "Any"
    if duration_sec <= 6.0:
        return "极短" if lang == "zh-CN" else "Micro"
    if duration_sec <= 60.0:
        return "短片" if lang == "zh-CN" else "Short"
    if duration_sec <= 600.0:
        return "中等" if lang == "zh-CN" else "Medium"
    return "长片" if lang == "zh-CN" else "Long"


def _media_kind_label(media_kind: str | None, lang: Language) -> str:
    mk = (media_kind or "").strip().lower()
    if not mk:
        return "其他" if lang == "zh-CN" else "Other"
    if lang == "zh-CN":
        return {
            "photo": "图片",
            "raw": "RAW原片",
            "video": "视频",
            "document": "文档",
            "design": "设计",
            "audio": "音频",
            "ebook": "电子书",
            "code_data": "代码数据",
            "archive_installer": "归档安装",
            "other": "其他",
        }.get(mk, mk)
    return {
        "photo": "Photo",
        "raw": "RAW",
        "video": "Video",
        "document": "Document",
        "design": "Design",
        "audio": "Audio",
        "ebook": "Ebook",
        "code_data": "Code_Data",
        "archive_installer": "Archive_Installer",
        "other": "Other",
    }.get(mk, mk.title())


def _camera_label(meta: dict[str, Any], lang: Language) -> str:
    make = str(meta.get("make") or meta.get("exif_make") or "").strip()
    model = str(meta.get("model") or meta.get("exif_model") or "").strip()
    if make and model:
        if make.lower() in model.lower():
            return model
        return f"{make} {model}"
    if model:
        return model
    if make:
        return make
    return "未知设备" if lang == "zh-CN" else "Unknown_Camera"


def _apply_tokens(
    text: str,
    tokens: dict[str, str],
    captures: dict[str, str],
) -> str:
    rendered = text

    def _replace_regex_token(match: re.Match[str]) -> str:
        group_name = match.group(1)
        fallback_key = match.group(2)
        val = captures.get(group_name, "")
        if val:
            return sanitize_path_segment(str(val), fallback="")
        if fallback_key:
            # Allow fallback to another known token (case-insensitive) or literal string
            for tk, tv in tokens.items():
                if tk.lower() == fallback_key.lower():
                    return tv
            return sanitize_path_segment(fallback_key, fallback="")
        return ""

    rendered = _REGEX_TOKEN_RE.sub(_replace_regex_token, rendered)
    for key, value in tokens.items():
        rendered = rendered.replace("{" + key + "}", value)
    return rendered


def render_destination_path(
    dest_root: Path,
    taxonomy: TaxonomyConfig,
    category_id: str | None,
    subcategory_id: str | None,
    original_name: str,
    ext: str,
    *,
    lang: Language = "zh-CN",
    captured_at: str | None = None,
    mtime_ns: int | None = None,
    suggested_filename: str | None = None,
    force_rename: bool | None = None,
    topic: str | None = None,
    metadata: dict[str, Any] | None = None,
    is_project_dir: bool = False,
    captures: dict[str, str] | None = None,
    tags: list[str] | None = None,
    source_path: str | None = None,
    size_bytes: int | None = None,
    duration_sec: float | None = None,
    media_kind: str | None = None,
    template_override: str | None = None,
    rename_template_override: str | None = None,
) -> Path:
    """Render the target path (before collision numbering) using category/subcategory/rule templates."""
    cat, sub = taxonomy.resolve(category_id, subcategory_id)
    lineage = taxonomy.get_node_lineage(cat.id, sub.id)

    inherited_template: str | None = None
    for node in reversed(lineage):
        if node.path_template:
            inherited_template = node.path_template
            break
    template = (
        (template_override or "").strip()
        or inherited_template
        or cat.path_template
        or "{Category}/{Subcategory}"
    )

    dt = parse_iso_datetime(captured_at)
    if dt is None and mtime_ns:
        dt = datetime.fromtimestamp(mtime_ns / 1e9)
    if dt is None:
        dt = datetime.now()

    norm_ext = normalize_ext(ext)
    ext_token = norm_ext.lstrip(".").upper() or "NOEXT"

    meta = metadata or {}
    orient_raw = str(meta.get("orientation") or "").lower()
    orient_map_zh = {
        "landscape": "横屏",
        "horizontal": "横屏",
        "portrait": "竖屏",
        "vertical": "竖屏",
        "square": "方形",
        "ultrawide": "超宽屏",
    }
    orient_val = (
        orient_map_zh.get(orient_raw, orient_raw or ("通用" if lang == "zh-CN" else "Any"))
        if lang == "zh-CN"
        else (orient_raw or "Any")
    )
    res_val = str(meta.get("resolution_tier") or ("通用" if lang == "zh-CN" else "Any"))

    eff_size = size_bytes if size_bytes is not None else meta.get("size_bytes")
    eff_dur = duration_sec if duration_sec is not None else meta.get("duration_sec")
    eff_kind = media_kind or meta.get("media_kind")
    parent_name = ""
    if source_path:
        parent_name = Path(source_path).parent.name
    if not parent_name:
        parent_name = "根目录" if lang == "zh-CN" else "Root"

    primary_tag = next((str(t).strip() for t in (tags or []) if str(t).strip()), "") or sub.label(lang)
    stem_val = Path(original_name).stem or "file"
    subpath_segments = [sanitize_path_segment(node.label(lang), fallback=node.id) for node in lineage]
    subpath_val = "/".join(subpath_segments)

    quarter = f"Q{(dt.month - 1) // 3 + 1}"
    domain_val = cat.domain or cat.label(lang)
    code_val = sub.code or cat.code or sub.id

    tokens: dict[str, str] = {
        "Domain": sanitize_path_segment(domain_val, fallback=cat.id),
        "Code": sanitize_path_segment(code_val, fallback=sub.id),
        "Category": sanitize_path_segment(cat.label(lang), fallback=cat.id),
        "Subcategory": sanitize_path_segment(sub.label(lang), fallback=sub.id),
        "Subpath": subpath_val,
        "YYYY": f"{dt.year:04d}",
        "MM": f"{dt.month:02d}",
        "DD": f"{dt.day:02d}",
        "YYYY-MM": f"{dt.year:04d}-{dt.month:02d}",
        "Quarter": quarter,
        "Ext": sanitize_path_segment(ext_token, fallback="FILE"),
        "Topic": sanitize_path_segment(topic or sub.label(lang), fallback=sub.id),
        "Orientation": sanitize_path_segment(orient_val, fallback="Any"),
        "Resolution": sanitize_path_segment(res_val, fallback="Any"),
        "SizeTier": sanitize_path_segment(_size_tier_label(eff_size, lang), fallback="Any"),
        "DurationTier": sanitize_path_segment(_duration_tier_label(eff_dur, lang), fallback="Any"),
        "Camera": sanitize_path_segment(_camera_label(meta, lang), fallback="Camera"),
        "Parent": sanitize_path_segment(parent_name, fallback="Root"),
        "MediaKind": sanitize_path_segment(_media_kind_label(eff_kind, lang), fallback="Other"),
        "PrimaryTag": sanitize_path_segment(primary_tag, fallback=sub.id),
        "Stem": sanitize_path_segment(stem_val, fallback="file"),
    }
    cap_map = {str(k): str(v) for k, v in (captures or {}).items() if v is not None}

    expanded_template = _apply_tokens(template.replace("\\", "/"), tokens, cap_map)
    rel_parts: list[str] = []
    for raw_part in expanded_template.split("/"):
        part = raw_part.strip()
        if not part or part in (".", ".."):
            continue
        safe_part = sanitize_path_segment(part, fallback="folder")
        if safe_part in (".", ".."):
            continue
        rel_parts.append(safe_part)

    should_rename = (
        force_rename
        if force_rename is not None
        else taxonomy.is_rename_enabled(cat.id, sub.id)
    )
    if is_project_dir:
        final_name = sanitize_path_segment(original_name, fallback="project")
    elif rename_template_override and rename_template_override.strip():
        rendered_rename = _apply_tokens(rename_template_override.strip(), tokens, cap_map)
        final_name = sanitize_filename(rendered_rename, norm_ext, fallback=stem_val)
    elif should_rename and suggested_filename:
        final_name = sanitize_filename(suggested_filename, norm_ext, fallback=stem_val)
    else:
        # Preserve original filename unless illegal NTFS chars appear.
        final_name = original_name

    target_dir = dest_root.joinpath(*rel_parts) if rel_parts else dest_root
    return target_dir / final_name
