"""PRD v0.6 conformance: privacy, store, diagnostics, import (area Pr).

Covers: the shared send/preview file filter (FR-C9), redaction accounting flags,
delete/retention zero-residue (proposal cache + budget journal), C.4.2 import
(schema/migrate/conflict), diagnostics shape (versions, no home path, no key
material, honest permissions), and log redaction with a rolling rotate cap.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from morphd.consumer import APP_VERSION
from morphd.consumer import store as store_module
from morphd.consumer.errors import ConsumerError
from morphd.consumer.privacy import (
    delete_scope,
    export_bundle,
    import_bundle,
    preview_payload,
    retention_sweep,
    sendable_harness_files,
)
from morphd.consumer.service import ConsumerService
from morphd.consumer.settings import ProjectManager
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


def _fake_dsh_install(service: ConsumerService, project: Path) -> None:
    record = {
        "host": "dsh",
        "version": "0.2.1",
        "config_dir": str(project),
        "project_root": str(project),
        "status": "adapted",
        "integration": "wrapper",
        "wrapper": str(project / "dsh.cmd"),
    }
    service.hosts._save_install(
        {"version": 1, "app_version": "0.6.0", "platform": "win32-x64", "hosts": [record]}
    )


# --- Findings 21/28: one send path; honest preview accounting ------------------------


def test_sendable_files_skip_secret_names_even_low_entropy(tmp_path, home):
    store = ConsumerStore(home)
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "AGENTS.md").write_text("# guidance\n", encoding="utf-8")
    # Low-entropy content: no text redaction pattern trips — only the NAME is secret.
    (project / "scripts" / ".env").write_text("pass=abc123\n", encoding="utf-8")
    (project / "scripts" / "ok.py").write_text("print(1)\n", encoding="utf-8")
    _fake_dsh_install(ConsumerService(home), project)
    session = {"id": "s1", "host": "dsh", "project": str(project), "workspace": str(project)}
    files, skipped, _redactions = sendable_harness_files(store, session, [])
    assert set(files) == {"AGENTS.md", "scripts/ok.py"}
    assert "scripts/.env" in skipped
    preview = preview_payload(store, session, {})
    assert preview["files"] == files
    assert "scripts/.env" in preview["excluded"]
    assert preview["truncated"] is False


def test_preview_truncated_flag_is_real(tmp_path, home):
    store = ConsumerStore(home)
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "AGENTS.md").write_text("# guidance\n", encoding="utf-8")
    for index in range(230):
        (project / "scripts" / f"tool_{index}.py").write_text("print(1)\n", encoding="utf-8")
    _fake_dsh_install(ConsumerService(home), project)
    session = {"id": "s2", "host": "dsh", "project": str(project), "workspace": str(project)}
    settings = {"privacy": {"excluded_globs": ["scripts/**"]}}
    preview = preview_payload(store, session, settings)
    assert len(preview["excluded"]) <= 200
    assert preview["truncated"] is True


def test_policy_forbids_dotenv_prefixed_names():
    from morphd.consumer.policy import check_candidate

    base = {"AGENTS.md": "old\n"}
    for rel in ("scripts/.env_backup", "scripts/prod.env", "scripts/.envold.py"):
        candidate = {**base, rel: "new\n"}
        check = check_candidate(
            runtime="dsh", base_tree=base, candidate_tree=candidate, appetite_name="bold"
        )
        assert check.ok is False, rel
        assert any("forbidden path or secret file" in v for v in check.violations), rel


# --- Finding 23: delete/retention purge derived proposal data -----------------------


def _plant_derived(store: ConsumerStore, session_id: str, job_id: str, project_id: str) -> Path:
    cache_entry = store.home / "runtime" / "cache" / "proposals" / "abc123"
    (cache_entry / "tree").mkdir(parents=True)
    (cache_entry / "tree" / "AGENTS.md").write_text(
        "mission text derived from " + session_id, encoding="utf-8"
    )
    (cache_entry / "meta.json").write_text(
        json.dumps(
            {
                "version": 1,
                "text": "redacted mission text",
                "session_id": session_id,
                "job_id": job_id,
                "project_id": project_id,
            }
        ),
        encoding="utf-8",
    )
    store.budget_journal.parent.mkdir(parents=True, exist_ok=True)
    store.budget_journal.write_text(
        "".join(
            json.dumps(row) + "\n"
            for row in [
                {
                    "at": "2026-11-01T00:00:00+00:00",
                    "ts": 1.0,
                    "event": "charge",
                    "reservation": "r1",
                    "kind": "analysis",
                    "label": "p/model",
                    "usd": 0.25,
                    "session_id": session_id,
                    "job_id": job_id,
                    "project_id": project_id,
                },
                {
                    "at": "2026-11-01T00:00:00+00:00",
                    "ts": 2.0,
                    "event": "charge",
                    "reservation": "r2",
                    "kind": "analysis",
                    "label": "p/model",
                    "usd": 0.5,
                    "session_id": "sess-keep",
                    "job_id": "job-keep",
                    "project_id": "proj_keep",
                },
            ]
        ),
        encoding="utf-8",
    )
    return cache_entry


def test_delete_scope_session_purges_cache_and_journal_refs(home):
    store = ConsumerStore(home)
    cache_entry = _plant_derived(store, "sess-del", "job-del", "proj_del")
    store.write_record("sessions", "sess-del", {"version": 1, "id": "sess-del", "project_id": "proj_del"})
    store.write_record("jobs", "job-del", {"version": 1, "id": "job-del", "session_id": "sess-del"})
    removed = delete_scope(store, "session", session_id="sess-del")
    assert removed["sessions"] == 1 and removed["jobs"] == 1
    assert removed["cache"] == 1
    assert not cache_entry.exists()
    journal_rows = [
        json.loads(line) for line in store.budget_journal.read_text(encoding="utf-8").splitlines() if line
    ]
    assert len(journal_rows) == 2
    deleted_rows = [r for r in journal_rows if "sess-del" not in json.dumps(r) and r.get("usd") == 0.25]
    assert deleted_rows, "the deleted session's row must lose its id references"
    assert all(k not in deleted_rows[0] for k in ("session_id", "job_id", "project_id"))
    # The OTHER session's spend row keeps its references and the money total is untouched.
    assert any(r.get("session_id") == "sess-keep" for r in journal_rows)
    assert sum(float(r["usd"]) for r in journal_rows) == 0.75


def test_delete_scope_project_and_all_cover_cache(home):
    store = ConsumerStore(home)
    _plant_derived(store, "sess-p1", "job-p1", "proj_purge")
    store.write_record(
        "projects", "proj_purge", {"version": 1, "id": "proj_purge", "root": str(store.home)}
    )
    store.write_record("sessions", "sess-p1", {"version": 1, "id": "sess-p1", "project_id": "proj_purge"})
    removed = delete_scope(store, "project", project_id="proj_purge")
    assert removed["cache"] == 1
    _plant_derived(store, "sess-p2", "job-p2", "proj_purge2")
    removed_all = delete_scope(store, "all")
    assert not (store.home / "runtime" / "cache" / "proposals").exists()
    assert removed_all["journal"] >= 1
    rows = [
        json.loads(line) for line in store.budget_journal.read_text(encoding="utf-8").splitlines() if line
    ]
    assert all("session_id" not in r for r in rows)


def test_retention_sweep_removes_cache_for_expired_sessions(home):
    store = ConsumerStore(home)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec="seconds")
    cache_entry = _plant_derived(store, "sess-old", "job-old", "proj_keep")
    store.write_record(
        "sessions", "sess-old", {"version": 1, "id": "sess-old", "project_id": "proj_x", "ended_at": old}
    )
    store.write_record("jobs", "job-old", {"version": 1, "id": "job-old", "session_id": "sess-old"})
    removed = retention_sweep(store)
    assert removed["sessions"] == 1
    assert removed["cache"] == 1
    assert not cache_entry.exists()


# --- Finding 1 / C.4.2: import (schema, migration, conflict, no plaintext keys) -----


def _minimal_bundle() -> dict:
    return {
        "version": 1,
        "settings": {
            "version": 1,
            "enabled": True,
            "trust_level": "advisor",
            "change_appetite": "conservative",
            "auto_apply": False,
            "auto_apply_window": "any",
            "auto_rollback": True,
            "trial_sessions": 3,
            "undo_days": 7,
            "budget": {
                "monthly_usd": 5,
                "per_session_usd": 0.5,
                "per_job_usd": 1,
                "alert_ratio": 0.8,
                "confirm_before_analysis": False,
            },
            "cadence": {
                "focus_mode": True,
                "quiet_hours": ["22:00", "08:00"],
                "weekly_cap": 2,
                "digest": "weekly",
                "system_notifications": False,
                "start_minimized": False,
                "suggestion_badge": False,
                "notification_sound": False,
                "close_window": "tray",
                "idle_delay_minutes": 0,
                "tray_enabled": True,
                "auto_apply_window_start": "22:00",
                "auto_apply_window_end": "08:00",
            },
            "privacy": {
                "telemetry": False,
                "retention_days": 30,
                "excluded_globs": ["vendor/**"],
                "local_only": False,
                "auto_discover_hosts": True,
                "paused_session_recording": "minimal",
                "snapshot_limit": 10,
            },
            "ui": {
                "theme": "system",
                "language": "system",
                "font_size": "medium",
                "contrast": "normal",
                "reduced_motion": "system",
                "style": "concise",
                "beginner": True,
                "terminology_tooltips": True,
                "screen_reader_optimized": True,
            },
            "models": {"preset": "balanced", "proposer": "p_x/m", "composer": "", "selector": "", "judge": None, "fallbacks": []},
            "analysis": {"depth": "adaptive", "k": 1, "modes": "parallel"},
            "enterprise": {"strict": False, "dual_approval": False, "container": False, "egress_allowlist": []},
        },
        "providers": {
            "version": 1,
            "providers": [
                {
                    "id": "p_x",
                    "label": "X",
                    "protocol": "openai-compatible",
                    "base_url": "http://127.0.0.1:9/v1",
                    "model": "m",
                    "key_ref": "vault:morphd:provider:p_x",
                    "price": {"confirmed": True},
                    "data_policy": "test",
                    "data_policy_ack": True,
                }
            ],
        },
        "projects": [],
        "sessions": [],
        "jobs": [],
        "candidates": [],
    }


def test_import_bundle_rejects_bad_schema(home):
    store = ConsumerStore(home)
    with pytest.raises(ConsumerError):
        import_bundle(store, "not-a-dict")
    bad_version = _minimal_bundle()
    bad_version["version"] = 99
    with pytest.raises(ConsumerError):
        import_bundle(store, bad_version)
    plaintext = _minimal_bundle()
    plaintext["providers"]["providers"][0]["api_key"] = "sk-live-secret"
    with pytest.raises(ConsumerError) as exc:
        import_bundle(store, plaintext)
    assert exc.value.code == "INVALID_REQUEST"
    bad_id = _minimal_bundle()
    bad_id["sessions"] = [{"id": "../escape"}]
    with pytest.raises(ConsumerError):
        import_bundle(store, bad_id)


def test_import_bundle_migrates_v0_and_never_trusts_foreign_key_refs(home):
    store = ConsumerStore(home)
    bundle = _minimal_bundle()
    bundle["version"] = 0  # whole bundle predates the version field
    bundle["sessions"] = [{"id": "s_v0"}]  # no version key → must migrate to v1
    bundle["providers"]["providers"][0]["key_ref"] = "vault:morphd:provider:someone_else"
    result = import_bundle(store, bundle, confirm=True)  # settings differ from defaults
    assert result["ok"] is True
    record = store.read_record("sessions", "s_v0")
    assert record["version"] == 1
    providers = store.read_json(store.providers_path)["providers"]
    # Foreign key_ref was dropped — an untrusted bundle cannot point a provider at
    # another provider's stored secret; plaintext keys are rejected outright.
    assert providers[0]["key_ref"] == ""


def test_import_bundle_conflict_requires_confirm(home):
    store = ConsumerStore(home)
    ProjectManager(store)  # ensure projects collection exists
    store.write_record(
        "projects",
        "proj_a",
        {"version": 1, "id": "proj_a", "root": "C:/old", "domain": "general"},
    )
    bundle = _minimal_bundle()
    bundle["projects"] = [{"version": 1, "id": "proj_a", "root": "C:/new", "domain": "code"}]
    first = import_bundle(store, bundle, confirm=False)
    assert first["ok"] is False
    assert {c["collection"] for c in first["conflicts"]} == {"projects", "settings"}
    # Nothing was overwritten without confirmation.
    assert store.read_record("projects", "proj_a")["root"] == "C:/old"
    second = import_bundle(store, bundle, confirm=True)
    assert second["ok"] is True
    assert store.read_record("projects", "proj_a")["root"] == "C:/new"
    assert second["imported"]["projects"] == 1


def test_export_import_roundtrip_carries_no_plaintext_key(home):
    service = ConsumerService(home)
    provider = service.providers.add(
        {
            "id": "p_rt",
            "label": "RT",
            "protocol": "openai-compatible",
            "base_url": "http://127.0.0.1:9/v1",
            "model": "m",
            "data_policy_ack": True,
            "price": {"confirmed": True},
        },
        "sk-roundtrip-secret",
    )
    stored_ref = service.store.read_json(service.store.providers_path)["providers"][0]["key_ref"]
    assert stored_ref  # key stored under a ref, never inline
    bundle = export_bundle(service.store)
    assert "sk-roundtrip-secret" not in json.dumps(bundle)
    assert bundle["providers"]["providers"][0]["key_ref"] == stored_ref
    other_home = Path(str(service.store.home) + "-b")
    store_b = ConsumerStore(other_home)
    result = import_bundle(store_b, bundle, confirm=True)
    assert result["ok"] is True
    imported = store_b.read_json(store_b.providers_path)["providers"]
    assert imported[0]["id"] == provider["id"]
    # key_ref survives (canonical for its own id) but the secret itself never travels.
    assert imported[0]["key_ref"] == stored_ref
    assert "sk-roundtrip-secret" not in json.dumps(store_b.read_json(store_b.providers_path))


# --- Findings 7/27: diagnostics versions block, no home, has_key, honest ACL ---------


def test_diagnostics_shape_versions_no_home_no_keys_no_misreport(home):
    service = ConsumerService(home)
    service.providers.add(
        {
            "id": "p_d",
            "label": "D",
            "protocol": "openai-compatible",
            "base_url": "http://127.0.0.1:9/v1",
            "model": "m",
            "data_policy_ack": True,
            "price": {"confirmed": True},
        },
        "sk-diag-secret-value",
    )
    _fake_dsh_install(service, service.store.home / "proj")
    diag = service.diagnostics()
    assert "home" not in diag
    versions = diag["versions"]
    assert versions["app"] == APP_VERSION
    assert versions["api"] == 1
    assert versions["config"] == 1
    assert isinstance(versions["hosts"], str) and "dsh" in versions["hosts"]
    assert versions["hosts_detail"] == {"dsh": "0.2.1"}
    provider_row = [p for p in diag["providers"] if p["id"] == "p_d"][0]
    # Finding 27: key_configured used stripped key_ref and was always False.
    assert provider_row["key_configured"] is True
    blob = json.dumps(diag, ensure_ascii=False)
    assert "sk-diag-secret-value" not in blob
    assert "key_ref" not in blob
    permission_check = [c for c in diag["checks"] if c["id"] == "permissions"][0]
    assert permission_check["detail"]  # never blank; reports the actual mechanism


# --- Findings 2/26: honest Windows permission probing and enforcement ---------------


def test_permissions_status_reports_unknown_and_broad_grants(home, monkeypatch):
    store = ConsumerStore(home)

    class Result:
        def __init__(self, code, out):
            self.returncode = code
            self.stdout = out
            self.stderr = ""

    monkeypatch.setattr(
        store_module,
        "_run_icacls",
        lambda args: Result(0, str(store.home) + "\r\n    BUILTIN\\Users (I)(OI)(CI)(RX)\r\n    DESKTOP\\u (I)(OI)(CI)(F)\r\nSuccessfully processed 1 files; Failed processing 0 files\r\n"),
    )
    status = store.permissions_status()
    assert status["ok"] is False
    assert "Users" in status["detail"]
    assert store.permissions_ok() is False

    monkeypatch.setattr(store_module, "_run_icacls", lambda args: None)
    unknown = store.permissions_status()
    assert unknown["ok"] is None
    assert store.permissions_ok() is False  # unknown is never reported as a pass

    monkeypatch.setattr(
        store_module,
        "_run_icacls",
        lambda args: Result(0, str(store.home) + "\r\n    DESKTOP\\u (I)(OI)(CI)(F)\r\n    NT AUTHORITY\\SYSTEM (I)(OI)(CI)(F)\r\nSuccessfully processed 1 files; Failed processing 0 files\r\n"),
    )
    private = store.permissions_status()
    assert private["ok"] is True


def test_broad_ace_grantee_parsing():
    parse = store_module._broad_ace_grantees
    assert parse("    Everyone (OI)(CI)(F)") == ["Everyone"]
    assert parse("    BUILTIN\\Users (I)(OI)(CI)(RX)") == ["BUILTIN\\Users"]
    assert parse("    NT AUTHORITY\\SYSTEM (I)(OI)(CI)(F)") == []
    assert parse("Successfully processed 1 files; Failed processing 0 files") == []


def test_ensure_records_acl_enforcement_outcome(home):
    store = ConsumerStore(home)
    marker = store.home / "runtime" / "permissions.json"
    # Enforcement runs once and its outcome is persisted for diagnostics honesty.
    assert marker.is_file()
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["status"] in ("enforced", "unsupported", "unknown", "skipped")
    assert payload.get("detail")


# --- Finding 25: log redaction + rolling prune --------------------------------------


def test_append_log_redacts_strings(home, monkeypatch):
    store = ConsumerStore(home)
    store.append_log("job_worker_error", error="failed with sk-AbCdEf0123456789AbCdEf")
    tail = json.dumps(store.log_tail(10))
    assert "sk-AbCdEf0123456789AbCdEf" not in tail
    assert "REDACTED" in tail


def test_rotated_logs_are_pruned(home, monkeypatch):
    store = ConsumerStore(home)
    monkeypatch.setattr(store_module, "_LOG_ROTATE_BYTES", 200)
    logs = store.home / "logs" / "events.jsonl"
    logs.write_text("x" * 300, encoding="utf-8")
    for index in range(7):
        (store.home / "logs" / f"events.2026110100000{index}.jsonl").write_text(
            "old\n", encoding="utf-8"
        )
    store.append_log("trigger_rotation", note="n" * 250)
    rotated = sorted((store.home / "logs").glob("events.*.jsonl"))
    assert len(rotated) <= store_module._ROTATED_LOG_KEEP + 1


# --- Budget mirror + errors mapping (Findings 8/30 + status kwarg) ------------------


def test_budget_snapshot_top_level_spent_remaining(home):
    from morphd.consumer.budget import ConsumerBudget

    budget = ConsumerBudget(ConsumerStore(home))
    budget.charge(0.25, kind="analysis", label="p/m")
    snap = budget.snapshot(
        monthly_limit=5.0, session_limit=1.0, job_limit=1.0, session_id=None, job_id=None
    ).to_dict()
    assert snap["spent"] == 0.25
    assert snap["remaining"] == 4.75
    assert snap["monthly"]["spent"] == snap["spent"]


def test_provider_not_recursive_status_mapping():
    from morphd.consumer.errors import ERROR_STATUS, ConsumerError

    assert ERROR_STATUS["PROVIDER_NOT_RECURSIVE"] == 422
    assert ERROR_STATUS["EGRESS_BLOCKED"] == 403
    err = ConsumerError("PROVIDER_NOT_RECURSIVE", "x", "y", status=422)
    assert err.http_status == 422


def test_retention_forever_zero_days_is_not_collapsed_to_default(home):
    """Audit P0: 0 means Forever — `or default` collapsed it to 30 days and swept data
    the user explicitly chose to keep."""
    store = ConsumerStore(home)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec="seconds")
    store.write_record("projects", "proj_forever", {"version": 1, "id": "proj_forever", "retention_days": 0})
    store.write_record("projects", "proj_timed", {"version": 1, "id": "proj_timed", "retention_days": 30})
    store.write_record(
        "sessions", "s_forever", {"version": 1, "id": "s_forever", "project_id": "proj_forever", "ended_at": old}
    )
    store.write_record(
        "sessions", "s_timed", {"version": 1, "id": "s_timed", "project_id": "proj_timed", "ended_at": old}
    )
    retention_sweep(store)
    assert store.read_record("sessions", "s_forever") is not None
    assert store.read_record("sessions", "s_timed") is None  # control: 30d still sweeps


def test_global_retention_forever_keeps_projects_without_override(home):
    from morphd.consumer.settings import SettingsManager

    store = ConsumerStore(home)
    manager = SettingsManager(store)
    settings = manager.load()
    settings["privacy"]["retention_days"] = 0
    manager.save(settings)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat(timespec="seconds")
    store.write_record(
        "sessions", "s_global", {"version": 1, "id": "s_global", "project_id": "proj_none", "ended_at": old}
    )
    retention_sweep(store)
    assert store.read_record("sessions", "s_global") is not None
