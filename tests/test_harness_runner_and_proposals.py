"""Tests for HarnessRunner Strata SSE tool loop, proposals execution, Undo, and Agent APIs."""

from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from zhengli.ai.client import get_local_ai_activity
from zhengli.main import create_app


def _seed_workspace(tmp_path: Path):
    app = create_app(data_dir=tmp_path / "data", auto_start_watcher=False)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True)

    csv_file = docs_dir / "travel_2026.csv"
    csv_file.write_text(
        "类别,商家,金额\n差旅,国航,1200\n差旅,酒店,800\n餐饮,咖啡,45\n",
        encoding="utf-8",
    )
    txt_file = docs_dir / "memo.md"
    txt_file.write_text("# 周报\n\n- 状态：进行中\n- 预算：2000\n", encoding="utf-8")

    # Set distinct old timestamp on txt_file to assert backup/undo timestamp fidelity
    old_ts = time.time() - 86400 * 30
    os.utime(txt_file, (old_ts, old_ts))

    app.state.db.upsert_watched_folder({"source_dir": str(docs_dir), "enabled": True})
    csv_item = app.state.db.upsert_file_item(
        {
            "source_path": str(csv_file),
            "current_path": str(csv_file),
            "original_name": csv_file.name,
            "ext": ".csv",
            "media_kind": "document",
            "size_bytes": csv_file.stat().st_size,
            "mtime_ns": csv_file.stat().st_mtime_ns,
            "category_id": "finance",
            "subcategory_id": "invoices",
            "tags": ["报销", "2026"],
            "status": "needs_review",
        }
    )
    txt_item = app.state.db.upsert_file_item(
        {
            "source_path": str(txt_file),
            "current_path": str(txt_file),
            "original_name": txt_file.name,
            "ext": ".md",
            "media_kind": "document",
            "size_bytes": txt_file.stat().st_size,
            "mtime_ns": txt_file.stat().st_mtime_ns,
            "category_id": "work",
            "subcategory_id": "notes",
            "tags": ["周报"],
            "status": "needs_review",
        }
    )
    client = TestClient(app)
    return app, client, docs_dir, csv_file, txt_file, csv_item, txt_item


def test_harness_runner_multi_step_tool_loop_and_sse_api(tmp_path: Path) -> None:
    app, client, _docs_dir, csv_file, _txt_file, csv_item, _txt_item = _seed_workspace(tmp_path)
    try:
        sess = client.post("/api/agent/sessions", json={"title": "", "mode": "deep"}).json()
        sid = sess["id"]

        call_turn = {"n": 0}

        def fake_stream(self, messages, tools=None, *, mode="fast", max_tokens=2048, tool_choice="auto", cancel_event=None):
            call_turn["n"] += 1
            if call_turn["n"] == 1:
                assert mode == "deep"
                yield {"type": "reasoning_delta", "text": "需要先用 query_spreadsheet 汇总金额。"}
                yield {
                    "type": "tool_calls_complete",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "query_spreadsheet",
                                "arguments": (
                                    f'{{"ref": "{csv_item["id"]}", "group_by": "类别", '
                                    f'"agg_col": "金额", "agg_fn": "sum"}}'
                                ),
                            },
                        }
                    ],
                }
                yield {
                    "type": "done",
                    "finish_reason": "tool_calls",
                    "usage": {"prompt_tokens": 300, "completion_tokens": 40, "prompt_tokens_details": {"cached_tokens": 120}},
                }
                return

            # Assert tool result arrived accurately inside messages
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            assert len(tool_msgs) == 1
            assert "2000" in tool_msgs[0]["content"]
            yield {"type": "content_delta", "text": "| 类别 | 合计 |\n| --- | --- |\n| 差旅 | 2000 |\n| 餐饮 | 45 |\n\n总计见 [1]。"}
            yield {
                "type": "done",
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 600, "completion_tokens": 35, "prompt_tokens_details": {"cached_tokens": 450}},
            }

        with patch("zhengli.ai.client.LocalAIClient.chat_with_tools_stream", new=fake_stream):
            with client.stream(
                "POST",
                f"/api/agent/sessions/{sid}/chat",
                json={"message": "帮我统计 travel_2026.csv 各类别报销总金额", "mode": "deep"},
            ) as resp:
                assert resp.status_code == 200
                body_text = "".join(resp.iter_text())

        assert "event: tool_start" in body_text
        assert "event: tool_result" in body_text
        assert "event: content_delta" in body_text
        assert "event: done" in body_text
        assert get_local_ai_activity()[1] == 0

        hist = client.get(f"/api/agent/sessions/{sid}/messages").json()
        assert hist["session"]["title"]
        assert len(hist["messages"]) == 2
        asst = hist["messages"][1]
        assert "2000" in asst["content"]
        assert len(asst["trace"]) == 1
        assert asst["trace"][0]["name"] == "query_spreadsheet"
        assert len(asst["citations"]) == 1
        assert asst["citations"][0]["path"] == str(csv_file)

        # Verify Markdown & CSV exports
        md_resp = client.get(f"/api/agent/messages/{asst['id']}/export?format=md")
        assert md_resp.status_code == 200
        assert "| 差旅 | 2000 |" in md_resp.text

        csv_resp = client.get(f"/api/agent/messages/{asst['id']}/export?format=csv")
        assert csv_resp.status_code == 200
        assert "差旅,2000" in csv_resp.text
    finally:
        app.state.db.close()


def test_harness_duplicate_breaker_and_max_steps_forced_synthesis(tmp_path: Path) -> None:
    app, client, _docs_dir, _csv_file, _txt_file, _csv_item, _txt_item = _seed_workspace(tmp_path)
    try:
        sess = client.post("/api/agent/sessions", json={"title": "LoopCheck", "mode": "fast"}).json()
        sid = sess["id"]

        seen_tool_choices: list[str] = []

        def loop_stream(self, messages, tools=None, *, mode="fast", max_tokens=2048, tool_choice="auto", cancel_event=None):
            seen_tool_choices.append(tool_choice)
            if tool_choice == "none":
                yield {"type": "content_delta", "text": "已汇总现有结果：共 2 个已入库文件。"}
                yield {"type": "done", "finish_reason": "stop", "usage": {}}
                return
            yield {
                "type": "tool_calls_complete",
                "tool_calls": [
                    {
                        "id": f"call_{len(seen_tool_choices)}",
                        "type": "function",
                        "function": {"name": "aggregate_library", "arguments": '{"group_by": "media_kind"}'},
                    }
                ],
            }
            yield {"type": "done", "finish_reason": "tool_calls", "usage": {}}

        with patch("zhengli.ai.client.LocalAIClient.chat_with_tools_stream", new=loop_stream):
            res = app.state.harness_runner.run_turn(sid, "统计库信息")

        # Duplicate call triggered breaker & step 8 forced tool_choice="none"
        assert seen_tool_choices[-1] == "none"
        assert "共 2 个已入库文件" in res.content
        assert any("重复工具调用" in st["summary"] for st in res.trace)
    finally:
        app.state.db.close()


def test_proposals_confirm_and_full_undo_roundtrip(tmp_path: Path) -> None:
    app, client, docs_dir, csv_file, txt_file, csv_item, txt_item = _seed_workspace(tmp_path)
    try:
        sess = client.post("/api/agent/sessions", json={"title": "Proposals"}).json()

        from zhengli.ai.client import LocalAIClient
        from zhengli.harness.scope import ScopeGuard
        from zhengli.harness.tools import ToolContext, ToolRegistry

        reg = ToolRegistry()
        ai_client = LocalAIClient(app.state.config_store.load_settings())
        ctx = ToolContext(
            db=app.state.db,
            config_store=app.state.config_store,
            engine=app.state.engine,
            client=ai_client,
            session=sess,
            scope=ScopeGuard(app.state.db, app.state.config_store, sess),
        )

        # 1. edit_text proposal + confirm + undo restores exact original bytes & mtime
        orig_txt_bytes = txt_file.read_bytes()
        orig_mtime_ns = txt_file.stat().st_mtime_ns
        edit_res = reg.execute(
            "propose_edit_text_file",
            {
                "ref": txt_item["id"],
                "edits": [{"target": "状态：进行中", "replacement": "状态：已完成"}],
            },
            ctx,
        )
        assert edit_res["ok"] is True
        edit_pid = edit_res["proposal_id"]

        conf_edit = client.post(f"/api/agent/proposals/{edit_pid}/confirm")
        assert conf_edit.status_code == 200
        assert "状态：已完成" in txt_file.read_text(encoding="utf-8")

        undo_edit = client.post(f"/api/agent/proposals/{edit_pid}/undo")
        assert undo_edit.status_code == 200
        assert undo_edit.json()["proposal"]["status"] == "reverted"
        assert txt_file.read_bytes() == orig_txt_bytes
        assert abs(txt_file.stat().st_mtime_ns - orig_mtime_ns) < 10_000_000

        # 2. write_report proposal + confirm + undo
        report_path = docs_dir / "summary_report.csv"
        rep_res = reg.execute(
            "propose_write_report",
            {
                "title": "导出报销表",
                "format": "csv",
                "output_path": str(report_path),
                "content": "类别,金额\n差旅,2000\n",
            },
            ctx,
        )
        assert rep_res["ok"] is True
        rep_pid = rep_res["proposal_id"]
        assert client.post(f"/api/agent/proposals/{rep_pid}/confirm").status_code == 200
        assert report_path.is_file()
        assert client.post(f"/api/agent/proposals/{rep_pid}/undo").status_code == 200
        assert not report_path.exists()

        # 3. file_ops (mkdir + move with mtime preservation) + undo
        archive_sub = docs_dir / "Archived"
        orig_csv_mtime_ns = csv_file.stat().st_mtime_ns
        fop_res = reg.execute(
            "propose_file_operations",
            {
                "title": "归档报销表格",
                "operations": [
                    {"action": "mkdir", "dst_path": str(archive_sub)},
                    {"action": "move", "ref": csv_item["id"], "dst_path": str(archive_sub / csv_file.name)},
                ],
            },
            ctx,
        )
        assert fop_res["ok"] is True
        fop_pid = fop_res["proposal_id"]
        assert client.post(f"/api/agent/proposals/{fop_pid}/confirm").status_code == 200
        moved_csv = archive_sub / csv_file.name
        assert moved_csv.is_file() and not csv_file.exists()
        assert abs(moved_csv.stat().st_mtime_ns - orig_csv_mtime_ns) < 10_000_000
        assert client.post(f"/api/agent/proposals/{fop_pid}/undo").status_code == 200
        assert csv_file.is_file() and not moved_csv.exists()

        # 4. metadata_update proposal + confirm + undo
        meta_res = reg.execute(
            "propose_metadata_update",
            {
                "title": "补充标签",
                "updates": [{"ref": txt_item["id"], "tags": ["周报", "已完成"], "category_id": "finance"}],
            },
            ctx,
        )
        assert meta_res["ok"] is True
        meta_pid = meta_res["proposal_id"]
        assert client.post(f"/api/agent/proposals/{meta_pid}/confirm").status_code == 200
        assert app.state.db.get_file_item(txt_item["id"])["category_id"] == "finance"
        assert client.post(f"/api/agent/proposals/{meta_pid}/undo").status_code == 200
        assert app.state.db.get_file_item(txt_item["id"])["category_id"] == "work"

        # 5. create_rule proposal + confirm + undo
        rule_res = reg.execute(
            "propose_create_rule",
            {
                "title": "自动归类报销表",
                "name": "报销 CSV 规则",
                "ext_pattern": ".csv",
                "keyword": "travel",
                "category_id": "finance",
                "subcategory_id": "invoices",
            },
            ctx,
        )
        assert rule_res["ok"] is True
        assert rule_res["matched_count"] >= 1
        rule_pid = rule_res["proposal_id"]
        assert client.post(f"/api/agent/proposals/{rule_pid}/confirm").status_code == 200
        assert any(r["name"] == "报销 CSV 规则" for r in app.state.db.list_rules())
        assert client.post(f"/api/agent/proposals/{rule_pid}/undo").status_code == 200
        assert not any(r["name"] == "报销 CSV 规则" for r in app.state.db.list_rules())

        # Hard delete action must always be refused upfront
        del_res = reg.execute(
            "propose_file_operations",
            {
                "title": "禁止删除",
                "operations": [{"action": "delete", "ref": txt_item["id"]}],
            },
            ctx,
        )
        assert del_res["ok"] is False

        # 6. Externally modified write_report refuses destructive undo
        rep2_path = docs_dir / "externally_edited.md"
        rep2 = reg.execute(
            "propose_write_report",
            {
                "title": "不可误删报告",
                "format": "md",
                "output_path": str(rep2_path),
                "content": "# 初始报告\n",
            },
            ctx,
        )
        assert client.post(f"/api/agent/proposals/{rep2['proposal_id']}/confirm").status_code == 200
        rep2_path.write_text("# 用户手动补充过的重要内容\n", encoding="utf-8")
        undo_rep2 = client.post(f"/api/agent/proposals/{rep2['proposal_id']}/undo")
        assert undo_rep2.status_code == 200
        assert undo_rep2.json()["ok"] is False
        assert "用户手动补充" in rep2_path.read_text(encoding="utf-8")

        # 7. organize_strategy proposal + confirm + undo restores files back to original paths
        strat_res = reg.execute(
            "propose_organize_strategy",
            {
                "title": "自动分类工作目录",
                "source_dir": str(docs_dir),
                "archive_mode": "in_place",
                "rename_enabled": False,
            },
            ctx,
        )
        assert strat_res["ok"] is True
        assert strat_res["item_count"] >= 2
        strat_pid = strat_res["proposal_id"]
        conf_strat = client.post(f"/api/agent/proposals/{strat_pid}/confirm")
        assert conf_strat.status_code == 200
        assert conf_strat.json()["result"]["succeeded"] >= 2
        assert Path(app.state.db.get_file_item(txt_item["id"])["current_path"]).is_file()

        undo_strat = client.post(f"/api/agent/proposals/{strat_pid}/undo")
        assert undo_strat.status_code == 200
        assert undo_strat.json()["proposal"]["status"] == "reverted"
        assert txt_file.is_file()
        assert csv_file.is_file()

        ai_client.close()
    finally:
        app.state.db.close()


def test_strata_sse_tool_stream_parser_and_400_fallback() -> None:
    import httpx

    from zhengli.ai.client import LocalAIClient
    from zhengli.config import AppSettings

    sse_lines = [
        ": ping",
        'data: {"choices":[{"delta":{"reasoning_content":"想一下"}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"search_files","arguments":"{\\"query\\":"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"demo\\"}"}}]},"finish_reason":"tool_calls"}]}',
        'data: {"usage":{"prompt_tokens":100,"completion_tokens":20,"prompt_tokens_details":{"cached_tokens":60}}}',
        "data: [DONE]",
    ]

    seen_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        payload = _json.loads(request.content.decode("utf-8"))
        seen_payloads.append(payload)
        if len(seen_payloads) == 1:
            return httpx.Response(400, json={"error": "unsupported reasoning_effort"})
        body = "\n".join(sse_lines) + "\n"
        return httpx.Response(200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"})

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    settings = AppSettings(ai_provider="strata", ai_base_url="http://127.0.0.1:8080/v1")
    client = LocalAIClient(settings)
    client._http_client = mock_http
    try:
        events = list(
            client.chat_with_tools_stream(
                [{"role": "user", "content": "hi"}],
                tools=[{"type": "function", "function": {"name": "search_files", "parameters": {}}}],
                mode="fast",
            )
        )
        assert len(seen_payloads) == 2
        assert "reasoning_effort" in seen_payloads[0]
        assert "reasoning_effort" not in seen_payloads[1]
        assert any(e["type"] == "reasoning_delta" and e["text"] == "想一下" for e in events)
        tc_ev = next(e for e in events if e["type"] == "tool_calls_complete")
        assert tc_ev["tool_calls"][0]["function"]["name"] == "search_files"
        assert tc_ev["tool_calls"][0]["function"]["arguments"] == '{"query":"demo"}'
        done_ev = next(e for e in events if e["type"] == "done")
        assert done_ev["usage"]["prompt_tokens_details"]["cached_tokens"] == 60
        assert get_local_ai_activity()[1] == 0
    finally:
        client.close()
