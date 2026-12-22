"""Dynamic long-term user memory extraction and compact system-prompt rendering."""

from __future__ import annotations

import json
import re

from zhengli.ai.client import LocalAIClient
from zhengli.db.database import Database

_MEMORY_SYSTEM_PROMPT = (
    "你是本地文件整理助手的记忆提炼模块。请从下面这一轮用户与助手对话中，"
    "提炼 0~3 条【长期有效、可跨会话复用的稳定事实或个人偏好】（例如：某块硬盘的用途、偏好的分类维度、命名规则、常用导出格式、常用目录）。\n"
    "严格禁止记录：一次性的临时查询需求、具体数值统计结果、密码/身份证号/银行卡/密钥等敏感隐私信息。\n"
    "请严格只输出 JSON：{\"memories\":[{\"key\":\"英文或短下划线键\",\"category\":\"disk|naming|preference|workflow\",\"content\":\"不超过60字的简明中文事实\"}]}；"
    "如果没有值得长期记住的新信息，输出 {\"memories\":[]}。"
)

_SENSITIVE_MEM_RE = re.compile(
    r"(密码|密钥|私钥|银行卡|信用卡|身份证|护照|token|secret|password|api_key)",
    re.IGNORECASE,
)


def render_memory_section(db: Database, *, max_chars: int = 1200) -> str:
    """Format persisted dynamic memories as a compact system-prompt section (never appended to chat)."""
    try:
        items = db.list_agent_memories(limit=24)
    except Exception:
        return ""
    if not items:
        return ""

    lines: list[str] = ["[用户长期偏好记忆（动态注入，仅作背景参考）]"]
    used = len(lines[0])
    for m in items:
        entry = f"- ({m.get('category', 'general')}) {m.get('mem_key', '')}: {m.get('content', '')}"
        if used + len(entry) + 1 > max_chars:
            break
        lines.append(entry)
        used += len(entry) + 1
    return "\n".join(lines) if len(lines) > 1 else ""


def _parse_memories_json(raw: str) -> list[dict[str, str]]:
    text = (raw or "").strip()
    if not text:
        return []
    # Strip fenced markdown json block if present
    fenced = re.search(r"\{.*\}", text, re.DOTALL)
    if fenced:
        text = fenced.group(0)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return []
    raw_list = obj.get("memories") if isinstance(obj, dict) else []
    if not isinstance(raw_list, list):
        return []
    out: list[dict[str, str]] = []
    for entry in raw_list[:3]:
        if not isinstance(entry, dict):
            continue
        key = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]", "_", str(entry.get("key") or "").strip())[:64].strip("_")
        content = str(entry.get("content") or "").strip()[:160]
        cat = str(entry.get("category") or "general").strip().lower()
        if cat not in ("disk", "naming", "preference", "workflow", "general"):
            cat = "general"
        if not key or not content:
            continue
        if _SENSITIVE_MEM_RE.search(key) or _SENSITIVE_MEM_RE.search(content):
            continue
        out.append({"key": key, "category": cat, "content": content})
    return out


def extract_and_update_memory(
    db: Database,
    client: LocalAIClient,
    session_id: str,
    user_text: str,
    assistant_text: str,
) -> int:
    """Silently extract durable user preferences after a turn and store in SQLite."""
    u_clean = (user_text or "").strip()
    a_clean = (assistant_text or "").strip()
    if len(u_clean) < 4 or not a_clean:
        return 0
    # Skip trivial error responses
    if a_clean.startswith(("（已停止生成）", "未能生成有效回复", "本地模型调用异常")):
        return 0

    user_prompt = f"用户提问：\n{u_clean[:1200]}\n\n助手回复摘要：\n{a_clean[:1500]}"
    try:
        model = client._pick_model(has_images=False)
        raw = client._call_raw(_MEMORY_SYSTEM_PROMPT, user_prompt, [], model, max_tokens=320)
    except Exception:
        return 0

    memories = _parse_memories_json(raw)
    if not memories:
        return 0

    saved = 0
    for mem in memories:
        try:
            db.upsert_agent_memory(
                mem["key"],
                mem["content"],
                category=mem["category"],
                source_session_id=session_id,
                max_entries=24,
            )
            saved += 1
        except Exception:
            continue
    return saved
