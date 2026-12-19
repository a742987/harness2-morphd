"""Candidate lifecycle: apply, revert, trial and automatic rollback."""

from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import store as engine_store
from .attention import AttentionManager
from .budget import ConsumerBudget
from .errors import ConsumerError
from .hosts import HostManager, _decode_harness_text
from .policy import check_candidate
from .settings import ProjectManager, SettingsManager, effective_settings
from .snapshots import SnapshotManager, tree_digest
from .store import ConsumerStore


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _median(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


class CandidateManager:
    def __init__(self, store: ConsumerStore):
        self.store = store
        self.hosts = HostManager(store)
        self.snapshots = SnapshotManager(store)
        self.settings_manager = SettingsManager(store)
        self.attention = AttentionManager(store)
        self.budget = ConsumerBudget(store)

    def get(self, candidate_id: str) -> dict:
        record = self.store.read_record("candidates", candidate_id)
        if not isinstance(record, dict):
            raise ConsumerError("CANDIDATE_NOT_FOUND", "这条建议不存在。", "刷新历史页。")
        return record

    def list(self, *, state: str | None = None, project_id: str | None = None) -> list[dict]:
        records = self.store.list_records("candidates")
        records.sort(
            key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")), reverse=True
        )
        return [
            item
            for item in records
            if (state is None or item.get("state") == state)
            and (project_id is None or item.get("project_id") == project_id)
        ]

    def current_tree(self, candidate: dict) -> dict[str, str]:
        return self.hosts.read_harness_tree(
            candidate["host"], project_root=candidate.get("project")
        )

    def is_stale(self, candidate: dict) -> bool:
        current = self.current_tree(candidate)
        return tree_digest(current) != candidate.get("base_hash")

    def apply(self, candidate_id: str, *, confirm: bool = False, automatic: bool = False) -> dict:
        if not confirm:
            raise ConsumerError("INVALID_REQUEST", "应用前需要确认。", "在建议卡片上点击“应用”。")
        with self.store.lock("harness-apply"):
            return self._apply_locked(candidate_id, automatic)

    def _apply_locked(self, candidate_id: str, automatic: bool) -> dict:
        candidate = self.get(candidate_id)
        if candidate.get("state") not in ("needs_apply",):
            raise ConsumerError(
                "INVALID_STATE",
                f"这条建议当前状态是 {candidate.get('state')}，不能应用。",
                "刷新页面后重试。",
            )
        settings = self.settings_manager.load()
        project = self.store.read_record("projects", str(candidate.get("project_id"))) or {}
        effective = effective_settings(settings, project)
        if automatic:
            if not effective.get("auto_apply") or effective.get("trust_level") not in ("assistant", "autopilot"):
                raise ConsumerError("FORBIDDEN", "自动应用未开启。", "在设置中显式开启。")
            if not effective.get("auto_rollback"):
                raise ConsumerError("FORBIDDEN", "自动应用要求自动回滚保持开启。", "先开启自动回滚。")
        current = self.current_tree(candidate)
        digest = tree_digest(current)
        base_tree = self._load_tree(candidate)
        if digest != candidate.get("base_hash"):
            # C.4.4: distinguish a manual edit of a file this candidate would overwrite
            # (APPLY_CONFLICT, keep the candidate so nothing is lost) from unrelated harness
            # drift that merely invalidates the candidate (CANDIDATE_STALE).
            conflict = []
            if isinstance(candidate.get("base_tree"), dict):
                for rel in candidate.get("files_changed", []) or []:
                    if (current.get(rel) or "") != (base_tree.get(rel) or ""):
                        conflict.append(rel)
            if conflict:
                raise ConsumerError(
                    "APPLY_CONFLICT",
                    "你要应用的文件已被手动修改，直接应用会覆盖这些改动。",
                    "先处理冲突文件，或重新分析生成新的建议。",
                    details={"conflicts": conflict},
                )
            self._set_state(candidate, "reverted", error="stale")
            raise ConsumerError(
                "CANDIDATE_STALE",
                "harness 已经变化，这条建议基于旧版本，不能直接应用。",
                "重新分析，或查看历史对比。",
            )
        check = check_candidate(
            runtime=candidate["host"],
            base_tree=base_tree,
            candidate_tree=candidate.get("candidate_tree") or {},
            appetite_name=effective.get("change_appetite", "conservative"),
        )
        if not check.ok:
            raise ConsumerError(
                "CANDIDATE_UNSAFE",
                "这条建议在重新校验时被拒绝。",
                "查看安全原因，或重新分析。",
                details={"violations": check.violations, "findings": check.findings},
            )
        changed = {
            rel: (candidate.get("candidate_tree") or {})[rel]
            for rel in candidate.get("files_changed", []) or []
            if rel in (candidate.get("candidate_tree") or {})
        }
        # Snapshot + write run inside ONE "harness-apply" critical section. A snapshot
        # taken outside the lock let a losing concurrent applier restore its own
        # pre-apply state after the winner had already written — silently reverting the
        # winner's harness files on the APPLY_CONFLICT rollback path.
        snapshot = self.snapshots.create(
            kind=candidate["host"],
            project_root=candidate["project"],
            reason="apply",
            candidate_id=candidate_id,
        )
        snapshot["entries"] = [e for e in snapshot["entries"] if e["rel"] in changed]
        candidate["added_files"] = sorted(set(changed) - {e["rel"] for e in snapshot["entries"]})
        try:
            # C.4.4: re-verify each target's pre-image INSIDE the write lock against the
            # candidate's base content, closing the check-vs-write TOCTOU window.
            expected_hashes = {
                rel: engine_store.sha256_text(base_tree.get(rel) or "") for rel in changed
            }
            self.hosts.apply_tree(
                candidate["host"],
                changed,
                project_root=candidate.get("project"),
                expected_hashes=expected_hashes,
                lock_name=None,
            )
        except Exception:
            # snapshots.restore only rewrites files captured before apply; candidate-
            # ADDED files must be unlinked here too or a rejected payload stays on disk
            # while the record claims the change was auto-reverted.
            # Never undo a pre-image conflict on a file we did not write.
            owned = []
            for entry in snapshot["entries"]:
                target = Path(entry["path"])
                if target.is_file() and _decode_harness_text(target.read_bytes()) == changed[entry["rel"]]:
                    owned.append(entry)
            self.snapshots.restore({**snapshot, "entries": owned}, take_lock=False)
            self._remove_added_files(candidate, snapshot, changed)
            raise
        current_after = self.current_tree(candidate)
        # C.4.4 hard condition #1 producer: re-scan the harness as it now exists on disk.
        # If the applied state fails the same policy the stored candidate passed, something
        # diverged during the write (or the target changed concurrently) — revert
        # immediately and record the security failure so trial logic never runs on it.
        post = check_candidate(
            runtime=candidate["host"],
            base_tree=base_tree,
            candidate_tree=current_after,
            appetite_name=effective.get("change_appetite", "conservative"),
        )
        if not post.ok:
            self.snapshots.restore(snapshot, take_lock=False)
            self._remove_added_files(candidate, snapshot, changed)
            trial = dict(candidate.get("trial") or {})
            observed = list(trial.get("observed") or [])
            observed.append(
                {
                    "session_id": None,
                    "ended_at": _now(),
                    "source": "post_apply_rescan",
                    "signals": {"security_failed": True},
                    "violations": list(post.violations[:5]),
                }
            )
            trial["observed"] = observed
            candidate.update(
                {
                    "state": "reverted",
                    "reverted_at": _now(),
                    "revert_reason": "security_failed",
                    "trial": {**trial, "ended_at": _now()},
                }
            )
            self.store.write_record("candidates", candidate_id, candidate)
            self._sync_job(candidate)
            self.store.append_log(
                "candidate_security_failed",
                candidate_id=candidate_id,
                stage="post_apply_rescan",
                violations=post.violations[:10],
            )
            raise ConsumerError(
                "CANDIDATE_UNSAFE",
                "应用后的 harness 重新扫描未通过，已立即自动还原。",
                "查看安全原因；这条建议已自动回滚。",
                details={"reason": "security_failed", "violations": post.violations[:10]},
            )
        if any(current_after.get(rel) != text for rel, text in changed.items()):
            raise ConsumerError("APPLY_CONFLICT", "写入后的内容与建议不一致。", "请核对文件与快照。")
        applied_hash = tree_digest(current_after)
        baseline = self.baseline(candidate)
        candidate.update(
            {
                "state": "applied",
                "applied_at": _now(),
                "snapshot_id": snapshot["id"],
                "applied_hash": applied_hash,
                "applied_bytes": {
                    rel: engine_store.sha256_file(self.hosts.target_for(
                        candidate["host"], rel, project_root=candidate["project"]
                    )) for rel in changed
                },
                "applied_files": {
                    rel: engine_store.sha256_text(text) for rel, text in changed.items()
                },
                "base_tree": base_tree,
                "safety": check.to_dict(),
                "automatic": bool(automatic),
                "trial": {
                    "n": 0,
                    "baseline": baseline,
                    "observed": [],
                    "started_at": _now(),
                },
            }
        )
        self.store.write_record("candidates", candidate_id, candidate)
        self._sync_job(candidate)
        self.store.append_log(
            "candidate_applied",
            candidate_id=candidate_id,
            host=candidate.get("host"),
            automatic=bool(automatic),
            files=candidate.get("files_changed"),
        )
        return candidate

    def _remove_added_files(self, candidate: dict, snapshot: dict, written: dict[str, str]) -> None:
        """Unlink files an apply created but the snapshot never captured.

        ``snapshots.restore`` only rewrites manifest entries (files that existed BEFORE
        apply), so candidate-added files would otherwise survive every automatic rollback
        path. Mirrors ``revert()``'s content-match guard: only unlink what we actually
        wrote, never a file the user created or edited in the meantime. Caller holds the
        "harness-apply" lock.
        """
        existing_rels = {str(entry.get("rel")) for entry in snapshot.get("entries", [])}
        for rel, text in written.items():
            if rel in existing_rels:
                continue
            target = self.hosts.target_for(
                candidate["host"], rel, project_root=candidate.get("project")
            )
            try:
                if not target.is_file():
                    continue
                current = engine_store.sha256_text(
                    target.read_text(encoding="utf-8", errors="replace")
                )
                if current == engine_store.sha256_text(text):
                    target.unlink()
            except OSError:
                pass

    def revert(self, candidate_id: str, *, confirm: bool = False, reason: str = "manual") -> dict:
        if not confirm:
            raise ConsumerError("INVALID_REQUEST", "撤销前需要确认。", "在历史页点击“撤销”。")
        with self.store.lock("harness-apply"):
            candidate = self.get(candidate_id)
            self._undo_locked([candidate], reason)
            return candidate

    def _validate_undo(self, candidate: dict, reason: str) -> dict:
        if candidate.get("state") not in ("applied", "trial", "kept"):
            raise ConsumerError("INVALID_STATE", "这条建议没有处于可撤销状态。", "刷新页面。")
        settings = self.settings_manager.load()
        undo_days = int(settings.get("undo_days", 7) or 7)
        applied = _parse(candidate.get("applied_at"))
        automatic_rollback = reason.startswith(("trial:", "feedback:", "restore_original"))
        if (
            applied
            and not automatic_rollback
            and datetime.now(timezone.utc) > applied + timedelta(days=undo_days)
        ):
            raise ConsumerError(
                "CANDIDATE_STALE",
                f"已超过 {undo_days} 天撤销窗口。",
                "使用“恢复原始 harness”或手动处理。",
            )
        snapshot_id = candidate.get("snapshot_id")
        if not snapshot_id:
            raise ConsumerError("NOT_FOUND", "没有找到这条建议的快照。", "无法安全撤销。")
        snapshot = self.snapshots.get(snapshot_id)
        if (snapshot.get("host") != candidate["host"]
                or Path(snapshot["project"]) != Path(candidate["project"])
                or snapshot.get("candidate_id") not in (None, candidate["id"])):
            raise ConsumerError("APPLY_CONFLICT", "快照与当前建议不匹配。", "请检查项目和宿主。")
        return snapshot

    def _undo_locked(self, candidates: list[dict], reason: str) -> str:
        """Preflight the entire newest-to-oldest chain before changing any files."""
        pairs = [(c, self._validate_undo(c, reason)) for c in candidates]
        pairs.sort(key=lambda pair: (pair[1]["created_at"], pair[1].get("created_ns", 0)),
                   reverse=True)
        before: dict[Path, bytes] = {}
        planned: dict[Path, bytes | None] = {}

        def conflict(path):
            return ConsumerError("APPLY_CONFLICT", f"{path} 已被修改、删除或无法核验。",
                                 "保留当前文件，请检查差异后手动恢复。")

        for candidate, snapshot in pairs:
            entries = {e["rel"]: e for e in snapshot["entries"]}
            applied = candidate.get("applied_files") or {}
            if not applied:
                raise conflict(candidate["id"])
            for rel, expected in applied.items():
                target = self.hosts.target_for(candidate["host"], rel, project_root=candidate["project"])
                if target not in planned:
                    if not target.is_file():
                        raise conflict(target)
                    before[target] = target.read_bytes()
                data = planned.get(target, before[target])
                if data is None:
                    raise conflict(target)
                digest = (candidate.get("applied_bytes") or {}).get(rel)
                if digest:
                    if engine_store.sha256_bytes(data) != digest:
                        raise conflict(target)
                elif engine_store.sha256_text(_decode_harness_text(data)) != expected:
                    legacy = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                    if engine_store.sha256_text(legacy) != expected:
                        raise conflict(target)
                if rel in entries:
                    entry = entries[rel]
                    backup = Path(entry["backup_path"])
                    if Path(entry["path"]) != target or not backup.is_file():
                        raise conflict(target)
                    original = backup.read_bytes()
                    if engine_store.sha256_bytes(original) != snapshot["hashes"].get(rel):
                        raise conflict(target)
                    planned[target] = original
                elif rel in candidate.get("added_files", []):
                    planned[target] = None
                else:
                    raise conflict(target)
        written = []
        try:
            for target, data in planned.items():
                if not target.is_file() or target.read_bytes() != before[target]:
                    raise conflict(target)
                if data is None:
                    target.unlink()
                else:
                    engine_store.atomic_write_bytes(target, data)
                written.append(target)
                if (target.exists() if data is None else target.read_bytes() != data):
                    raise conflict(target)
        except (OSError, ConsumerError) as exc:
            # Compensate only writes that still match this operation.
            unresolved = []
            for path in reversed(written):
                try:
                    if path.is_symlink() or (path.read_bytes() if path.exists() else None) != planned[path]:
                        unresolved.append(str(path))
                        continue
                    engine_store.atomic_write_bytes(path, before[path])
                    if path.read_bytes() != before[path]:
                        unresolved.append(str(path))
                except OSError:
                    unresolved.append(str(path))
            raise ConsumerError(
                "APPLY_CONFLICT", "恢复中断，未确认全部文件已还原。",
                "检查文件权限、当前内容和快照后重试。",
                details={"unresolved": unresolved},
            ) from exc
        for candidate, snapshot in pairs:
            if candidate.get("_snapshot_only"):
                snapshot.pop("undo", None)
                self.store.write_record("snapshots", snapshot["id"], snapshot)
                continue
            candidate.update(state="reverted", reverted_at=_now(), revert_reason=reason,
                             trial={**(candidate.get("trial") or {}), "ended_at": _now()})
            self.store.write_record("candidates", candidate["id"], candidate)
            self._sync_job(candidate)
            self.store.append_log("candidate_reverted", candidate_id=candidate["id"], reason=reason)
        return pairs[-1][1]["id"]

    def feedback(self, candidate_id: str, reason: str, *, note: str = "", kind: str = "") -> dict:
        reasons = {
            "useful",
            "not_useful",
            "intrusive",
            "expensive",
            "wrong",
            "already_known",
            "ignore",
            "not_this_kind",
            # §5.9 feedback-loop presentation controls: indefinite project mute plus the
            # matching un-mute actions (the UI sends an explicit kind for unmute_kind).
            "mute_project",
            "unmute_project",
            "unmute_kind",
        }
        if reason not in reasons:
            raise ConsumerError("INVALID_REQUEST", "未知的反馈类型。", "选择有用的反馈原因。")
        candidate = self.get(candidate_id)
        feedback = list(candidate.get("feedback") or [])
        entry = {"reason": reason, "note": note[:1000], "at": _now()}
        target_kind = str(kind or "") or str(candidate.get("kind") or "")
        if reason == "unmute_kind" and target_kind:
            entry["kind"] = target_kind
        feedback.append(entry)
        candidate["feedback"] = feedback
        self.store.write_record("candidates", candidate_id, candidate)
        stats = self.attention.record_feedback(
            str(candidate.get("project_id") or ""),
            reason,
            candidate_kind=target_kind,
        )
        if reason in ("not_useful", "wrong") and candidate.get("state") in ("applied", "trial"):
            candidate = self.revert(candidate_id, confirm=True, reason=f"feedback:{reason}")
        return {"ok": True, "candidate": candidate, "attention": stats}

    # --- trial ---------------------------------------------------------------
    def _session_feedback_counts(self) -> dict[str, int]:
        """Per-session negative user feedback (§ C.4.4 trial metric list: user_feedback)."""
        counts: dict[str, int] = {}
        for candidate in self.store.list_records("candidates"):
            sid = str(candidate.get("session_id") or "")
            if not sid:
                continue
            negative = sum(
                1
                for item in candidate.get("feedback") or []
                if isinstance(item, dict) and item.get("reason") in ("not_useful", "wrong")
            )
            if negative:
                counts[sid] = counts.get(sid, 0) + negative
        return counts

    def baseline(self, candidate: dict, *, exclude_session_id: str | None = None) -> dict:
        applied = _parse(candidate.get("applied_at")) or datetime.now(timezone.utc)
        domain = str(candidate.get("domain") or "") or None
        feedback_counts = self._session_feedback_counts()
        sessions = []
        for session in self.store.list_records("sessions"):
            if session.get("host") != candidate.get("host"):
                continue
            if session.get("project_id") != candidate.get("project_id"):
                continue
            # C.4.4: the baseline is scoped to the session domain as configured when the
            # candidate was created; changing a project's domain must not silently mix old
            # domains into the new baseline. Sessions without a stored domain (pre-v0.6
            # records) remain eligible so history is not discarded.
            session_domain = str(session.get("domain") or "")
            if domain and session_domain and session_domain != domain:
                continue
            if exclude_session_id and session.get("id") == exclude_session_id:
                continue
            # C.4.4: the baseline uses recent non-incognito, non-paused sessions only.
            if session.get("status") in ("paused", "vacation", "incognito"):
                continue
            ended = _parse(session.get("ended_at"))
            if ended is None or ended > applied:
                continue
            sessions.append(session)
        sessions = sorted(sessions, key=lambda s: s.get("ended_at", ""))[-5:]
        signals = [s.get("signals") or {} for s in sessions]
        return {
            "n": len(sessions),
            "domain": domain or "",
            "achieved_rate": (
                sum(1 for s in signals if s.get("achieved") is True) / len(signals) if signals else None
            ),
            # delivered is part of the C.4.4 metric list; None-valued signals stay unknown
            # and are excluded from the median-like rate rather than counted as failures.
            "delivered_rate": (
                sum(1 for s in signals if s.get("delivered") is True)
                / len([s for s in signals if s.get("delivered") is not None])
                if any(s.get("delivered") is not None for s in signals)
                else None
            ),
            "corrections": _median([float(s.get("corrections", 0) or 0) for s in signals]),
            "tool_loops": _median([float(s.get("tool_loops", 0) or 0) for s in signals]),
            "turns": _median(
                [
                    float(s.get("turns"))
                    if s.get("turns") is not None
                    else float(len(session.get("user_turns") or []))
                    for s, session in zip(signals, sessions)
                ]
            ),
            "user_feedback": _median(
                [float(feedback_counts.get(str(s.get("id")), 0)) for s in sessions]
            ),
            "session_ids": [s.get("id") for s in sessions],
        }

    def observe_session(self, session: dict) -> list[dict]:
        """Update every open trial for matching host/project after a session ends."""
        results = []
        # Compute once per session, not once per open candidate (the old call sat inside
        # the loop and re-read every candidate file each time -> O(N²) at session end).
        feedback_counts = self._session_feedback_counts()
        for candidate in self.list(state="applied") + self.list(state="trial"):
            if candidate.get("host") != session.get("host"):
                continue
            if candidate.get("project_id") != session.get("project_id"):
                continue
            trial = candidate.get("trial") or {}
            observed = list(trial.get("observed") or [])
            if any(item.get("session_id") == session.get("id") for item in observed):
                continue
            observed.append(
                {
                    "session_id": session.get("id"),
                    "ended_at": session.get("ended_at"),
                    "signals": session.get("signals") or {},
                    # C.4.4 trial metric list: per-session user_feedback (negative feedback
                    # recorded against candidates produced by that session).
                    "user_feedback": int(
                        feedback_counts.get(str(session.get("id")), 0)
                    ),
                }
            )
            trial["observed"] = observed
            trial["n"] = len(observed)
            candidate["trial"] = trial
            candidate["state"] = "trial"
            self.store.write_record("candidates", str(candidate["id"]), candidate)
            self._sync_job(candidate)
            decision = self._trial_decision(candidate)
            auto_rollback = bool(self.settings_manager.load().get("auto_rollback", True))
            if decision.get("revert") and not auto_rollback and not decision.get("hard"):
                decision["auto_rollback_disabled"] = True
                decision["revert"] = False
            if decision.get("revert"):
                candidate = self.revert(
                    str(candidate["id"]), confirm=True, reason=f"trial:{decision['reason']}"
                )
                decision["candidate"] = candidate
            elif decision.get("keep"):
                candidate["state"] = "kept"
                candidate["kept_at"] = _now()
                self.store.write_record("candidates", str(candidate["id"]), candidate)
                self._sync_job(candidate)
                decision["candidate"] = candidate
            results.append(decision)
        return results

    def _trial_decision(self, candidate: dict) -> dict:
        trial = candidate.get("trial") or {}
        observed = trial.get("observed") or []
        baseline = trial.get("baseline") or {}
        settings = self.settings_manager.load()
        trial_sessions = int(settings.get("trial_sessions", 3) or 3)
        if not observed:
            return {"candidate_id": candidate.get("id"), "revert": False, "keep": False}
        last_two = observed[-2:]
        corrections = [int((o.get("signals") or {}).get("corrections", 0) or 0) for o in last_two]
        loops = [int((o.get("signals") or {}).get("tool_loops", 0) or 0) for o in last_two]
        base_corr = baseline.get("corrections")
        base_loops = baseline.get("tool_loops")
        for item in observed:
            signals = item.get("signals") or {}
            if signals.get("security_failed") is True:
                return {
                    "candidate_id": candidate.get("id"),
                    "revert": True,
                    "hard": True,
                    "reason": "security_failed",
                }
            if signals.get("delivered") is False:
                return {
                    "candidate_id": candidate.get("id"),
                    "revert": True,
                    "hard": True,
                    "reason": "delivered_false",
                }
            if signals.get("user_reverted") is True:
                return {
                    "candidate_id": candidate.get("id"),
                    "revert": True,
                    "hard": True,
                    "reason": "user_reverted",
                }
        # C.4.4 hard condition #6: a host crash is only attributed to the candidate when it
        # repeats under the same candidate — two consecutive trial sessions carrying the
        # crash signal (produced from abnormal host exits by the lifecycle layer).
        last_two_signals = [(o.get("signals") or {}) for o in observed[-2:]]
        if len(last_two_signals) == 2 and all(
            s.get("crash") is True for s in last_two_signals
        ):
            return {
                "candidate_id": candidate.get("id"),
                "revert": True,
                "hard": True,
                "reason": "host_crash",
            }
        if (
            base_corr is not None
            and len(last_two) == 2
            and all(value >= base_corr + 1 for value in corrections)
        ):
            return {
                "candidate_id": candidate.get("id"),
                "revert": True,
                "hard": True,
                "reason": "corrections_regressed",
            }
        if (
            base_loops is not None
            and len(last_two) == 2
            and all(value > base_loops for value in loops)
        ):
            return {
                "candidate_id": candidate.get("id"),
                "revert": True,
                "hard": True,
                "reason": "tool_loops_regressed",
            }
        applied_at = _parse(candidate.get("applied_at"))
        undo_days = int(settings.get("undo_days", 7) or 7)
        if (
            applied_at is not None
            and len(observed) < trial_sessions
            and datetime.now(timezone.utc) > applied_at + timedelta(days=undo_days)
        ):
            return {
                "candidate_id": candidate.get("id"),
                "revert": True,
                "hard": True,
                "reason": "trial_window_expired",
            }
        if int(baseline.get("n", 0) or 0) == 0:
            # No baseline: only hard rollback signals apply. A neutral trial is not evidence
            # of regression, so keep the candidate instead of guessing.
            if len(observed) >= trial_sessions:
                return {"candidate_id": candidate.get("id"), "revert": False, "keep": True, "reason": "no_baseline"}
            return {"candidate_id": candidate.get("id"), "revert": False, "keep": False}
        if len(observed) >= trial_sessions:
            improvements = 0
            regressions = 0
            base_ach = baseline.get("achieved_rate")
            achieved = [
                1.0 if (o.get("signals") or {}).get("achieved") is True else 0.0
                for o in observed
                if (o.get("signals") or {}).get("achieved") is not None
            ]
            if base_ach is not None and achieved:
                current = sum(achieved) / len(achieved)
                improvements += int(current > base_ach)
                regressions += int(current < base_ach)
            if base_corr is not None:
                current_corr = _median([float((o.get("signals") or {}).get("corrections", 0) or 0) for o in observed])
                if current_corr is not None:
                    improvements += int(current_corr < base_corr)
                    regressions += int(current_corr > base_corr)
            if base_loops is not None:
                current_loops = _median([float((o.get("signals") or {}).get("tool_loops", 0) or 0) for o in observed])
                if current_loops is not None:
                    improvements += int(current_loops < base_loops)
                    regressions += int(current_loops > base_loops)
            # The PRD requires at least one improving signal and no regression to keep a
            # candidate; a neutral trial is not evidence of improvement.
            if regressions == 0 and improvements >= 1:
                return {"candidate_id": candidate.get("id"), "revert": False, "keep": True, "reason": "improved"}
            return {"candidate_id": candidate.get("id"), "revert": True, "reason": "no_improvement"}
        return {"candidate_id": candidate.get("id"), "revert": False, "keep": False}

    def restore_original(self, *, host: str, project_root: str, confirm: bool = False) -> dict:
        if not confirm:
            raise ConsumerError("INVALID_REQUEST", "恢复原始 harness 前需要确认。", "在设置中点击确认。")
        project = ProjectManager(self.store).for_root(Path(project_root))
        with self.store.lock("harness-apply"):
            active = [
                c for c in self.list(project_id=project["id"])
                if c.get("host") == host and c.get("state") in ("kept", "trial", "applied")
                and Path(c["project"]) == Path(project_root).resolve()
            ]
            for snapshot in self.store.list_records("snapshots"):
                if (snapshot.get("undo") and snapshot.get("host") == host
                        and snapshot.get("project_id") == project["id"]
                        and Path(snapshot["project"]) == Path(project_root).resolve()):
                    active.append({
                        **snapshot["undo"], "_snapshot_only": True, "state": "applied",
                        "host": host, "project": snapshot["project"], "id": snapshot["candidate_id"],
                        "snapshot_id": snapshot["id"],
                    })
            if not active:
                raise ConsumerError("NOT_FOUND", "此宿主没有可恢复的改动。", "无需恢复。")
            snapshot_id = self._undo_locked(active, "restore_original")
        self.store.append_log("restore_original", host=host, project_id=project["id"])
        return {"ok": True, "snapshot_id": snapshot_id, "project_id": project["id"]}

    # --- helpers -------------------------------------------------------------
    def _sync_job(self, candidate: dict) -> None:
        job_id = candidate.get("job_id")
        if not job_id:
            return
        job = self.store.read_record("jobs", str(job_id))
        if not isinstance(job, dict):
            return
        state = str(candidate.get("state") or "")
        if state in ("applied", "trial", "kept", "reverted", "needs_apply"):
            job["state"] = state
            job["candidate_id"] = candidate.get("id")
            job["updated_at"] = _now()
            self.store.write_record("jobs", str(job_id), job)

    def _set_state(self, candidate: dict, state: str, *, error: str = "") -> None:
        candidate["state"] = state
        if error:
            candidate["error"] = error
        self.store.write_record("candidates", str(candidate["id"]), candidate)

    def _load_tree(self, candidate: dict) -> dict[str, str]:
        tree = candidate.get("base_tree")
        if isinstance(tree, dict):
            return {str(k): str(v) for k, v in tree.items()}
        return self.current_tree(candidate)
