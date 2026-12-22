"""Multi-step streaming Local File Agent Harness runner powered by Strata."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any

from zhengli.ai.client import LocalAIClient
from zhengli.config import ConfigStore
from zhengli.db.database import Database
from zhengli.harness.compaction import (
    compact_session_history,
    compute_session_context_stats,
    get_active_messages_after_compaction,
)
from zhengli.harness.memory import extract_and_update_memory, render_memory_section
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.skills import ensure_builtin_skills, render_skills_catalog
from zhengli.harness.tools import ToolContext, ToolRegistry, execute_external_mcp_tool
from zhengli.harness.types import HarnessRunResult

MAX_TOOL_OUTPUT_CHARS = 6000
CONTEXT_PRUNE_CHAR_BUDGET = 42000


def _build_system_prompt(
    scope: ScopeGuard,
    mode: str,
    *,
    memory_section: str = "",
    skills_catalog: str = "",
    summary_text: str = "",
) -> str:
    attached = [str(p) for p in scope.attached_paths()]
    vols = [
        f"{v.get('label') or v['volume_id']}({v.get('last_mount_letter') or '-'}, {'在线' if v.get('is_online') else '离线'})"
        for v in scope.db.list_volumes()
    ]
    mode_hint = (
        "当前为【深度分析】模式：可多步深读与跨文件推理验证。"
        if mode == "deep"
        else "当前为【快速模式】：尽量合并查询、以最少步骤准确作答。"
    )
    sections = [
        "你是 Zhengli（整理）内置的本地文件分析与资源管理专家，运行在完全离线的本机环境。\n"
        f"{mode_hint}\n\n"
        "核心守则（务必严格遵守）：\n"
        "1. **证据驱动，绝不编造**：所有文件名、路径、金额、数量、大小、日期与文件内容都必须来自工具返回；未确认的细节务必先调用工具核实。\n"
        "2. **确定性计算优先**：遇到磁盘空间统计、大文件排行、分类汇总请调用 `aggregate_library`；遇到 Excel/CSV 表格筛选与金额求和请调用 `query_spreadsheet`；面对批量多份发票/合同/图片提炼时调用 `batch_extract_files`，严禁口算或估算数值。\n"
        "3. **分层深读与任务计划**：先用 `search_files` / `list_volumes_and_folders` 定位，再对目标文件按需调用 `read_document`、`search_inside_files`、`compare_documents` 或 `inspect_visual`；复杂多步任务可调用 `update_task_plan` 展示实时进度。\n"
        "4. **出处标注**：回答中使用 Markdown，并在引用事实后面标注与工具返回 `cite` 编号对应的角标如 `[1]`、`[2]`；若文件位于离线盘，明确提示其所在硬盘名称。\n"
        "5. **写操作只生成提案**：当用户明确要求移动、重命名、复制、建目录、移入隔离区、更新标签/分类、导出报告、编辑文本文件、新建规则或生成整理策略时，调用对应的 `propose_*` 工具生成确认卡片，严禁假装已经改动磁盘；永远不要要求永久硬删除文件。\n"
        "6. **敏感隔离尊重**：若工具返回 `sensitive_locked`，立即如实告知用户并在回答中提醒其在界面点击「本次会话授权读取」。\n\n"
        f"当前已登记硬盘：{', '.join(vols) if vols else '暂无硬盘记录'}\n"
        f"当前会话额外挂载目录/文件：{', '.join(attached) if attached else '无'}"
    ]
    if memory_section:
        sections.append(memory_section)
    if skills_catalog:
        sections.append(skills_catalog)
    if summary_text.strip():
        sections.append(f"[早期已压缩对话历史摘要]\n{summary_text.strip()}")
    return "\n\n".join(sections) + "\n"


def _prune_context_messages(messages: list[dict[str, Any]], budget_chars: int = CONTEXT_PRUNE_CHAR_BUDGET) -> None:
    """Trim old bulky tool outputs in-place while preserving system prompt & recent turns."""
    def _total_chars() -> int:
        return sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)

    if _total_chars() <= budget_chars:
        return
    # Protect messages[0] (system) and the last 4 messages
    cutoff = max(1, len(messages) - 4)
    for idx in range(1, cutoff):
        m = messages[idx]
        if m.get("role") == "tool":
            c = str(m.get("content") or "")
            if len(c) > 400:
                m["content"] = c[:320] + "\n... [早期工具详细输出已折叠以节省上下文]"
                if _total_chars() <= budget_chars:
                    return


def _summarize_args(args: dict[str, Any]) -> str:
    if not args:
        return ""
    compact = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    return compact[:120] + ("..." if len(compact) > 120 else "")


class HarnessRunner:
    """Orchestrates multi-step Strata tool loops with streaming SSE callbacks & cancel support."""

    def __init__(
        self,
        config_store: ConfigStore,
        db: Database,
        engine: Any = None,
        registry: ToolRegistry | None = None,
        mcp_manager: Any = None,
    ) -> None:
        self.config_store = config_store
        self.db = db
        self.engine = engine
        self.registry = registry or ToolRegistry()
        self.mcp_manager = mcp_manager
        self._cancel_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}

    def cancel(self, session_id: str) -> bool:
        with self._cancel_lock:
            ev = self._cancel_events.get(session_id)
            if ev is not None:
                ev.set()
                return True
        return False

    def _register_cancel(self, session_id: str) -> threading.Event:
        with self._cancel_lock:
            ev = threading.Event()
            self._cancel_events[session_id] = ev
            return ev

    def _clear_cancel(self, session_id: str, ev: threading.Event) -> None:
        with self._cancel_lock:
            if self._cancel_events.get(session_id) is ev:
                self._cancel_events.pop(session_id, None)

    def regenerate_last_turn(
        self,
        session_id: str,
        *,
        mode: str | None = None,
        emit: Callable[[dict[str, Any]], None] | None = None,
    ) -> HarnessRunResult:
        """Delete the latest assistant response (and its pending proposals) and rerun the last user message."""
        msgs = self.db.list_agent_messages(session_id, limit=200)
        if not msgs:
            raise ValueError("当前会话暂无可重新生成的对话。")
        if msgs[-1]["role"] == "assistant":
            last_asst = msgs[-1]
            self.db.delete_pending_proposals_for_message(last_asst["id"])
            self.db.delete_agent_message(last_asst["id"])
            msgs = self.db.list_agent_messages(session_id, limit=200)
        last_user = next((m for m in reversed(msgs) if m["role"] == "user"), None)
        if not last_user:
            raise ValueError("未找到上一条用户提问，无法重新生成。")
        self.db.delete_agent_message(last_user["id"])
        return self.run_turn(session_id, str(last_user["content"] or ""), mode=mode, emit=emit)

    def run_turn(
        self,
        session_id: str,
        user_message: str,
        *,
        mode: str | None = None,
        emit: Callable[[dict[str, Any]], None] | None = None,
    ) -> HarnessRunResult:
        def _emit(ev_type: str, **data: Any) -> None:
            if emit is not None:
                emit({"type": ev_type, **data})

        session = self.db.get_agent_session(session_id)
        if not session:
            raise ValueError(f"会话不存在：{session_id}")

        clean_mode = "deep" if (mode or session.get("mode")) == "deep" else "fast"
        if mode and mode != session.get("mode"):
            session = self.db.update_agent_session(session_id, mode=clean_mode) or session

        if not (session.get("title") or "").strip():
            auto_title = user_message.strip().splitlines()[0][:32]
            if auto_title:
                session = self.db.update_agent_session(session_id, title=auto_title) or session

        self.db.add_agent_message(session_id, "user", user_message)

        settings = self.config_store.load_settings()
        ensure_builtin_skills(self.config_store.skills_dir)
        client = LocalAIClient(settings)

        # Auto-compact earlier history when approaching 75% of the configured 32K context window
        pre_history = self.db.list_agent_messages(session_id, limit=400)
        pre_stats = compute_session_context_stats(
            session,
            pre_history,
            context_window=settings.harness_context_window,
            compact_ratio=settings.harness_compact_ratio,
        )
        if pre_stats["needs_compaction"]:
            comp_res = compact_session_history(
                self.db,
                client,
                session_id,
                keep_recent=6,
                context_window=settings.harness_context_window,
                compact_ratio=settings.harness_compact_ratio,
            )
            session = self.db.get_agent_session(session_id) or session
            if comp_res.get("compacted_count", 0) > 0:
                _emit(
                    "compacted",
                    compacted_count=comp_res["compacted_count"],
                    summary=comp_res.get("summary_text", ""),
                    context_stats=comp_res.get("context_stats", {}),
                )

        scope = ScopeGuard(self.db, self.config_store, session)
        ctx = ToolContext(
            db=self.db,
            config_store=self.config_store,
            engine=self.engine,
            client=client,
            session=session,
            scope=scope,
            on_plan_update=lambda steps: _emit("plan_updated", steps=steps),
            on_batch_progress=lambda current, total, fn: _emit(
                "batch_progress", current=current, total=total, filename=fn
            ),
            mcp_manager=self.mcp_manager,
        )

        memory_section = render_memory_section(self.db) if settings.harness_auto_memory else ""
        skills_catalog = (
            render_skills_catalog(self.config_store.skills_dir)
            if settings.harness_auto_skills
            else ""
        )
        sys_prompt = _build_system_prompt(
            scope,
            clean_mode,
            memory_section=memory_section,
            skills_catalog=skills_catalog,
            summary_text=str(session.get("summary_text") or ""),
        )

        history = self.db.list_agent_messages(session_id, limit=200)
        active_history = get_active_messages_after_compaction(session, history)
        messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
        for msg in active_history[-16:]:
            role = msg["role"]
            if role in ("user", "assistant"):
                messages.append({"role": role, "content": msg.get("content") or ""})

        cancel_ev = self._register_cancel(session_id)
        max_steps = 10 if clean_mode == "deep" else 8

        tools_schema = self.registry.get_openai_schemas()
        if not settings.harness_auto_skills:
            tools_schema = [
                t for t in tools_schema if (t.get("function") or {}).get("name") != "load_skill"
            ]
        external_mcp_by_name: dict[str, dict[str, Any]] = {}
        if self.mcp_manager is not None:
            for ext in self.mcp_manager.get_external_tool_specs():
                external_mcp_by_name[ext["full_name"]] = ext
                tools_schema.append(ext["schema"])

        trace_steps: list[dict[str, Any]] = []
        reasoning_parts: list[str] = []
        content_parts: list[str] = []
        total_usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cached_tokens": 0,
            "reasoning_tokens": 0,
        }
        last_tool_sig = ""
        repeat_count = 0
        cancelled = False

        _emit("status", status="thinking", mode=clean_mode)

        try:
            for step in range(1, max_steps + 1):
                if cancel_ev.is_set():
                    cancelled = True
                    break

                _prune_context_messages(messages)
                force_final = step == max_steps
                if force_final:
                    messages.append(
                        {
                            "role": "system",
                            "content": "工具调用步数已达上限，请立即基于目前已掌握的所有事实、统计与引用给出完整、清晰、诚实的最终回答。",
                        }
                    )

                step_content: list[str] = []
                step_reasoning: list[str] = []
                step_tool_calls: list[dict[str, Any]] = []

                stream_iter = client.chat_with_tools_stream(
                    messages,
                    tools=None if force_final else tools_schema,
                    mode=clean_mode,
                    max_tokens=2048 if clean_mode == "deep" else 1600,
                    tool_choice="none" if force_final else "auto",
                    cancel_event=cancel_ev,
                )

                for ev in stream_iter:
                    etype = ev.get("type")
                    if etype == "cancelled":
                        cancelled = True
                        break
                    if etype == "reasoning_delta":
                        txt = str(ev.get("text") or "")
                        if txt:
                            step_reasoning.append(txt)
                            reasoning_parts.append(txt)
                            _emit("reasoning_delta", text=txt)
                    elif etype == "content_delta":
                        txt = str(ev.get("text") or "")
                        if txt:
                            step_content.append(txt)
                            content_parts.append(txt)
                            _emit("content_delta", text=txt)
                    elif etype == "tool_calls_complete":
                        step_tool_calls = list(ev.get("tool_calls") or [])
                    elif etype == "done":
                        u = ev.get("usage") or {}
                        total_usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
                        total_usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
                        pt_det = u.get("prompt_tokens_details") or {}
                        ct_det = u.get("completion_tokens_details") or {}
                        total_usage["cached_tokens"] = max(
                            total_usage["cached_tokens"],
                            int(pt_det.get("cached_tokens") or 0),
                        )
                        total_usage["reasoning_tokens"] += int(ct_det.get("reasoning_tokens") or 0)

                if cancelled or not step_tool_calls:
                    break

                # Append assistant tool_calls turn to conversation history
                messages.append(
                    {
                        "role": "assistant",
                        "content": "".join(step_content) or "",
                        "tool_calls": step_tool_calls,
                    }
                )
                # Clear intermediate non-final text accumulation if model spoke before tools
                if step_content and not force_final:
                    content_parts.append("\n\n")

                for tc in step_tool_calls:
                    if cancel_ev.is_set():
                        cancelled = True
                        break
                    call_id = str(tc.get("id") or f"call_{step}")
                    fn = tc.get("function") or {}
                    tname = str(fn.get("name") or "")
                    raw_args = str(fn.get("arguments") or "{}")
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                        if not isinstance(parsed_args, dict):
                            parsed_args = {}
                    except json.JSONDecodeError:
                        parsed_args = {}

                    sig = f"{tname}:{json.dumps(parsed_args, sort_keys=True, ensure_ascii=False)}"
                    if sig == last_tool_sig:
                        repeat_count += 1
                    else:
                        last_tool_sig = sig
                        repeat_count = 0

                    args_summary = _summarize_args(parsed_args)
                    _emit("tool_start", step=step, call_id=call_id, name=tname, args_summary=args_summary)

                    t0 = time.perf_counter()
                    prev_prop_count = len(ctx.created_proposals)
                    prev_block_count = len(ctx.sensitive_blocks)

                    if repeat_count >= 1:
                        tool_res: dict[str, Any] = {
                            "ok": False,
                            "error": "检测到与上一步完全相同的重复工具调用。请直接利用已有结果回答或换用更精确的工具/参数。",
                        }
                    elif tname in external_mcp_by_name:
                        ext_spec = external_mcp_by_name[tname]
                        tool_res = execute_external_mcp_tool(
                            ext_spec["server_id"],
                            ext_spec["server_name"],
                            ext_spec["tool_name"],
                            bool(ext_spec["readonly"]),
                            parsed_args,
                            ctx,
                        )
                    else:
                        tool_res = self.registry.execute(tname, parsed_args, ctx)

                    elapsed_ms = int((time.perf_counter() - t0) * 1000)

                    # Emit events for newly created sensitive blocks & proposals
                    for sb in ctx.sensitive_blocks[prev_block_count:]:
                        _emit("sensitive_blocked", block=sb)
                    for pr in ctx.created_proposals[prev_prop_count:]:
                        _emit("proposal_created", proposal=pr)

                    serialized = json.dumps(tool_res, ensure_ascii=False)
                    if len(serialized) > MAX_TOOL_OUTPUT_CHARS:
                        serialized = serialized[:MAX_TOOL_OUTPUT_CHARS] + '... [工具输出已截断]"}'

                    step_entry = {
                        "step": step,
                        "call_id": call_id,
                        "name": tname,
                        "args_summary": args_summary,
                        "ok": bool(tool_res.get("ok", True)) if not tool_res.get("blocked") else False,
                        "elapsed_ms": elapsed_ms,
                        "summary": str(
                            tool_res.get("error")
                            or tool_res.get("message")
                            or (f"命中 {tool_res.get('returned')} 条" if "returned" in tool_res else "已完成")
                        ),
                    }
                    trace_steps.append(step_entry)
                    _emit("tool_result", **step_entry)

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": tname,
                            "content": serialized,
                        }
                    )

                if cancelled:
                    break
        except Exception as exc:
            err_msg = f"本地模型调用异常：{exc}"
            _emit("error", error=err_msg)
            if not content_parts:
                content_parts.append(err_msg)
        finally:
            self._clear_cancel(session_id, cancel_ev)
            client.close()

        final_content = "".join(content_parts).strip()
        if not final_content:
            final_content = "（已停止生成）" if cancelled else "未能生成有效回复，请检查本地 Strata 模型是否正常运行。"

        final_reasoning = "".join(reasoning_parts).strip()
        cits = [c.to_dict() for c in ctx.citations]

        saved_msg = self.db.add_agent_message(
            session_id,
            "assistant",
            final_content,
            reasoning_content=final_reasoning,
            trace=trace_steps,
            citations=cits,
            usage=total_usage,
        )
        for pr in ctx.created_proposals:
            self.db.update_agent_proposal(pr["id"], message_id=saved_msg["id"])
        linked_props = [self.db.get_agent_proposal(p["id"]) or p for p in ctx.created_proposals]

        post_history = self.db.list_agent_messages(session_id, limit=400)
        latest_sess = self.db.get_agent_session(session_id) or session
        context_stats = compute_session_context_stats(
            latest_sess,
            post_history,
            system_prompt_chars=len(sys_prompt),
            context_window=settings.harness_context_window,
            compact_ratio=settings.harness_compact_ratio,
        )

        # Silently extract durable preferences in a non-blocking daemon thread
        if settings.harness_auto_memory and not cancelled and len(final_content) > 8:
            def _bg_memory() -> None:
                mem_client = LocalAIClient(settings)
                try:
                    extract_and_update_memory(
                        self.db,
                        mem_client,
                        session_id,
                        user_message,
                        final_content,
                    )
                except Exception:
                    pass
                finally:
                    mem_client.close()

            threading.Thread(
                target=_bg_memory,
                name=f"zhengli-mem-{session_id[:8]}",
                daemon=True,
            ).start()

        _emit(
            "done",
            message=saved_msg,
            citations=cits,
            proposals=linked_props,
            sensitive_blocks=ctx.sensitive_blocks,
            usage=total_usage,
            context_stats=context_stats,
            cancelled=cancelled,
        )
        return HarnessRunResult(
            content=final_content,
            reasoning_content=final_reasoning,
            trace=trace_steps,
            citations=cits,
            proposals=linked_props,
            sensitive_blocks=ctx.sensitive_blocks,
            usage=total_usage,
            cancelled=cancelled,
        )
