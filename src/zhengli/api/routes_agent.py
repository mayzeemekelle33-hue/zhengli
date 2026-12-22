"""FastAPI router for the Zhengli AI Workspace & built-in Harness (`/api/agent`)."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from zhengli.ai.client import LocalAIClient
from zhengli.harness.compaction import compact_session_history, compute_session_context_stats
from zhengli.harness.executor import execute_proposal, undo_proposal
from zhengli.harness.mcp_client import McpClientManager, build_export_mcp_snippets
from zhengli.harness.runner import HarnessRunner
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.skills import list_skills
from zhengli.utils import to_long_path, utc_now_iso


class CreateSessionRequest(BaseModel):
    title: str = ""
    mode: Literal["fast", "deep"] = "fast"
    volume_ids: list[str] = Field(default_factory=list)
    attached_paths: list[str] = Field(default_factory=list)


class UpdateSessionRequest(BaseModel):
    title: str | None = None
    mode: Literal["fast", "deep"] | None = None
    volume_ids: list[str] | None = None
    attached_paths: list[str] | None = None


class ChatRequest(BaseModel):
    message: str
    mode: Literal["fast", "deep"] | None = None


class AttachPathRequest(BaseModel):
    path: str


class UnlockSensitiveRequest(BaseModel):
    item_id: str = ""
    path: str = ""


class RevealPathRequest(BaseModel):
    session_id: str = ""
    path: str


class RegenerateRequest(BaseModel):
    mode: Literal["fast", "deep"] | None = None


class McpServerUpsertRequest(BaseModel):
    id: str = ""
    name: str
    command: str
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str = ""
    enabled: bool = True
    readonly_tools: list[str] = Field(default_factory=list)
    trust_all_readonly: bool = False


def _get_mcp_manager(request: Request) -> McpClientManager:
    mgr = getattr(request.app.state, "mcp_manager", None)
    if mgr is None:
        mgr = McpClientManager(config_store=request.app.state.config_store)
        request.app.state.mcp_manager = mgr
    return mgr


def _get_runner(request: Request) -> HarnessRunner:
    runner = getattr(request.app.state, "harness_runner", None)
    if runner is None:
        runner = HarnessRunner(
            config_store=request.app.state.config_store,
            db=request.app.state.db,
            engine=request.app.state.engine,
            mcp_manager=_get_mcp_manager(request),
        )
        request.app.state.harness_runner = runner
    return runner


async def _stream_runner_task(
    request: Request,
    runner: HarnessRunner,
    session_id: str,
    target_fn: Any,
) -> StreamingResponse:
    loop = asyncio.get_running_loop()
    q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def _emit(ev: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(q.put_nowait, ev)

    def _worker() -> None:
        try:
            target_fn(_emit)
        except Exception as exc:
            _emit({"type": "error", "error": str(exc)})
        finally:
            loop.call_soon_threadsafe(q.put_nowait, None)

    threading.Thread(
        target=_worker,
        name=f"zhengli-harness-{session_id[:8]}",
        daemon=True,
    ).start()

    async def _sse_gen() -> Any:
        try:
            while True:
                if await request.is_disconnected():
                    runner.cancel(session_id)
                    break
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15.0)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item is None:
                    break
                ev_name = str(item.get("type") or "message")
                yield f"event: {ev_name}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            if await request.is_disconnected():
                runner.cancel(session_id)

    return StreamingResponse(
        _sse_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _extract_markdown_tables_to_csv(markdown_text: str) -> bytes:
    """Extract Markdown pipe tables (or prose fallback) into Excel-friendly UTF-8-SIG CSV."""
    lines = (markdown_text or "").splitlines()
    rows: list[list[str]] = []
    sep_re = re.compile(r"^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")

    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if sep_re.match(stripped):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if any(cells):
            rows.append(cells)

    buf = io.StringIO()
    writer = csv.writer(buf)
    if rows:
        for r in rows:
            writer.writerow(r)
    else:
        writer.writerow(["line_no", "content"])
        for idx, line in enumerate(lines, start=1):
            if line.strip():
                writer.writerow([idx, line.strip()])
    return buf.getvalue().encode("utf-8-sig")


def build_agent_router() -> APIRouter:
    router = APIRouter(prefix="/api/agent", tags=["agent"])

    @router.get("/sessions")
    def list_sessions(request: Request) -> list[dict[str, Any]]:
        db = request.app.state.db
        return db.list_agent_sessions()

    @router.post("/sessions")
    def create_session(request: Request, body: CreateSessionRequest) -> dict[str, Any]:
        db = request.app.state.db
        cfg = request.app.state.config_store
        scope_obj = {
            "volume_ids": [v.strip() for v in body.volume_ids if v.strip()],
            "attached_paths": [],
        }
        sess = db.create_agent_session(title=body.title, mode=body.mode, scope=scope_obj)
        guard = ScopeGuard(db, cfg, sess)
        clean_attached: list[str] = []
        for raw_p in body.attached_paths:
            txt = (raw_p or "").strip()
            if not txt:
                continue
            p = Path(os.path.abspath(txt))
            if not guard.is_blocked_system_path(p) and os.path.exists(to_long_path(p)):
                clean_attached.append(str(p))
        if clean_attached:
            sess = (
                db.update_agent_session(
                    sess["id"],
                    scope={**scope_obj, "attached_paths": clean_attached},
                )
                or sess
            )
        return sess

    @router.patch("/sessions/{session_id}")
    def update_session(
        request: Request,
        session_id: str,
        body: UpdateSessionRequest,
    ) -> dict[str, Any]:
        db = request.app.state.db
        existing = db.get_agent_session(session_id)
        if not existing:
            raise HTTPException(status_code=404, detail="会话不存在")
        scope = dict(existing.get("scope") or {})
        if body.volume_ids is not None:
            scope["volume_ids"] = [v.strip() for v in body.volume_ids if v.strip()]
        if body.attached_paths is not None:
            scope["attached_paths"] = [p.strip() for p in body.attached_paths if p.strip()]
        updated = db.update_agent_session(
            session_id,
            title=body.title,
            mode=body.mode,
            scope=scope if (body.volume_ids is not None or body.attached_paths is not None) else None,
        )
        return updated or existing

    @router.delete("/sessions/{session_id}")
    def delete_session(request: Request, session_id: str) -> dict[str, Any]:
        db = request.app.state.db
        runner = _get_runner(request)
        runner.cancel(session_id)
        ok = db.delete_agent_session(session_id)
        if not ok:
            raise HTTPException(status_code=404, detail="会话不存在")
        return {"ok": True}

    @router.get("/sessions/{session_id}/messages")
    def get_session_messages(request: Request, session_id: str) -> dict[str, Any]:
        db = request.app.state.db
        cfg = request.app.state.config_store
        sess = db.get_agent_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="会话不存在")
        settings = cfg.load_settings()
        messages = db.list_agent_messages(session_id)
        proposals = db.list_agent_proposals(session_id)
        stats = compute_session_context_stats(
            sess,
            messages,
            context_window=settings.harness_context_window,
            compact_ratio=settings.harness_compact_ratio,
        )
        return {
            "session": sess,
            "messages": messages,
            "proposals": proposals,
            "context_stats": stats,
        }

    @router.post("/sessions/{session_id}/compact")
    def compact_session_api(request: Request, session_id: str) -> dict[str, Any]:
        db = request.app.state.db
        cfg = request.app.state.config_store
        sess = db.get_agent_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="会话不存在")
        settings = cfg.load_settings()
        client = LocalAIClient(settings)
        try:
            res = compact_session_history(
                db,
                client,
                session_id,
                keep_recent=6,
                context_window=settings.harness_context_window,
                compact_ratio=settings.harness_compact_ratio,
            )
            return {**res, "session": db.get_agent_session(session_id)}
        finally:
            client.close()

    @router.post("/sessions/{session_id}/attach")
    def attach_path(
        request: Request,
        session_id: str,
        body: AttachPathRequest,
    ) -> dict[str, Any]:
        db = request.app.state.db
        cfg = request.app.state.config_store
        sess = db.get_agent_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="会话不存在")
        raw = (body.path or "").strip().strip('"')
        if not raw:
            raise HTTPException(status_code=400, detail="路径不能为空")
        p = Path(os.path.abspath(raw))
        guard = ScopeGuard(db, cfg, sess)
        if guard.is_blocked_system_path(p):
            raise HTTPException(status_code=403, detail=f"安全护栏禁止挂载系统或内部目录：{p}")
        if not os.path.exists(to_long_path(p)):
            raise HTTPException(status_code=404, detail=f"本地路径不存在：{p}")

        scope = dict(sess.get("scope") or {})
        attached = [str(x) for x in (scope.get("attached_paths") or []) if str(x).strip()]
        norm_new = os.path.normcase(str(p))
        if not any(os.path.normcase(x) == norm_new for x in attached):
            attached.append(str(p))
        scope["attached_paths"] = attached
        return db.update_agent_session(session_id, scope=scope) or sess

    @router.delete("/sessions/{session_id}/attach")
    def detach_path(
        request: Request,
        session_id: str,
        path: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        db = request.app.state.db
        sess = db.get_agent_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="会话不存在")
        norm_target = os.path.normcase(os.path.abspath(path.strip()))
        scope = dict(sess.get("scope") or {})
        attached = [
            str(x)
            for x in (scope.get("attached_paths") or [])
            if os.path.normcase(os.path.abspath(str(x))) != norm_target
        ]
        scope["attached_paths"] = attached
        return db.update_agent_session(session_id, scope=scope) or sess

    @router.post("/sessions/{session_id}/unlock-sensitive")
    def unlock_sensitive(
        request: Request,
        session_id: str,
        body: UnlockSensitiveRequest,
    ) -> dict[str, Any]:
        db = request.app.state.db
        sess = db.get_agent_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="会话不存在")
        if not body.item_id.strip() and not body.path.strip():
            raise HTTPException(status_code=400, detail="请提供 item_id 或 path")
        unlocked = list(sess.get("unlocked_sensitive") or [])
        entry = {
            "item_id": body.item_id.strip(),
            "path": os.path.abspath(body.path.strip()) if body.path.strip() else "",
            "unlocked_at": utc_now_iso(),
        }
        key = f"{entry['item_id']}|{os.path.normcase(entry['path'])}"
        if not any(
            f"{u.get('item_id','')}|{os.path.normcase(str(u.get('path') or ''))}" == key
            for u in unlocked
            if isinstance(u, dict)
        ):
            unlocked.append(entry)
        return db.update_agent_session(session_id, unlocked_sensitive=unlocked) or sess

    @router.post("/sessions/{session_id}/cancel")
    def cancel_session_turn(request: Request, session_id: str) -> dict[str, Any]:
        runner = _get_runner(request)
        cancelled = runner.cancel(session_id)
        return {"ok": True, "cancelled": cancelled}

    @router.post("/sessions/{session_id}/chat")
    async def chat_stream(
        request: Request,
        session_id: str,
        body: ChatRequest,
    ) -> StreamingResponse:
        db = request.app.state.db
        sess = db.get_agent_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="会话不存在")
        msg_text = (body.message or "").strip()
        if not msg_text:
            raise HTTPException(status_code=400, detail="输入内容不能为空")
        runner = _get_runner(request)
        return await _stream_runner_task(
            request,
            runner,
            session_id,
            lambda emit: runner.run_turn(session_id, msg_text, mode=body.mode, emit=emit),
        )

    @router.post("/sessions/{session_id}/regenerate")
    async def regenerate_stream(
        request: Request,
        session_id: str,
        body: RegenerateRequest | None = None,
    ) -> StreamingResponse:
        db = request.app.state.db
        sess = db.get_agent_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="会话不存在")
        runner = _get_runner(request)
        target_mode = body.mode if body else None
        return await _stream_runner_task(
            request,
            runner,
            session_id,
            lambda emit: runner.regenerate_last_turn(session_id, mode=target_mode, emit=emit),
        )

    @router.post("/proposals/{proposal_id}/confirm")
    def confirm_proposal(request: Request, proposal_id: str) -> dict[str, Any]:
        db = request.app.state.db
        cfg = request.app.state.config_store
        engine = request.app.state.engine
        mcp_mgr = _get_mcp_manager(request)
        try:
            return execute_proposal(db, cfg, engine, proposal_id, mcp_manager=mcp_mgr)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, PermissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/proposals/{proposal_id}/reject")
    def reject_proposal(request: Request, proposal_id: str) -> dict[str, Any]:
        db = request.app.state.db
        prop = db.get_agent_proposal(proposal_id)
        if not prop:
            raise HTTPException(status_code=404, detail="提案不存在")
        if prop["status"] != "pending":
            raise HTTPException(status_code=400, detail=f"提案当前状态为 '{prop['status']}'")
        updated = db.update_agent_proposal(
            proposal_id,
            status="rejected",
            resolved_at=utc_now_iso(),
        )
        return {"ok": True, "proposal": updated}

    @router.post("/proposals/{proposal_id}/undo")
    def undo_proposal_api(request: Request, proposal_id: str) -> dict[str, Any]:
        db = request.app.state.db
        engine = request.app.state.engine
        try:
            return undo_proposal(db, engine, proposal_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/messages/{message_id}/export")
    def export_message(
        request: Request,
        message_id: str,
        format: Literal["md", "csv"] = Query(default="md"),
    ) -> Response:
        db = request.app.state.db
        msg = db.get_agent_message(message_id)
        if not msg:
            raise HTTPException(status_code=404, detail="消息记录不存在")
        content = str(msg.get("content") or "")
        if format == "csv":
            data = _extract_markdown_tables_to_csv(content)
            return Response(
                content=data,
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="zhengli_export_{message_id[:8]}.csv"'
                },
            )
        return Response(
            content=content.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="zhengli_report_{message_id[:8]}.md"'
            },
        )

    @router.post("/reveal-path")
    def reveal_scoped_path(request: Request, body: RevealPathRequest) -> dict[str, Any]:
        db = request.app.state.db
        cfg = request.app.state.config_store
        sess = (
            db.get_agent_session(body.session_id)
            if body.session_id.strip()
            else {"scope": {}, "unlocked_sensitive": []}
        ) or {"scope": {}, "unlocked_sensitive": []}
        guard = ScopeGuard(db, cfg, sess)
        target = Path(os.path.abspath(body.path))
        ok, err = guard.is_path_allowed(target, for_write_report=True)
        if not ok:
            raise HTTPException(status_code=403, detail=err)
        if not os.path.exists(to_long_path(target)):
            raise HTTPException(status_code=404, detail="文件在磁盘上不存在")
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(target)])
        return {"ok": True, "path": str(target)}

    # ---- Dynamic Memory, Skills & Bidirectional MCP Management ----

    @router.get("/memory")
    def get_memory_info(request: Request) -> dict[str, Any]:
        items = request.app.state.db.list_agent_memories(limit=30)
        return {"count": len(items), "items": items}

    @router.delete("/memory")
    def clear_memory_api(request: Request) -> dict[str, Any]:
        cleared = request.app.state.db.clear_agent_memories()
        return {"ok": True, "cleared": cleared}

    @router.get("/skills")
    def list_skills_api(request: Request) -> dict[str, Any]:
        cfg = request.app.state.config_store
        items = list_skills(cfg.skills_dir)
        return {"skills_dir": str(cfg.skills_dir), "count": len(items), "skills": items}

    @router.get("/mcp/export-config")
    def get_mcp_export_config(
        request: Request,
        allow_proposals: bool = Query(default=False),
    ) -> dict[str, Any]:
        return build_export_mcp_snippets(
            request.app.state.config_store,
            allow_proposals=allow_proposals,
        )

    @router.get("/mcp/servers")
    def list_mcp_servers_api(request: Request) -> list[dict[str, Any]]:
        return _get_mcp_manager(request).list_servers()

    @router.post("/mcp/servers")
    def upsert_mcp_server_api(request: Request, body: McpServerUpsertRequest) -> list[dict[str, Any]]:
        return _get_mcp_manager(request).upsert_server(body.model_dump())

    @router.delete("/mcp/servers/{server_id}")
    def delete_mcp_server_api(request: Request, server_id: str) -> list[dict[str, Any]]:
        return _get_mcp_manager(request).delete_server(server_id)

    @router.post("/mcp/servers/{server_id}/test")
    def test_mcp_server_api(request: Request, server_id: str) -> dict[str, Any]:
        try:
            return _get_mcp_manager(request).test_server(server_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
