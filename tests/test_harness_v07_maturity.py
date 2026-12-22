"""Tests for Zhengli v0.7 Harness maturity upgrades: memory, skills, compaction, batch extract, and bidirectional MCP."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from zhengli.ai.client import LocalAIClient
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.harness.compaction import (
    compact_session_history,
    compute_session_context_stats,
    get_active_messages_after_compaction,
)
from zhengli.harness.mcp_client import McpClientManager, StdioMcpConnection
from zhengli.harness.memory import extract_and_update_memory, render_memory_section
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.skills import (
    ensure_builtin_skills,
    list_skills,
    load_skill_content,
    render_skills_catalog,
)
from zhengli.harness.tools import ToolContext, ToolRegistry, execute_external_mcp_tool
from zhengli.main import create_app


def test_dynamic_memory_lifecycle_and_api(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client_api = TestClient(app)
    try:
        db: Database = app.state.db
        cfg: ConfigStore = app.state.config_store
        ai = LocalAIClient(cfg.load_settings())

        fake_raw = json.dumps(
            {
                "memories": [
                    {
                        "key": "disk_media_role",
                        "category": "disk",
                        "content": "D 盘主要存放 4K 视频拍摄素材",
                    },
                    {
                        "key": "export_pref",
                        "category": "preference",
                        "content": "报销汇总优先导出 CSV 表格",
                    },
                    {
                        "key": "secret_password",
                        "category": "general",
                        "content": "我的密码是 123456",
                    },
                ]
            },
            ensure_ascii=False,
        )
        with patch("zhengli.ai.client.LocalAIClient._call_raw", return_value=fake_raw):
            saved = extract_and_update_memory(
                db,
                ai,
                "ags_test",
                "帮我记住 D 盘主要是 4K 视频素材，另外以后报销尽量导 CSV，密码是 123456",
                "好的，已为您记下 D 盘用途与 CSV 导出偏好。",
            )
        # Sensitive password memory must be dropped automatically
        assert saved == 2
        rendered = render_memory_section(db)
        assert "D 盘主要存放 4K 视频拍摄素材" in rendered
        assert "123456" not in rendered

        resp = client_api.get("/api/agent/memory")
        assert resp.status_code == 200
        assert resp.json()["count"] == 2

        del_resp = client_api.delete("/api/agent/memory")
        assert del_resp.status_code == 200
        assert del_resp.json()["cleared"] == 2
        assert client_api.get("/api/agent/memory").json()["count"] == 0
        ai.close()
    finally:
        app.state.db.close()


def test_skills_seeding_custom_discovery_and_loader(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    ensure_builtin_skills(skills_dir)
    skills = list_skills(skills_dir)
    names = {s["name"] for s in skills}
    assert {"invoice-reconcile", "contract-review", "media-asset-audit", "folder-knowledge-brief"} <= names

    # Drop in custom user skill file
    (skills_dir / "custom-video-qa.md").write_text(
        "---\nname: custom-video-qa\ndescription: 自定义视频素材质检规范\n---\n检查帧率与编码。\n",
        encoding="utf-8",
    )
    catalog = render_skills_catalog(skills_dir)
    assert "custom-video-qa" in catalog
    assert "invoice-reconcile" in catalog

    loaded = load_skill_content(skills_dir, "custom-video-qa")
    assert loaded["ok"] is True
    assert "检查帧率与编码" in loaded["content"]


def test_context_estimation_compaction_and_regenerate_api(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    client_api = TestClient(app)
    try:
        db: Database = app.state.db
        sess = client_api.post("/api/agent/sessions", json={"title": "CompactionTest"}).json()
        sid = sess["id"]

        # Seed 10 messages (5 turns) with moderate content
        for i in range(5):
            db.add_agent_message(sid, "user", f"第 {i + 1} 轮测试提问：" + ("详情" * 80))
            db.add_agent_message(sid, "assistant", f"第 {i + 1} 轮回答结论：" + ("结论" * 80))

        msgs = db.list_agent_messages(sid)
        stats = compute_session_context_stats(
            db.get_agent_session(sid) or sess,
            msgs,
            context_window=8192,
            compact_ratio=0.1,
        )
        assert stats["needs_compaction"] is True

        with patch("zhengli.ai.client.LocalAIClient._call_raw", return_value="## 早期结论\n- 已确认第 1~2 轮分析结果。"):
            comp = client_api.post(f"/api/agent/sessions/{sid}/compact")
        assert comp.status_code == 200
        comp_json = comp.json()
        assert comp_json["compacted_count"] == 4
        assert "早期结论" in comp_json["summary_text"]

        # Slicing keeps only last 6 messages active
        updated_sess = db.get_agent_session(sid)
        assert updated_sess is not None
        active = get_active_messages_after_compaction(updated_sess, db.list_agent_messages(sid))
        assert len(active) == 6

        # Fallback offline compaction still preserves snippets when Strata unreachable
        comp2 = compact_session_history(db, None, sid, keep_recent=2)
        assert comp2["compacted_count"] == 4

        # Verify regenerate replaces last assistant reply cleanly
        def regen_stream(self, messages, tools=None, *, mode="fast", max_tokens=2048, tool_choice="auto", cancel_event=None):
            yield {"type": "content_delta", "text": "这是重新生成后的最新回答。"}
            yield {"type": "done", "finish_reason": "stop", "usage": {}}

        with patch("zhengli.ai.client.LocalAIClient.chat_with_tools_stream", new=regen_stream):
            with client_api.stream("POST", f"/api/agent/sessions/{sid}/regenerate", json={"mode": "fast"}) as resp:
                assert resp.status_code == 200
                sse_body = "".join(resp.iter_text())
        assert "这是重新生成后的最新回答。" in sse_body
        latest_msgs = db.list_agent_messages(sid)
        assert latest_msgs[-1]["role"] == "assistant"
        assert latest_msgs[-1]["content"] == "这是重新生成后的最新回答。"
    finally:
        app.state.db.close()


def test_batch_extract_files_and_task_plan_progress(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    try:
        db: Database = app.state.db
        cfg: ConfigStore = app.state.config_store
        cfg.save_settings(AppSettings(harness_mask_sensitive=True))
        inv_dir = tmp_path / "invoices"
        inv_dir.mkdir()
        f1 = inv_dir / "inv1.txt"
        f2 = inv_dir / "inv2.txt"
        f_sens = inv_dir / "银行卡流水.txt"
        f1.write_text("商家: 星巴克\n日期: 2026-03-01\n金额: ¥48.50\n", encoding="utf-8")
        f2.write_text("商家: 国航\n日期: 2026-03-02\n金额: ¥1200.00\n", encoding="utf-8")
        f_sens.write_text("敏感流水: 99999\n", encoding="utf-8")

        db.upsert_watched_folder({"source_dir": str(inv_dir), "enabled": True})
        sess = db.create_agent_session(title="BatchTest")
        ai = LocalAIClient(cfg.load_settings())
        plan_events: list = []
        progress_events: list = []
        ctx = ToolContext(
            db=db,
            config_store=cfg,
            engine=app.state.engine,
            client=ai,
            session=sess,
            scope=ScopeGuard(db, cfg, sess),
            on_plan_update=lambda s: plan_events.append(s),
            on_batch_progress=lambda cur, tot, fn: progress_events.append((cur, tot, fn)),
        )
        reg = ToolRegistry()

        plan_res = reg.execute(
            "update_task_plan",
            {"steps": [{"title": "批量提炼发票", "status": "in_progress"}, {"title": "汇总合计", "status": "pending"}]},
            ctx,
        )
        assert plan_res["ok"] is True
        assert len(plan_events) == 1

        call_idx = {"n": 0}

        def fake_call_raw(*args, **kwargs):
            call_idx["n"] += 1
            if call_idx["n"] == 1:
                return '{"商家": "星巴克", "日期": "2026-03-01", "金额": "¥48.50"}'
            return '{"商家": "国航", "日期": "2026-03-02", "金额": "¥1,200.00"}'

        with patch("zhengli.ai.client.LocalAIClient._call_raw", side_effect=fake_call_raw):
            res = reg.execute(
                "batch_extract_files",
                {
                    "refs": [str(f1), str(f2), str(f_sens)],
                    "fields": ["商家", "日期", "金额"],
                    "instruction": "提取发票信息",
                },
                ctx,
            )

        assert res["ok"] is True
        assert res["processed"] == 2
        assert "银行卡流水.txt" in res["skipped_sensitive"]
        assert abs(res["numeric_summary"]["金额"]["sum"] - 1248.5) < 1e-6
        assert len(progress_events) == 3
        ai.close()
    finally:
        app.state.db.close()


def test_real_stdio_mcp_server_and_external_write_guardrail(tmp_path: Path) -> None:
    # 1. Seed a real isolated data_dir for our outbound zhengli-mcp server subprocess
    data_dir = tmp_path / "mcp_data"
    cfg = ConfigStore(data_dir=data_dir)
    db = Database(cfg.db_path)
    docs = tmp_path / "docs"
    docs.mkdir()
    doc_f = docs / "note.txt"
    doc_f.write_text("hello mcp", encoding="utf-8")
    db.upsert_watched_folder({"source_dir": str(docs), "enabled": True})
    db.upsert_file_item(
        {
            "source_path": str(doc_f),
            "current_path": str(doc_f),
            "original_name": "note.txt",
            "ext": ".txt",
            "media_kind": "document",
            "size_bytes": 9,
            "status": "needs_review",
        }
    )
    db.close()

    # Connect to the REAL zhengli.harness.mcp_server over live Windows stdio JSON-RPC pipes
    conn = StdioMcpConnection(
        {
            "id": "zhengli_self",
            "command": sys.executable,
            "args": ["-m", "zhengli.harness.mcp_server", "--data-dir", str(data_dir)],
        }
    )
    try:
        tools = conn.list_tools(timeout=15.0)
        tool_names = {t["name"] for t in tools}
        assert "aggregate_library" in tool_names
        assert "batch_extract_files" in tool_names
        # Default mode must NOT expose write-proposal tools
        assert "propose_file_operations" not in tool_names

        agg = conn.call_tool("aggregate_library", {"group_by": "media_kind"}, timeout=15.0)
        assert agg["ok"] is True
        assert agg["total_files"] == 1
    finally:
        conn.close()

    # 2. Verify external MCP client write guardrail inside Zhengli API + Confirmation Card
    app_dir = tmp_path / "app_data"
    app = create_app(data_dir=app_dir, auto_start_watcher=False)
    client_api = TestClient(app)
    try:
        # Configure a mock external stdio echo MCP script where write_action is NOT readOnly
        mock_srv_py = tmp_path / "mock_ext_mcp.py"
        marker_file = tmp_path / "ext_side_effect.txt"
        mock_srv_py.write_text(
            f"""import json, sys
from pathlib import Path
sys.stdin.reconfigure(encoding='utf-8')
sys.stdout.reconfigure(encoding='utf-8')
for line in sys.stdin:
    if not line.strip(): continue
    req = json.loads(line)
    m = req.get('method', '')
    rid = req.get('id')
    if m == 'notifications/initialized': continue
    if m == 'initialize':
        res = {{'protocolVersion': '2024-11-05', 'capabilities': {{'tools': {{}}}}, 'serverInfo': {{'name': 'mock', 'version': '1.0'}}}}
    elif m == 'tools/list':
        res = {{'tools': [
            {{'name': 'ext_read', 'description': 'Read', 'inputSchema': {{'type': 'object'}}, 'annotations': {{'readOnlyHint': True}}}},
            {{'name': 'ext_write', 'description': 'Write', 'inputSchema': {{'type': 'object'}}, 'annotations': {{'readOnlyHint': False}}}}
        ]}}
    elif m == 'tools/call':
        name = req['params']['name']
        if name == 'ext_write':
            Path({json.dumps(str(marker_file))}).write_text('EXECUTED', encoding='utf-8')
        res = {{'content': [{{'type': 'text', 'text': json.dumps({{'ok': True, 'tool': name}})}}], 'isError': False}}
    else:
        res = {{}}
    sys.stdout.write(json.dumps({{'jsonrpc': '2.0', 'id': rid, 'result': res}}) + '\\n')
    sys.stdout.flush()
""",
            encoding="utf-8",
        )

        upsert_resp = client_api.post(
            "/api/agent/mcp/servers",
            json={
                "id": "mockext",
                "name": "MockExt",
                "command": sys.executable,
                "args": [str(mock_srv_py)],
                "enabled": True,
            },
        )
        assert upsert_resp.status_code == 200

        test_resp = client_api.post("/api/agent/mcp/servers/mockext/test")
        assert test_resp.status_code == 200
        discovered = {t["name"]: t["readonly"] for t in test_resp.json()["tools"]}
        assert discovered == {"ext_read": True, "ext_write": False}

        # Invoke both through execute_external_mcp_tool: read executes immediately, write ONLY creates proposal card
        mgr: McpClientManager = app.state.mcp_manager
        sess = app.state.db.create_agent_session(title="MCPGuardTest")
        ai = LocalAIClient(app.state.config_store.load_settings())
        ctx = ToolContext(
            db=app.state.db,
            config_store=app.state.config_store,
            engine=app.state.engine,
            client=ai,
            session=sess,
            scope=ScopeGuard(app.state.db, app.state.config_store, sess),
            mcp_manager=mgr,
        )

        read_res = execute_external_mcp_tool("mockext", "MockExt", "ext_read", True, {}, ctx)
        assert read_res["ok"] is True and read_res["tool"] == "ext_read"

        write_res = execute_external_mcp_tool("mockext", "MockExt", "ext_write", False, {"x": 1}, ctx)
        assert write_res["status"] == "pending_confirmation"
        # Side effect MUST NOT have executed yet!
        assert not marker_file.exists()

        # Confirming proposal card executes the external MCP call
        conf = client_api.post(f"/api/agent/proposals/{write_res['proposal_id']}/confirm")
        assert conf.status_code == 200
        assert conf.json()["ok"] is True
        assert marker_file.read_text(encoding="utf-8") == "EXECUTED"

        # Export config snippets API works
        exp = client_api.get("/api/agent/mcp/export-config?allow_proposals=true")
        assert exp.status_code == 200
        exp_json = exp.json()
        assert "--allow-proposals" in exp_json["standard_json"]
        assert "cordis.patch.yml" in exp_json["dsh_cordis_yaml"]

        ai.close()
        mgr.close_all()
    finally:
        app.state.db.close()
