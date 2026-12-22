"""Idle auto-stop background monitor for local Niko1221/Strata inference servers."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from zhengli.ai.client import get_local_ai_activity, stop_local_strata, touch_ai_activity
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.utils import utc_now_iso, validate_offline_url


def _iso_from_ts(ts: float | None) -> str | None:
    if not ts or ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).replace(microsecond=0).isoformat()


def _server_root(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if url.endswith("/v1"):
        return url[:-3]
    return url


class StrataAutoStopManager:
    """Monitors idle time on local Strata and cleanly stops it when the configured timeout expires."""

    def __init__(
        self,
        config_store: ConfigStore,
        db: Database,
        events: Any,
        *,
        poll_interval_sec: float = 15.0,
    ) -> None:
        self.config_store = config_store
        self.db = db
        self.events = events
        self.poll_interval_sec = max(1.0, float(poll_interval_sec))

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

        now = time.time()
        self._enabled_at_ts: float = now
        self._baseline_ts: float = now
        self._last_seen_running_ts: float = 0.0
        self._cached_status: dict[str, Any] = {
            "enabled": False,
            "timeout_minutes": 15,
            "model_running": False,
            "busy": False,
            "idle_seconds": 0,
            "remaining_seconds": None,
            "last_activity_at": None,
            "last_auto_stop_at": None,
            "last_auto_stop_ok": None,
            "last_auto_stop_message": "",
        }

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="zhengli-strata-autostop",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=3.0)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.check_once()
            except Exception:
                pass
            self._wake_event.wait(timeout=self.poll_interval_sec)
            self._wake_event.clear()

    def mark_started(self, now: float | None = None) -> None:
        cur = time.time() if now is None else float(now)
        touch_ai_activity()
        with self._lock:
            self._enabled_at_ts = cur
            self._baseline_ts = cur
            self._last_seen_running_ts = cur
            self._cached_status["model_running"] = True
            self._cached_status["busy"] = False
            self._cached_status["idle_seconds"] = 0
            settings = self.config_store.load_settings()
            if settings.ai_provider == "strata" and settings.strata_auto_stop_enabled:
                self._cached_status["enabled"] = True
                self._cached_status["timeout_minutes"] = settings.strata_auto_stop_minutes
                self._cached_status["remaining_seconds"] = settings.strata_auto_stop_minutes * 60
        self._wake_event.set()

    def mark_stopped(self) -> None:
        with self._lock:
            self._cached_status["model_running"] = False
            self._cached_status["busy"] = False
            self._cached_status["idle_seconds"] = 0
            self._cached_status["remaining_seconds"] = None
        self._wake_event.set()

    def sync_from_health(self, health: dict[str, Any], now: float | None = None) -> None:
        """Refresh running/activity baseline directly from a LocalAIClient.health_check() dict."""
        cur = time.time() if now is None else float(now)
        settings = self.config_store.load_settings()
        enabled = settings.ai_provider == "strata" and bool(settings.strata_auto_stop_enabled)
        timeout_sec = max(60, int(settings.strata_auto_stop_minutes) * 60)
        reachable = bool(health.get("reachable")) and settings.ai_provider == "strata"

        with self._lock:
            self._cached_status["enabled"] = enabled
            self._cached_status["timeout_minutes"] = int(settings.strata_auto_stop_minutes)
            self._cached_status["model_running"] = reachable
            if not reachable:
                self._cached_status["busy"] = False
                self._cached_status["idle_seconds"] = 0
                self._cached_status["remaining_seconds"] = None
                return

            self._last_seen_running_ts = cur
            local_ts, active_calls = get_local_ai_activity()
            in_flight = int(health.get("in_flight") or 0)
            srv_last = float(health.get("last_request_at") or 0.0)
            srv_started = float(health.get("server_started_at") or 0.0)
            busy = active_calls > 0 or in_flight > 0
            baseline = max(local_ts, srv_last, srv_started, self._enabled_at_ts)
            if busy:
                baseline = cur
            self._baseline_ts = baseline
            idle_sec = 0 if busy else max(0, int(cur - baseline))
            self._cached_status["busy"] = busy
            self._cached_status["idle_seconds"] = idle_sec
            self._cached_status["remaining_seconds"] = (
                max(0, timeout_sec - idle_sec) if enabled else None
            )
            self._cached_status["last_activity_at"] = _iso_from_ts(
                max(local_ts, srv_last, srv_started) or None
            )

    def notify_settings_changed(self, old: AppSettings, new: AppSettings) -> None:
        now = time.time()
        turned_on = (not old.strata_auto_stop_enabled) and new.strata_auto_stop_enabled
        minutes_changed = old.strata_auto_stop_minutes != new.strata_auto_stop_minutes
        provider_changed = old.ai_provider != new.ai_provider
        with self._lock:
            if turned_on or minutes_changed or provider_changed:
                self._enabled_at_ts = now
                self._baseline_ts = max(self._baseline_ts, now)
            enabled = new.ai_provider == "strata" and bool(new.strata_auto_stop_enabled)
            self._cached_status["enabled"] = enabled
            self._cached_status["timeout_minutes"] = int(new.strata_auto_stop_minutes)
            if not enabled:
                self._cached_status["remaining_seconds"] = None
            elif self._cached_status.get("model_running"):
                self._cached_status["idle_seconds"] = 0
                self._cached_status["remaining_seconds"] = int(new.strata_auto_stop_minutes) * 60
        self._wake_event.set()

    def _has_running_ai_job(self) -> bool:
        try:
            jobs = self.db.list_jobs(limit=20)
            return any(j.get("status") == "running" and j.get("use_ai") for j in jobs)
        except Exception:
            return False

    def _probe_strata_status(self, settings: AppSettings) -> dict[str, Any] | None:
        try:
            url = validate_offline_url(settings.ai_base_url, allow_lan=False)
        except ValueError:
            return None
        parsed = urlparse(url)
        if not parsed.hostname:
            return None
        root = _server_root(url)
        headers: dict[str, str] = {}
        if settings.ai_api_key:
            headers["Authorization"] = f"Bearer {settings.ai_api_key}"
        try:
            with httpx.Client(timeout=1.5, trust_env=False) as client:
                resp = client.get(f"{root}/v1/status", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    return data if isinstance(data, dict) else {}
                # Fall back to /v1/models if an OpenAI-compat mock serves only /v1/models
                m_resp = client.get(f"{root}/v1/models", headers=headers)
                if m_resp.status_code == 200:
                    return {}
        except Exception:
            return None
        return None

    def check_once(self, now: float | None = None) -> dict[str, Any]:
        """Run one deterministic idle-check cycle (also used directly by unit tests)."""
        cur = time.time() if now is None else float(now)
        settings = self.config_store.load_settings()
        enabled = settings.ai_provider == "strata" and bool(settings.strata_auto_stop_enabled)
        timeout_minutes = max(1, int(settings.strata_auto_stop_minutes))
        timeout_sec = timeout_minutes * 60

        if not enabled:
            with self._lock:
                self._cached_status.update(
                    {
                        "enabled": False,
                        "timeout_minutes": timeout_minutes,
                        "busy": False,
                        "idle_seconds": 0,
                        "remaining_seconds": None,
                    }
                )
                return dict(self._cached_status)

        status_doc = self._probe_strata_status(settings)
        if status_doc is None:
            with self._lock:
                self._cached_status.update(
                    {
                        "enabled": True,
                        "timeout_minutes": timeout_minutes,
                        "model_running": False,
                        "busy": False,
                        "idle_seconds": 0,
                        "remaining_seconds": None,
                    }
                )
                return dict(self._cached_status)

        has_running_job = self._has_running_ai_job()
        local_ts, active_calls = get_local_ai_activity()
        activity = status_doc.get("activity") if isinstance(status_doc.get("activity"), dict) else {}
        in_flight = int((activity or {}).get("in_flight") or 0)
        srv_last_req = float((activity or {}).get("last_request_at") or 0.0)
        srv_started = float(status_doc.get("started") or 0.0)

        busy = has_running_job or active_calls > 0 or in_flight > 0
        if busy:
            touch_ai_activity()
            with self._lock:
                self._last_seen_running_ts = cur
                self._baseline_ts = cur
                self._cached_status.update(
                    {
                        "enabled": True,
                        "timeout_minutes": timeout_minutes,
                        "model_running": True,
                        "busy": True,
                        "idle_seconds": 0,
                        "remaining_seconds": timeout_sec,
                        "last_activity_at": _iso_from_ts(cur),
                    }
                )
                return dict(self._cached_status)

        with self._lock:
            if not self._cached_status.get("model_running") and cur > self._last_seen_running_ts + 5.0:
                # Strata came online (e.g. started externally via .bat); give a fresh grace window from discovery if srv_started is absent
                if srv_started <= 0 and srv_last_req <= 0 and local_ts < self._last_seen_running_ts:
                    self._enabled_at_ts = max(self._enabled_at_ts, cur)
            self._last_seen_running_ts = cur
            baseline_ts = max(local_ts, srv_last_req, srv_started, self._enabled_at_ts)
            self._baseline_ts = baseline_ts
            last_act = max(local_ts, srv_last_req, srv_started)

        idle_sec = max(0.0, cur - baseline_ts)
        remaining_sec = max(0.0, timeout_sec - idle_sec)

        if remaining_sec > 0.0:
            with self._lock:
                self._cached_status.update(
                    {
                        "enabled": True,
                        "timeout_minutes": timeout_minutes,
                        "model_running": True,
                        "busy": False,
                        "idle_seconds": int(idle_sec),
                        "remaining_seconds": int(round(remaining_sec)),
                        "last_activity_at": _iso_from_ts(last_act or None),
                    }
                )
                return dict(self._cached_status)

        # Idle timeout reached: drain/stop Strata and broadcast SSE event.
        res = stop_local_strata(settings)
        ok = bool(res.get("ok"))
        msg = str(res.get("message") or res.get("error") or "")
        stopped_at = utc_now_iso()
        with self._lock:
            self._cached_status.update(
                {
                    "enabled": True,
                    "timeout_minutes": timeout_minutes,
                    "model_running": not ok,
                    "busy": False,
                    "idle_seconds": int(idle_sec),
                    "remaining_seconds": 0 if ok else 0,
                    "last_activity_at": _iso_from_ts(last_act or None),
                    "last_auto_stop_at": stopped_at,
                    "last_auto_stop_ok": ok,
                    "last_auto_stop_message": msg,
                }
            )
            snapshot = dict(self._cached_status)

        try:
            self.events.publish(
                "strata_auto_stopped",
                {
                    "ok": ok,
                    "timeout_minutes": timeout_minutes,
                    "message": msg,
                    "health": res.get("health"),
                    "auto_stop": snapshot,
                },
            )
        except Exception:
            pass
        return snapshot

    def status(self, *, probe: bool = False) -> dict[str, Any]:
        """Return live auto-stop snapshot, dynamically updating countdown against current wall time."""
        settings = self.config_store.load_settings()
        enabled = settings.ai_provider == "strata" and bool(settings.strata_auto_stop_enabled)
        timeout_minutes = max(1, int(settings.strata_auto_stop_minutes))
        timeout_sec = timeout_minutes * 60

        if probe:
            # Read-only status probe never triggers destructive stop directly unless timeout expired via background loop;
            # sync_from_health updates reachable/busy state cleanly.
            status_doc = self._probe_strata_status(settings) if settings.ai_provider == "strata" else None
            if status_doc is None:
                self.mark_stopped()
            else:
                activity = status_doc.get("activity") if isinstance(status_doc.get("activity"), dict) else {}
                self.sync_from_health(
                    {
                        "reachable": True,
                        "in_flight": (activity or {}).get("in_flight", 0),
                        "last_request_at": (activity or {}).get("last_request_at"),
                        "server_started_at": status_doc.get("started"),
                    }
                )

        now = time.time()
        local_ts, active_calls = get_local_ai_activity()
        with self._lock:
            snap = dict(self._cached_status)
            snap["enabled"] = enabled
            snap["timeout_minutes"] = timeout_minutes
            if not enabled:
                snap["remaining_seconds"] = None
                return snap
            if snap.get("model_running"):
                if active_calls > 0:
                    snap["busy"] = True
                    snap["idle_seconds"] = 0
                    snap["remaining_seconds"] = timeout_sec
                else:
                    baseline = max(self._baseline_ts, local_ts, self._enabled_at_ts)
                    idle_sec = max(0, int(now - baseline))
                    snap["idle_seconds"] = idle_sec
                    snap["remaining_seconds"] = max(0, timeout_sec - idle_sec)
            else:
                snap["remaining_seconds"] = None
            return snap
