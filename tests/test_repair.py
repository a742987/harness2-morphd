from contextlib import contextmanager

import pytest

from morphd import store
from morphd.consumer import hosts, keychain
from morphd.consumer.errors import ConsumerError
from morphd.consumer.service import ConsumerService


@pytest.fixture
def service(env, monkeypatch):
    monkeypatch.setattr(keychain, "_keyring_available", lambda: False)
    monkeypatch.setattr(hosts.HostManager, "record_for", lambda self, kind: {"host": kind})
    return ConsumerService(env["home"])


def event(workspace):
    source = workspace / "fake.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    return dict(
        host="codex",
        workspace=str(workspace),
        events_path=str(source),
        started_at="2025-05-01T00:00:00Z",
        ended_at="2025-05-01T01:00:00Z",
        user_turns=[{"text": "sample"}, {"text": "fix", "corrective": True}],
    )


@pytest.mark.parametrize("scope", ["session", "project"])
@pytest.mark.parametrize("value", [None, "", " ", 42])
def test_delete_requires_id(service, workspace, scope, value):
    a = service.session_end(event(workspace))
    with pytest.raises(ConsumerError, match=".") as exc:
        service.privacy_delete({"scope": scope, scope + "_id": value}, confirm=True)
    assert exc.value.code == "INVALID_REQUEST"
    assert service.session_get(a["session_id"])


@pytest.mark.parametrize("legacy", [False, True])
def test_deleted_spool_never_reappears(service, workspace, legacy):
    payload = event(workspace)
    a = service.session_end(payload)
    path = next((service.store.home / "spool").glob("*.json"))
    if legacy:
        store.atomic_write_json(path, {"type": "session-end", "payload": payload})
        path.rename(path.with_suffix(".failed"))
    else:
        assert store.read_json(path)["payload"]["session_id"] == a["session_id"]
    service.privacy_delete({"scope": "session", "session_id": a["session_id"]}, confirm=True)
    assert not list(path.parent.iterdir())
    service._drain_spool()
    assert not service.store.list_records("sessions")
    assert not service.store.list_records("jobs")


def test_deferred_restart_preserves_evidence(service, workspace):
    a = service.session_end(event(workspace))
    service._drain_spool()
    c = service.jobs.complete_deferred_ingest(
        service.store.read_record("jobs", a["job_id"]), service.session_get(a["session_id"])
    )
    assert [t["text"] for t in c["user_turns"]] == ["sample", "fix"]
    assert c["signals"]["corrections"] == 1
    assert c["started_at"] == "2025-05-01T00:00:00+00:00"
    assert c["ended_at"] == "2025-05-01T01:00:00+00:00"
    assert not list((service.store.home / "spool").iterdir())


@pytest.mark.parametrize("legacy", [False, True])
def test_reset_then_analyze(service, workspace, legacy):
    a = service.session_end(
        dict(
            host="codex", workspace=str(workspace), session_id="sid", user_turns=[{"text": "test"}]
        )
    )
    if legacy:
        service.store.delete_record("jobs", a["job_id"])
    else:
        service.reset_learning(confirm=True)
        assert not service.session_get("sid").get("job_id")
    b = service.session_analyze("sid", confirm=True)
    assert b["queued"]
    assert service.store.read_record("jobs", b["job_id"])["state"] == "queued"
    assert service.session_get("sid")["job_id"] == b["job_id"]
    assert service.session_analyze("sid", confirm=True)["already"]


def applied(service, workspace, host="codex", text="after"):
    name = "CLAUDE.md" if host == "claude-code" else "AGENTS.md"
    f = workspace / name
    if not f.exists():
        f.write_text("before", encoding="utf-8")
    cid = host + text
    snap = service.candidates.snapshots.create(
        kind=host, project_root=str(workspace), reason="apply", candidate_id=cid
    )
    f.write_text(text, encoding="utf-8")
    service.store.write_record(
        "candidates",
        cid,
        dict(
            id=cid,
            project_id=snap["project_id"],
            host=host,
            project=str(workspace),
            state="trial",
            snapshot_id=snap["id"],
            applied_files={name: store.sha256_text(text)},
            candidate_tree={name: text},
        ),
    )
    return f, cid


def test_original_scoped_to_host_and_owned_files(service, workspace):
    other, oid = applied(service, workspace, "claude-code")
    target, cid = applied(service, workspace)
    applied(service, workspace, text="latest")
    service.candidates.restore_original(host="codex", project_root=str(workspace), confirm=True)
    assert target.read_text() == "before"
    assert other.read_text() == "after"
    assert service.candidates.get(oid)["state"] == "trial"
    assert service.candidates.get(cid)["state"] == "reverted"


@pytest.mark.parametrize("original", [False, True])
@pytest.mark.parametrize("deleted", [False, True])
def test_restore_checks_inside_lock(service, workspace, monkeypatch, original, deleted):
    target, cid = applied(service, workspace)
    lock = service.store.lock

    @contextmanager
    def competing(name):
        with lock(name):
            if name == "harness-apply":
                if deleted:
                    target.unlink()
                else:
                    target.write_text("manual", encoding="utf-8")
            yield

    monkeypatch.setattr(service.store, "lock", competing)
    with pytest.raises(ConsumerError) as exc:
        if original:
            service.candidates.restore_original(
                host="codex", project_root=str(workspace), confirm=True
            )
        else:
            service.candidates.revert(cid, confirm=True)
    assert exc.value.code == "APPLY_CONFLICT"
    assert not target.exists() if deleted else target.read_text() == "manual"
    assert service.candidates.get(cid)["state"] == "trial"


def test_corrupt_backup_does_not_replace_current_files(service, workspace):
    target, cid = applied(service, workspace)
    sid = service.candidates.get(cid)["snapshot_id"]
    (service.store.home / "snapshots" / sid / "files" / "AGENTS.md").write_bytes(b"bad")
    with pytest.raises(ConsumerError) as exc:
        service.candidates.revert(cid, confirm=True)
    assert exc.value.code == "APPLY_CONFLICT"
    assert target.read_bytes() == b"after"


def test_failed_original_restore_rolls_back_prior_writes(service, workspace, monkeypatch):
    first, cid = applied(service, workspace)
    second = workspace / ".agents" / "skills" / "example" / "SKILL.md"
    second.parent.mkdir(parents=True)
    second.write_bytes(b"new")
    c = service.candidates.get(cid)
    rel = ".agents/skills/example/SKILL.md"
    c["added_files"] = [rel]
    c["applied_files"][rel] = store.sha256_text("new")
    service.store.write_record("candidates", cid, c)
    real = type(second).unlink

    def fail(path, *args, **kwargs):
        if path == second:
            raise PermissionError("busy")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(type(second), "unlink", fail)
    with pytest.raises(ConsumerError) as exc:
        service.candidates.restore_original(host="codex", project_root=str(workspace), confirm=True)
    assert exc.value.code == "APPLY_CONFLICT"
    assert first.read_bytes() == b"after"
    assert second.read_bytes() == b"new"
    assert service.candidates.get(cid)["state"] == "trial"


def test_pending_reset_keeps_raw_evidence_until_manual_analysis(service, workspace):
    a = service.session_end(event(workspace))
    service.reset_learning(confirm=True)
    service._drain_spool()
    assert not service.store.list_records("jobs")
    result = service.session_analyze(a["session_id"], confirm=True)
    job = service.store.read_record("jobs", result["job_id"])
    session = service.jobs.complete_deferred_ingest(job, service.session_get(a["session_id"]))
    assert session["signals"]["corrections"] == 1


def test_delete_during_ingest_cannot_resurrect_session(service, workspace, monkeypatch):
    from morphd.consumer import jobs

    a = service.session_end(event(workspace))
    original = jobs.ingest

    def delete_during_parse(**kwargs):
        result = original(**kwargs)
        service.privacy_delete({"scope": "session", "session_id": a["session_id"]}, confirm=True)
        return result

    monkeypatch.setattr(jobs, "ingest", delete_during_parse)
    service.jobs._run(a["job_id"])
    service._drain_spool()
    assert not service.store.list_records("sessions")
    assert not service.store.list_records("jobs")


def test_restore_after_learning_reset_retains_only_undo_metadata(service, workspace):
    target, _ = applied(service, workspace)
    service.reset_learning(confirm=True)
    assert not service.store.list_records("candidates")
    service.candidates.restore_original(host="codex", project_root=str(workspace), confirm=True)
    assert target.read_bytes() == b"before"
    assert not service.store.list_records("candidates")
    assert not service.store.list_records("snapshots")[0].get("undo")


@pytest.mark.parametrize("host", ["claude-code", "dsh"])
def test_deferred_explicit_turns_on_other_hosts(service, workspace, host):
    payload = event(workspace)
    if host == "dsh":
        (workspace / "fake.jsonl").write_text(
            '{"type":"session","id":"fake","version":3}\n', encoding="utf-8"
        )
    a = service.session_end({**payload, "host": host})
    record = service.jobs.complete_deferred_ingest(
        service.store.read_record("jobs", a["job_id"]), service.session_get(a["session_id"])
    )
    assert record["signals"]["corrections"] == 1
    assert record["user_turns"][1]["text"] == "fix"


def test_project_delete_purges_only_its_unprocessed_events(service, workspace, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    project = service.projects.for_root(workspace)
    for folder in [workspace, other]:
        service.spool_event({"type": "session-end", "payload": event(folder)})
    service.privacy_delete({"scope": "project", "project_id": project["id"]}, confirm=True)
    service._drain_spool()
    remaining = service.store.list_records("sessions")
    assert [record["project"] for record in remaining] == [str(other)]


def test_delete_session_id_cannot_match_unrelated_record_ids(service, workspace):
    a = service.session_end(event(workspace))
    sid = a["session_id"]
    for collection in ["jobs", "candidates", "snapshots"]:
        service.store.write_record(collection, sid, {"id": sid, "session_id": "unrelated"})
    service.privacy_delete({"scope": "session", "session_id": sid}, confirm=True)
    for collection in ["jobs", "candidates", "snapshots"]:
        assert service.store.read_record(collection, sid)["session_id"] == "unrelated"
