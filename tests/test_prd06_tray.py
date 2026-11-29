"""PRD v0.6 conformance tests: headless tray logic (singleton, crash bound, menu states).

No pystray GUI, no window: every behavior lives in module-level helpers that are exercised
directly with fake MORPHD_HOME state (FR-C17 acceptance without Windows GUI E2E).
"""

from __future__ import annotations

import json
import os

import pytest

from morphd import store as engine_store
from morphd import winproc
from morphd.consumer import lifecycle
from morphd.consumer import tray as tray_module
from morphd.consumer.lifecycle import _live_tray_pid, server_info
from morphd.consumer.service import ConsumerService
from morphd.consumer.settings import validate_settings
from morphd.consumer.tray import (
    LIVENESS_INTERVAL_S,
    REFRESH_BUDGET_S,
    ConfirmGate,
    acquire_tray_singleton,
    incognito_targets,
    release_tray_singleton,
    request_shell_quit,
    settings_url,
    should_show_badge,
)


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MORPHD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MORPHD_VAULT_PASSPHRASE", "test-passphrase")
    monkeypatch.setattr("morphd.consumer.keychain._keyring_available", lambda: False)
    (tmp_path / "home" / "runtime").mkdir(parents=True)
    return tmp_path / "home"


# --- finding 22 (1): crash detection via server_info pointer -----------------------------


def test_server_info_returns_none_after_pointer_pid_dies(home, monkeypatch):
    pointer = {
        "pid": 999_998,
        "base_url": "http://127.0.0.1:1",
        "url": "http://127.0.0.1:1/#token",
        "host_token": "t",
        "started_at": "2026-11-18T00:00:00Z",
    }
    engine_store.atomic_write_json(home / "runtime" / "server.json", pointer)
    assert server_info(home) is None, "a dead server pointer must read as gone, not stale"
    # and a live pointer is returned
    pointer["pid"] = os.getpid()
    engine_store.atomic_write_json(home / "runtime" / "server.json", pointer)
    assert server_info(home)["pid"] == os.getpid()


def test_crash_detection_bound_is_under_5_seconds():
    # C.4.6: the watcher liveness-checks every LIVENESS_INTERVAL_S and a refresh may
    # burn at most REFRESH_BUDGET_S of wall time before returning control.
    assert LIVENESS_INTERVAL_S + REFRESH_BUDGET_S <= 5.0


# --- J1: run_tray singleton ----------------------------------------------------------------


def test_tray_singleton_refuses_live_pid_and_reclaims_dead_one(home, monkeypatch):
    monkeypatch.setattr(winproc, "pid_alive", lambda pid: False)
    (home / "runtime" / "tray.pid").write_text("999999", encoding="utf-8")
    assert _live_tray_pid(home) is None  # stale pid cleaned
    assert acquire_tray_singleton(home) is True
    assert (home / "runtime" / "tray.pid").read_text(encoding="utf-8") == str(os.getpid())
    # the same pid (self) must be allowed through
    assert acquire_tray_singleton(home) is True
    # a different live pid declines the second helper (single-instance aggregation)
    (home / "runtime" / "tray.pid").write_text("999997", encoding="utf-8")
    monkeypatch.setattr(winproc, "pid_alive", lambda pid: int(pid or 0) == 999997)
    assert acquire_tray_singleton(home) is False
    assert _live_tray_pid(home) == 999997  # untouched by the declined acquire
    release_tray_singleton(home)


def test_run_tray_exits_zero_when_another_tray_is_live(home, monkeypatch):
    (home / "runtime" / "tray.pid").write_text("999996", encoding="utf-8")
    monkeypatch.setattr(winproc, "pid_alive", lambda pid: int(pid or 0) == 999996)
    # run_tray declines at the singleton gate long before any GUI import; if a bug
    # let it through, there is no server.json so it still exits 0 without a window.
    assert tray_module.run_tray(home) == 0
    assert (home / "runtime" / "tray.pid").read_text(encoding="utf-8") == "999996"


def test_maybe_spawn_tray_no_ops_with_live_tray_and_respects_gating(home, monkeypatch):
    pytest.importorskip("pystray", reason="auto-spawn is skipped entirely without the tray extra")
    spawns: list = []

    class FakeProc:
        pid = 4242

    def fake_popen(command, **kwargs):
        spawns.append(command)
        return FakeProc()

    # build the service BEFORE patching Popen: ConsumerStore init shells out to icacls,
    # which internally uses subprocess.Popen as a context manager.
    service = ConsumerService(home)
    monkeypatch.setattr(winproc, "pid_alive", lambda pid: False)
    monkeypatch.setattr(lifecycle.subprocess, "Popen", fake_popen)

    # gating: settings tray_enabled=False → nothing spawns
    settings = service.settings_manager.load()
    settings["cadence"]["tray_enabled"] = False
    service.settings_manager.save(settings)
    assert lifecycle._maybe_spawn_tray(service, home) is None
    assert spawns == []
    settings["cadence"]["tray_enabled"] = True
    service.settings_manager.save(settings)

    # gating: MORPHD_TRAY=0
    monkeypatch.setenv("MORPHD_TRAY", "0")
    assert lifecycle._maybe_spawn_tray(service, home) is None
    assert spawns == []
    monkeypatch.delenv("MORPHD_TRAY")

    # normal spawn writes tray.pid
    proc = lifecycle._maybe_spawn_tray(service, home)
    assert proc is not None and len(spawns) == 1
    assert (home / "runtime" / "tray.pid").read_text(encoding="utf-8") == "4242"

    # singleton: a live tray pid suppresses the second spawn
    monkeypatch.setattr(winproc, "pid_alive", lambda pid: int(pid or 0) == 4242)
    assert lifecycle._maybe_spawn_tray(service, home) is None
    assert len(spawns) == 1


# --- finding 22 (3): stop_learning double confirm + shell-quit ------------------------------


def test_confirm_gate_requires_two_clicks_then_resets():
    gate = ConfirmGate(window_seconds=5.0)
    assert gate.click(now=100.0) is False, "first click only arms"
    assert gate.click(now=101.0) is True, "second click inside the window confirms"
    assert gate.click(now=102.0) is False, "gate resets after firing"
    assert gate.click(now=200.0) is False, "stale arming expires"


def test_request_shell_quit_writes_marker_without_touching_host_records(home):
    hosts_dir = home / "runtime" / "hosts"
    hosts_dir.mkdir(parents=True)
    record = hosts_dir / "dsh-123.json"
    record.write_text(json.dumps({"host": "dsh", "pid": 123}), encoding="utf-8")
    install = home / "install.json"
    install.write_text(json.dumps({"version": 1, "hosts": [{"host": "dsh"}]}), encoding="utf-8")
    before = record.read_bytes()
    marker = request_shell_quit(home)
    assert marker == home / "runtime" / "shell-quit" and marker.is_file()
    assert record.read_bytes() == before
    assert json.loads(install.read_text(encoding="utf-8"))["hosts"] == [{"host": "dsh"}]


# --- finding 22 (4) + J3: settings defaults, badge gating, incognito targets ----------------


def test_settings_defaults_gate_badge_and_close_to_tray():
    cadence = validate_settings({})["cadence"]
    assert cadence["suggestion_badge"] is False
    assert cadence["close_window"] == "tray"
    # default settings → badge never shows even with presented candidates
    candidates = [{"id": "c1", "presented": True}]
    assert should_show_badge(cadence, candidates) is False


def test_badge_only_for_presented_needs_apply_candidates():
    assert should_show_badge({"suggestion_badge": True}, []) is False
    assert should_show_badge({"suggestion_badge": True}, [{"id": "c1", "presented": False}]) is False
    assert should_show_badge({"suggestion_badge": True}, [{"id": "c1", "presented": True}]) is True


def test_incognito_targets_expose_this_and_next_with_cancel_state():
    assert incognito_targets({}, "") == {
        "this_session": False,
        "this_active": False,
        "next_active": False,
    }
    status = {
        "learning": {
            "incognito_sessions": ["sess-a"],
            "incognito_next": True,
            "active_sessions": [{"session_id": "sess-a"}],
        }
    }
    got = incognito_targets(status, "sess-a")
    assert got == {"this_session": True, "this_active": True, "next_active": True}
    other = incognito_targets(status, "sess-b")
    assert other == {"this_session": True, "this_active": False, "next_active": True}


# --- J2: settings route ---------------------------------------------------------------------


def test_settings_url_appends_learning_hash_route():
    assert settings_url({"url": "http://127.0.0.1:8123"}) == "http://127.0.0.1:8123/#/learning"
    assert settings_url({"url": "http://127.0.0.1:8123/"}) == "http://127.0.0.1:8123/#/learning"
    assert settings_url({"base_url": "http://127.0.0.1:9"}) == "http://127.0.0.1:9/#/learning"
    # a bootstrap-token fragment URL must not have its fragment replaced
    untouched = "http://127.0.0.1:8123/#bootstrap"
    assert settings_url({"url": untouched}) == untouched
