"""Bilingual 32K context token estimation and automatic history compaction."""

from __future__ import annotations

import math
from typing import Any

from zhengli.ai.client import LocalAIClient
from zhengli.db.database import Database

_COMPACT_SYSTEM_PROMPT = (
    "你是对话上下文压缩专家。请把提供的历史对话浓缩为精炼、高密度的中文结构化摘要。\n"
    "必须保留：1) 用户核心目标与已确定的筛选/分类约束；2) 涉及的确切文件路径、硬盘卷标和数字统计结果；3) 已生成或已执行的提案结论。\n"
    "省略闲聊措辞与冗长过渡句，总字数控制在 500 字以内。"
)


def estimate_tokens(text: str) -> int:
    """Estimate LLM tokens for mixed CJK + English/ASCII text cleanly with 0 dependencies."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f")
    other = len(text) - cjk
    return max(1, math.ceil(cjk / 1.35 + other / 3.8))


def get_active_messages_after_compaction(
    session: dict[str, Any],
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    boundary_id = str(session.get("compacted_before_msg_id") or "").strip()
    if not boundary_id:
        return list(messages)
    for idx, msg in enumerate(messages):
        if msg.get("id") == boundary_id:
            return list(messages[idx + 1 :])
    return list(messages)


def compute_session_context_stats(
    session: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    system_prompt_chars: int = 1800,
    context_window: int = 32768,
    compact_ratio: float = 0.75,
) -> dict[str, Any]:
    active = get_active_messages_after_compaction(session, messages)
    summary = str(session.get("summary_text") or "")
    used = estimate_tokens(summary) + max(200, int(system_prompt_chars / 2.2))
    for msg in active:
        used += estimate_tokens(str(msg.get("content") or ""))
        if msg.get("reasoning_content"):
            used += min(400, estimate_tokens(str(msg["reasoning_content"])))
        if msg.get("trace"):
            used += min(600, len(msg["trace"]) * 45)
        used += 8  # message framing overhead

    win = max(4096, int(context_window or 32768))
    ratio = round(min(1.5, used / win), 4)
    threshold_tokens = int(win * float(compact_ratio or 0.75))
    return {
        "used_tokens": used,
        "context_window": win,
        "ratio": ratio,
        "threshold_tokens": threshold_tokens,
        "compacted": bool(summary),
        "active_messages": len(active),
        "total_messages": len(messages),
        "needs_compaction": bool(used >= threshold_tokens and len(active) > 6),
    }


def _fallback_summarize(existing_summary: str, dropped_msgs: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    if existing_summary.strip():
        parts.append(existing_summary.strip()[:500])
    for m in dropped_msgs:
        role_label = "用户" if m.get("role") == "user" else "助手"
        snippet = str(m.get("content") or "").strip().replace("\n", " ")[:140]
        if snippet:
            parts.append(f"- {role_label}: {snippet}")
    return "\n".join(parts[-14:])[:1400]


def compact_session_history(
    db: Database,
    client: LocalAIClient | None,
    session_id: str,
    *,
    keep_recent: int = 6,
    context_window: int = 32768,
    compact_ratio: float = 0.75,
) -> dict[str, Any]:
    """Compress older conversation messages into `agent_sessions.summary_text`."""
    session = db.get_agent_session(session_id)
    if not session:
        raise FileNotFoundError(f"会话不存在：{session_id}")

    all_msgs = db.list_agent_messages(session_id, limit=400)
    active = get_active_messages_after_compaction(session, all_msgs)
    keep = max(2, int(keep_recent))
    if len(active) <= keep:
        stats = compute_session_context_stats(
            session, all_msgs, context_window=context_window, compact_ratio=compact_ratio
        )
        return {"ok": True, "compacted_count": 0, "summary_text": session.get("summary_text", ""), "context_stats": stats}

    to_compress = active[:-keep]
    boundary_id = str(to_compress[-1]["id"])
    existing_summary = str(session.get("summary_text") or "").strip()

    transcript_lines: list[str] = []
    if existing_summary:
        transcript_lines.append(f"[已有早期摘要]\n{existing_summary}\n")
    for m in to_compress:
        role_label = "用户" if m.get("role") == "user" else "助手"
        transcript_lines.append(f"{role_label}：{str(m.get('content') or '')[:900]}")

    new_summary = ""
    if client is not None:
        try:
            model = client._pick_model(has_images=False)
            raw = client._call_raw(
                _COMPACT_SYSTEM_PROMPT,
                "\n\n".join(transcript_lines)[:12000],
                [],
                model,
                max_tokens=750,
            )
            new_summary = (raw or "").strip()[:1600]
        except Exception:
            new_summary = ""

    if not new_summary:
        new_summary = _fallback_summarize(existing_summary, to_compress)

    updated = (
        db.update_agent_session(
            session_id,
            summary_text=new_summary,
            compacted_before_msg_id=boundary_id,
        )
        or session
    )
    stats = compute_session_context_stats(
        updated, all_msgs, context_window=context_window, compact_ratio=compact_ratio
    )
    return {
        "ok": True,
        "compacted_count": len(to_compress),
        "summary_text": new_summary,
        "context_stats": stats,
    }
