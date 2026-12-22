"""Strict-offline local LLM/VLM client powered by Niko1221/Strata (with OpenAI-compat support)."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from zhengli.ai.prompts import (
    AnalysisProfile,
    ClassificationOutput,
    build_batch_text_messages,
    build_messages,
    build_video_storyboard_messages,
    build_visual_grid_messages,
    parse_batch_classification_json,
    parse_classification_json,
    parse_video_storyboard_response,
    parse_visual_grid_response,
)
from zhengli.config import AppSettings
from zhengli.extractors.pipeline import ExtractedContent
from zhengli.scanner.walker import ScannedUnit
from zhengli.taxonomy import TaxonomyConfig, resolve_preset_target
from zhengli.utils import validate_offline_url

RECOMMENDED_STRATA_MODELS: list[dict[str, Any]] = [
    {
        "family": "qwen4-35b-a3b",
        "quant": "UD-IQ4_XS",
        "model": "qwen4-35b-a3b-ud-iq4_xs",
        "title": "Qwen4-35B-A3B (UD-IQ4_XS)",
        "size_gb": 30.7,
        "vision": True,
        "recommended": True,
        "note": "High-accuracy Qwen4 MoE GGUF with mmproj-BF16 vision reader & MTP drafter",
    },
    {
        "family": "qwen4-35b-a3b",
        "quant": "UD-IQ3_XXS",
        "model": "Qwen4-35B-A3B",
        "title": "Qwen4-35B-A3B (UD-IQ3_XXS)",
        "size_gb": 27.6,
        "vision": True,
        "recommended": False,
        "note": "Smaller Qwen4 MoE GGUF with mmproj-BF16 vision & MTP",
    },
    {
        "family": "qwen36",
        "quant": "UD-Q4_K_XL",
        "model": "Qwen3.6-35B-A3B",
        "title": "Qwen3.6-35B-A3B (UD-Q4_K_XL)",
        "size_gb": 22.9,
        "vision": True,
        "recommended": False,
        "note": "Lighter 22.9 GB bilingual MoE with strata-vision",
    },
    {
        "family": "ornith",
        "quant": "Q4_K_M",
        "model": "Ornith-1.5-35B-A3B",
        "title": "Ornith-1.5-35B-A3B (Q4_K_M)",
        "size_gb": 21.7,
        "vision": True,
        "recommended": False,
        "note": "Compact 35B-A3B MoE vision model",
    },
]

_OWNED_STRATA_LOCK = threading.Lock()
_OWNED_STRATA_PIDS: dict[int, dict[str, Any]] = {}

_LAST_AI_ACTIVITY_LOCK = threading.Lock()
_LAST_AI_ACTIVITY_TS: float = 0.0
_ACTIVE_AI_CALLS: int = 0

_STRATA_PROC_MARKERS = (
    "strata-q4-lite",
    "strata-vision",
    "strata-engine",
    "strata.exe",
    "strata.cmd",
    "strata_cli",
    "strata_control",
    "serve\\server.py",
    "serve/server.py",
)


def touch_ai_activity() -> float:
    """Record current timestamp as recent local AI usage."""
    global _LAST_AI_ACTIVITY_TS
    now = time.time()
    with _LAST_AI_ACTIVITY_LOCK:
        _LAST_AI_ACTIVITY_TS = max(_LAST_AI_ACTIVITY_TS, now)
        return _LAST_AI_ACTIVITY_TS


def begin_ai_activity() -> None:
    """Mark an in-flight local AI request."""
    global _LAST_AI_ACTIVITY_TS, _ACTIVE_AI_CALLS
    now = time.time()
    with _LAST_AI_ACTIVITY_LOCK:
        _ACTIVE_AI_CALLS += 1
        _LAST_AI_ACTIVITY_TS = max(_LAST_AI_ACTIVITY_TS, now)


def end_ai_activity() -> None:
    """Mark completion of an in-flight local AI request and refresh idle baseline."""
    global _LAST_AI_ACTIVITY_TS, _ACTIVE_AI_CALLS
    now = time.time()
    with _LAST_AI_ACTIVITY_LOCK:
        _ACTIVE_AI_CALLS = max(0, _ACTIVE_AI_CALLS - 1)
        _LAST_AI_ACTIVITY_TS = max(_LAST_AI_ACTIVITY_TS, now)


def get_local_ai_activity() -> tuple[float, int]:
    """Return (last_activity_unix_ts, active_in_flight_calls)."""
    with _LAST_AI_ACTIVITY_LOCK:
        return _LAST_AI_ACTIVITY_TS, _ACTIVE_AI_CALLS


def _strata_home() -> Path:
    if env := os.environ.get("STRATA_DATA_DIR"):
        return Path(env)
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            return Path(local_app) / "Strata"
    return Path.home() / ".local" / "share" / "strata"


def find_strata_executable() -> str | None:
    """Locate the installed Niko1221/Strata CLI (`strata.cmd` / `strata.exe` / `strata`)."""
    found = shutil.which("strata")
    if found:
        return found

    home = _strata_home()
    candidates = [
        home / "terminal" / "current" / "bin" / "strata.cmd",
        home / "terminal" / "current" / "bin" / "strata.exe",
        home / "terminal" / "current" / "bin" / "strata",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)

    term_dir = home / "terminal"
    if term_dir.is_dir():
        versions = sorted(
            (d for d in term_dir.iterdir() if d.is_dir() and d.name != "current"),
            key=lambda d: d.name,
            reverse=True,
        )
        for vdir in versions:
            for name in ("strata.cmd", "strata.exe", "strata"):
                cand = vdir / "bin" / name
                if cand.is_file():
                    return str(cand)
    return None


def _has_installed_engine(home: Path) -> tuple[bool, list[str]]:
    """Detect whether at least one compiled Strata engine & vision reader binary exists locally."""
    found: list[str] = []
    for sub in ("components", "engines", "engine"):
        root = home / sub
        if not root.is_dir():
            continue
        for pat in ("strata-engine*", "strata-vision*", "strata-q4-lite*", "strata.exe"):
            for p in root.rglob(pat):
                if p.is_file() and p.suffix.lower() in ("", ".exe"):
                    found.append(p.name)
    unique = sorted(set(found))
    return bool(unique), unique[:20]


def _parse_context_from_profile(raw: dict[str, Any]) -> int | None:
    ctx = raw.get("context") or raw.get("ctx")
    if isinstance(ctx, int):
        return ctx
    args = raw.get("args")
    if isinstance(args, list):
        for i, item in enumerate(args[:-1]):
            if str(item) in ("--max-context", "--context", "-c"):
                try:
                    return int(str(args[i + 1]))
                except ValueError:
                    return None
    return None


def list_strata_profiles(extra_paths: list[str] | None = None) -> list[dict[str, Any]]:
    """List installed local Strata run configs (explicit custom paths first, then workspace & install dir)."""
    candidates: list[tuple[Path, bool]] = []
    for ep in extra_paths or []:
        cleaned = (ep or "").strip()
        if cleaned:
            p = Path(cleaned)
            if p.is_file():
                candidates.append((p, True))

    local_dir = Path.cwd() / ".zhengli"
    if local_dir.is_dir():
        for cfg_file in sorted(local_dir.glob("strata-*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            candidates.append((cfg_file, True))

    home = _strata_home()
    install_dir = home / "install"
    if install_dir.is_dir():
        for cfg_file in sorted(install_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            candidates.append((cfg_file, False))

    seen: set[str] = set()
    profiles: list[dict[str, Any]] = []
    for cfg_file, is_custom in candidates:
        norm = os.path.normcase(os.path.abspath(str(cfg_file)))
        if norm in seen:
            continue
        seen.add(norm)
        try:
            raw = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        if not any(k in raw for k in ("model_name", "model", "exe", "pack", "args")):
            continue
        vision_cfg = raw.get("vision")
        mmproj_ok = bool(isinstance(vision_cfg, dict) and vision_cfg.get("mmproj") and Path(str(vision_cfg["mmproj"])).is_file())
        profiles.append(
            {
                "name": str(raw.get("model_name") or raw.get("name") or cfg_file.stem),
                "filename": cfg_file.name,
                "path": str(cfg_file),
                "arch": str(raw.get("arch") or ""),
                "vision": bool(vision_cfg) and (mmproj_ok or not isinstance(vision_cfg, dict)),
                "context": _parse_context_from_profile(raw),
                "custom": is_custom,
            }
        )
    return profiles


def build_strata_install_command(settings: AppSettings) -> str:
    """Build the exact non-interactive CLI command to download/setup the configured Strata MoE model."""
    parsed = urlparse(settings.ai_base_url or "http://127.0.0.1:8080/v1")
    port = parsed.port or 8080
    parts = [
        "strata",
        "launch",
        "--family",
        settings.strata_family or "qwen4-35b-a3b",
        "--model",
        settings.strata_quant or "UD-IQ3_XXS",
        "--context",
        settings.strata_context or "32k",
        "--vision",
        settings.strata_vision or "on",
        "--parallel",
        str(settings.strata_parallel or 1),
        "--access",
        "local",
        "--port",
        str(port),
    ]
    if (settings.strata_family or "").lower() == "qwen4-35b-a3b" and not settings.ai_thinking:
        parts.extend(["--effort", "off"])
    if settings.strata_data_dir.strip():
        parts.extend(["--data-dir", f'"{settings.strata_data_dir.strip()}"'])
    parts.extend(["--tune", "skip", "--no-tui", "--yes"])
    return " ".join(parts)


def get_strata_inventory(settings: AppSettings) -> dict[str, Any]:
    """Return local read-only Strata CLI, CUDA engine, vision reader, and model profile inventory."""
    home = _strata_home()
    exe = find_strata_executable()
    engine_ok, engine_bins = _has_installed_engine(home)
    profiles = list_strata_profiles(extra_paths=[settings.strata_profile_path])
    has_vision_reader = any("vision" in b.lower() for b in engine_bins)
    return {
        "home": str(home),
        "cli_installed": bool(exe),
        "executable": exe or "",
        "engine_installed": engine_ok,
        "engine_binaries": engine_bins,
        "vision_reader_installed": has_vision_reader,
        "active_profile_path": settings.strata_profile_path.strip(),
        "profiles": profiles,
        "profiles_count": len(profiles),
        "recommended_models": RECOMMENDED_STRATA_MODELS,
        "install_command": build_strata_install_command(settings),
    }


def _strata_cmd_argv(exe: str, args: list[str]) -> list[str]:
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/c", exe, *args]
    return [exe, *args]


def _server_root(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if url.endswith("/v1"):
        return url[:-3]
    return url


def start_local_strata(settings: AppSettings, wait_sec: float = 12.0) -> dict[str, Any]:
    """Start local headless Strata inference server on localhost (`--offline` when enabled).

    Never triggers an unprompted multi-GB model download; returns `needs_model_install=True`
    with the exact `strata launch ...` command if no local profile is installed yet.
    """
    if settings.ai_provider != "strata":
        raise ValueError("One-click Strata start is only supported when provider is 'strata'.")

    # Smart VRAM Yield: release any cached ONNX DirectML GPU memory before Strata 35B loads.
    try:
        from zhengli.ai.semantic_engine import unload_all_semantic_engines

        unload_all_semantic_engines()
    except Exception:
        pass

    url = validate_offline_url(settings.ai_base_url, allow_lan=False)
    client = LocalAIClient(settings)
    current = client.health_check(timeout_sec=1.5)
    if current["reachable"]:
        return {
            "ok": True,
            "started": False,
            "already_running": True,
            "needs_model_install": False,
            "executable": find_strata_executable() or "",
            "pid": None,
            "install_command": build_strata_install_command(settings),
            "health": current,
            "error": "",
        }

    exe = find_strata_executable()
    if not exe:
        return {
            "ok": False,
            "started": False,
            "already_running": False,
            "needs_model_install": False,
            "executable": "",
            "pid": None,
            "install_command": "irm -TimeoutSec 120 https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex",
            "health": current,
            "error": "Strata CLI not found on PATH or in %LOCALAPPDATA%\\Strata\\terminal.",
        }

    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8080
    explicit_profile = settings.strata_profile_path.strip()
    profiles = list_strata_profiles(extra_paths=[explicit_profile])
    preset = settings.strata_preset.strip()

    if explicit_profile and Path(explicit_profile).is_file():
        sub_args = [
            "serve",
            "--profile",
            explicit_profile,
            "--host",
            host,
            "--port",
            str(port),
        ]
        if settings.strata_parallel > 1:
            sub_args.extend(["--parallel", str(settings.strata_parallel)])
        if settings.strata_offline:
            sub_args.append("--offline")
    elif preset:
        sub_args = [
            "launch",
            "--preset",
            preset,
            "--access",
            "local",
            "--listen",
            host,
            "--port",
            str(port),
            "--vision",
            settings.strata_vision,
            "--parallel",
            str(settings.strata_parallel),
            "--no-tui",
        ]
    elif profiles:
        # Prefer vision-enabled custom/matching profile first, else most recent installed profile.
        want = (settings.ai_model or "").strip().lower()
        chosen = next(
            (p for p in profiles if p.get("vision") and want and want in p["name"].lower()),
            None,
        ) or next(
            (p for p in profiles if want and want in p["name"].lower()),
            profiles[0],
        )
        sub_args = [
            "serve",
            "--profile",
            chosen["path"],
            "--host",
            host,
            "--port",
            str(port),
        ]
        if settings.strata_parallel > 1:
            sub_args.extend(["--parallel", str(settings.strata_parallel)])
        if settings.strata_offline:
            sub_args.append("--offline")
    else:
        cmd_str = build_strata_install_command(settings)
        return {
            "ok": False,
            "started": False,
            "already_running": False,
            "needs_model_install": True,
            "executable": exe,
            "pid": None,
            "install_command": cmd_str,
            "health": current,
            "error": (
                "No Strata MoE model is installed locally yet. "
                f"Run once in PowerShell to download & prepare: {cmd_str}"
            ),
        }

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(_strata_cmd_argv(exe, sub_args), **popen_kwargs)
    with _OWNED_STRATA_LOCK:
        _OWNED_STRATA_PIDS[port] = {
            "pid": proc.pid,
            "profile": explicit_profile or preset or "",
            "started_at": time.time(),
        }
    touch_ai_activity()

    deadline = time.monotonic() + max(1.0, wait_sec)
    latest = current
    while time.monotonic() < deadline:
        time.sleep(0.5)
        latest = client.health_check(timeout_sec=1.5)
        if latest["reachable"]:
            return {
                "ok": True,
                "started": True,
                "already_running": False,
                "needs_model_install": False,
                "executable": exe,
                "pid": proc.pid,
                "install_command": build_strata_install_command(settings),
                "health": latest,
                "error": "",
            }
        if proc.poll() is not None and not preset:
            return {
                "ok": False,
                "started": False,
                "already_running": False,
                "needs_model_install": False,
                "executable": exe,
                "pid": proc.pid,
                "install_command": build_strata_install_command(settings),
                "health": latest,
                "error": f"strata exited immediately with code {proc.returncode}.",
            }

    return {
        "ok": False,
        "started": True,
        "already_running": False,
        "needs_model_install": False,
        "executable": exe,
        "pid": proc.pid,
        "install_command": build_strata_install_command(settings),
        "health": latest,
        "error": (
            f"Launched Strata server (PID {proc.pid}); large MoE models can take 20-60s to load into RAM/VRAM. "
            "Click Test Connection again shortly."
        ),
    }


def _is_strata_process(name: str, cmdline: str) -> bool:
    """Return True only if process name or command line positively identifies a Strata runtime."""
    hay = f"{name or ''} {cmdline or ''}".lower()
    if any(m in hay for m in _STRATA_PROC_MARKERS):
        return True
    # Match `--profile ... serve` / `strata serve` invocations reliably.
    return "strata" in hay and ("--profile" in hay or "--engine strata" in hay or " serve " in hay)


def _find_local_port_listeners(port: int) -> list[dict[str, Any]]:
    """Return local TCP listeners on `port` with PID, process name, and command line."""
    if os.name != "nt":
        return []
    ps_script = (
        f"$p = {int(port)}; "
        "$pids = @(Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | "
        "Select-Object -ExpandProperty OwningProcess -Unique); "
        "if (-not $pids -or $pids.Count -eq 0) { "
        "$pids = @(netstat -ano -p tcp | Select-String -Pattern (\":\" + $p + \"\\s+.*LISTENING\\s+(\\d+)\") | "
        "ForEach-Object { [int]$_.Matches[0].Groups[1].Value } | Select-Object -Unique) }; "
        "$out = @(); foreach ($id in $pids) { if ($id -le 0) { continue }; "
        "$proc = Get-CimInstance Win32_Process -Filter (\"ProcessId=\" + $id) -ErrorAction SilentlyContinue; "
        "$out += @{ pid = [int]$id; name = [string]($proc.Name); cmdline = [string]($proc.CommandLine) } }; "
        "if ($out.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject @($out) -Compress }"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        raw = (res.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        rows = parsed if isinstance(parsed, list) else [parsed]
        out: list[dict[str, Any]] = []
        for row in rows:
            if isinstance(row, dict) and row.get("pid"):
                out.append(
                    {
                        "pid": int(row["pid"]),
                        "name": str(row.get("name") or ""),
                        "cmdline": str(row.get("cmdline") or ""),
                    }
                )
        return out
    except Exception:
        return []


def _terminate_pid_tree(pid: int) -> tuple[bool, str]:
    """Terminate a verified Strata process tree cleanly."""
    if pid <= 0:
        return False, "invalid pid"
    if os.name == "nt":
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            msg = (res.stdout or res.stderr or "").strip()
            return res.returncode == 0, msg[:200]
        except Exception as exc:
            return False, str(exc)
    try:
        os.kill(int(pid), signal.SIGTERM)
        return True, f"sent SIGTERM to {pid}"
    except Exception as exc:
        return False, str(exc)


def _request_strata_unload(root: str, headers: dict[str, str]) -> bool:
    """Ask Strata server to unload GPU/RAM engine handles cleanly before process termination."""
    try:
        unload_headers = {k: v for k, v in headers.items() if k.lower() != "origin"}
        unload_headers["Content-Type"] = "application/json"
        with httpx.Client(timeout=4.0, trust_env=False) as client:
            resp = client.post(f"{root}/v1/unload", json={}, headers=unload_headers)
            return resp.status_code in (200, 409)
    except Exception:
        return False


def stop_local_strata(settings: AppSettings, wait_sec: float = 6.0) -> dict[str, Any]:
    """Stop local Strata server cleanly across unload, CLI preset stop, and verified process-tree exit."""
    if settings.ai_provider != "strata":
        raise ValueError("Stop Strata is only supported when provider is 'strata'.")
    url = validate_offline_url(settings.ai_base_url, allow_lan=False)
    parsed = urlparse(url)
    port = parsed.port or 8080
    root = _server_root(url)

    client = LocalAIClient(settings)
    current = client.health_check(timeout_sec=1.5)
    if not current["reachable"]:
        with _OWNED_STRATA_LOCK:
            _OWNED_STRATA_PIDS.pop(port, None)
        return {
            "ok": True,
            "stopped": False,
            "already_stopped": True,
            "method": "already_stopped",
            "pids": [],
            "health": current,
            "message": "Strata server is not running.",
            "error": "",
        }

    messages: list[str] = []
    methods: list[str] = []
    killed_pids: list[int] = []

    # Layer 1: Graceful GPU/RAM engine unload so VRAM/RAM handles release cleanly.
    if _request_strata_unload(root, client._headers()):
        methods.append("unload")
        messages.append("Requested /v1/unload")

    # Layer 2: Only invoke `strata launch --stop` when configured with a launch preset.
    exe = find_strata_executable()
    if settings.strata_preset.strip() and exe:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            res = subprocess.run(
                _strata_cmd_argv(exe, ["launch", "--stop"]),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=15,
                creationflags=creationflags,
            )
            out = (res.stdout or res.stderr or "").strip()
            if out:
                messages.append(out[:200])
            if res.returncode == 0:
                methods.append("launch_stop")
        except Exception as exc:
            messages.append(str(exc))

    # Layer 3: Verified Strata listener & owned PID tree termination (`strata serve` does not exit on /v1/unload).
    listeners = _find_local_port_listeners(port)
    strata_pids: list[int] = []
    foreign_listeners: list[dict[str, Any]] = []
    for entry in listeners:
        if _is_strata_process(entry.get("name", ""), entry.get("cmdline", "")):
            strata_pids.append(int(entry["pid"]))
        else:
            foreign_listeners.append(entry)

    with _OWNED_STRATA_LOCK:
        owned_info = _OWNED_STRATA_PIDS.get(port)
    owned_pid = int(owned_info["pid"]) if owned_info and owned_info.get("pid") else None

    target_pids: list[int] = list(dict.fromkeys(strata_pids))
    if not target_pids and owned_pid and not foreign_listeners:
        target_pids.append(owned_pid)

    if not target_pids and foreign_listeners:
        foreign_desc = ", ".join(
            f"{e.get('name') or 'unknown'}(PID {e.get('pid')})" for e in foreign_listeners[:4]
        )
        err_msg = f"Port {port} is occupied by non-Strata process ({foreign_desc}); refused to terminate."
        latest = client.health_check(timeout_sec=1.0)
        return {
            "ok": False,
            "stopped": False,
            "already_stopped": False,
            "method": "refused",
            "pids": [],
            "health": latest,
            "error": err_msg,
            "message": err_msg,
        }

    for pid in target_pids:
        ok_kill, msg_kill = _terminate_pid_tree(pid)
        if msg_kill:
            messages.append(msg_kill)
        if ok_kill:
            killed_pids.append(pid)
            if "pid_tree" not in methods:
                methods.append("pid_tree")

    deadline = time.monotonic() + max(1.0, wait_sec)
    latest = client.health_check(timeout_sec=1.0)
    while latest["reachable"] and time.monotonic() < deadline:
        time.sleep(0.3)
        latest = client.health_check(timeout_sec=1.0)

    stopped = not latest["reachable"]
    if stopped:
        with _OWNED_STRATA_LOCK:
            _OWNED_STRATA_PIDS.pop(port, None)
        return {
            "ok": True,
            "stopped": True,
            "already_stopped": False,
            "method": "+".join(methods) or "stopped",
            "pids": killed_pids,
            "health": latest,
            "message": " | ".join(messages) if messages else "Stopped local Strata server.",
            "error": "",
        }

    err_text = (
        f"Strata on port {port} is still reachable after stop attempt."
        + (f" ({' | '.join(messages)})" if messages else "")
    )
    return {
        "ok": False,
        "stopped": False,
        "already_stopped": False,
        "method": "+".join(methods) or "failed",
        "pids": killed_pids,
        "health": latest,
        "error": err_text,
        "message": err_text,
    }


def fallback_classify(
    unit: ScannedUnit,
    extracted: ExtractedContent,
    reason: str = "",
    taxonomy: TaxonomyConfig | None = None,
) -> ClassificationOutput:
    """Conservative extension + metadata fallback classifier when AI is disabled or offline.

    Always returns confidence <= 0.60 so watcher auto-move won't move unverified files blindly.
    Maps cleanly onto whichever taxonomy preset (`general` or `asset_library`) is active.
    """
    ext = unit.ext
    name_lower = unit.original_name.lower()
    meta = extracted.metadata

    cat, sub, conf, sensitive = "other", "misc", 0.35, False
    candidates: list[tuple[str, str]] = []

    if unit.media_kind in ("photo", "raw"):
        cat, sub, conf = "photos", "products_objects", 0.45
        if any(k in name_lower for k in ("screenshot", "screen shot", "屏幕截图", "截屏", "snip", "capture")):
            sub, conf = "screenshots", 0.60
            candidates = [("images", "screenshots"), ("photos", "screenshots")]
        elif any(k in name_lower for k in ("发票", "receipt", "invoice", "bill", "账单", "小票")):
            sub, conf = "receipts_invoices", 0.58
            candidates = [("images", "receipts_ids"), ("photos", "receipts_invoices")]
        elif any(k in name_lower for k in ("身份证", "护照", "驾照", "idcard", "passport", "license", "银行卡")):
            sub, conf, sensitive = "ids_certificates", 0.60, True
            candidates = [("images", "receipts_ids"), ("photos", "ids_certificates")]
        elif meta.get("has_alpha"):
            sub, conf = "textures_stock", 0.56
            candidates = [("images", "cutouts_icons"), ("photos", "textures_stock")]
        elif any(k in name_lower for k in ("texture", "pbr", "albedo", "normal", "roughness", "纹理", "贴图")):
            sub, conf = "textures_stock", 0.56
            candidates = [("images", "textures_pbr"), ("photos", "textures_stock")]
        elif any(k in name_lower for k in ("wallpaper", "壁纸")):
            sub, conf = "wallpapers", 0.55
            candidates = [("images", "wallpapers"), ("photos", "wallpapers")]
        elif any(k in name_lower for k in ("meme", "表情", "sticker")) or (ext == ".gif" and meta.get("animated")):
            sub, conf = "memes_stickers", 0.50
            candidates = [("images", "memes_stickers"), ("photos", "memes_stickers")]
        elif meta.get("make") or meta.get("model") or unit.media_kind == "raw":
            sub, conf = "travel_landscapes", 0.45
            candidates = [("images", "scene_refs"), ("photos", "travel_landscapes")]
        else:
            candidates = [("images", "scene_refs"), ("photos", "products_objects")]
    elif unit.media_kind == "video":
        cat, sub, conf = "videos", "personal_clips", 0.45
        if any(k in name_lower for k in ("screen", "录屏", "obs", "bandicam", "tutorial", "教程")):
            sub, conf = "screen_recordings", 0.58
            candidates = [("video_assets", "tutorials_screen"), ("videos", "screen_recordings")]
        elif any(k in name_lower for k in ("green", "chroma", "绿幕", "抠像")):
            sub, conf = "b_roll_footage", 0.56
            candidates = [("video_assets", "green_screen"), ("videos", "b_roll_footage")]
        elif any(k in name_lower for k in ("overlay", "vfx", "particle", "transition", "特效", "转场", "粒子")):
            sub, conf = "b_roll_footage", 0.54
            candidates = [("video_assets", "vfx_overlays"), ("videos", "b_roll_footage")]
        elif any(k in name_lower for k in ("meeting", "zoom", "teams", "会议", "腾讯会议")):
            sub, conf = "meetings_talks", 0.58
            candidates = [("video_assets", "tutorials_screen"), ("videos", "meetings_talks")]
        elif meta.get("orientation") in ("vertical", "portrait") and (extracted.duration_sec or 999) <= 180:
            sub, conf = "short_videos", 0.50
            candidates = [("video_assets", "vertical_clips"), ("videos", "short_videos")]
        elif (extracted.duration_sec or 0) >= 1800:
            sub, conf = "movies_shows", 0.48
            candidates = [("video_assets", "film_clips"), ("videos", "movies_shows")]
        else:
            candidates = [("video_assets", "b_roll"), ("videos", "personal_clips")]
    elif unit.media_kind == "document":
        cat, sub, conf = "documents", "work_reports", 0.45
        if ext in {".xls", ".xlsx", ".xlsm", ".ods"}:
            sub, conf = "spreadsheets", 0.58
            candidates = [("docs_copy", "spreadsheets"), ("documents", "spreadsheets")]
        elif ext == ".pptx":
            sub, conf = "work_reports", 0.55
            candidates = [("design_resources", "presentation_templates"), ("docs_copy", "proposals_reports"), ("documents", "work_reports")]
        elif any(k in name_lower for k in ("发票", "invoice", "receipt", "报销", "财务", "tax", "账单")):
            sub, conf = "finance_invoices", 0.58
            candidates = [("docs_copy", "invoices_finance"), ("documents", "finance_invoices")]
        elif any(k in name_lower for k in ("合同", "协议", "contract", "nda", "agreement", "报价")):
            sub, conf = "contracts", 0.58
            candidates = [("docs_copy", "contracts_quotes"), ("documents", "contracts")]
        elif any(k in name_lower for k in ("简历", "resume", "cv", "offer")):
            sub, conf = "resumes", 0.58
            candidates = [("docs_copy", "proposals_reports"), ("documents", "resumes")]
        elif any(k in name_lower for k in ("说明", "手册", "manual", "guide", "datasheet", "规范")):
            sub, conf = "manuals", 0.55
            candidates = [("docs_copy", "manuals_specs"), ("documents", "manuals")]
        elif any(k in name_lower for k in ("prompt", "提示词", "文案", "脚本", "note", "笔记")):
            sub, conf = "study_notes", 0.55
            candidates = [("docs_copy", "notes_prompts"), ("documents", "study_notes")]
        elif any(k in name_lower for k in ("身份证", "护照", "体检", "病历", "medical", "passport")):
            sub, conf, sensitive = "personal_sensitive", 0.58, True
            candidates = [("docs_copy", "personal_sensitive"), ("documents", "personal_sensitive")]
        else:
            candidates = [("docs_copy", "proposals_reports"), ("documents", "work_reports")]
    elif unit.media_kind == "design":
        cat, conf = "design", 0.60
        if ext in {".ttf", ".otf", ".woff", ".woff2", ".ttc"}:
            sub = "fonts"
            candidates = [("design_resources", "fonts"), ("design", "fonts")]
        elif ext in {".cube", ".3dl", ".look"}:
            sub = "luts"
            candidates = [("design_resources", "luts"), ("design", "luts")]
        elif ext in {".svg", ".eps", ".ai"}:
            sub = "vectors_icons"
            candidates = [("design_resources", "vectors"), ("design", "vectors_icons")]
        elif ext in {".blend", ".obj", ".fbx", ".glb", ".gltf", ".c4d"}:
            sub = "models_3d"
            candidates = [("design_resources", "models_3d"), ("design", "models_3d")]
        else:
            sub = "source_files"
            candidates = [("design_resources", "psd_layered"), ("design", "source_files")]
    elif unit.media_kind == "audio":
        cat, conf = "audio", 0.52
        if (extracted.duration_sec or 999) <= 15 or any(k in name_lower for k in ("sfx", "音效", "click", "whoosh")):
            sub = "sfx"
            candidates = [("audio_assets", "sfx"), ("audio", "sfx")]
        elif any(k in name_lower for k in ("ambience", "ambient", "rain", "wind", "环境", "白噪音")):
            sub = "sfx"
            candidates = [("audio_assets", "ambience"), ("audio", "sfx")]
        elif any(k in name_lower for k in ("podcast", "录音", "voice", "memo", "播客", "会议", "旁白")):
            sub = "voice_podcasts"
            candidates = [("audio_assets", "voice_narration"), ("audio", "voice_podcasts")]
        else:
            sub = "music"
            candidates = [("audio_assets", "bgm_music"), ("audio", "music")]
    elif unit.media_kind == "ebook":
        cat, conf = "ebooks", 0.60
        sub = "comics" if ext in {".cbz", ".cbr"} else "books"
        candidates = [("ebooks", sub), ("code_packages", "ebooks")]
    elif unit.media_kind == "code_data":
        cat, conf = "code_data", 0.58
        if ext == ".ipynb":
            sub = "notebooks"
            candidates = [("code_data", "notebooks"), ("code_packages", "scripts")]
        elif ext in {".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".xml", ".sqlite", ".db", ".parquet"}:
            sub = "datasets"
            candidates = [("code_packages", "datasets"), ("code_data", "datasets")]
        else:
            sub = "scripts"
            candidates = [("code_packages", "scripts"), ("code_data", "scripts")]
    elif unit.media_kind == "archive_installer":
        cat, conf = "archives_installers", 0.60
        if ext in {".exe", ".msi", ".msix", ".apk", ".dmg"}:
            sub = "installers"
            candidates = [("code_packages", "installers"), ("archives_installers", "installers")]
        elif ext in {".iso", ".img"}:
            sub = "disk_images"
            candidates = [("code_packages", "disk_images"), ("archives_installers", "disk_images")]
        else:
            sub = "archives"
            candidates = [("code_packages", "asset_archives"), ("archives_installers", "archives")]

    if taxonomy is not None and candidates:
        mapped = resolve_preset_target(taxonomy, candidates)
        if mapped is not None:
            cat, sub = mapped
    elif taxonomy is not None:
        c_def, s_def = taxonomy.resolve(cat, sub)
        cat, sub = c_def.id, s_def.id

    return ClassificationOutput(
        category_id=cat,
        subcategory_id=sub,
        confidence=conf,
        caption=f"{unit.original_name} ({unit.media_kind})",
        tags=[unit.media_kind] + ([ext.lstrip(".")] if ext else []),
        sensitive=sensitive,
        sensitive_reason="Filename sensitive keyword" if sensitive else "",
        reasoning=reason or "Heuristic extension/filename fallback (AI skipped or unavailable)",
    )


class LocalAIClient:
    """Strict-offline client for Niko1221/Strata (`/v1/status` + `/v1/chat/completions`) and OpenAI-compat servers."""

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings
        self.base_url = validate_offline_url(settings.ai_base_url, allow_lan=settings.ai_allow_lan)
        self._resolved_model_cache: str = ""
        self._http_lock = threading.Lock()
        self._http_client: httpx.Client | None = None

    def _get_http_client(self) -> httpx.Client:
        with self._http_lock:
            if self._http_client is None or self._http_client.is_closed:
                timeout = httpx.Timeout(self.settings.ai_timeout_sec, connect=10.0)
                limits = httpx.Limits(max_keepalive_connections=4, max_connections=8)
                self._http_client = httpx.Client(timeout=timeout, limits=limits, trust_env=False)
            return self._http_client

    def close(self) -> None:
        with self._http_lock:
            if self._http_client is not None and not self._http_client.is_closed:
                self._http_client.close()
                self._http_client = None

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.settings.ai_api_key:
            headers["Authorization"] = f"Bearer {self.settings.ai_api_key}"
        return headers

    def _pick_model(self, has_images: bool) -> str:
        if not has_images and self.settings.ai_text_model.strip():
            return self.settings.ai_text_model.strip()
        if self._resolved_model_cache:
            return self._resolved_model_cache
        return self.settings.ai_model.strip() or "auto"

    def health_check(self, timeout_sec: float = 5.0) -> dict[str, Any]:
        """Probe local Strata (`/v1/status` + `/v1/models`) or OpenAI-compatible server."""
        inv = get_strata_inventory(self.settings)
        base_payload: dict[str, Any] = {
            "reachable": False,
            "provider": self.settings.ai_provider,
            "base_url": self.settings.ai_base_url,
            "models": [],
            "active_model": self.settings.ai_model,
            "active_model_installed": False,
            "vision_enabled": None,
            "engine_version": "",
            "context_length": None,
            "concurrency_serving": None,
            "gpu": None,
            "ram": None,
            "strata_installed": inv["cli_installed"],
            "strata_engine_installed": inv["engine_installed"],
            "strata_vision_reader_installed": inv["vision_reader_installed"],
            "strata_profiles_count": inv["profiles_count"],
            "strata_install_command": inv["install_command"],
            "recommended_models": [m["title"] for m in RECOMMENDED_STRATA_MODELS],
            "recommended_strata_models": RECOMMENDED_STRATA_MODELS,
            "error": "",
        }
        try:
            url = validate_offline_url(self.settings.ai_base_url, allow_lan=self.settings.ai_allow_lan)
        except ValueError as exc:
            base_payload["error"] = str(exc)
            return base_payload

        root = _server_root(url)
        models: list[str] = []
        status_doc: dict[str, Any] | None = None
        try:
            with httpx.Client(timeout=timeout_sec, trust_env=False) as client:
                if self.settings.ai_provider == "strata":
                    try:
                        st_resp = client.get(f"{root}/v1/status", headers=self._headers())
                        if st_resp.status_code == 200:
                            status_doc = st_resp.json()
                    except httpx.HTTPStatusError:
                        status_doc = None

                m_resp = client.get(f"{root}/v1/models", headers=self._headers())
                m_resp.raise_for_status()
                m_data = m_resp.json()
                models = [str(m.get("id", "")) for m in m_data.get("data", []) if m.get("id")]

            loaded_model = ""
            if isinstance(status_doc, dict) and status_doc.get("model"):
                loaded_model = str(status_doc["model"])
                if loaded_model and loaded_model not in models:
                    models.insert(0, loaded_model)

            configured = self.settings.ai_model.strip()
            if loaded_model:
                self._resolved_model_cache = loaded_model
            elif models:
                self._resolved_model_cache = configured if configured in models else models[0]

            installed = bool(
                models
                and (
                    not configured
                    or configured.lower() == "auto"
                    or configured in models
                    or any(configured.lower() in m.lower() for m in models)
                    or (self.settings.ai_provider == "strata" and bool(loaded_model or models))
                )
            )
            vision_info = status_doc.get("vision") if isinstance(status_doc, dict) else None
            machine = status_doc.get("machine") if isinstance(status_doc, dict) else None
            ctx_info = status_doc.get("context") if isinstance(status_doc, dict) else None
            conc_info = status_doc.get("concurrency") if isinstance(status_doc, dict) else None
            activity_info = status_doc.get("activity") if isinstance(status_doc, dict) else None

            base_payload.update(
                {
                    "reachable": True,
                    "base_url": url,
                    "models": models,
                    "active_model": loaded_model or configured or (models[0] if models else ""),
                    "active_model_installed": installed,
                    "vision_enabled": bool(vision_info.get("enabled"))
                    if isinstance(vision_info, dict)
                    else None,
                    "engine_version": str(status_doc.get("engine") or "")
                    if isinstance(status_doc, dict)
                    else "",
                    "context_length": ctx_info.get("native")
                    if isinstance(ctx_info, dict)
                    else (status_doc.get("cache_max_tokens") if isinstance(status_doc, dict) else None),
                    "concurrency_serving": conc_info.get("serving")
                    if isinstance(conc_info, dict)
                    else None,
                    "gpu": machine.get("gpu") if isinstance(machine, dict) else None,
                    "ram": machine.get("ram") if isinstance(machine, dict) else None,
                    "loaded": bool(status_doc.get("loaded"))
                    if isinstance(status_doc, dict) and "loaded" in status_doc
                    else None,
                    "in_flight": int(activity_info.get("in_flight") or 0)
                    if isinstance(activity_info, dict)
                    else None,
                    "last_request_at": activity_info.get("last_request_at")
                    if isinstance(activity_info, dict)
                    else None,
                    "server_started_at": status_doc.get("started")
                    if isinstance(status_doc, dict)
                    else None,
                    "error": "",
                }
            )
            return base_payload
        except Exception as exc:
            base_payload["base_url"] = url
            base_payload["error"] = str(exc)
            return base_payload

    def _call_raw(
        self,
        system_prompt: str,
        user_prompt: str,
        images_b64: list[str],
        model: str,
        *,
        max_tokens: int = 300,
    ) -> str:
        url = validate_offline_url(self.settings.ai_base_url, allow_lan=self.settings.ai_allow_lan)
        root = _server_root(url)
        endpoint = f"{root}/v1/chat/completions"

        if images_b64:
            content: Any = [{"type": "text", "text": user_prompt}]
            for b64 in images_b64:
                content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    }
                )
        else:
            content = user_prompt

        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "temperature": 0.1,
            "max_tokens": int(max_tokens),
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
        }
        if self.settings.ai_provider == "strata" and not self.settings.ai_thinking:
            # Skip thinking tokens for fast single-pass structured JSON classification on Strata.
            payload["reasoning_effort"] = "none"
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        client = self._get_http_client()
        begin_ai_activity()
        try:
            resp = client.post(endpoint, json=payload, headers=self._headers())
            if resp.status_code in (400, 422) and (
                "reasoning_effort" in payload or "response_format" in payload
            ):
                # Graceful fallback if a particular OpenAI-compat server or model rejects optional hints.
                plain = {
                    k: v
                    for k, v in payload.items()
                    if k not in ("reasoning_effort", "chat_template_kwargs", "response_format")
                }
                resp = client.post(endpoint, json=plain, headers=self._headers())
            resp.raise_for_status()
            body = resp.json()
        finally:
            end_ai_activity()

        choices = body.get("choices") or []
        if not choices:
            raise ValueError("Empty choices returned by local Strata / OpenAI-compatible endpoint.")
        msg = choices[0].get("message") or {}
        return str(msg.get("content") or "")

    def classify(
        self,
        unit: ScannedUnit,
        extracted: ExtractedContent,
        taxonomy: TaxonomyConfig,
        *,
        analysis_profile: AnalysisProfile | None = None,
    ) -> tuple[ClassificationOutput, str, str]:
        """Classify a single unit. Returns (output, model_used, classified_by)."""
        has_images = bool(extracted.vlm_images_b64)
        model = self._pick_model(has_images)
        profile: AnalysisProfile = analysis_profile or self.settings.analysis_profile
        max_tokens = 260 if profile == "fast" else (450 if profile == "balanced" else 700)
        system_prompt, user_prompt = build_messages(
            unit,
            extracted,
            taxonomy,
            output_lang=self.settings.output_language,
            analysis_profile=profile,
        )

        last_err: Exception | None = None
        for attempt in range(2):
            prompt_to_send = (
                user_prompt
                if attempt == 0
                else user_prompt
                + "\n\nIMPORTANT: Return ONLY raw valid JSON matching the exact schema."
            )
            raw = self._call_raw(
                system_prompt,
                prompt_to_send,
                extracted.vlm_images_b64,
                model,
                max_tokens=max_tokens if attempt == 0 else max(max_tokens, 450),
            )
            try:
                parsed = parse_classification_json(raw, taxonomy)
                return parsed, model, ("vlm" if has_images else "llm")
            except Exception as exc:
                last_err = exc
        raise ValueError(f"Failed to parse structured JSON after retry: {last_err}")

    def classify_text_batch(
        self,
        entries: list[tuple[str, ScannedUnit, ExtractedContent]],
        taxonomy: TaxonomyConfig,
    ) -> tuple[dict[str, ClassificationOutput], str]:
        """Classify a batch of text/metadata-only units in a single LLM request.

        Returns (id -> ClassificationOutput, model_used). Missing IDs are left for single-item fallback.
        """
        if not entries:
            return {}, ""
        model = self._pick_model(has_images=False)
        system_prompt, user_prompt = build_batch_text_messages(
            entries, taxonomy, output_lang=self.settings.output_language
        )
        max_tokens = min(2000, max(480, len(entries) * 210))
        raw = self._call_raw(system_prompt, user_prompt, [], model, max_tokens=max_tokens)
        return parse_batch_classification_json(raw, taxonomy), model

    async def classify_visual_grid(
        self,
        grid_b64: str,
        slots: list[dict[str, Any]],
        *,
        taxonomy: TaxonomyConfig,
        lang: str = "zh-CN",
    ) -> list[dict[str, Any]]:
        """Classify up to 4 labeled images stitched into a 2x2 JPEG contact sheet in one async VLM call."""
        if not slots or not grid_b64:
            return []
        url = validate_offline_url(self.settings.ai_base_url, allow_lan=self.settings.ai_allow_lan)
        root = _server_root(url)
        endpoint = f"{root}/v1/chat/completions"
        model = self._pick_model(has_images=True)
        messages = build_visual_grid_messages(grid_b64, slots, taxonomy, lang=lang)
        max_tokens = min(1600, max(480, len(slots) * 260))

        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "temperature": 0.1,
            "max_tokens": int(max_tokens),
            "response_format": {"type": "json_object"},
            "messages": messages,
        }
        if self.settings.ai_provider == "strata" and not self.settings.ai_thinking:
            payload["reasoning_effort"] = "none"
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        timeout = httpx.Timeout(self.settings.ai_timeout_sec, connect=10.0)
        begin_ai_activity()
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.post(endpoint, json=payload, headers=self._headers())
                if resp.status_code in (400, 422) and (
                    "reasoning_effort" in payload or "response_format" in payload
                ):
                    plain = {
                        k: v
                        for k, v in payload.items()
                        if k not in ("reasoning_effort", "chat_template_kwargs", "response_format")
                    }
                    resp = await client.post(endpoint, json=plain, headers=self._headers())
                resp.raise_for_status()
                body = resp.json()
        finally:
            end_ai_activity()

        choices = body.get("choices") or []
        if not choices:
            return []
        msg = choices[0].get("message") or {}
        raw_text = str(msg.get("content") or "")
        rows = parse_visual_grid_response(raw_text, len(slots))
        for row in rows:
            cat, sub = taxonomy.resolve(row.get("category_id"), row.get("subcategory_id"))
            row["category_id"] = cat.id
            row["subcategory_id"] = sub.id
            if taxonomy.is_sensitive_pair(cat.id, sub.id):
                row["sensitive"] = True
                if not row.get("sensitive_reason"):
                    row["sensitive_reason"] = "Sensitive category"
        return rows

    async def classify_video_storyboard(
        self,
        storyboard_b64: str,
        item_meta: dict[str, Any],
        *,
        taxonomy: TaxonomyConfig,
        lang: str = "zh-CN",
    ) -> dict[str, Any]:
        """Classify a single video from its chronological timestamped storyboard image."""
        if not storyboard_b64:
            return {}
        url = validate_offline_url(self.settings.ai_base_url, allow_lan=self.settings.ai_allow_lan)
        root = _server_root(url)
        endpoint = f"{root}/v1/chat/completions"
        model = self._pick_model(has_images=True)
        messages = build_video_storyboard_messages(storyboard_b64, item_meta, taxonomy, lang=lang)

        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "temperature": 0.1,
            "max_tokens": 520,
            "response_format": {"type": "json_object"},
            "messages": messages,
        }
        if self.settings.ai_provider == "strata" and not self.settings.ai_thinking:
            payload["reasoning_effort"] = "none"
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        timeout = httpx.Timeout(self.settings.ai_timeout_sec, connect=10.0)
        begin_ai_activity()
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.post(endpoint, json=payload, headers=self._headers())
                if resp.status_code in (400, 422) and (
                    "reasoning_effort" in payload or "response_format" in payload
                ):
                    plain = {
                        k: v
                        for k, v in payload.items()
                        if k not in ("reasoning_effort", "chat_template_kwargs", "response_format")
                    }
                    resp = await client.post(endpoint, json=plain, headers=self._headers())
                resp.raise_for_status()
                body = resp.json()
        finally:
            end_ai_activity()

        choices = body.get("choices") or []
        if not choices:
            return {}
        msg = choices[0].get("message") or {}
        raw_text = str(msg.get("content") or "")
        parsed = parse_video_storyboard_response(raw_text)
        if not parsed:
            return {}
        cat, sub = taxonomy.resolve(parsed.get("category_id"), parsed.get("subcategory_id"))
        parsed["category_id"] = cat.id
        parsed["subcategory_id"] = sub.id
        if taxonomy.is_sensitive_pair(cat.id, sub.id):
            parsed["sensitive"] = True
            if not parsed.get("sensitive_reason"):
                parsed["sensitive_reason"] = "Sensitive category"
        return parsed

    def chat_single_visual(
        self,
        question: str,
        image_b64: str,
        *,
        ocr_hint: str = "",
        max_tokens: int = 700,
    ) -> str:
        """Isolated single-turn vision inspection call (keeps image tokens out of main loop)."""
        url = validate_offline_url(self.settings.ai_base_url, allow_lan=self.settings.ai_allow_lan)
        root = _server_root(url)
        endpoint = f"{root}/v1/chat/completions"
        model = self._pick_model(has_images=True)

        prompt_parts = [f"用户问题：{question}"]
        if ocr_hint.strip():
            prompt_parts.append(f"辅助本地 OCR 文本参考：\n{ocr_hint.strip()[:1500]}")
        prompt_parts.append("请用清晰、准确、简洁的中文（如问题为英文则用英文）直接回答，重点描述画面/文档中的可见文字、主体、数据与关键细节。")

        payload: dict[str, Any] = {
            "model": model,
            "stream": False,
            "temperature": 0.1,
            "max_tokens": int(max_tokens),
            "messages": [
                {
                    "role": "system",
                    "content": "你是本地视觉文档与素材分析专家，仅根据图片和给定提示如实描述，不臆测未出现的内容。",
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "\n\n".join(prompt_parts)},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                        },
                    ],
                },
            ],
        }
        if self.settings.ai_provider == "strata":
            payload["reasoning_effort"] = "none"
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        client = self._get_http_client()
        begin_ai_activity()
        try:
            resp = client.post(endpoint, json=payload, headers=self._headers())
            if resp.status_code in (400, 422) and (
                "reasoning_effort" in payload or "chat_template_kwargs" in payload
            ):
                plain = {
                    k: v
                    for k, v in payload.items()
                    if k not in ("reasoning_effort", "chat_template_kwargs")
                }
                resp = client.post(endpoint, json=plain, headers=self._headers())
            resp.raise_for_status()
            body = resp.json()
        finally:
            end_ai_activity()

        choices = body.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        return str(msg.get("content") or "").strip()

    def chat_with_tools_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        mode: str = "fast",
        max_tokens: int = 2048,
        tool_choice: str = "auto",
        cancel_event: threading.Event | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream OpenAI-format chat completions with native tool calling on Strata."""
        url = validate_offline_url(self.settings.ai_base_url, allow_lan=self.settings.ai_allow_lan)
        root = _server_root(url)
        endpoint = f"{root}/v1/chat/completions"
        model = self._pick_model(has_images=False)

        def _build_payload(with_thinking_hints: bool) -> dict[str, Any]:
            pl: dict[str, Any] = {
                "model": model,
                "stream": True,
                "temperature": 0.2 if mode == "deep" else 0.1,
                "max_tokens": int(max_tokens),
                "messages": messages,
            }
            if tools and tool_choice != "none":
                pl["tools"] = tools
                pl["tool_choice"] = tool_choice
            if with_thinking_hints and self.settings.ai_provider == "strata":
                if mode == "deep":
                    pl["reasoning_effort"] = "medium"
                    pl["chat_template_kwargs"] = {"enable_thinking": True}
                else:
                    pl["reasoning_effort"] = "none"
                    pl["chat_template_kwargs"] = {"enable_thinking": False}
            return pl

        client = self._get_http_client()
        tool_calls_acc: dict[int, dict[str, Any]] = {}
        finish_reason = "stop"
        usage: dict[str, Any] = {}
        rejected_tool_calls: Any = None
        cancelled = False

        begin_ai_activity()
        try:
            payload = _build_payload(with_thinking_hints=True)
            with client.stream("POST", endpoint, json=payload, headers=self._headers()) as resp:
                if resp.status_code in (400, 422) and (
                    "reasoning_effort" in payload or "chat_template_kwargs" in payload
                ):
                    fallback_pl = _build_payload(with_thinking_hints=False)
                    with client.stream(
                        "POST", endpoint, json=fallback_pl, headers=self._headers()
                    ) as resp2:
                        resp2.raise_for_status()
                        for ev in self._consume_sse_tool_stream(
                            resp2, tool_calls_acc, cancel_event
                        ):
                            if ev.get("type") == "_meta":
                                finish_reason = ev.get("finish_reason") or finish_reason
                                usage = ev.get("usage") or usage
                                rejected_tool_calls = (
                                    ev.get("rejected_tool_calls") or rejected_tool_calls
                                )
                                cancelled = bool(ev.get("cancelled"))
                            else:
                                yield ev
                else:
                    resp.raise_for_status()
                    for ev in self._consume_sse_tool_stream(resp, tool_calls_acc, cancel_event):
                        if ev.get("type") == "_meta":
                            finish_reason = ev.get("finish_reason") or finish_reason
                            usage = ev.get("usage") or usage
                            rejected_tool_calls = (
                                ev.get("rejected_tool_calls") or rejected_tool_calls
                            )
                            cancelled = bool(ev.get("cancelled"))
                        else:
                            yield ev
        finally:
            end_ai_activity()

        if cancelled or (cancel_event is not None and cancel_event.is_set()):
            yield {"type": "cancelled"}
            return

        if tool_calls_acc:
            ordered = [tool_calls_acc[idx] for idx in sorted(tool_calls_acc)]
            yield {"type": "tool_calls_complete", "tool_calls": ordered}
        yield {
            "type": "done",
            "finish_reason": finish_reason,
            "usage": usage,
            "rejected_tool_calls": rejected_tool_calls,
        }

    def _consume_sse_tool_stream(
        self,
        resp: httpx.Response,
        tool_calls_acc: dict[int, dict[str, Any]],
        cancel_event: threading.Event | None,
    ) -> Iterator[dict[str, Any]]:
        finish_reason = "stop"
        usage: dict[str, Any] = {}
        rejected: Any = None
        cancelled = False

        for raw_line in resp.iter_lines():
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            line = (raw_line or "").strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue

            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            if chunk.get("strata_rejected_tool_calls"):
                rejected = chunk["strata_rejected_tool_calls"]

            choices = chunk.get("choices") or []
            if not choices:
                continue
            ch0 = choices[0] or {}
            if ch0.get("finish_reason"):
                finish_reason = str(ch0["finish_reason"])
            delta = ch0.get("delta") or {}

            r_text = delta.get("reasoning_content")
            if r_text:
                yield {"type": "reasoning_delta", "text": str(r_text)}

            c_text = delta.get("content")
            if c_text:
                yield {"type": "content_delta", "text": str(c_text)}

            for tc in delta.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                idx = int(tc.get("index") or 0)
                slot = tool_calls_acc.setdefault(
                    idx,
                    {
                        "id": str(tc.get("id") or f"call_{idx}_{int(time.time() * 1000)}"),
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                if tc.get("id"):
                    slot["id"] = str(tc["id"])
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] = str(fn["name"])
                if fn.get("arguments"):
                    slot["function"]["arguments"] += str(fn["arguments"])

        yield {
            "type": "_meta",
            "finish_reason": finish_reason,
            "usage": usage,
            "rejected_tool_calls": rejected,
            "cancelled": cancelled,
        }
