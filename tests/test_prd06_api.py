"""PRD v0.6 conformance: local API response shapes (area C.4.3 / H).

The Web UI (wave-2, already landed) is coded against these exact shapes — the
engine must serve them: pause/resume/vacation → Settings(+_runtime), incognito →
{active}, preview → {payload, redactions}, delete → {ok, removed}, import →
{ok, conflicts, imported}, pause-and-restore → Settings, diagnostics versions,
budget top-level spent/remaining, effective auto_apply in status, and 400/404
instead of 500 for client input errors (Finding 9).
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from test_consumer import ApiClient

from morphd.consumer.api import LocalServer
from morphd.consumer.service import ConsumerService
from morphd.consumer.store import ConsumerStore


@pytest.fixture()
def home(tmp_path, monkeypatch):
    # Same isolation fixture as tests/test_consumer.py (temp MORPHD_HOME, vault
    # passphrase, no keyring, no running hosts).
    monkeypatch.setenv("MORPHD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MORPHD_VAULT_PASSPHRASE", "test-passphrase")
    monkeypatch.setattr("morphd.consumer.hosts.host_running", lambda kind: False)
    monkeypatch.setattr("morphd.consumer.keychain._keyring_available", lambda: False)
    return tmp_path / "home"


def _client(service):
    server = LocalServer(service)
    server.start()
    client = ApiClient(server.base_url)
    status, payload = client.request(
        "POST", "/api/auth/exchange", {"bootstrap_token": server.bootstrap_token}
    )
    assert status == 200
    client.csrf = payload["csrf_token"]
    return server, client


def _session_record(store: ConsumerStore, sid: str = "s-api", **extra) -> dict:
    record = {
        "version": 1,
        "id": sid,
        "host": "",
        "project_id": "proj_api",
        "project": "",
        "workspace": "",
        "source_workspace": "",
        "started_at": "2026-11-01T10:00:00+00:00",
        "ended_at": "2026-11-01T10:05:00+00:00",
        "end_reason": "completed",
        "signals": {"achieved": False, "corrections": 1},
        "status": "recorded",
        "user_turns": [{"text": "rotate the sk-ABCDEFGHIJKLMNOP1234 key", "corrective": False}],
        "trajectory_summary": "",
        "redaction": {"removed_files": 0, "redacted_fields": []},
    }
    record.update(extra)
    store.write_record("sessions", sid, record)
    return record


# --- Findings 3/4/19: learning + incognito response envelopes ------------------------


def test_learning_pause_resume_vacation_return_settings(home):
    service = ConsumerService(home)
    server, client = _client(service)
    try:
        status, payload = client.request("POST", "/api/learning/pause", {"until": "1d"})
        assert status == 200, payload
        assert "trust_level" in payload and "budget" in payload  # Settings object
        assert payload["_runtime"]["paused"] is True
        assert "last_vacation_skipped" in payload["_runtime"]

        status, payload = client.request("POST", "/api/learning/vacation", {"active": True})
        assert status == 200
        assert payload["_runtime"]["vacation"] is True
        service.attention.note_vacation_skip()
        service.attention.note_vacation_skip()

        status, payload = client.request("POST", "/api/learning/resume", {})
        assert status == 200
        assert payload["_runtime"]["paused"] is False
        assert payload["_runtime"]["last_vacation_skipped"] == 2
    finally:
        server.stop()


def test_incognito_returns_active_flag(home):
    service = ConsumerService(home)
    server, client = _client(service)
    try:
        status, payload = client.request("POST", "/api/sessions/incognito", {"active": True})
        assert status == 200
        assert payload["active"] is True
        assert payload["state"]["next"] is True
        status, payload = client.request(
            "POST", "/api/sessions/incognito", {"active": True, "session_id": "s-one"}
        )
        assert payload["active"] is True
        assert payload["state"]["sessions"] == ["s-one"]
        status, payload = client.request(
            "POST", "/api/sessions/incognito", {"active": False, "session_id": "s-one"}
        )
        assert payload["active"] is False
        assert "s-one" not in payload["state"]["sessions"]
    finally:
        server.stop()


# --- Finding 5/29: preview {payload, redactions} ------------------------------------


def test_privacy_preview_envelope(home):
    service = ConsumerService(home)
    _session_record(service.store)
    server, client = _client(service)
    try:
        status, payload = client.request("POST", "/api/privacy/preview", {"session_id": "s-api"})
        assert status == 200, payload
        assert "payload" in payload and "redactions" in payload
        assert isinstance(payload["redactions"], list)
        assert payload["payload"]["session_id"] == "s-api"
        # A secret in a user turn is redacted and reported as a label line.
        assert any("turns/trajectory" in line for line in payload["redactions"])
        assert "sk-ABCDEFGHIJKLMNOP1234" not in str(payload["payload"])
        status, payload = client.request("GET", "/api/privacy/preview?session_id=s-api")
        assert status == 200
        assert "payload" in payload and "redactions" in payload
    finally:
        server.stop()


# --- Findings 6/23/24: delete envelope + zero residue; import route -----------------


def test_privacy_delete_envelope_and_confirm_gate(home):
    service = ConsumerService(home)
    _session_record(service.store, "s-del")
    server, client = _client(service)
    try:
        status, payload = client.request(
            "POST", "/api/privacy/delete", {"scope": "session", "session_id": "s-del"}
        )
        assert status == 400  # confirm gate stays
        status, payload = client.request(
            "POST",
            "/api/privacy/delete",
            {"scope": "session", "session_id": "s-del", "confirm": True},
        )
        assert status == 200, payload
        assert payload["ok"] is True
        assert payload["removed"]["sessions"] == 1
        assert service.store.read_record("sessions", "s-del") is None
    finally:
        server.stop()


def test_privacy_import_route_validates_and_confirms(home):
    service = ConsumerService(home)
    store = service.store
    store.write_record("projects", "proj_i", {"version": 1, "id": "proj_i", "root": "C:/first"})
    server, client = _client(service)
    bundle = {
        "version": 1,
        "projects": [{"version": 1, "id": "proj_i", "root": "C:/second", "domain": "general"}],
    }
    try:
        status, payload = client.request("POST", "/api/privacy/import", {"bundle": 5})
        assert status == 400
        assert payload["error"]["code"] == "INVALID_REQUEST"

        status, payload = client.request("POST", "/api/privacy/import", {"bundle": bundle})
        assert status == 200
        assert payload["ok"] is False  # conflict without confirm
        assert payload["conflicts"] and payload["conflicts"][0]["id"] == "proj_i"
        assert store.read_record("projects", "proj_i")["root"] == "C:/first"

        status, payload = client.request(
            "POST", "/api/privacy/import", {"bundle": bundle, "confirm": True}
        )
        assert status == 200
        assert payload["ok"] is True
        assert payload["imported"]["projects"] == 1
        assert store.read_record("projects", "proj_i")["root"] == "C:/second"
    finally:
        server.stop()


# --- Finding 9: 400/404 instead of 500 for client errors ----------------------------


def test_query_and_path_and_body_errors_are_client_errors(home):
    service = ConsumerService(home)
    server, client = _client(service)
    try:
        status, payload = client.request("GET", "/api/sessions?limit=abc")
        assert status == 400, (status, payload)
        assert payload["error"]["code"] == "INVALID_REQUEST"

        status, payload = client.request("GET", "/api/sessions/...")
        assert status == 404, (status, payload)
        assert payload["error"]["code"] == "NOT_FOUND"

        status, payload = client.request("PUT", "/api/settings", {"cadence": None})
        assert status == 400, (status, payload)
        assert payload["error"]["code"] == "INVALID_REQUEST"

        status, payload = client.request("PUT", "/api/settings", {"budget": "x"})
        assert status == 400, (status, payload)
        assert payload["error"]["code"] == "INVALID_REQUEST"

        status, payload = client.request("GET", "/api/sessions?limit=50")
        assert status == 200 and isinstance(payload, list)
    finally:
        server.stop()


# --- Findings 8/10: budget mirror + effective auto_apply in status -------------------


def test_budget_top_level_spent_remaining(home):
    service = ConsumerService(home)
    server, client = _client(service)
    try:
        status, payload = client.request("GET", "/api/budget")
        assert status == 200
        assert "spent" in payload and "remaining" in payload
        assert payload["monthly"]["limit"] == 5.0
        assert payload["remaining"] == payload["monthly"]["remaining"]
    finally:
        server.stop()


def test_status_exposes_effective_auto_apply(home):
    service = ConsumerService(home)
    settings = service.settings_manager.load()
    settings.update(
        {
            "trust_level": "assistant",
            "change_appetite": "balanced",
            "auto_apply": True,
            "autopilot_ack": True,
        }
    )
    service.settings_manager.save(settings)
    server, client = _client(service)
    try:
        status, payload = client.request("GET", "/api/status")
        assert status == 200
        # assistant + non-conservative → the engine will NOT auto-apply; the UI must see
        # the effective value, not the raw checkbox.
        assert payload["learning"]["auto_apply"] is False
        assert "auto_apply_window" in payload["learning"]
    finally:
        server.stop()


# --- Pause-and-restore (FR-C9 one-click escape hatch) -------------------------------


def test_pause_and_restore_requires_confirm_and_pauses_learning(home):
    service = ConsumerService(home)
    server, client = _client(service)
    try:
        status, payload = client.request("POST", "/api/learning/pause-and-restore", {})
        assert status == 400
        status, payload = client.request(
            "POST", "/api/learning/pause-and-restore", {"confirm": True}
        )
        assert status == 200, payload
        assert payload["enabled"] is False  # learning paused in the same action
        assert payload["_restore"] == {"restored": [], "errors": []}
        assert service.settings_manager.load()["enabled"] is False
    finally:
        server.stop()


# --- Findings 12/18 through the API: feedback extras + security signal consumers ----


def test_candidate_feedback_route_forwards_kind_and_mutes(home):
    service = ConsumerService(home)
    service.projects.for_root(home / "projx")
    project = service.projects.list()[0]
    service.store.write_record(
        "candidates",
        "c-fb",
        {
            "version": 1,
            "id": "c-fb",
            "project_id": project["id"],
            "kind": "skill",
            "state": "needs_apply",
            "feedback": [],
        },
    )
    server, client = _client(service)
    try:
        status, payload = client.request(
            "POST", "/api/candidates/c-fb/feedback", {"reason": "not_this_kind"}
        )
        assert status == 200, payload
        assert payload["attention"]["suppressed_kinds"] == ["skill"]
        status, payload = client.request(
            "POST", "/api/candidates/c-fb/feedback", {"reason": "unmute_kind", "kind": "skill"}
        )
        assert payload["attention"]["suppressed_kinds"] == []
        status, payload = client.request(
            "POST", "/api/candidates/c-fb/feedback", {"reason": "mute_project"}
        )
        assert payload["attention"]["muted"] is True
        status, payload = client.request(
            "GET", "/api/status"
        )
        prompt = payload["feedback"]["prompts"][0]
        assert prompt["project_muted"] is True
        status, payload = client.request(
            "POST", "/api/candidates/c-fb/feedback", {"reason": "nonsense"}
        )
        assert status == 400
    finally:
        server.stop()


def test_trial_decision_consumes_security_and_crash_signals(home):
    # C.4.4 hard conditions #1/#6 read the wired signals: security_failed fires on the
    # first observation; a crash must REPEAT (2 consecutive) under the same candidate.
    service = ConsumerService(home)
    base = {
        "version": 1,
        "id": "c-sec",
        "host": "dsh",
        "project_id": "proj_s",
        "state": "trial",
        "applied_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "trial": {"n": 0, "baseline": {"n": 0}, "observed": []},
        "feedback": [],
    }
    manager = service.candidates

    cand = dict(base)
    cand["trial"] = {"observed": [{"session_id": "s1", "signals": {"security_failed": True}}]}
    decision = manager._trial_decision(cand)
    assert decision["revert"] is True and decision["hard"] is True
    assert decision["reason"] == "security_failed"

    cand = dict(base)
    cand["trial"] = {"observed": [{"session_id": "s1", "signals": {"crash": True}}]}
    assert manager._trial_decision(cand)["revert"] is False  # one crash: watch, don't act

    cand = dict(base)
    cand["trial"] = {
        "observed": [
            {"session_id": "s1", "signals": {"crash": True}},
            {"session_id": "s2", "signals": {"crash": True}},
        ]
    }
    decision = manager._trial_decision(cand)
    assert decision["revert"] is True and decision["hard"] is True
    assert decision["reason"] == "host_crash"
