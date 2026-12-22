"""Markdown skill packs under `.zhengli/skills/` with lazy on-demand loading."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

BUILTIN_SKILLS: dict[str, str] = {
    "invoice-reconcile": """---
name: invoice-reconcile
description: 财务发票、收据、费用清单与报销台账的批量提炼、精确求和及报表导出规范。
---
# 发票与财务台账对账流程

当用户要求整理、统计或核对多张发票、收据、账单或报销表时，严格遵循以下步骤：
1. 如涉及多个步骤，先调用 `update_task_plan` 建立清晰步骤清单。
2. 先用 `search_files` 定位候选 PDF / 图片 / Excel / CSV 文件；涉及敏感证件或个人银行流水文件且被拦截时，暂停读取等待用户单次授权。
3. **Excel / CSV 台账**：优先调用 `query_spreadsheet` 按列过滤并让 Python 做 `sum`/`avg`/`count` 分组统计，绝不心算。
4. **多份单张发票（PDF/图片/扫描件）**：调用 `batch_extract_files`，字段建议包含 `["日期", "商家或收款方", "发票号或单据号", "类别", "含税金额", "税额"]`，并由返回结果里的 `numeric_summary` 获取精确合计。
5. 需要导出成果时，调用 `propose_write_report` 生成 `.csv` 或 `.md` 核对报表供用户确认。
""",
    "contract-review": """---
name: contract-review
description: 合同、协议文本的条款排查、风险摘要与多版本差异逐条对比规范。
---
# 合同审查与版本对比规范

1. 使用 `search_files` 或 `search_inside_files` 定位合同正本与修订版本。
2. 若需比较两版合同，必须先调用 `compare_documents(ref_a, ref_b)` 获得精准 `unified_diff` 行级变更，再针对变更周边页码/段落调用 `read_document` 读取上下文原文。
3. 重点核查并明确标出页码/条款出处 `[cite]`：
   - 标的金额、付款节点与发票开具条件；
   - 交付周期、验收标准与违约金/赔偿上限；
   - 知识产权归属、保密义务、单方解约与争议管辖。
4. 如用户要求将修订建议落盘，可用 `propose_write_report` 输出审查清单，或用 `propose_edit_text_file` 对 Markdown/TXT 草案生成 Diff 补丁确认卡。
""",
    "media-asset-audit": """---
name: media-asset-audit
description: 全盘图片、视频、PSD/SVG 设计素材的空间盘点、特征筛选与批量归档提案规范。
---
# 素材库盘点与系统归档规范

1. 先调用 `aggregate_library(group_by="volume", top_largest=10, include_duplicates=True)` 或按 `media_kind`/`resolution_tier` 获取零幻觉磁盘分布。
2. 需要按横竖屏（`orientation`）、分辨率（`4k`/`8k`）、透明通道（`has_alpha`）或标签挑图时，调用 `search_files` 精确过滤；对需要看内容的重点图片/设计稿按需调用 `inspect_visual`。
3. 如需调整素材分类标签或按维度生成整理方案：
   - 仅补充标签/分类 → 调用 `propose_metadata_update`；
   - 精准移动/改名特定文件 → 调用 `propose_file_operations`（默认保留 `mtime`/`ctime`）；
   - 对整块硬盘/目录套用多层级策略 → 调用 `propose_organize_strategy`；
   - 沉淀长期规则 → 调用 `propose_create_rule`。
""",
    "folder-knowledge-brief": """---
name: folder-knowledge-brief
description: 对已扫描或临时挂载的目录进行资料结构梳理、核心内容提炼与目录级简报输出。
---
# 目录知识简报梳理规范

1. 先调用 `list_volumes_and_folders(directory=...)` 盘清目标目录的一级结构与文件分布。
2. 对核心文档/代码说明（README、方案文档、重点 PDF/Word/PPT）分批使用 `read_document` 或 `batch_extract_files` 提取主旨，避免盲目通读超长二进制或无关文件。
3. 输出结构化简报：目录定位与体量概览 -> 按主题分类的核心资料表（附 `[1]` 可点击引用与离线盘提示） -> 缺失或冗余资料提醒。
4. 如用户希望将目录简报保存为 `INDEX.md` 等说明文档，通过 `propose_write_report` 生成待确认卡片。
""",
}

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)


def ensure_builtin_skills(skills_dir: Path) -> None:
    """Seed built-in skills if missing without overwriting user modifications."""
    skills_dir.mkdir(parents=True, exist_ok=True)
    for stem, content in BUILTIN_SKILLS.items():
        target = skills_dir / f"{stem}.md"
        if not target.exists():
            target.write_text(content.strip() + "\n", encoding="utf-8")


def _parse_skill_file(path: Path) -> tuple[str, str, str]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    name = path.stem
    desc = ""
    body = raw
    m = _FRONTMATTER_RE.match(raw)
    if m:
        meta_raw, body = m.group(1), m.group(2)
        try:
            meta = yaml.safe_load(meta_raw) or {}
            if isinstance(meta, dict):
                name = str(meta.get("name") or name).strip()
                desc = str(meta.get("description") or "").strip()
        except yaml.YAMLError:
            pass
    if not desc:
        for ln in body.splitlines():
            clean = ln.strip().lstrip("#").strip()
            if clean:
                desc = clean[:120]
                break
    return name, desc, body.strip()


def list_skills(skills_dir: Path) -> list[dict[str, str]]:
    ensure_builtin_skills(skills_dir)
    out: list[dict[str, str]] = []
    for fp in sorted(skills_dir.glob("*.md"), key=lambda p: p.name.lower()):
        try:
            name, desc, _ = _parse_skill_file(fp)
            out.append({"name": name, "description": desc, "file": fp.name, "path": str(fp)})
        except OSError:
            continue
    return out


def render_skills_catalog(skills_dir: Path, *, max_chars: int = 900) -> str:
    skills = list_skills(skills_dir)
    if not skills:
        return ""
    lines = ["[可用专业技能包（命中场景时再调用 `load_skill` 按需加载）]"]
    used = len(lines[0])
    for s in skills:
        entry = f"- `{s['name']}`: {s['description']}"
        if used + len(entry) + 1 > max_chars:
            break
        lines.append(entry)
        used += len(entry) + 1
    return "\n".join(lines) if len(lines) > 1 else ""


def load_skill_content(skills_dir: Path, name: str, *, max_chars: int = 6000) -> dict[str, Any]:
    ensure_builtin_skills(skills_dir)
    target_key = (name or "").strip().lower()
    if not target_key:
        return {"ok": False, "error": "缺少技能名称 name。"}

    for fp in sorted(skills_dir.glob("*.md"), key=lambda p: p.name.lower()):
        try:
            s_name, s_desc, s_body = _parse_skill_file(fp)
        except OSError:
            continue
        if s_name.lower() == target_key or fp.stem.lower() == target_key:
            truncated = len(s_body) > max_chars
            return {
                "ok": True,
                "name": s_name,
                "description": s_desc,
                "path": str(fp),
                "content": s_body[:max_chars] + ("\n... [技能文本已截断]" if truncated else ""),
            }
    available = [s["name"] for s in list_skills(skills_dir)]
    return {"ok": False, "error": f"未找到技能 '{name}'，可用技能：{available}"}
