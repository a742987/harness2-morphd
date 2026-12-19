"""Send previews, redaction, retention, export, import and deletion."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config as engine_config
from .. import sanitize
from .. import store as engine_store
from . import API_VERSION
from .budget import invalidate_events_cache
from .errors import ConsumerError
from .hosts import HostManager
from .keychain import KeyVault
from .migrations import CURRENT_VERSION, MIGRATIONS
from .providers import validate_provider
from .session_import import intake_id
from .settings import ProjectManager, SettingsManager, validate_project, validate_settings
from .store import ConsumerStore
from .util import excluded, is_secret_path

EXPORT_FILES = ("settings", "providers", "projects", "sessions", "jobs", "candidates")
_INSTRUCTION_BY_HOST = {"dsh": "AGENTS.md", "claude-code": "CLAUDE.md", "codex": "AGENTS.md"}
# C.4.2: a bundle may reference a stored key via ``key_ref`` but must never carry key
# material itself; any field whose name looks like a secret is rejected at import.
_PLAINTEXT_KEY_PARTS = ("api_key", "apikey", "secret", "password", "token", "authorization", "credential")
_IMPORT_RECORD_COLLECTIONS = ("projects", "sessions", "jobs", "candidates")
_EXCLUDED_PREVIEW_LIMIT = 200


def _session_workspace(store: ConsumerStore, session_id: str) -> Path:
    return store.home / "sessions" / session_id / "workspace"


def sendable_harness_files(
    store: ConsumerStore, session: dict, globs: list[str]
) -> tuple[dict[str, str], list[str], list[dict]]:
    """The one code path that decides which harness files are sent to the provider.

    Both ``preview_payload`` (what the user sees before analysis) and the analyzer's
    proposal seed are built from this function, so ``preview == send`` holds by
    construction (FR-C9 / PRD §10.4). Excluded globs, secret-named files
    (``is_secret_path`` — e.g. ``scripts/.env``, ``skills/x/.npmrc``) and files whose
    content trips the text redaction patterns never enter the payload, and the base
    instruction fallback is part of the preview like the rest of the payload.
    """
    host = str(session.get("host") or "")
    project_root = str(session.get("project") or session.get("workspace") or "")
    harness: dict[str, str] = {}
    if host in _INSTRUCTION_BY_HOST:
        try:
            harness = HostManager(store).read_harness_tree(
                host, project_root=project_root, include_base=False
            )
        except Exception:
            harness = {}
    files: dict[str, str] = {}
    skipped: list[str] = []
    file_redactions: list[dict] = []
    for rel, text in sorted(harness.items()):
        if excluded(rel, globs) or is_secret_path(rel):
            skipped.append(rel)
            continue
        cleaned, labels = sanitize.redact_text(text)
        if labels:
            # Secret-bearing harness files are excluded from the request instead of being
            # sent with placeholders that a model could copy back into the real file.
            skipped.append(rel)
            file_redactions.append({"path": rel, "labels": labels})
            continue
        files[rel] = cleaned
    instruction = _INSTRUCTION_BY_HOST.get(host)
    if instruction and instruction not in files:
        # The analyzer ships the packaged base instruction when the project has none; the
        # preview must show exactly the same content.
        base_file = engine_config.packaged_base_harness(host) / instruction
        if base_file.is_file():
            try:
                base_text = base_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                base_text = ""
            if base_text and not excluded(instruction, globs) and not is_secret_path(instruction):
                cleaned, labels = sanitize.redact_text(base_text)
                if labels:
                    skipped.append(instruction)
                    file_redactions.append({"path": instruction, "labels": labels})
                else:
                    files[instruction] = cleaned
    return files, skipped, file_redactions


def preview_payload(store: ConsumerStore, session: dict, settings: dict) -> dict:
    """Build a redacted view of what is actually sent for this session.

    The proposer sees the current harness files, the user turns and the redacted
    trajectory summary. Workspace source files are *not* uploaded; the preview lists only
    their paths as excluded context so the promise matches the real request.
    """
    workspace = Path(str(session.get("workspace") or ""))
    if not workspace.is_dir():
        source = Path(str(session.get("source_workspace") or ""))
        workspace = source if source.is_dir() else _session_workspace(store, str(session.get("id", "")))
    globs = list(settings.get("privacy", {}).get("excluded_globs", []) or [])
    project = ProjectManager(store).for_root(Path(session.get("project") or workspace), create=False)
    globs.extend(project.get("excluded_globs", []) or [])
    files, skipped, file_redactions = sendable_harness_files(store, session, globs)
    if workspace.is_dir():
        for path in engine_store.iter_files(workspace):
            rel = path.relative_to(workspace).as_posix()
            if excluded(rel, globs) or is_secret_path(rel):
                skipped.append(rel)
    # C.3.6: the truncated flag is real — the excluded list above the cap is dropped from
    # the response but the preview says so instead of claiming completeness.
    truncated = len(skipped) > _EXCLUDED_PREVIEW_LIMIT
    skipped = sorted(set(skipped))[:_EXCLUDED_PREVIEW_LIMIT]
    turns = []
    for turn in session.get("user_turns", []) or []:
        text, labels = sanitize.redact_text(str(turn.get("text", "")))
        turns.append({"text": text, "corrective": bool(turn.get("corrective")), "redactions": labels})
    traj, labels = sanitize.redact_text(str(session.get("trajectory_summary", "")))
    payload = {
        "session_id": session.get("id"),
        "host": session.get("host"),
        "project": Path(str(session.get("project") or "project")).name,
        "user_turns": turns,
        "trajectory_summary": traj,
        "files": files,
        "excluded": skipped,
        "truncated": truncated,
        "redactions": {
            "text": labels,
            "files": file_redactions,
            "excluded_globs": globs,
        },
        "estimated_tokens": max(
            1,
            sum(len(v) for v in files.values()) // 4
            + sum(len(t["text"]) for t in turns) // 4
            + len(traj) // 4,
        ),
        "note": "Workspace source contents are not sent. Secret-bearing harness files are skipped; turns and trajectory are redacted.",
    }
    return payload


def _export_provider(provider: dict) -> dict:
    """Strip secret-bearing fields even from legacy or hand-edited provider records."""
    secret_parts = ("api_key", "apikey", "secret", "password", "token", "authorization", "credential")
    clean = {}
    for key, value in provider.items():
        lowered = str(key).lower()
        if lowered in ("key_ref", "key_hint") or not any(part in lowered for part in secret_parts):
            clean[key] = value
    clean["key_ref"] = provider.get("key_ref", "")
    return clean


def export_bundle(store: ConsumerStore) -> dict:
    settings = SettingsManager(store).load()
    providers = store.read_json(store.providers_path, default={"version": 1, "providers": []})
    safe_providers = {
        "version": 1,
        "providers": [_export_provider(p) for p in providers.get("providers", [])],
    }
    snapshots = []
    for manifest in store.list_records("snapshots"):
        snapshots.append({k: v for k, v in manifest.items() if k != "entries"})
    return {
        "version": 1,
        "exported_at": engine_store.utc_now(),
        "settings": settings,
        "providers": safe_providers,
        "projects": store.list_records("projects"),
        "sessions": store.list_records("sessions"),
        "jobs": store.list_records("jobs"),
        "candidates": [
            {
                key: value
                for key, value in candidate.items()
                if key not in ("base_tree", "candidate_tree", "applied_files")
            }
            for candidate in store.list_records("candidates")
        ],
        "snapshots_manifest": snapshots,
        "note": "API keys are not exported. Snapshot file contents are not included.",
    }


def write_export(store: ConsumerStore) -> Path:
    exports = store.home / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    out = exports / f"morphd-export-{engine_store.utc_stamp()}.json"
    engine_store.atomic_write_text(out, json.dumps(export_bundle(store), indent=2, ensure_ascii=False))
    # Exports contain full session/job data. Keep the recent ones for the download links
    # but do not let repeated clicks grow the data directory without bound.
    stale = sorted(exports.glob("morphd-export-*.json"), key=lambda path: path.name, reverse=True)
    for path in stale[20:]:
        try:
            path.unlink()
        except OSError:
            pass
    return out


# --- C.4.2 import: schema validation, versioned migration, conflict confirmation -------


def _migrate_imported(payload: dict) -> dict:
    """Run the bundle record through migrations.MIGRATIONS up to CURRENT_VERSION."""
    version = payload.get("version", 0)
    if isinstance(version, bool) or not isinstance(version, int):
        raise ConsumerError("INVALID_REQUEST", "数据包记录的 version 无效。", "重新导出后再导入。")
    if version > CURRENT_VERSION:
        raise ConsumerError(
            "INVALID_REQUEST",
            "数据包来自更新版本的 harness2-morphd。",
            "先升级应用，再导入该数据包。",
        )
    upgraded = payload
    while version < CURRENT_VERSION:
        step = MIGRATIONS.get(version)
        if step is None:
            raise ConsumerError(
                "INVALID_REQUEST", f"没有从版本 {version} 迁移的路径。", "升级到匹配的版本后重试。"
            )
        upgraded = step(dict(upgraded))
        next_version = upgraded.get("version")
        if (
            isinstance(next_version, bool)
            or not isinstance(next_version, int)
            or next_version <= version
        ):
            raise ConsumerError("INVALID_REQUEST", "迁移结果无效。", "重新导出后再导入。")
        version = next_version
    return upgraded


def _reject_plaintext_key_fields(item: dict, *, where: str) -> None:
    for key, value in item.items():
        lowered = str(key).lower()
        if value and any(part in lowered for part in _PLAINTEXT_KEY_PARTS) and lowered not in (
            "key_ref",
            "key_hint",
            "data_policy",
        ):
            raise ConsumerError(
                "INVALID_REQUEST",
                f"数据包在 {where} 中包含了明文凭据字段 {key}。",
                "导入只接受 key_ref；请删除明文 Key 后重试。",
            )


def _normalize_imported_provider(item: dict) -> dict:
    clean = validate_provider(item, provider_id=str(item.get("id") or ""))
    # key_ref must be the canonical ref for this provider id; anything else (foreign or
    # hand-crafted) is dropped so an untrusted bundle can never point a provider at
    # another provider's stored secret. The secret itself never travels in a bundle.
    parsed = KeyVault.parse_ref(str(clean.get("key_ref") or ""))
    if not parsed or parsed[1] != clean.get("id"):
        clean["key_ref"] = ""
        clean["key_hint"] = ""
    return clean


def import_bundle(store: ConsumerStore, bundle, *, confirm: bool = False) -> dict:
    """Validate/migrate/merge a C.4.2 export bundle; conflicts need explicit confirm.

    Non-conflicting records import on a first pass; if anything conflicts with existing
    local data the response lists the conflicts and nothing is overwritten until the same
    call repeats with ``confirm=True`` (which then also replaces the conflicting records).
    """
    if not isinstance(bundle, dict):
        raise ConsumerError("INVALID_REQUEST", "数据包必须是 JSON 对象。", "选择之前导出的 .json 文件。")
    version = bundle.get("version", 0)
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ConsumerError("INVALID_REQUEST", "数据包缺少有效 version。", "使用应用导出的数据包。")
    if version > CURRENT_VERSION:
        raise ConsumerError(
            "INVALID_REQUEST",
            "数据包来自更新版本的 harness2-morphd。",
            "先升级应用，再导入该数据包。",
        )

    settings_in = bundle.get("settings")
    if settings_in is not None:
        if not isinstance(settings_in, dict):
            raise ConsumerError("INVALID_REQUEST", "settings 必须是对象。", "重新导出后再导入。")
        settings_in = _migrate_imported(settings_in)
    providers_in = bundle.get("providers")
    if providers_in is not None:
        if not isinstance(providers_in, dict) or not isinstance(providers_in.get("providers"), list):
            raise ConsumerError("INVALID_REQUEST", "providers 必须是 {providers:[...]}。", "重新导出后再导入。")
    clean_providers: list[dict] = []
    for item in (providers_in or {}).get("providers", []) or []:
        if not isinstance(item, dict):
            raise ConsumerError("INVALID_REQUEST", "服务商条目必须是对象。", "重新导出后再导入。")
        _reject_plaintext_key_fields(item, where=f"provider {item.get('id', '?')}")
        clean_providers.append(_normalize_imported_provider(_migrate_imported(item)))

    records: dict[str, list[dict]] = {}
    for collection in _IMPORT_RECORD_COLLECTIONS:
        raw = bundle.get(collection)
        if raw is None:
            raw = []
        if not isinstance(raw, list):
            raise ConsumerError("INVALID_REQUEST", f"{collection} 必须是数组。", "重新导出后再导入。")
        cleaned: list[dict] = []
        for item in raw:
            if not isinstance(item, dict):
                raise ConsumerError("INVALID_REQUEST", f"{collection} 条目必须是对象。", "重新导出后再导入。")
            item = _migrate_imported(item)
            record_id = str(item.get("id") or "")
            try:
                store.record_path(collection, record_id)
            except Exception as exc:
                raise ConsumerError(
                    "INVALID_REQUEST", f"{collection} 中存在非法记录 ID。", "重新导出后再导入。"
                ) from exc
            if collection == "projects":
                item = validate_project(item)
            cleaned.append(item)
        records[collection] = cleaned

    current_settings = SettingsManager(store).load()
    conflicts: list[dict] = []
    validated_settings = None
    if settings_in is not None:
        try:
            validated_settings = validate_settings(settings_in)
        except ConsumerError as exc:
            raise ConsumerError(
                "INVALID_REQUEST", "数据包中的设置未通过校验。", "修正设置后重新导出。",
                details={"code": exc.code},
            ) from exc
        if engine_store.payload_hash(validated_settings) != engine_store.payload_hash(current_settings):
            conflicts.append({"path": "settings", "collection": "settings", "id": "config"})
    existing_providers = {
        str(p.get("id")): p for p in store.read_json(store.providers_path, default={"providers": []}).get("providers", [])
    }
    for provider in clean_providers:
        existing = existing_providers.get(str(provider.get("id")))
        if isinstance(existing, dict) and engine_store.payload_hash(existing) != engine_store.payload_hash(provider):
            conflicts.append({"path": f"providers/{provider.get('id')}", "collection": "providers", "id": provider.get("id")})
    for collection, items in records.items():
        for item in items:
            existing = store.read_record(collection, str(item.get("id")))
            if isinstance(existing, dict) and engine_store.payload_hash(existing) != engine_store.payload_hash(item):
                conflicts.append({"path": f"{collection}/{item.get('id')}", "collection": collection, "id": item.get("id")})

    if conflicts and not confirm:
        # Nothing is written while unresolved conflicts exist (C.4.2 conflict confirmation).
        return {"ok": False, "conflicts": conflicts, "imported": {}}

    imported: dict[str, int] = {}
    if validated_settings is not None:
        with store.lock("settings"):
            store.write_json(store.config_path, validated_settings)
        imported["settings"] = 1
    if clean_providers:
        merged_by_id = dict(existing_providers)
        for provider in clean_providers:
            merged_by_id[str(provider.get("id"))] = provider
        store.write_json(store.providers_path, {"version": 1, "providers": list(merged_by_id.values())})
        imported["providers"] = len(clean_providers)
    for collection, items in records.items():
        for item in items:
            store.write_record(collection, str(item.get("id")), item)
        imported[collection] = len(items)
    store.append_log(
        "privacy_import",
        bundle_version=version,
        imported=imported,
        conflicts=len(conflicts),
        confirmed=bool(conflicts and confirm),
    )
    return {"ok": True, "conflicts": conflicts, "imported": imported}


def _purge_spool(
    store: ConsumerStore, session_ids: set[str], project_id: str | None = None
) -> int:
    """FR-C9 residue: intake spool files carry the UNREDACTED host payload (user_turns
    text, absolute paths) until the deferred ingest succeeds. Deleting a session — or
    letting one expire — must remove its spooled raw copy too, not just the record.
    Returns the number of files removed."""
    spool = store.home / "spool"
    dropped = 0
    if not spool.is_dir():
        return 0
    for path in sorted(spool.glob("*.json")) + sorted(spool.glob("*.failed")):
        try:
            payload = engine_store.read_json(path)
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        sid = str(inner.get("session_id") or inner.get("sessionId") or payload.get("session_id") or "")
        if inner.get("host") and not sid.strip():
            sid = intake_id(str(inner["host"]), inner)
        root = inner.get("project_root") or inner.get("workspace")
        project_match = (project_id and root and ProjectManager(store).for_root(
            Path(str(root)), create=False
        )["id"] == project_id)
        if (sid and sid in session_ids) or project_match:
            try:
                path.unlink()
                dropped += 1
            except OSError:
                pass
    return dropped


def _purge_derived(
    store: ConsumerStore,
    *,
    session_ids: set[str] | None = None,
    job_ids: set[str] | None = None,
    project_ids: set[str] | None = None,
    all_refs: bool = False,
) -> tuple[int, int]:
    """Remove proposal-cache entries and budget-journal references of deleted records.

    FR-C9 "删除后无残留": the BYOK proposal cache stores the (redacted) mission text and
    seed tree tagged with session/job/project ids, so it must go with its source session.
    Budget journal rows carry no content — only ids, model labels and amounts — so their
    id references are stripped while the spend totals stay auditable and monthly
    enforcement remains correct.
    """
    session_ids = {str(i) for i in session_ids or set() if str(i)}
    job_ids = {str(i) for i in job_ids or set() if str(i)}
    project_ids = {str(i) for i in project_ids or set() if str(i)}
    purged = 0
    cache_root = store.home / "runtime" / "cache" / "proposals"
    if cache_root.is_dir():
        for entry in sorted(cache_root.iterdir()):
            if not entry.is_dir():
                continue
            meta = engine_store.read_json(entry / "meta.json")
            if not isinstance(meta, dict):
                # Interrupted proposals have no meta.json yet; the round journal now
                # carries the same identity context so they are still attributable.
                journal = engine_store.read_json(entry / "rounds" / "journal.json")
                meta = journal.get("cache_context") if isinstance(journal, dict) else None
            if not isinstance(meta, dict):
                if all_refs:
                    shutil.rmtree(entry, ignore_errors=True)
                    purged += 1
                continue
            if (
                all_refs
                or str(meta.get("session_id") or "") in session_ids
                or str(meta.get("job_id") or "") in job_ids
                or str(meta.get("project_id") or "") in project_ids
            ):
                shutil.rmtree(entry, ignore_errors=True)
                purged += 1
    scrubbed = 0
    journal = store.budget_journal
    if journal.is_file() and (all_refs or session_ids or job_ids or project_ids):
        # Read-modify-write under the same process/file lock every append uses. Reading
        # outside the lock let a concurrent reserve/charge append land between the read
        # and the rewrite, silently erasing that spend from the hard-limit ledger.
        with store.lock("budget"):
            events = engine_store.read_jsonl(journal)
            changed = False
            for event in events:
                if all_refs or (
                    str(event.get("session_id") or "") in session_ids
                    or str(event.get("job_id") or "") in job_ids
                    or str(event.get("project_id") or "") in project_ids
                ):
                    for key in ("session_id", "job_id", "project_id"):
                        if key in event:
                            event.pop(key, None)
                    changed = True
                    scrubbed += 1
            if changed:
                text = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events)
                engine_store.atomic_write_text(journal, text)
                # The in-memory parse cache is keyed on size/mtime, but a same-size rewrite
                # within one filesystem tick could otherwise keep the pre-scrub rows.
                invalidate_events_cache(journal)
    return purged, scrubbed


def delete_scope(
    store: ConsumerStore,
    scope: str,
    *,
    session_id: str | None = None,
    project_id: str | None = None,
) -> dict:
    with store.lock("session-intake"):
        return _delete_scope_locked(store, scope, session_id=session_id, project_id=project_id)


def _delete_scope_locked(
    store: ConsumerStore,
    scope: str,
    *,
    session_id: str | None = None,
    project_id: str | None = None,
) -> dict:
    if scope not in ("session", "project", "all"):
        raise ConsumerError("INVALID_REQUEST", "未知的删除范围", "选择会话、项目或全部数据。")
    target = session_id if scope == "session" else project_id
    if scope != "all" and (
        not isinstance(target, str) or not target.strip() or target != target.strip()
    ):
        raise ConsumerError("INVALID_REQUEST", "缺少有效的删除目标。", "请指定会话或项目 ID。")
    removed = {"sessions": 0, "jobs": 0, "candidates": 0, "snapshots": 0, "files": 0}
    sessions = store.list_records("sessions")
    jobs = store.list_records("jobs")
    candidates = store.list_records("candidates")

    def match(record: dict, *, session_record: bool = False) -> bool:
        if scope == "all":
            return True
        if scope == "session":
            return record.get("id" if session_record else "session_id") == session_id
        return record.get("project_id") == project_id

    session_ids: set[str] = set()
    candidate_ids: set[str] = set()
    job_ids: set[str] = set()
    project_ids: set[str] = set()
    if scope == "session":
        session_ids.add(session_id)
    if scope == "project" and project_id:
        project_ids.add(str(project_id))
    for record in sessions:
        if match(record, session_record=True):
            session_ids.add(str(record.get("id")))
            store.delete_record("sessions", str(record.get("id")))
            shutil.rmtree(store.home / "sessions" / str(record.get("id")), ignore_errors=True)
            removed["sessions"] += 1
    removed["files"] += _purge_spool(store, session_ids, project_id if scope == "project" else None)
    for record in candidates:
        if match(record) or record.get("session_id") in session_ids:
            candidate_ids.add(str(record.get("id")))
    for record in jobs:
        if match(record) or record.get("session_id") in session_ids:
            jid = str(record.get("id"))
            job_ids.add(jid)
            store.delete_record("jobs", jid)
            shutil.rmtree(store.home / "jobs" / jid, ignore_errors=True)
            removed["jobs"] += 1
    for record in candidates:
        if match(record) or record.get("job_id") in {
            j.get("id") for j in jobs if match(j) or j.get("session_id") in session_ids
        }:
            cid = str(record.get("id"))
            candidate_ids.add(cid)
            store.delete_record("candidates", cid)
            try:
                (store.home / "diffs" / f"{cid}.diff").unlink()
            except FileNotFoundError:
                pass
            shutil.rmtree(store.home / "candidates" / cid, ignore_errors=True)
            removed["candidates"] += 1
    for manifest in store.list_records("snapshots"):
        if (
            match(manifest)
            or manifest.get("candidate_id") in candidate_ids
        ):
            sid = str(manifest.get("id"))
            store.delete_record("snapshots", sid)
            shutil.rmtree(store.home / "snapshots" / sid, ignore_errors=True)
            removed["snapshots"] += 1
    if scope == "project" and project_id:
        ProjectManager(store).delete(project_id)
    if scope == "all":
        for project in store.list_records("projects"):
            store.delete_record("projects", str(project.get("id")))
        for sub in ("spool", "exports", "library", "backups", "runtime/cache", "proposals"):
            shutil.rmtree(store.home / sub, ignore_errors=True)
            if sub in ("spool", "exports"):
                (store.home / sub).mkdir(parents=True, exist_ok=True)
        for name in ("manual-projects.json", "state.json"):
            try:
                (store.home / name).unlink()
            except FileNotFoundError:
                pass
        for path in (store.home / "logs").glob("events*.jsonl"):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        state = store.runtime_state_path
        try:
            state.unlink()
        except FileNotFoundError:
            pass
        removed["cache"], removed["journal"] = _purge_derived(store, all_refs=True)
    else:
        removed["cache"], removed["journal"] = _purge_derived(
            store, session_ids=session_ids, job_ids=job_ids, project_ids=project_ids
        )
    store.invalidate_metadata_caches()
    store.append_log("privacy_delete", scope=scope, removed=removed)
    return removed


def retention_sweep(store: ConsumerStore, *, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    settings = SettingsManager(store).load()
    _default_raw = settings.get("privacy", {}).get("retention_days", 30)
    default_days = int(30 if _default_raw is None else _default_raw)
    projects = {p["id"]: p for p in ProjectManager(store).list() if p.get("id")}
    removed = {"sessions": 0, "jobs": 0, "candidates": 0}
    session_project = {}
    deleted_session_ids: set[str] = set()
    for session in store.list_records("sessions"):
        pid = session.get("project_id")
        session_project[session.get("id")] = pid
        # 0 is a real value ("Forever"), not a missing one: never `or`-collapse it to
        # the default, or choosing 永久 would still delete the user's data at 30 days.
        project_days = (projects.get(pid, {}) or {}).get("retention_days")
        try:
            days = default_days if project_days is None else int(project_days)
        except (TypeError, ValueError):
            days = default_days
        if days <= 0:
            continue
        try:
            ended = datetime.fromisoformat(str(session.get("ended_at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if ended + timedelta(days=days) >= now:
            continue
        deleted_session_ids.add(str(session.get("id")))
        store.delete_record("sessions", str(session.get("id")))
        shutil.rmtree(store.home / "sessions" / str(session.get("id")), ignore_errors=True)
        removed["sessions"] += 1
    deleted_job_ids: set[str] = set()
    for job in store.list_records("jobs"):
        sid = job.get("session_id")
        if sid in session_project and not (store.home / "sessions" / f"{sid}.json").exists():
            deleted_job_ids.add(str(job.get("id")))
            store.delete_record("jobs", str(job.get("id")))
            shutil.rmtree(store.home / "jobs" / str(job.get("id")), ignore_errors=True)
            removed["jobs"] += 1
    for candidate in store.list_records("candidates"):
        if candidate.get("session_id") in session_project and not (
            store.home / "sessions" / f"{candidate.get('session_id')}.json"
        ).exists():
            cid = str(candidate.get("id"))
            store.delete_record("candidates", cid)
            try:
                (store.home / "diffs" / f"{cid}.diff").unlink()
            except FileNotFoundError:
                pass
            shutil.rmtree(store.home / "candidates" / cid, ignore_errors=True)
            removed["candidates"] += 1
        elif candidate.get("job_id") in deleted_job_ids:
            cid = str(candidate.get("id"))
            store.delete_record("candidates", cid)
            try:
                (store.home / "diffs" / f"{cid}.diff").unlink()
            except FileNotFoundError:
                pass
            shutil.rmtree(store.home / "candidates" / cid, ignore_errors=True)
            removed["candidates"] += 1
    # FR-C9: expiring a session also expires its derived proposal cache, id-tagged
    # journal rows, and any still-spooling raw intake payload (no residue behind).
    removed["spool"] = _purge_spool(store, deleted_session_ids)
    removed["cache"], removed["journal"] = _purge_derived(
        store, session_ids=deleted_session_ids, job_ids=deleted_job_ids
    )
    store.invalidate_metadata_caches()
    return removed


def diagnostics(store: ConsumerStore, *, app_version: str, host_checks: list[dict] | None = None) -> dict:
    from .providers import ProvidersManager

    settings = SettingsManager(store).load()
    providers = ProvidersManager(store).public_providers()
    host_versions: dict[str, str] = {}
    try:
        for record in HostManager(store).install_records():
            kind = str(record.get("host") or "")
            if kind:
                host_versions[kind] = str(record.get("version") or "")
    except Exception:
        host_versions = {}
    permission_state = store.permissions_status()
    local_checks = [
        {
            "id": "permissions",
            "name": "存储权限",
            "ok": bool(permission_state.get("ok")),
            "detail": str(permission_state.get("detail") or ""),
        },
        {"id": "telemetry", "name": "遥测", "ok": not settings.get("privacy", {}).get("telemetry"), "detail": "默认关闭"},
    ]
    # C.4.3: {versions, checks[], logs_tail}. The absolute data-directory path (which
    # embeds the Windows username) is deliberately not part of the copy-pasteable
    # diagnostics bundle; FR-C11 host versions ship in versions.hosts.
    return {
        "version": 1,
        "app_version": app_version,
        "versions": {
            "app": app_version,
            "api": API_VERSION,
            "config": CURRENT_VERSION,
            "hosts": "; ".join(f"{kind} {version}".strip() for kind, version in sorted(host_versions.items())),
            "hosts_detail": host_versions,
        },
        "permissions_ok": bool(permission_state.get("ok")),
        "disk": store.disk_usage(),
        "hosts": host_checks or [],
        "checks": local_checks + list(host_checks or []),
        "providers": [
            {
                "id": p.get("id"),
                "label": p.get("label"),
                "protocol": p.get("protocol"),
                "model": p.get("model"),
                # FR-C11: public_providers() strips key_ref unless include_ref=True and
                # publishes has_key instead; reading key_ref here always reported False.
                # (Never pass include_ref — diagnostics must not carry key refs.)
                "key_configured": bool(p.get("has_key")),
                "price_confirmed": bool((p.get("price") or {}).get("confirmed")),
                "local": bool(p.get("local")),
            }
            for p in providers
        ],
        "budget": settings.get("budget", {}),
        "logs_tail": store.log_tail(50),
    }
