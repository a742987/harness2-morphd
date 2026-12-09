"""Regression tests for the 2026-12-09 optimization/audit pass.

Every test is local and hermetic: temp homes, loopback fake servers, no real hosts.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from morphd import store as engine_store
from morphd import winproc
from morphd.consumer.api import MAX_SESSIONS, SESSION_TTL_S, LocalServer
from morphd.consumer.budget import ConsumerBudget
from morphd.consumer.errors import ConsumerError
from morphd.consumer.hosts import DISCOVERY_CACHE_S, HostManager
from morphd.consumer.providers import ProviderClient
from morphd.consumer.service import ConsumerService
from morphd.consumer.store import ConsumerStore


@pytest.fixture()
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    monkeypatch.setenv("MORPHD_HOME", str(path))
    monkeypatch.setenv("MORPHD_VAULT_PASSPHRASE", "test-passphrase")
    monkeypatch.setattr("morphd.consumer.hosts.host_running", lambda kind: False)
    monkeypatch.setattr("morphd.consumer.keychain._keyring_available", lambda: False)
    return path


# --- process checks ---------------------------------------------------------------


def test_pid_alive_uses_current_process_and_image_hint():
    pid = os.getpid()
    assert winproc.pid_alive(pid) is True
    assert winproc.pid_alive(pid, image_hint=Path(sys.executable).name) is True
    assert winproc.pid_alive(pid, image_hint="definitely-not-this-image.exe") is False
    # An impossible pid must be reported dead, not raise through ctypes.
    assert winproc.pid_alive(2**31 - 1) is False
    assert winproc.pid_alive("not-a-pid") is False


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe quoting is Windows-only")
def test_cmd_launcher_quotes_metacharacters(tmp_path):
    import subprocess

    payload = tmp_path / "argv.json"
    marker = tmp_path / "injected.txt"
    writer = tmp_path / "writer.py"
    writer.write_text(
        "import json, pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]), encoding='utf-8')\n",
        encoding="utf-8",
    )
    shim = tmp_path / "host.cmd"
    shim.write_text(
        f'@echo off\r\n"{sys.executable}" "{writer}" "%~dp0argv.json" %*\r\n',
        encoding="utf-8",
    )
    hostile = f'a & echo injected>"{marker}"'
    args = ["plain", "with space", hostile, "a|b", "x^y", "lt<gt>", "(paren)", 'q"q']
    result = subprocess.run(
        winproc.command_line(shim, args), capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(payload.read_text(encoding="utf-8")) == args
    assert not marker.exists(), "cmd metacharacters must not execute as a second command"


# --- log tail & budget event cache --------------------------------------------------


def test_log_tail_reads_only_recent_records(home):
    store = ConsumerStore(home)
    log = store.home / "logs" / "events.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as fh:
        for index in range(2500):
            fh.write(json.dumps({"event": f"e{index}", "text": "记录-" * 20}) + "\n")
    tail = store.log_tail(5)
    assert [item["event"] for item in tail] == ["e2495", "e2496", "e2497", "e2498", "e2499"]
    assert all(item["text"].startswith("记录-") for item in tail)
    assert store.log_tail(10000)[-1]["event"] == "e2499"


def test_budget_journal_parse_is_cached_until_append(home, monkeypatch):
    store = ConsumerStore(home)
    budget = ConsumerBudget(store)
    budget.reserve(0.5, kind="analysis", label="m", session_id="s", job_id="j")
    calls = {"n": 0}
    original = engine_store.read_jsonl

    def counting(path):
        calls["n"] += 1
        return original(path)

    monkeypatch.setattr(engine_store, "read_jsonl", counting)
    assert len(budget.events()) == 1
    assert len(budget.events()) == 1
    assert calls["n"] == 1, "an unchanged journal must not be reparsed"
    budget.release("does-not-matter", reason="test")
    assert len(budget.events()) == 2
    assert calls["n"] == 2, "an append must invalidate the cache"


# --- diagnostics caches ---------------------------------------------------------------


def test_disk_usage_cache_and_invalidation(home, monkeypatch):
    store = ConsumerStore(home)
    before = store.disk_usage()
    payload = store.home / "sessions" / "new.bin"
    payload.write_bytes(b"x" * 4096)
    assert store.disk_usage()["bytes"] == before["bytes"], "cached snapshot must be reused"
    assert store.disk_usage(ttl_s=0)["bytes"] >= before["bytes"] + 4096
    store.invalidate_metadata_caches()
    assert store.disk_usage()["bytes"] >= before["bytes"] + 4096




# --- host discovery cache -------------------------------------------------------------


def test_discovery_cache_survives_dashboard_poll_interval(home, monkeypatch):
    store = ConsumerStore(home)
    manager = HostManager(store)
    monkeypatch.setattr("morphd.consumer.hosts._common_bin_dirs", lambda: [])
    monkeypatch.setattr("morphd.consumer.hosts._path_binaries", lambda name: [])
    monkeypatch.setattr("morphd.consumer.hosts._registry_entries", lambda kinds, registry=None: [])
    manager._discover_cache = (time.monotonic() - 60, [{"kind": "cached"}])
    cached = manager.discover()
    assert cached == [{"kind": "cached"}], "a 32s poll must reuse the discovery result"
    manager._discover_cache = (time.monotonic() - DISCOVERY_CACHE_S - 1, [{"kind": "stale"}])
    assert manager.discover() == []


# --- local API sessions ---------------------------------------------------------------


def test_api_sessions_expire_and_are_capped(home):
    service = ConsumerService(home)
    server = LocalServer(service)
    token, _csrf = server.new_session()
    assert server.session(token) is not None
    with server._lock:
        server._sessions[token]["at"] = time.time() - SESSION_TTL_S - 1
    assert server.session(token) is None, "an expired session token must not authenticate"
    for _ in range(MAX_SESSIONS + 8):
        server.new_session()
    assert len(server._sessions) <= MAX_SESSIONS


# --- provider HTTP hardening ----------------------------------------------------------


class _Server:
    def __init__(self, handler):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _provider(base_url: str) -> dict:
    return {
        "id": "p_test",
        "protocol": "openai-compatible",
        "base_url": base_url,
        "model": "fake-model",
        "max_output": 64,
        "timeout_s": 5,
        "price": {"confirmed": True},
    }


def test_proxy_tun_fake_ip_is_not_treated_as_lan():
    from morphd.consumer.providers import _is_local_url, validate_provider

    # 198.18.0.0/15 is a benchmark range used by proxy TUN fake-IP DNS. It is not a LAN,
    # and cleartext API keys must not be sent there.
    assert _is_local_url("http://198.18.0.94:11434/v1") is False
    payload = {
        "protocol": "openai-compatible",
        "base_url": "http://198.18.0.94:11434/v1",
        "model": "m",
        "data_policy_ack": True,
        "price": {"confirmed": True},
    }
    with pytest.raises(ConsumerError) as excinfo:
        validate_provider(payload)
    assert excinfo.value.code == "INVALID_REQUEST"
    assert _is_local_url("http://192.168.5.24:11434/v1") is True


def test_provider_rejects_oversized_response(monkeypatch):
    from morphd.consumer import providers

    body = b'{"choices":[],"padding":"' + b"x" * 4096 + b'"}'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = _Server(Handler)
    monkeypatch.setattr(providers, "MAX_RESPONSE_BYTES", 1024)
    try:
        with pytest.raises(ConsumerError) as excinfo:
            ProviderClient(_provider(server.base_url), "secret-key").complete(
                [{"role": "user", "content": "hi"}]
            )
        assert excinfo.value.code == "PROVIDER_UNAVAILABLE"
        assert "过大" in excinfo.value.message
    finally:
        server.close()


def test_provider_does_not_follow_redirect_with_credentials():
    seen: list[str] = []

    class Target(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            seen.append(self.headers.get("Authorization", ""))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    target = _Server(Target)

    class Redirect(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(307)
            self.send_header("Location", target.base_url + "/v1/chat/completions")
            self.send_header("Content-Length", "0")
            self.end_headers()

    redirect = _Server(Redirect)
    try:
        with pytest.raises(ConsumerError) as excinfo:
            ProviderClient(_provider(redirect.base_url), "secret-key").complete(
                [{"role": "user", "content": "hi"}]
            )
        assert excinfo.value.code == "PROVIDER_INVALID_REQUEST"
        assert "重定向" in excinfo.value.message
        assert seen == [], "the Authorization header must never reach the redirect target"
    finally:
        redirect.close()
        target.close()


# --- harness text round-trip -----------------------------------------------------------


def test_apply_preserves_gbk_crlf_and_utf8_bom(home, tmp_path):
    from morphd import store as engine_store

    service = ConsumerService(home)
    project = tmp_path / "project"
    project.mkdir()
    service.store.write_json(
        service.store.install_path,
        {
            "version": 1,
            "hosts": [
                {
                    "host": "dsh",
                    "project_root": str(project),
                    "config_dir": "",
                    "status": "adapted",
                }
            ],
        },
    )
    gbk = project / "AGENTS.md"
    raw = "# 中文指南\r\n第二行：保留 GBK 与 CRLF\r\n".encode("gbk")
    gbk.write_bytes(raw)
    tree = service.hosts.read_harness_tree("dsh", project_root=str(project))
    assert "中文指南" in tree["AGENTS.md"]
    assert "\r" not in tree["AGENTS.md"], "the in-memory tree is normalised to LF"
    edited = tree["AGENTS.md"].replace("第二行", "第二行（已编辑）")
    service.hosts.apply_tree(
        "dsh",
        {"AGENTS.md": edited},
        project_root=str(project),
        expected_hashes={
            "AGENTS.md": engine_store.sha256_text(tree["AGENTS.md"]),
        },
    )
    stored = gbk.read_bytes()
    assert stored.decode("gbk").replace("\r\n", "\n") == edited.replace("\r\n", "\n")
    assert stored.count(b"\r\n") == raw.count(b"\r\n")
    assert not stored.startswith(b"\xef\xbb\xbf")

    bom = project / "skills" / "bom.md"
    bom.parent.mkdir(parents=True, exist_ok=True)
    bom.write_bytes(b"\xef\xbb\xbforiginal\n")
    bom_tree = service.hosts.read_harness_tree("dsh", project_root=str(project))
    service.hosts.apply_tree(
        "dsh",
        {"skills/bom.md": "changed\n"},
        project_root=str(project),
        expected_hashes={"skills/bom.md": engine_store.sha256_text(bom_tree["skills/bom.md"])},
    )
    assert bom.read_bytes() == b"\xef\xbb\xbfchanged\n"


# --- job retry releases budget reservations -------------------------------------------


def test_unexpected_job_error_releases_reservation_before_retry(home, monkeypatch):
    service = ConsumerService(home)
    runner = service.jobs
    session = {
        "version": 1,
        "id": "sess-budget-leak",
        "host": "dsh",
        "project_id": "p_one",
        "project": str(home / "project"),
        "ended_at": "2026-12-01T10:00:00+00:00",
        "status": "recorded",
    }
    service.store.write_record("sessions", session["id"], session)
    job = runner.enqueue(session)
    reservation = service.budget.reserve(
        0.25, kind="analysis", label="fake", session_id=session["id"], job_id=job["id"]
    )

    def failing_run(job_arg, session_arg, **kwargs):
        job_arg["checkpoint"] = {"stage": "propose", "reservation": reservation}
        service.store.write_record("jobs", job["id"], job_arg)
        raise RuntimeError("simulated post-reserve crash")

    monkeypatch.setattr(runner.analyzer, "run", failing_run)
    runner._run(job["id"])
    stored = service.store.read_record("jobs", job["id"])
    assert stored["state"] == "queued", "first unexpected error retries once"
    released = [
        event
        for event in service.budget.events()
        if event.get("event") == "release" and event.get("reservation") == reservation
    ]
    assert released, "the reservation must be released before re-queueing"
    assert "reservation" not in (stored.get("checkpoint") or {})


def test_concurrent_deliveries_create_one_job(home):
    service = ConsumerService(home)
    runner = service.jobs
    base = {
        "version": 1,
        "id": "sess-race",
        "host": "dsh",
        "project_id": "p_one",
        "project": str(home / "project"),
        "status": "recorded",
    }
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def deliver(ended_at: str) -> None:
        barrier.wait()
        results.append(runner.enqueue({**base, "ended_at": ended_at}))

    first = threading.Thread(target=deliver, args=("2026-12-01T10:00:00+00:00",))
    second = threading.Thread(target=deliver, args=("2026-12-01T10:00:01+00:00",))
    first.start()
    second.start()
    first.join(5)
    second.join(5)
    assert len(results) == 2
    assert results[0]["id"] == results[1]["id"], "one session must map to one job"
    assert len(service.store.list_records("jobs")) == 1


def test_cancel_request_is_cleared_by_retry(home):
    service = ConsumerService(home)
    runner = service.jobs
    session = {
        "version": 1,
        "id": "sess-cancel-retry",
        "host": "dsh",
        "project_id": "p_one",
        "project": str(home / "project"),
        "ended_at": "2026-12-01T10:00:00+00:00",
        "status": "recorded",
    }
    service.store.write_record("sessions", session["id"], session)
    job = runner.enqueue(session)
    stored = service.store.read_record("jobs", job["id"])
    stored["state"] = "running"
    service.store.write_record("jobs", job["id"], stored)
    runner.cancel(job["id"])
    assert job["id"] in runner._cancel
    stored = service.store.read_record("jobs", job["id"])
    stored["state"] = "canceled"
    service.store.write_record("jobs", job["id"], stored)
    runner.retry(job["id"])
    assert job["id"] not in runner._cancel, "a retry must not inherit the old cancel request"


def test_snapshot_prune_keeps_snapshots_referenced_by_active_candidates(home):
    from datetime import datetime, timedelta, timezone

    from morphd.consumer.snapshots import SnapshotManager

    service = ConsumerService(home)
    project_id = "proj_prune"
    now = datetime.now(timezone.utc)
    ids = []
    for index in range(10):
        sid = f"snap_p{index}"
        ids.append(sid)
        service.store.write_record(
            "snapshots",
            sid,
            {
                "version": 1,
                "id": sid,
                "project_id": project_id,
                "created_at": (now - timedelta(days=10 - index)).isoformat(),
            },
        )
    protected = ids[2]  # older than the newest five, not the pinned earliest
    service.store.write_record(
        "candidates",
        "cand_prune",
        {
            "version": 1,
            "id": "cand_prune",
            "project_id": project_id,
            "state": "applied",
            "snapshot_id": protected,
        },
    )
    SnapshotManager(service.store)._prune(project_id, keep=5)
    remaining = {record["id"] for record in service.store.list_records("snapshots")}
    assert protected in remaining, "an active candidate's snapshot must survive pruning"
    assert ids[0] in remaining, "the earliest snapshot stays pinned for restore-original"


def test_ctrl_c_exit_is_not_a_crash():
    from morphd.consumer.session_import import crash_from_exit, end_reason_from_exit

    assert crash_from_exit(0xC000013A) is False
    assert end_reason_from_exit(0xC000013A) == "aborted"
    assert crash_from_exit(0xC0000005) is True


def test_sanitize_leak_paths_are_case_insensitive(tmp_path):
    from morphd import sanitize

    src = tmp_path / "src"
    (src / "Rubrics").mkdir(parents=True)
    (src / "Rubrics" / "answer.md").write_text("secret\n", encoding="utf-8")
    (src / "RUBRICS.json").write_text("{}\n", encoding="utf-8")
    (src / "ok.txt").write_text("visible\n", encoding="utf-8")
    dest = tmp_path / "dest"
    report = sanitize.sanitize_tree(src, dest)
    assert not (dest / "Rubrics").exists()
    assert not (dest / "RUBRICS.json").exists()
    assert (dest / "ok.txt").is_file()
    assert "Rubrics" in report.skipped_leak_paths
    assert "RUBRICS.json" in report.skipped_leak_paths


def test_nested_json_equals_high_signal_leaf_is_a_hidden_term():
    from morphd.contract import TaskContract

    task = TaskContract.new(
        task_ref="nested",
        instruction="do it",
        workspace_sha256="0" * 64,
        domain="demo",
        checks=[
            {"type": "json_equals", "path": "m.json", "pointer": "/p", "value": {"password": "supersecret123"}},
            {"type": "json_equals", "path": "m.json", "pointer": "/n", "value": 100000},
        ],
    )
    terms = task.hidden_terms()
    assert "supersecret123" in terms
    assert "100000" not in terms


def test_verify_report_evidence_rejects_tampered_delta(tmp_path):
    from morphd import evaluation
    from morphd.metrics import paired_delta

    def run_dir(name: str, *, achieved: bool) -> Path:
        path = tmp_path / name
        path.mkdir()
        (path / "meta.json").write_text(
            json.dumps({"status": "done", "task_ref": "t1"}), encoding="utf-8"
        )
        (path / "metrics.json").write_text(
            json.dumps(
                {
                    "achieved": achieved,
                    "delivered": True,
                    "convergence_turns": 1,
                    "correction_messages": 0,
                    "tool_error_loop": False,
                    "turns": 1,
                    "bucket": "completed",
                }
            ),
            encoding="utf-8",
        )
        return path

    base_dir = run_dir("base", achieved=False)
    cand_dir = run_dir("cand", achieved=True)
    base = {
        "task_ref": "t1",
        "status": "done",
        "run_dir": str(base_dir),
        "achieved": False,
        "delivered": True,
        "convergence_turns": 1,
        "correction_messages": 0,
        "tool_error_loop": False,
        "turns": 1,
        "bucket": "completed",
        "convergence_cost": 1,
        "tool_error_loop_int": 0,
    }
    candidate = {
        **base,
        "run_dir": str(cand_dir),
        "achieved": True,
    }
    keys = (
        "achieved",
        "delivered",
        "convergence_cost",
        "correction_messages",
        "tool_error_loop_int",
        "turns",
    )
    report = {
        "status": "done",
        "n_tasks": 1,
        "rows": [{"task_ref": "t1", "base": base, "candidate": candidate}],
        "deltas": {key: paired_delta([base], [candidate], key) for key in keys},
    }
    evaluation.verify_report_evidence(report)
    report["deltas"]["achieved"]["delta"] = 0.5
    with pytest.raises(evaluation.EvaluationError):
        evaluation.verify_report_evidence(report)


def test_duplicate_release_is_idempotent(home):
    service = ConsumerService(home)
    runner = service.jobs
    job = {"id": "j_x", "checkpoint": {"reservation": "r1"}}
    service.budget.reserve(0.1, kind="analysis", label="m", job_id="j_x")
    # Point the checkpoint at a real reservation id so the release succeeds.
    real = service.budget.reserve(0.1, kind="analysis", label="m", job_id="j_x")
    job["checkpoint"] = {"reservation": real}
    runner._release_reservation(job)
    runner._release_reservation(job)
    releases = [
        event
        for event in service.budget.events()
        if event.get("event") == "release" and event.get("reservation") == real
    ]
    assert len(releases) == 1