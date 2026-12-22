"""Tests for fixing Strata stop failure and idle auto-stop lifecycle manager."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from zhengli.ai.client import LocalAIClient, stop_local_strata
from zhengli.ai.idle_manager import StrataAutoStopManager
from zhengli.config import AppSettings, ConfigStore
from zhengli.db.database import Database
from zhengli.engine import EventBus
from zhengli.main import create_app


def test_stop_local_strata_already_stopped(tmp_path: Path) -> None:
    settings = AppSettings(ai_provider="strata", ai_base_url="http://127.0.0.1:8080/v1")
    with patch.object(LocalAIClient, "health_check", return_value={"reachable": False}):
        res = stop_local_strata(settings)
    assert res["ok"] is True
    assert res["stopped"] is False
    assert res["already_stopped"] is True
    assert res["method"] == "already_stopped"


def test_stop_local_strata_unloads_and_kills_verified_strata_listener() -> None:
    settings = AppSettings(ai_provider="strata", ai_base_url="http://127.0.0.1:8080/v1")
    health_seq = [
        {"reachable": True, "models": ["qwen4-35b-a3b-ud-iq4_xs"]},
        {"reachable": False, "models": []},
    ]
    with (
        patch.object(LocalAIClient, "health_check", side_effect=health_seq),
        patch("zhengli.ai.client._request_strata_unload", return_value=True) as mock_unload,
        patch(
            "zhengli.ai.client._find_local_port_listeners",
            return_value=[
                {
                    "pid": 24680,
                    "name": "python.exe",
                    "cmdline": r'"C:\Users\NO boy\AppData\Local\Strata\terminal\0.1.78\python\python.exe" "C:\Users\NO boy\AppData\Local\Strata\terminal\0.1.78\serve\server.py" --engine strata --port 8080',
                }
            ],
        ),
        patch("zhengli.ai.client._terminate_pid_tree", return_value=(True, "terminated 24680")) as mock_kill,
    ):
        res = stop_local_strata(settings, wait_sec=2.0)

    assert res["ok"] is True
    assert res["stopped"] is True
    assert res["already_stopped"] is False
    assert res["pids"] == [24680]
    assert "unload" in res["method"]
    assert "pid_tree" in res["method"]
    mock_unload.assert_called_once()
    mock_kill.assert_called_once_with(24680)


def test_stop_local_strata_refuses_foreign_process_on_port() -> None:
    settings = AppSettings(ai_provider="strata", ai_base_url="http://127.0.0.1:8080/v1")
    with (
        patch.object(LocalAIClient, "health_check", return_value={"reachable": True, "models": []}),
        patch("zhengli.ai.client._request_strata_unload", return_value=False),
        patch(
            "zhengli.ai.client._find_local_port_listeners",
            return_value=[{"pid": 9999, "name": "node.exe", "cmdline": "node dev-server.js --port 8080"}],
        ),
        patch("zhengli.ai.client._terminate_pid_tree") as mock_kill,
    ):
        res = stop_local_strata(settings, wait_sec=1.0)

    assert res["ok"] is False
    assert res["stopped"] is False
    assert res["method"] == "refused"
    assert "node.exe" in res["error"]
    mock_kill.assert_not_called()


def test_auto_stop_manager_respects_busy_and_stops_when_idle_exceeded(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "data")
    base = AppSettings(
        ai_provider="strata",
        ai_base_url="http://127.0.0.1:8080/v1",
        strata_auto_stop_enabled=True,
        strata_auto_stop_minutes=5,
    )
    store.save_settings(base)
    db = Database(store.db_path)
    events = EventBus()
    published: list[tuple[str, dict]] = []
    events.publish = lambda etype, payload: published.append((etype, payload))  # type: ignore[method-assign]

    mgr = StrataAutoStopManager(store, db, events, poll_interval_sec=60.0)
    t0 = time.time() - 1000.0
    mgr._enabled_at_ts = t0
    mgr._baseline_ts = t0

    # 1) Busy via Strata activity.in_flight > 0 -> must NOT stop even if baseline is old
    with (
        patch.object(
            mgr,
            "_probe_strata_status",
            return_value={"started": t0, "activity": {"in_flight": 1, "last_request_at": t0}},
        ),
        patch("zhengli.ai.idle_manager.stop_local_strata") as mock_stop,
    ):
        st_busy = mgr.check_once(now=t0 + 600)
        assert st_busy["busy"] is True
        mock_stop.assert_not_called()

    # 2) Busy via DB active AI scan job -> must NOT stop
    job = db.create_job(str(tmp_path), str(tmp_path / "out"), use_ai=True)
    db.update_job(job["id"], status="running")
    with (
        patch.object(
            mgr,
            "_probe_strata_status",
            return_value={"started": t0, "activity": {"in_flight": 0, "last_request_at": t0}},
        ),
        patch("zhengli.ai.idle_manager.stop_local_strata") as mock_stop,
    ):
        st_job = mgr.check_once(now=t0 + 600)
        assert st_job["busy"] is True
        mock_stop.assert_not_called()
    db.update_job(job["id"], status="completed")

    # 3) Immediately after notify_settings_changed -> fresh grace window, must NOT ambush stop
    mgr.notify_settings_changed(
        AppSettings(strata_auto_stop_enabled=False, strata_auto_stop_minutes=5),
        base,
    )
    just_now = time.time()
    with (
        patch.object(
            mgr,
            "_probe_strata_status",
            return_value={"started": t0, "activity": {"in_flight": 0, "last_request_at": t0}},
        ),
        patch("zhengli.ai.idle_manager.stop_local_strata") as mock_stop,
    ):
        st_grace = mgr.check_once(now=just_now + 10)
        assert st_grace["model_running"] is True
        assert (st_grace["remaining_seconds"] or 0) > 250
        mock_stop.assert_not_called()

    # 4) Once idle exceeds timeout -> triggers stop_local_strata and emits SSE event
    with (
        patch("zhengli.ai.idle_manager.get_local_ai_activity", return_value=(just_now, 0)),
        patch.object(
            mgr,
            "_probe_strata_status",
            return_value={"started": just_now, "activity": {"in_flight": 0, "last_request_at": just_now}},
        ),
        patch(
            "zhengli.ai.idle_manager.stop_local_strata",
            return_value={"ok": True, "stopped": True, "message": "stopped", "health": {"reachable": False}},
        ) as mock_stop,
    ):
        st_done = mgr.check_once(now=just_now + 305)
        mock_stop.assert_called_once()
        assert st_done["model_running"] is False
        assert st_done["last_auto_stop_ok"] is True
        assert any(evt == "strata_auto_stopped" for evt, _ in published)


def test_api_auto_stop_and_settings_roundtrip(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        cur = client.get("/api/settings").json()
        cur["strata_auto_stop_enabled"] = True
        cur["strata_auto_stop_minutes"] = 20
        saved = client.put("/api/settings", json=cur)
        assert saved.status_code == 200
        assert saved.json()["strata_auto_stop_enabled"] is True
        assert saved.json()["strata_auto_stop_minutes"] == 20

        auto_res = client.get("/api/ai/auto-stop").json()
        assert auto_res["enabled"] is True
        assert auto_res["timeout_minutes"] == 20

        info_res = client.get("/api/ai/strata/info").json()
        assert "auto_stop" in info_res
        assert info_res["auto_stop"]["timeout_minutes"] == 20

        with patch(
            "zhengli.api.routes.stop_local_strata",
            return_value={"ok": True, "stopped": True, "already_stopped": False, "method": "pid_tree", "pids": [1234], "health": {"reachable": False}, "message": "stopped"},
        ):
            stop_res = client.post("/api/ai/stop-strata")
        assert stop_res.status_code == 200
        assert stop_res.json()["ok"] is True
        assert stop_res.json()["auto_stop"]["model_running"] is False
