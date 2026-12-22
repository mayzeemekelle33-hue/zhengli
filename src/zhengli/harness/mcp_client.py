"""Pure-Python JSON-RPC 2.0 stdio MCP client manager & config export helpers."""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from zhengli.config import ConfigStore

MCP_PROTOCOL_VERSION = "2024-11-05"


def _sanitize_server_id(raw: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_\-]", "_", (raw or "").strip().lower()).strip("_")
    return clean[:32] or f"mcp_{int(time.time())}"


def load_mcp_servers_config(config_store: ConfigStore) -> list[dict[str, Any]]:
    path = config_store.mcp_config_path
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("servers"), list):
            return [dict(s) for s in data["servers"] if isinstance(s, dict)]
        if isinstance(data, list):
            return [dict(s) for s in data if isinstance(s, dict)]
    except Exception:
        pass
    return []


def save_mcp_servers_config(config_store: ConfigStore, servers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clean_list: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for s in servers:
        if not isinstance(s, dict):
            continue
        sid = _sanitize_server_id(str(s.get("id") or s.get("name") or ""))
        if sid in seen_ids:
            continue
        seen_ids.add(sid)
        cmd = str(s.get("command") or "").strip()
        if not cmd:
            continue
        args = [str(a) for a in (s.get("args") or []) if str(a).strip()]
        env = {str(k): str(v) for k, v in (s.get("env") or {}).items()} if isinstance(s.get("env"), dict) else {}
        ro_tools = [str(t).strip() for t in (s.get("readonly_tools") or []) if str(t).strip()]
        clean_list.append(
            {
                "id": sid,
                "name": str(s.get("name") or sid).strip(),
                "command": cmd,
                "args": args,
                "env": env,
                "cwd": str(s.get("cwd") or "").strip(),
                "enabled": bool(s.get("enabled", True)),
                "readonly_tools": ro_tools,
                "trust_all_readonly": bool(s.get("trust_all_readonly", False)),
            }
        )
    config_store.mcp_config_path.write_text(
        json.dumps({"servers": clean_list}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return clean_list


def build_export_mcp_snippets(config_store: ConfigStore, *, allow_proposals: bool = False) -> dict[str, Any]:
    """Generate ready-to-paste MCP snippets for external clients and DeepSeek Harness."""
    py_exe = sys.executable
    data_dir = str(config_store.data_dir)
    args = ["-m", "zhengli.harness.mcp_server", "--data-dir", data_dir]
    if allow_proposals:
        args.append("--allow-proposals")

    standard_json = json.dumps(
        {
            "mcpServers": {
                "zhengli": {
                    "command": py_exe,
                    "args": args,
                }
            }
        },
        ensure_ascii=False,
        indent=2,
    )
    dsh_args_str = ", ".join(json.dumps(a, ensure_ascii=False) for a in args)
    dsh_yaml = (
        "# 写入 ~/.dsh/profiles/web/cordis.patch.yml（接入 DeepSeek Harness）\n"
        "- insert:\n"
        "  - id: mcp-zhengli\n"
        "    name: '@deepseek-ai/dsh-mcp-client'\n"
        "    config:\n"
        "      serverName: zhengli\n"
        "      transport: stdio\n"
        f"      command: {json.dumps(py_exe, ensure_ascii=False)}\n"
        f"      args: [{dsh_args_str}]\n"
    )
    return {
        "command": py_exe,
        "args": args,
        "allow_proposals": allow_proposals,
        "standard_json": standard_json,
        "dsh_cordis_yaml": dsh_yaml,
    }


class StdioMcpConnection:
    """Thread-safe newline-delimited JSON-RPC 2.0 subprocess MCP client."""

    def __init__(self, server_cfg: dict[str, Any]) -> None:
        self.cfg = dict(server_cfg)
        self._lock = threading.Lock()
        self._req_lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._pending: dict[int, queue.Queue[dict[str, Any] | None]] = {}
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._initialized = False

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._initialized

    def start(self, *, timeout: float = 20.0) -> None:
        with self._lock:
            if self.is_alive():
                return
            self.close()
            cmd = [str(self.cfg["command"]), *[str(a) for a in (self.cfg.get("args") or [])]]
            env = dict(os.environ)
            for k, v in (self.cfg.get("env") or {}).items():
                env[str(k)] = str(v)
            cwd_raw = str(self.cfg.get("cwd") or "").strip()
            cwd = cwd_raw if cwd_raw and Path(cwd_raw).is_dir() else None
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=cwd,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            self._proc = proc
            self._reader_thread = threading.Thread(
                target=self._read_stdout_loop,
                args=(proc,),
                name=f"zhengli-mcp-out-{self.cfg.get('id', '')}",
                daemon=True,
            )
            self._stderr_thread = threading.Thread(
                target=self._read_stderr_loop,
                args=(proc,),
                name=f"zhengli-mcp-err-{self.cfg.get('id', '')}",
                daemon=True,
            )
            self._reader_thread.start()
            self._stderr_thread.start()

        init_res = self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "zhengli-harness", "version": "0.7.0"},
            },
            timeout=timeout,
        )
        if not isinstance(init_res, dict):
            raise RuntimeError("MCP initialize returned invalid response")
        self.notify("notifications/initialized", {})
        self._initialized = True

    def _read_stdout_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                txt = line.strip()
                if not txt:
                    continue
                try:
                    msg = json.loads(txt)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and "id" in msg and msg["id"] is not None:
                    req_id = msg["id"]
                    with self._req_lock:
                        q = self._pending.get(req_id)
                    if q is not None:
                        q.put(msg)
        except Exception:
            pass
        finally:
            with self._req_lock:
                for q in self._pending.values():
                    q.put(None)

    def _read_stderr_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stderr is not None
        try:
            for line in proc.stderr:
                clean = line.strip()
                if clean:
                    self._stderr_tail.append(clean)
        except Exception:
            pass

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        with self._req_lock:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> Any:
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise RuntimeError("MCP 子进程未运行或已退出。")

        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1)
        with self._req_lock:
            req_id = self._next_id
            self._next_id += 1
            self._pending[req_id] = q
            payload = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": params or {},
            }
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except OSError as exc:
                self._pending.pop(req_id, None)
                raise RuntimeError(f"发送 MCP 请求失败：{exc}") from exc

        try:
            msg = q.get(timeout=max(1.0, float(timeout)))
        except queue.Empty as exc:
            stderr_note = " | ".join(list(self._stderr_tail)[-3:])
            raise TimeoutError(f"MCP 请求 `{method}` 超时 ({timeout}s)。{stderr_note}") from exc
        finally:
            with self._req_lock:
                self._pending.pop(req_id, None)

        if msg is None:
            stderr_note = " | ".join(list(self._stderr_tail)[-3:])
            raise RuntimeError(f"MCP 服务已断开连接。{stderr_note}")
        if "error" in msg and msg["error"] is not None:
            err = msg["error"]
            raise RuntimeError(
                err.get("message") if isinstance(err, dict) else str(err)
            )
        return msg.get("result")

    def list_tools(self, *, timeout: float = 20.0) -> list[dict[str, Any]]:
        if not self.is_alive():
            self.start(timeout=timeout)
        res = self.request("tools/list", {}, timeout=timeout)
        tools = res.get("tools") if isinstance(res, dict) else []
        return [dict(t) for t in (tools or []) if isinstance(t, dict)]

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        if not self.is_alive():
            self.start(timeout=timeout)
        res = self.request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=timeout,
        )
        if not isinstance(res, dict):
            return {"ok": True, "result": res}
        is_err = bool(res.get("isError", False))
        content = res.get("content") or []
        texts: list[str] = []
        for c in content:
            if isinstance(c, dict) and c.get("type") == "text":
                texts.append(str(c.get("text") or ""))
        joined = "\n".join(texts).strip()
        if is_err:
            return {"ok": False, "error": joined or "MCP 工具执行失败"}
        # Parse JSON text if valid so LLM receives structured data cleanly
        if joined.startswith(("{", "[")):
            try:
                parsed = json.loads(joined)
                if isinstance(parsed, dict):
                    return parsed
                return {"ok": True, "data": parsed}
            except json.JSONDecodeError:
                pass
        return {"ok": True, "output": joined}

    def close(self) -> None:
        self._initialized = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


class McpClientManager:
    """Manages enabled local stdio MCP servers, tool discovery, and safe invocation."""

    def __init__(self, config_store: ConfigStore) -> None:
        self.config_store = config_store
        self._lock = threading.Lock()
        self._conns: dict[str, StdioMcpConnection] = {}
        self._tools_cache: dict[str, list[dict[str, Any]]] = {}

    def list_servers(self) -> list[dict[str, Any]]:
        servers = load_mcp_servers_config(self.config_store)
        with self._lock:
            for s in servers:
                sid = s["id"]
                conn = self._conns.get(sid)
                s["connected"] = bool(conn and conn.is_alive())
                s["cached_tools_count"] = len(self._tools_cache.get(sid) or [])
        return servers

    def upsert_server(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        servers = load_mcp_servers_config(self.config_store)
        sid = _sanitize_server_id(str(cfg.get("id") or cfg.get("name") or ""))
        new_entry = {**cfg, "id": sid}
        replaced = False
        for i, existing in enumerate(servers):
            if existing["id"] == sid:
                servers[i] = new_entry
                replaced = True
                break
        if not replaced:
            servers.append(new_entry)
        saved = save_mcp_servers_config(self.config_store, servers)
        self._drop_connection(sid)
        return saved

    def delete_server(self, server_id: str) -> list[dict[str, Any]]:
        servers = [s for s in load_mcp_servers_config(self.config_store) if s["id"] != server_id]
        saved = save_mcp_servers_config(self.config_store, servers)
        self._drop_connection(server_id)
        return saved

    def _drop_connection(self, server_id: str) -> None:
        with self._lock:
            conn = self._conns.pop(server_id, None)
            self._tools_cache.pop(server_id, None)
        if conn is not None:
            conn.close()

    def _get_or_create_conn(self, cfg: dict[str, Any]) -> StdioMcpConnection:
        sid = cfg["id"]
        with self._lock:
            conn = self._conns.get(sid)
            if conn is None:
                conn = StdioMcpConnection(cfg)
                self._conns[sid] = conn
            return conn

    def _is_tool_readonly(self, cfg: dict[str, Any], tool: dict[str, Any]) -> bool:
        tname = str(tool.get("name") or "")
        ann = tool.get("annotations")
        if isinstance(ann, dict) and ann.get("readOnlyHint") is True:
            return True
        ro_set = {str(x).strip() for x in (cfg.get("readonly_tools") or []) if str(x).strip()}
        if tname in ro_set:
            return True
        if cfg.get("trust_all_readonly"):
            return True
        return False

    def test_server(self, server_id: str) -> dict[str, Any]:
        servers = {s["id"]: s for s in load_mcp_servers_config(self.config_store)}
        cfg = servers.get(server_id)
        if not cfg:
            raise FileNotFoundError(f"未找到 MCP Server 配置：{server_id}")
        t0 = time.perf_counter()
        conn = self._get_or_create_conn(cfg)
        tools = conn.list_tools(timeout=20.0)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        with self._lock:
            self._tools_cache[server_id] = tools
        formatted = [
            {
                "name": str(t.get("name") or ""),
                "description": str(t.get("description") or ""),
                "readonly": self._is_tool_readonly(cfg, t),
            }
            for t in tools
        ]
        return {
            "ok": True,
            "server_id": server_id,
            "elapsed_ms": elapsed_ms,
            "tools": formatted,
        }

    def get_external_tool_specs(self) -> list[dict[str, Any]]:
        """Discover OpenAI schemas and metadata for all enabled external MCP servers."""
        servers = load_mcp_servers_config(self.config_store)
        specs: list[dict[str, Any]] = []
        for cfg in servers:
            if not cfg.get("enabled", True):
                continue
            sid = cfg["id"]
            try:
                with self._lock:
                    tools = list(self._tools_cache.get(sid) or [])
                if not tools:
                    conn = self._get_or_create_conn(cfg)
                    tools = conn.list_tools(timeout=12.0)
                    with self._lock:
                        self._tools_cache[sid] = tools
            except Exception:
                # Gracefully skip broken/offline external MCP servers without breaking core chat
                continue

            for t in tools:
                tname = str(t.get("name") or "").strip()
                if not tname:
                    continue
                ro = self._is_tool_readonly(cfg, t)
                full_name = f"mcp__{sid}__{tname}"
                desc = str(t.get("description") or f"External MCP tool {tname} ({sid})").strip()
                if not ro:
                    desc += " [写副作用工具：调用后将生成待确认卡片，用户点击确认后才执行]"
                params = t.get("inputSchema")
                if not isinstance(params, dict):
                    params = {"type": "object", "properties": {}}
                specs.append(
                    {
                        "full_name": full_name,
                        "server_id": sid,
                        "server_name": cfg.get("name") or sid,
                        "tool_name": tname,
                        "readonly": ro,
                        "schema": {
                            "type": "function",
                            "function": {
                                "name": full_name,
                                "description": desc[:500],
                                "parameters": params,
                            },
                        },
                    }
                )
        return specs

    def call_external_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        servers = {s["id"]: s for s in load_mcp_servers_config(self.config_store)}
        cfg = servers.get(server_id)
        if not cfg:
            return {"ok": False, "error": f"外部 MCP Server '{server_id}' 未配置或已删除。"}
        if not cfg.get("enabled", True):
            return {"ok": False, "error": f"外部 MCP Server '{server_id}' 当前已停用。"}
        conn = self._get_or_create_conn(cfg)
        return conn.call_tool(tool_name, arguments or {}, timeout=60.0)

    def close_all(self) -> None:
        with self._lock:
            conns = list(self._conns.values())
            self._conns.clear()
            self._tools_cache.clear()
        for c in conns:
            try:
                c.close()
            except Exception:
                pass
