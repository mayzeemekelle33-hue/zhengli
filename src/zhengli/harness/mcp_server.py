"""Standard JSON-RPC 2.0 stdio MCP Server exposing Zhengli's Local File Harness tools."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, TextIO

from zhengli import __version__
from zhengli.ai.client import LocalAIClient
from zhengli.config import ConfigStore
from zhengli.db.database import Database
from zhengli.harness.scope import ScopeGuard
from zhengli.harness.tools import ToolContext, ToolRegistry

MCP_PROTOCOL_VERSION = "2024-11-05"
_MCP_INTERNAL_SKIP = frozenset({"load_skill", "update_task_plan"})


class ZhengliMcpServer:
    """Offline stdio MCP Server exposing Zhengli's indexed search, readers, math & optional proposals."""

    def __init__(
        self,
        data_dir: Path | None = None,
        *,
        allow_proposals: bool = False,
    ) -> None:
        self.config_store = ConfigStore(data_dir=data_dir)
        self.db = Database(self.config_store.db_path)
        self.allow_proposals = bool(allow_proposals)
        self.registry = ToolRegistry()
        self._client = LocalAIClient(self.config_store.load_settings())
        self._session_id = "ags_mcp_external"

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            self.db.close()

    def _ensure_session(self) -> dict[str, Any]:
        sess = self.db.get_agent_session(self._session_id)
        if sess is None:
            sess = self.db.create_agent_session(
                title="External MCP Session",
                mode="fast",
                scope={},
                session_id=self._session_id,
            )
        return sess

    def _exposed_specs(self) -> list[Any]:
        specs = []
        for spec in self.registry._specs.values():
            if spec.name in _MCP_INTERNAL_SKIP:
                continue
            if not spec.readonly and not self.allow_proposals:
                continue
            specs.append(spec)
        return specs

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        req_id = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        # JSON-RPC notifications have no id and require no reply.
        if req_id is None and method.startswith("notifications/"):
            return None
        if method == "notifications/initialized":
            return None

        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or MCP_PROTOCOL_VERSION)
            proto = MCP_PROTOCOL_VERSION if client_proto >= MCP_PROTOCOL_VERSION else client_proto
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "zhengli-mcp", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            tools_payload = []
            for spec in self._exposed_specs():
                tools_payload.append(
                    {
                        "name": spec.name,
                        "description": spec.description,
                        "inputSchema": spec.parameters,
                        "annotations": {
                            "readOnlyHint": bool(spec.readonly),
                            "destructiveHint": False,
                            "openWorldHint": False,
                        },
                    }
                )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": tools_payload},
            }

        if method == "tools/call":
            tname = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            allowed_names = {s.name for s in self._exposed_specs()}
            if tname not in allowed_names:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32601,
                        "message": f"Tool '{tname}' is not available (allow_proposals={self.allow_proposals}).",
                    },
                }
            sess = self._ensure_session()
            ctx = ToolContext(
                db=self.db,
                config_store=self.config_store,
                engine=None,
                client=self._client,
                session=sess,
                scope=ScopeGuard(self.db, self.config_store, sess),
            )
            result = self.registry.execute(tname, args, ctx)
            is_err = bool(result.get("blocked") or (result.get("ok") is False))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result, ensure_ascii=False),
                        }
                    ],
                    "isError": is_err,
                },
            }

        if req_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(
        self,
        in_stream: TextIO | None = None,
        out_stream: TextIO | None = None,
    ) -> None:
        if in_stream is None:
            if hasattr(sys.stdin, "reconfigure"):
                sys.stdin.reconfigure(encoding="utf-8", errors="replace")
            in_stream = sys.stdin
        if out_stream is None:
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            out_stream = sys.stdout

        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                err_reply = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err_reply, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue

            if not isinstance(req, dict):
                continue
            try:
                reply = self.handle_request(req)
            except Exception as exc:
                reply = {
                    "jsonrpc": "2.0",
                    "id": req.get("id"),
                    "error": {"code": -32603, "message": str(exc)},
                }
            if reply is not None:
                out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out_stream.flush()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="zhengli-mcp",
        description="Expose Zhengli's local file search, document readers & analytics over stdio MCP.",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Path to .zhengli data dir")
    parser.add_argument(
        "--allow-proposals",
        action="store_true",
        help="Also expose propose_* write-proposal tools (still require confirmation in Zhengli UI).",
    )
    args = parser.parse_args(argv)
    srv = ZhengliMcpServer(data_dir=args.data_dir, allow_proposals=args.allow_proposals)
    try:
        srv.serve_stdio()
    finally:
        srv.close()


if __name__ == "__main__":
    main()
