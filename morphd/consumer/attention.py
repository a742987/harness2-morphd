"""Quiet hours, focus, pause/vacation, weekly caps and feedback-driven down-ranking.

Analysis and presentation are deliberately decoupled (PRD §8.7): sessions always enqueue
unless explicitly incognito/paused, while this module decides whether a suggestion may be
surfaced proactively. Everything suppressed remains in the local inbox.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from typing import Any

from .settings import deep_merge
from .store import ConsumerStore

DEFAULT_STATE: dict[str, Any] = {
    "version": 1,
    "paused_until": None,
    "vacation": False,
    "vacation_skipped": 0,
    "last_vacation_skipped": 0,
    "incognito_next": False,
    "incognito_next_at": None,
    "incognito_sessions": [],
    "incognito_done": [],
    "active_sessions": [],
    "weekly": {},
    "feedback": {},
    "alerts": {},
    "last_digest": None,
    "tray_processed": 0,
}


def parse_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now().astimezone()).astimezone()


def _parse_hhmm(value: str) -> tuple[int, int]:
    hour, minute = value.split(":", 1)
    return int(hour), int(minute)


class AttentionManager:
    def __init__(self, store: ConsumerStore):
        self.store = store

    # --- runtime state --------------------------------------------------------
    def state(self) -> dict:
        raw = self.store.read_json(self.store.runtime_state_path, default={})
        return deep_merge(DEFAULT_STATE, raw if isinstance(raw, dict) else {})

    def _mutate(self, mutator):
        """Read-modify-write the runtime state under one lock.

        Every mutation used to read outside the lock and write inside it. Two hook/API
        threads then lost each other's updates: a session-end removal could resurrect an
        active session (focus mode stuck on) and concurrent weekly claims could exceed
        the cap. The file lock is not reentrant, so mutators must not call ``_save``.
        """
        with self.store.lock("state"):
            state = self.state()
            before = copy.deepcopy(state)
            value = mutator(state)
            # Most hook-path calls are no-ops (no pending incognito, no active session).
            # Writing state.json + fsync on every SessionEnd made the p95 enqueue budget
            # depend on disk latency; only persist an actual change.
            if state != before:
                self.store.write_json(self.store.runtime_state_path, state)
        return state if value is None else value

    def update(self, **changes) -> dict:
        return self._mutate(lambda state: state.update(changes))

    # --- pause / vacation -----------------------------------------------------
    def pause(self, until: str | None, *, now: datetime | None = None) -> dict:
        now = parse_now(now)
        target: datetime | None = None
        if until and until not in ("until_resume", "forever"):
            durations = {"1h": timedelta(hours=1), "1d": timedelta(days=1), "1w": timedelta(weeks=1)}
            if until in durations:
                target = now + durations[until]
            else:
                try:
                    target = datetime.fromisoformat(until.replace("Z", "+00:00"))
                except ValueError:
                    target = now + timedelta(days=1)

        def mutate(state: dict) -> None:
            if target is None:
                state["paused_until"] = None
                state["paused_forever"] = True
            else:
                state["paused_until"] = target.astimezone(timezone.utc).isoformat(timespec="seconds")
                state["paused_forever"] = False

        state = self._mutate(mutate)
        self.store.append_log("learning_paused", until=state.get("paused_until"))
        return state

    def resume(self) -> dict:
        def mutate(state: dict) -> None:
            state["paused_until"] = None
            state["paused_forever"] = False
            was_vacation = bool(state.get("vacation"))
            state["last_vacation_skipped"] = (
                int(state.get("vacation_skipped", 0) or 0) if was_vacation else 0
            )
            state["vacation_skipped"] = 0
            state["vacation"] = False

        state = self._mutate(mutate)
        self.store.append_log("learning_resumed", skipped=state["last_vacation_skipped"])
        return state

    def note_vacation_skip(self) -> int:
        def mutate(state: dict) -> int:
            if not state.get("vacation"):
                return 0
            state["vacation_skipped"] = int(state.get("vacation_skipped", 0) or 0) + 1
            return int(state["vacation_skipped"])

        return int(self._mutate(mutate))

    def set_vacation(self, active: bool) -> dict:
        def mutate(state: dict) -> None:
            state["vacation"] = bool(active)
            if active:
                state["vacation_started"] = parse_now().isoformat(timespec="seconds")
                state["paused_until"] = None
                state["paused_forever"] = False

        state = self._mutate(mutate)
        self.store.append_log("vacation", active=bool(active))
        return state

    def is_paused(self, *, now: datetime | None = None) -> bool:
        state = self.state()
        if state.get("vacation"):
            return True
        if state.get("paused_forever"):
            return True
        raw = state.get("paused_until")
        if not raw:
            return False
        try:
            until = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            return False
        return parse_now(now) < until.astimezone(parse_now(now).tzinfo)

    # --- incognito / focus ----------------------------------------------------
    def set_incognito(self, active: bool, session_id: str | None = None) -> dict:
        def mutate(state: dict) -> None:
            sessions = list(state.get("incognito_sessions", []))
            if active:
                if session_id:
                    if session_id not in sessions:
                        sessions.append(session_id)
                else:
                    state["incognito_next"] = True
                    state["incognito_next_at"] = parse_now().isoformat(timespec="seconds")
            else:
                if session_id:
                    sessions = [s for s in sessions if s != session_id]
                else:
                    state["incognito_next"] = False
                    state["incognito_next_at"] = None
                    sessions = []
            state["incognito_sessions"] = sessions

        state = self._mutate(mutate)
        self.store.append_log("incognito", active=bool(active), session_id=session_id)
        return state

    def is_incognito(self, session_id: str | None = None) -> bool:
        state = self.state()
        if session_id and session_id in state.get("incognito_sessions", []):
            return True
        if session_id is None:
            return bool(state.get("incognito_next"))
        return False

    def consume_incognito(self, session_id: str) -> bool:
        def mutate(state: dict) -> bool:
            sessions = list(state.get("incognito_sessions", []))
            matched = False
            if session_id in sessions:
                sessions.remove(session_id)
                state["incognito_sessions"] = sessions
                matched = True
            elif state.get("incognito_next"):
                state["incognito_next"] = False
                matched = True
            if not matched:
                return False
            done = list(state.get("incognito_done", []))
            if session_id not in done:
                done.append(session_id)
            state["incognito_done"] = done[-500:]
            return True

        return bool(self._mutate(mutate))

    def was_incognito(self, session_id: str) -> bool:
        return session_id in set(self.state().get("incognito_done", []))

    def session_started(self, session_id: str, host: str) -> None:
        def mutate(state: dict) -> None:
            active = [
                item
                for item in state.get("active_sessions", [])
                if item.get("session_id") != session_id
            ]
            active.append(
                {
                    "session_id": session_id,
                    "host": host,
                    "started_at": parse_now().isoformat(timespec="seconds"),
                }
            )
            state["active_sessions"] = active
            if state.get("incognito_next"):
                sessions = list(state.get("incognito_sessions", []))
                if session_id not in sessions:
                    sessions.append(session_id)
                state["incognito_sessions"] = sessions
                state["incognito_next"] = False
                state["incognito_next_at"] = None

        self._mutate(mutate)

    def apply_pending_incognito(self, session_id: str, started_at: str) -> bool:
        """Apply a pre-set "next session incognito" only to sessions that started after it.

        This covers hosts whose session-start signal is unavailable; a session that was
        already running when the user toggled incognito is not retroactively captured (its
        already-recorded content is not re-sent) but the next one is.
        """
        def mutate(state: dict) -> bool:
            if not state.get("incognito_next"):
                return False
            try:
                started = datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
                marker = datetime.fromisoformat(str(state.get("incognito_next_at") or ""))
            except ValueError:
                return False
            if started < marker:
                return False
            sessions = list(state.get("incognito_sessions", []))
            if session_id not in sessions:
                sessions.append(session_id)
            state["incognito_sessions"] = sessions
            state["incognito_next"] = False
            state["incognito_next_at"] = None
            return True

        return bool(self._mutate(mutate))

    def session_ended(self, session_id: str) -> None:
        def mutate(state: dict) -> None:
            state["active_sessions"] = [
                item
                for item in state.get("active_sessions", [])
                if item.get("session_id") != session_id
            ]

        self._mutate(mutate)

    def clear_host_sessions(self, host: str) -> None:
        def mutate(state: dict) -> None:
            state["active_sessions"] = [
                item for item in state.get("active_sessions", []) if item.get("host") != host
            ]

        self._mutate(mutate)

    def is_focus_active(self) -> bool:
        return bool(self.state().get("active_sessions"))

    # --- cadence --------------------------------------------------------------
    @staticmethod
    def _in_quiet_hours(quiet: list[str] | None, now: datetime) -> bool:
        if not quiet:
            return False
        try:
            start = now.replace(
                hour=_parse_hhmm(quiet[0])[0], minute=_parse_hhmm(quiet[0])[1], second=0, microsecond=0
            )
            end = now.replace(
                hour=_parse_hhmm(quiet[1])[0], minute=_parse_hhmm(quiet[1])[1], second=0, microsecond=0
            )
        except (ValueError, IndexError):
            return False
        if start == end:
            return False
        if start < end:
            return start <= now < end
        return now >= start or now < end

    @staticmethod
    def week_key(now: datetime) -> str:
        iso = now.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"

    # PRD §4.7 / ADR-0009: the weekly proactive cap is enforced both per project and as a
    # product-wide total, so several projects together can never exceed weekly_cap.
    GLOBAL_WEEK_KEY = "_global"

    def weekly_count(self, project_id: str, *, now: datetime | None = None) -> int:
        state = self.state()
        week = state.get("weekly", {}).get(self.week_key(parse_now(now)), {})
        try:
            return int(week.get(project_id, 0))
        except (TypeError, ValueError):
            return 0

    def weekly_total(self, *, now: datetime | None = None) -> int:
        return self.weekly_count(self.GLOBAL_WEEK_KEY, now=now)

    def _increment_weekly(self, project_id: str, *, now: datetime | None = None) -> int:
        key = self.week_key(parse_now(now))

        def mutate(state: dict) -> int:
            weeks = state.setdefault("weekly", {})
            week = weeks.setdefault(key, {})
            week[project_id] = int(week.get(project_id, 0)) + 1
            if project_id != self.GLOBAL_WEEK_KEY:
                week[self.GLOBAL_WEEK_KEY] = int(week.get(self.GLOBAL_WEEK_KEY, 0)) + 1
            # Keep only the current and adjacent week to keep state bounded.
            for old in sorted(weeks)[:-2]:
                weeks.pop(old, None)
            return int(week[project_id])

        return int(self._mutate(mutate))

    def feedback_stats(self, project_id: str) -> dict:
        return dict(self.state().get("feedback", {}).get(project_id, {}))

    def _trigger(self, stats: dict) -> str:
        """Which down-rank trigger fired (C.4.4: 3 ignores OR 2 'not useful')."""
        counts = stats.get("counts") or {}
        if int(stats.get("consecutive_ignores", 0) or 0) >= 3:
            return "ignores"
        if self._effective_not_useful(stats, counts) >= 2:
            return "not_useful"
        return ""

    @staticmethod
    def _effective_not_useful(stats: dict, counts: dict) -> int:
        # FR-C13: resume acknowledges the current generation of "not useful" counts, so
        # later feedback of any kind cannot silently re-suppress an un-suppressed project.
        raw = int(counts.get("not_useful", 0) or 0)
        acked = int(stats.get("not_useful_acked", 0) or 0)
        return max(0, raw - acked)

    def feedback_overview(self) -> dict:
        """Projects with a pending reason prompt, an active mute, or suppressed kinds."""
        prompts = []
        for project_id, stats in sorted(self.state().get("feedback", {}).items()):
            if not isinstance(stats, dict):
                continue
            suppressed = sorted(stats.get("suppressed_kinds") or [])
            muted = bool(stats.get("muted"))
            if not (stats.get("ask_reason") or muted or suppressed):
                continue
            counts = stats.get("counts") or {}
            prompt = {
                "project_id": project_id,
                "downranked": bool(stats.get("downranked")),
                "counts": {
                    key: value
                    for key, value in counts.items()
                    if isinstance(value, int) and not isinstance(value, bool)
                },
                "quiet_until": stats.get("quiet_until"),
            }
            trigger = self._trigger(stats)
            if trigger:
                prompt["trigger"] = trigger
            if suppressed:
                prompt["suppressed_kinds"] = suppressed
            if muted:
                prompt["project_muted"] = True
            prompts.append(prompt)
        return {"prompts": prompts}

    def respond_feedback(self, project_id: str, reason: str) -> dict:
        """Record the reason chosen in the prompt, then resume normal presentation."""
        if reason != "resume":
            self.record_feedback(project_id, reason)
        return self.reset_downrank(project_id, clear_quiet=reason == "resume")

    # §5.9: presentation-control actions taken from the feedback loop. These are durable
    # user choices, not quality ratings, so they never feed the down-rank counters.
    MUTE_REASONS = ("mute_project", "unmute_project", "unmute_kind")

    def record_feedback(self, project_id: str, reason: str, *, candidate_kind: str = "") -> dict:
        def mutate(state: dict) -> dict:
            projects = state.setdefault("feedback", {})
            stats = dict(projects.get(project_id, {}))
            counts = dict(stats.get("counts", {}))
            if reason in self.MUTE_REASONS:
                if reason == "mute_project":
                    # §5.9 "静音项目": indefinite project mute until an explicit unmute.
                    stats["muted"] = True
                elif reason == "unmute_project":
                    stats["muted"] = False
                elif reason == "unmute_kind":
                    kinds = [
                        k for k in (stats.get("suppressed_kinds") or []) if k != candidate_kind
                    ]
                    stats["suppressed_kinds"] = sorted(kinds)
            else:
                counts[reason] = int(counts.get(reason, 0)) + 1
                if reason in ("ignore", "useful", "applied"):
                    stats["consecutive_ignores"] = (
                        int(stats.get("consecutive_ignores", 0)) + 1
                        if reason == "ignore"
                        else 0
                    )
                if reason == "not_this_kind" and candidate_kind:
                    kinds = set(stats.get("suppressed_kinds", []))
                    kinds.add(candidate_kind)
                    stats["suppressed_kinds"] = sorted(kinds)
                if reason == "intrusive":
                    stats["quiet_until"] = (parse_now() + timedelta(days=7)).isoformat(
                        timespec="seconds"
                    )
            stats["counts"] = counts
            stats["updated_at"] = parse_now().isoformat(timespec="seconds")
            if (
                int(stats.get("consecutive_ignores", 0)) >= 3
                or self._effective_not_useful(stats, counts) >= 2
            ):
                stats["downranked"] = True
                stats["ask_reason"] = True
            projects[project_id] = stats
            state["feedback"] = projects
            return stats

        stats = self._mutate(mutate)
        self.store.append_log("feedback", project_id=project_id, reason=reason)
        return stats

    def reset_downrank(self, project_id: str, *, clear_quiet: bool = False) -> dict:
        def mutate(state: dict) -> dict:
            stats = dict(state.get("feedback", {}).get(project_id, {}))
            stats["downranked"] = False
            stats["ask_reason"] = False
            stats["consecutive_ignores"] = 0
            # FR-C13 durability: acknowledge every "not useful" seen so far. Without this
            # the next feedback of any kind re-fired the lifetime `counts.not_useful >= 2`
            # trigger and silently re-suppressed a project the user just resumed.
            counts = stats.get("counts") or {}
            stats["not_useful_acked"] = max(
                int(stats.get("not_useful_acked", 0) or 0),
                int(counts.get("not_useful", 0) or 0),
            )
            if clear_quiet:
                stats.pop("quiet_until", None)
            state.setdefault("feedback", {})[project_id] = stats
            return stats

        return self._mutate(mutate)

    def presentation(self, *, settings: dict, project_id: str, confidence: str = "normal",
                     kind: str = "instruction", now: datetime | None = None) -> dict:
        """Return {present, reason} without side effects. ``claim`` records a weekly slot."""
        now = parse_now(now)
        if not settings.get("enabled", True):
            return {"present": False, "reason": "disabled"}
        if self.is_paused(now=now):
            return {"present": False, "reason": "paused"}
        if self.is_incognito(None):
            return {"present": False, "reason": "incognito"}
        cadence = settings.get("cadence", {})
        if cadence.get("focus_mode", True) and self.is_focus_active():
            return {"present": False, "reason": "focus"}
        if self._in_quiet_hours(cadence.get("quiet_hours"), now):
            return {"present": False, "reason": "quiet_hours"}
        stats = self.feedback_stats(project_id)
        if stats.get("muted"):
            return {"present": False, "reason": "project_muted"}
        if stats.get("downranked"):
            return {"present": False, "reason": "downranked"}
        quiet_until = stats.get("quiet_until")
        if quiet_until:
            try:
                if now < datetime.fromisoformat(str(quiet_until).replace("Z", "+00:00")).astimezone(now.tzinfo):
                    return {"present": False, "reason": "feedback_quiet"}
            except ValueError:
                pass
        if kind in set(stats.get("suppressed_kinds", [])):
            return {"present": False, "reason": "kind_suppressed"}
        cap = int(cadence.get("weekly_cap", 2) or 0)
        # ADR-0009: both the per-project and the product-wide weekly bucket must have room.
        count = max(self.weekly_count(project_id, now=now), self.weekly_total(now=now))
        if count >= cap:
            return {"present": False, "reason": "weekly_cap"}
        digest = cadence.get("digest", "weekly")
        if digest == "only_inbox":
            return {"present": False, "reason": "inbox_only"}
        if confidence != "high" and digest in ("daily", "weekly"):
            return {"present": False, "reason": "digest"}
        return {"present": True, "reason": "high_confidence" if confidence == "high" else "immediate"}

    def claim_presentation(self, project_id: str, *, now: datetime | None = None) -> int:
        return self._increment_weekly(project_id, now=now)

    def reset_week(self, project_id: str, *, now: datetime | None = None) -> None:
        key = self.week_key(parse_now(now))

        def mutate(state: dict) -> None:
            state.setdefault("weekly", {}).setdefault(key, {})[project_id] = 0

        self._mutate(mutate)
