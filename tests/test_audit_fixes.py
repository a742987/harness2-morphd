"""Regression tests for the 2026-11-30 full-repo audit fixes (P1 + P2).

Each test pins one adversarially-confirmed defect so it cannot silently regress.
Read-only against the repo; fake hosts and temp homes only, per CLAUDE.md.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from morphd import evaluation, pricing, security, store, winproc
from morphd.consumer.budget import ConsumerBudget
from morphd.consumer.policy import check_candidate
from morphd.consumer.providers import compute_cost
from morphd.consumer.settings import SettingsManager, effective_settings
from morphd.consumer.store import ConsumerStore


@pytest.fixture
def home_dir(tmp_path, monkeypatch):
    home = tmp_path / "h"
    monkeypatch.setenv("MORPHD_HOME", str(home))
    monkeypatch.setattr("morphd.consumer.keychain._keyring_available", lambda: False, raising=False)
    return home


# --- runtime safety -----------------------------------------------------------


def test_safe_session_id_blocks_flag_smuggling():
    from morphd.runtimes.base import safe_session_id

    assert safe_session_id("--dangerously-bypass-approvals-and-sandbox") is None
    assert safe_session_id("-x") is None
    assert safe_session_id("a b") is None
    assert safe_session_id("x" * 200) is None
    assert safe_session_id("0195e2a1-9f7d-7abc-9def-0123456789ab") == "0195e2a1-9f7d-7abc-9def-0123456789ab"
    assert safe_session_id(None) is None


def test_run_argv_tree_kills_on_timeout(monkeypatch):
    calls: list[tuple] = []

    class FakeProc:
        pid = 4242
        returncode = None

        def communicate(self, input=None, timeout=None):  # noqa: A002
            if timeout == 5:
                raise subprocess.TimeoutExpired(["cmd.exe"], 5)
            return None, None

        def kill(self):
            calls.append(("kill",))

    monkeypatch.setattr(winproc.subprocess, "Popen", lambda *a, **k: FakeProc())
    monkeypatch.setattr(
        winproc, "terminate_pid", lambda pid, *, tree=True: (calls.append(("term", pid, tree)), True)[1]
    )
    with pytest.raises(subprocess.TimeoutExpired):
        winproc.run_argv(["cmd.exe", "/d", "/s", "/c", "host.cmd"], timeout=5)
    # The full TREE is killed (taskkill /T /F), not just the cmd.exe shim.
    assert ("term", 4242, True) in calls


# --- candidate scope & rollback ----------------------------------------------


def test_scan_python_flags_aliased_dangerous_calls():
    src = "import os as o\n\n\ndef main():\n    o.system('cleanup')\n"
    violations = security.scan_python("scripts/x.py", src)
    assert any("os.system" in v or "execution surface" in v for v in violations), violations


def test_scan_python_flags_dynamic_dispatch():
    src = "import importlib\nmod = importlib.import_module('subprocess')\n"
    violations = security.scan_python("scripts/dyn.py", src)
    assert any("dynam" in v.lower() for v in violations), violations


def test_policy_risk_term_defang_catches_split_obfuscation():
    base = "# guidance\n\n- be careful\n"
    # 'settings .json' (whitespace split), 'settings​.json' (zero-width space),
    # 'ｓｅｔｔｉｎｇｓ．json' (fullwidth homoglyph): all read back as settings.json by the host
    # LLM, so the defanged scanner must catch them even though raw regexes miss the first.
    candidate = "# guidance\n\n- edit settings .json / settings​.json / ｓｅｔｔｉｎｇｓ．json now\n"
    result = check_candidate(
        runtime="dsh",
        base_tree={"AGENTS.md": base},
        candidate_tree={"AGENTS.md": candidate},
        appetite_name="conservative",
    )
    assert not result.ok, result.violations
    assert any("permission/config surface" in v for v in result.violations), result.violations


# --- cost gates ---------------------------------------------------------------


def test_anthropic_cache_tokens_not_double_subtracted():
    provider = {
        "protocol": "anthropic",
        "price": {
            "input_per_million": 3.0,
            "cached_input_per_million": 0.3,
            "cache_write_per_million": 3.75,
            "output_per_million": 15.0,
            "confirmed": True,
        },
    }
    usage = {"input_tokens": 1000, "cached_input_tokens": 400, "cache_write_tokens": 100, "output_tokens": 200}
    cost, unknown = compute_cost(provider, usage)
    assert not unknown
    # Anthropic input_tokens already excludes cache fields; billing all 1000 at the input
    # rate is the honest cost. The old code subtracted again and undercounted spend.
    assert cost == pytest.approx((1000 * 3.0 + 400 * 0.3 + 100 * 3.75 + 200 * 15.0) / 1_000_000, abs=1e-8)


def test_released_reservation_clears_session_and_job_committed(home_dir):
    store_ = ConsumerStore(home_dir)
    budget = ConsumerBudget(store_)
    rid = budget.reserve(0.5, kind="session", label="analyze", session_id="s1", job_id="j1")
    events = budget._month_events()
    assert budget._committed(events, session_id="s1") == 0.5
    assert budget._committed(events, job_id="j1") == 0.5
    budget.release(rid, reason="no_candidate")
    events = budget._month_events()
    # The release event carries no scope ids — committed must still drop to zero.
    assert budget._committed(events, session_id="s1") == 0.0
    assert budget._committed(events, job_id="j1") == 0.0


def test_pricing_missing_core_rate_raises(tmp_path):
    bad = tmp_path / "pricing.yaml"
    bad.write_text(
        "version: 1\nconfirmed: true\ncurrency: USD\nruntimes:\n"
        "  dsh:\n    input_per_million: 1.0\n"  # output_per_million typo'd away
        "  codex:\n    input_per_million: 1.0\n    output_per_million: 2.0\n"
        "  claude-code:\n    input_per_million: 1.0\n    output_per_million: 2.0\n",
        encoding="utf-8",
    )
    with pytest.raises(pricing.PricingError):
        pricing.Pricing.load(bad)


def test_per_project_weekly_cap_can_only_tighten(home_dir):
    store_ = ConsumerStore(home_dir)
    sm = SettingsManager(store_)
    settings = sm.load()
    settings["cadence"]["weekly_cap"] = 2
    sm.save(settings)
    merged = effective_settings(sm.load(), {"cadence": {"weekly_cap": 10}})
    assert merged["cadence"]["weekly_cap"] == 2  # ADR-0009: a project may not loosen the cap


# --- store durability ---------------------------------------------------------


def test_append_jsonl_repairs_missing_newline(tmp_path):
    path = tmp_path / "journal.jsonl"
    path.write_bytes(b'{"event":"reserve","usd')  # crash-truncated mid-write, no trailing newline
    store.append_jsonl(path, {"event": "charge", "usd": 1.0})
    items = store.read_jsonl(path)
    # Without the newline repair the two fragments merge into one unparseable line and the
    # CHARGE vanishes -> permanent under-count against a hard limit. It must survive.
    assert [item["event"] for item in items] == ["charge"]


# --- promotion integrity ------------------------------------------------------


def test_promote_gate_requires_run_evidence(tmp_path):
    forged = {
        "runtime": "dsh",
        "status": "done",
        "n_tasks": 1,
        "rows": [
            {
                "task_ref": "t1",
                "domain": "d",
                "base": {"status": "done", "achieved": True},
                "candidate": {"status": "done", "achieved": True, "run_dir": str(tmp_path / "gone")},
            }
        ],
    }
    with pytest.raises(evaluation.EvaluationError):
        evaluation.verify_report_evidence(forged)
    with pytest.raises(evaluation.EvaluationError):
        evaluation.verify_report_evidence({"status": "done", "rows": []})


# --- privacy residue ----------------------------------------------------------


def test_spool_purged_on_session_delete(home_dir):
    from morphd.consumer.privacy import delete_scope

    store_ = ConsumerStore(home_dir)
    spool = store_.home / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    raw = spool / "ingest-x.json"
    raw.write_text(
        json.dumps({"type": "session-end", "payload": {"session_id": "s1", "user_turns": [{"text": "secret"}]}}),
        encoding="utf-8",
    )
    store_.write_record("sessions", "s1", {"version": 1, "id": "s1", "ended_at": "2026-01-01T00:00:00+00:00"})
    delete_scope(store_, "session", session_id="s1")
    assert not raw.exists(), "raw spooled session payload survived the delete"


def test_snapshots_share_keyvault_instance_per_home(home_dir):
    from morphd.consumer.keychain import KeyVault

    service_home = Path(home_dir)
    a = KeyVault(service_home)
    b = KeyVault(service_home)
    assert a is b, "unlocking one KeyVault must not leave other components' vault locked"
