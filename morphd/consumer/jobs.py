"""In-host analysis queue: idempotent enqueue, checkpoints, cancel and resume."""

from __future__ import annotations

import hashlib
import os
import queue
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import store as engine_store
from .analyzer import Analyzer
from .attention import AttentionManager
from .budget import ConsumerBudget
from .errors import ConsumerError
from .session_import import (
    SessionContext,
    _iso,
    context_from_payload,
    ingest,
    intake_id,
    save_session,
)
from .settings import ProjectManager, SettingsManager, effective_settings
from .store import ConsumerStore

# C.4.4 job running rules: the contract's ``triaging`` observation state is folded into
# ``running`` (triage is a zero-model step executed at the start of ``running``); this is
# disclosed in docs/prd-mapping.md rather than emitting an extra persisted state.
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "canceled", "paused", "noop", "failed"},
    "running": {
        "queued",
        "paused",
        "canceled",
        "noop",
        "needs_apply",
        "applied",
        "trial",
        "kept",
        "reverted",
        "failed",
    },
    "paused": {"queued", "running", "canceled", "noop", "failed"},
    "noop": {"queued"},
    "failed": {"queued"},
    "canceled": {"queued"},
    "needs_apply": {"applied", "trial", "kept", "reverted"},
    "applied": {"trial", "kept", "reverted"},
    "trial": {"kept", "reverted"},
    "kept": {"reverted"},
    "reverted": set(),
}
RETRYABLE_STATES = ("failed", "canceled", "noop")
# C.4.4: auto-apply queue entries expire after 7 days outside the chosen window.
DEFERRED_AUTO_APPLY_TTL_DAYS = 7
# FR-C1 (C1): the elected primary worker rescans shared disk state so jobs enqueued by
# non-primary host processes (their own loopback servers) run without a restart.
RESCAN_INTERVAL_S = 2.0
# FR-C3: honest per-job resource caps. Defaults are generous so normal analyses are
# unaffected; tests inject tiny values through the documented environment overrides.
JOB_MEMORY_MB_DEFAULT = 1024.0
JOB_CPU_S_DEFAULT = 600.0
RESOURCE_LIMIT_CODE = "RESOURCE_LIMIT_EXCEEDED"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _job_id(session: dict) -> str:
    key = f"{session.get('host')}\0{session.get('id')}\0{session.get('ended_at')}"
    return "j_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]


def _parse_iso(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def _limit_number(env_name: str, default: float) -> float:
    raw = str(os.environ.get(env_name, "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _working_set_bytes() -> int | None:
    """Current process memory watermark (FR-C3).

    Mechanism: ``psapi.GetProcessMemoryInfo`` -> ``PROCESS_MEMORY_COUNTERS.WorkingSetSize``.
    Best-effort by design: when the API is unavailable the memory cap degrades to "not
    checked" rather than failing every job. The watermark is process-wide (the analysis
    runs as a thread inside the host-bound engine process), so this is an honest
    whole-process ceiling, not a hard sandbox.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        # Exact HANDLE typing matters: the default int restype truncates the current
        # process pseudo-handle on 64-bit Windows and the call fails with ERROR_INVALID_PARAMETER.
        kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
        psapi = ctypes.WinDLL("psapi")  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(ProcessMemoryCounters),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if not psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            return None
        return int(counters.WorkingSetSize) if counters.WorkingSetSize else None
    except Exception:
        return None


def _lower_thread_priority() -> None:
    """Best-effort below-normal priority so analysis never outranks the host UI (FR-C3)."""
    if os.name != "nt":
        return
    try:
        import ctypes

        thread = ctypes.windll.kernel32.GetCurrentThread()  # type: ignore[attr-defined]
        # THREAD_PRIORITY_BELOW_NORMAL == 1
        ctypes.windll.kernel32.SetThreadPriority(thread, 1)  # type: ignore[attr-defined]
    except Exception:
        pass


def _resource_error(detail: str) -> ConsumerError:
    return ConsumerError(
        RESOURCE_LIMIT_CODE,
        f"分析任务超出资源限制（{detail}），已停止，不会继续消耗预算。",
        "缩小项目上下文或在诊断页查看原因；确认后可在历史页重试该任务。",
    )


class JobRunner:
    """A single worker owned by the host lifecycle.

    The queue is persisted in job JSON so a host exit cannot lose a session. Workers never
    outlive ``stop()`` and never retry in the background after the host is gone.
    """

    def __init__(self, store: ConsumerStore):
        self.store = store
        self.settings = SettingsManager(store)
        self.projects = ProjectManager(store)
        self.attention = AttentionManager(store)
        self.budget = ConsumerBudget(store)
        self.analyzer = Analyzer(store)
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._cancel: set[str] = set()
        self._thread: threading.Thread | None = None
        self._supervisor: threading.Thread | None = None
        self._running_id: str | None = None
        self._yield = threading.Event()
        self._lock = threading.Lock()
        self._pid = os.getpid()
        # Job ids currently held in the in-memory queue (C1 rescan must not duplicate).
        self._pending: set[str] = set()
        self._last_rescan = 0.0
        # FR-C3 per-job resource accounting (worker thread only).
        self._cpu_base = 0.0
        self._resource_hit: str = ""

    # --- lifecycle ------------------------------------------------------------
    def start(self) -> None:
        if (self._thread and self._thread.is_alive()) or (
            self._supervisor and self._supervisor.is_alive()
        ):
            return
        self._stop.clear()
        self._yield.clear()
        self._register_worker()
        if self._is_primary_worker():
            self._start_worker()
        self._supervisor = threading.Thread(
            target=self._supervise, name="morphd-job-supervisor", daemon=True
        )
        self._supervisor.start()
        self.store.append_log("job_runner_started")

    def _workers_root(self) -> Path:
        return self.store.home / "runtime" / "workers"

    def _register_worker(self) -> None:
        root = self._workers_root()
        root.mkdir(parents=True, exist_ok=True)
        engine_store.atomic_write_json(
            root / f"{self._pid}.json",
            {
                "version": 1,
                "pid": self._pid,
                "started_at": _now(),
                # Identity guard against Windows PID reuse (see winproc.pid_alive).
                "image": Path(sys.executable).name,
            },
        )

    def _unregister_worker(self) -> None:
        try:
            (self._workers_root() / f"{self._pid}.json").unlink()
        except OSError:
            pass

    def _alive_worker_pids(self) -> list[int]:
        from .. import winproc

        root = self._workers_root()
        pids: list[int] = []
        if not root.is_dir():
            # Never return an empty set: the calling process is by definition alive,
            # otherwise min() in _is_primary_worker() could raise on a fresh home.
            return [self._pid]
        for path in root.glob("*.json"):
            payload = engine_store.read_json(path)
            try:
                pid = int(payload.get("pid", 0)) if isinstance(payload, dict) else 0
            except (TypeError, ValueError):
                pid = 0
            image = str(payload.get("image") or "") if isinstance(payload, dict) else ""
            # A stale workers/<pid>.json whose pid the OS later recycled to an unrelated
            # process must NOT count as a live worker — that permanently blocked primary
            # election (silent total learning stall). The recorded image name breaks ties.
            if pid and winproc.pid_alive(pid, image_hint=image or None):
                pids.append(pid)
            else:
                try:
                    path.unlink()
                except OSError:
                    pass
        if self._pid not in pids:
            pids.append(self._pid)
        return sorted(set(pids))

    def _is_primary_worker(self) -> bool:
        return min(self._alive_worker_pids()) == self._pid

    def _push(self, job_id: str) -> None:
        with self._lock:
            if job_id in self._pending:
                return
            self._pending.add(job_id)
        self._queue.put(job_id)

    def _pop(self, timeout: float) -> str | None:
        try:
            job_id = self._queue.get(timeout=timeout)
        except queue.Empty:
            return "empty"
        if job_id is not None:
            with self._lock:
                self._pending.discard(job_id)
        return job_id

    def _start_worker(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._recover()
        self._thread = threading.Thread(target=self._work, name="morphd-jobs", daemon=True)
        self._thread.start()

    def _supervise(self) -> None:
        while not self._stop.wait(2.0):
            primary = self._is_primary_worker()
            if primary and not self._yield.is_set():
                if not (self._thread and self._thread.is_alive()):
                    self._start_worker()
            elif not primary:
                # Another live host owns the queue. Mark the current job to pause at the
                # next safe point instead of letting two workers process the same JSON.
                self._yield.set()
                if self._thread and not self._thread.is_alive():
                    self._thread = None
            else:
                self._yield.clear()

    def stop(self, *, timeout: float = 10.0) -> None:
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        with self._lock:
            running = self._running_id
        if running:
            self._mark_paused(running, reason="host_exit")
        thread_alive = False
        if self._thread:
            self._thread.join(timeout=timeout)
            thread_alive = self._thread.is_alive()
            self._thread = None
        if self._supervisor:
            self._supervisor.join(timeout=2)
            self._supervisor = None
        # Keep the worker registration until the thread is confirmed dead; unlinking it
        # early let another process elect itself primary alongside a live worker.
        if not thread_alive:
            self._unregister_worker()
        else:
            self.store.append_log("job_runner_stop_slow")
        self.store.append_log("job_runner_stopped")

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def current_job(self) -> str | None:
        with self._lock:
            return self._running_id

    def _stop_requested(self) -> bool:
        with self._lock:
            current = self._running_id
        return (
            self._stop.is_set()
            or self._yield.is_set()
            or (current is not None and current in self._cancel)
        )

    def _resource_violation(self) -> str:
        """FR-C3: check the job's CPU-seconds and the process memory watermark.

        CPU accounting uses ``time.process_time()`` deltas between stages/rounds (the
        worker is the process's only model-calling thread, so the delta is a honest
        approximation of the job's CPU cost). Memory uses the process working set.
        """
        cpu_limit = _limit_number("MORPHD_JOB_CPU_S", JOB_CPU_S_DEFAULT)
        elapsed = time.process_time() - self._cpu_base
        if elapsed > cpu_limit:
            return f"CPU {elapsed:.0f}s > 上限 {cpu_limit:.0f}s"
        memory_limit_mb = _limit_number("MORPHD_JOB_MEMORY_MB", JOB_MEMORY_MB_DEFAULT)
        working_set = _working_set_bytes()
        if working_set is not None and working_set > memory_limit_mb * 1024 * 1024:
            return f"内存 {working_set / 1024 / 1024:.0f}MB > 上限 {memory_limit_mb:.0f}MB"
        return ""

    def _raise_if_resource_hit(self) -> None:
        if self._resource_hit:
            detail = self._resource_hit
            self._resource_hit = ""
            raise _resource_error(detail)

    def _stage_gate(self) -> bool:
        """should_stop predicate handed to the analyzer: resource checks run between
        every stage/round. The predicate must not raise (callers embed it in ``finally``
        blocks), so violations latch and the worker fails the job on unwind."""
        violation = self._resource_violation()
        if violation:
            self._resource_hit = violation
        return self._stop_requested()

    # --- enqueue --------------------------------------------------------------
    def _recover(self) -> None:
        resumable = []
        for job in self.store.list_records("jobs"):
            state = job.get("state")
            if state == "running":
                job["state"] = "paused"
                job["updated_at"] = _now()
                job.setdefault("checkpoint", {})["stage"] = job.get("checkpoint", {}).get("stage", "queued")
                self.store.write_record("jobs", str(job["id"]), job)
                state = "paused"
            if state in ("queued", "paused"):
                if state == "paused":
                    # Contract C.4.4: a completed model call is journalled and released
                    # here, so recovery re-queues the job without a stale reservation and
                    # the round-journal inside the proposal work root prevents re-billing
                    # of already-finished rounds. The cleaned checkpoint is persisted so
                    # the released reservation can never be double-released later.
                    self._release_reservation(job)
                    job["checkpoint"] = {
                        key: value
                        for key, value in (job.get("checkpoint") or {}).items()
                        if key != "reservation"
                    }
                    job["updated_at"] = _now()
                    self.store.write_record("jobs", str(job["id"]), job)
                resumable.append(job)
        # C.4.4: the queue is ordered by session_end_at (fallback created_at for legacy
        # records written before this field existed).
        for job in sorted(
            resumable,
            key=lambda item: (str(item.get("session_end_at") or item.get("created_at") or ""), str(item["id"])),
        ):
            self._push(str(job["id"]))
        if resumable:
            self.store.append_log("jobs_recovered", count=len(resumable))
        self._sweep_deferred_candidates()

    def enqueue(
        self,
        session: dict,
        *,
        force: bool = False,
        deferred_ingest: bool = False,
    ) -> dict | None:
        # FR-C2 idempotency: the job id hashes host + session_id + session_end_at, so the
        # dedupe query must include the host dimension too; two hosts using the same
        # session id never dedupe against each other. Two SessionEnd hooks (or two host
        # processes) can race read-then-write, and a delivery without ended_at derives a
        # different job id each time, so the whole check-then-create runs under one shared
        # lock. Without it one session could be analyzed twice and billed twice.
        with self.store.lock("jobs-enqueue"):
            existing = [
                job
                for job in self.store.list_records("jobs")
                if job.get("session_id") == session.get("id")
                and job.get("host") == session.get("host")
            ]
            if existing:
                return existing[0]
            settings = self.settings.load()
            project = self.store.read_record("projects", str(session.get("project_id"))) or {}
            budget = {
                "usd": float(
                    (project.get("budget") or {}).get(
                        "per_session_usd", settings["budget"]["per_session_usd"]
                    )
                ),
                "per_job_usd": float(
                    (project.get("budget") or {}).get(
                        "per_job_usd", settings["budget"]["per_job_usd"]
                    )
                ),
            }
            job_id = _job_id(session)
            job_dir = self.store.home / "jobs" / job_id
            job_dir.mkdir(parents=True, exist_ok=True)
            job = {
                "version": 1,
                "id": job_id,
                "session_id": session.get("id"),
                "host": session.get("host"),
                "project_id": session.get("project_id"),
                "project": session.get("project"),
                # C.4.4: the queue is ordered by session_end_at, not by wall-clock enqueue
                # time (spooled late events would otherwise cut the line).
                "session_end_at": session.get("ended_at") or _now(),
                "state": "queued",
                "created_at": _now(),
                "updated_at": _now(),
                "attempts": 0,
                "budget": budget,
                "model": dict(settings.get("models") or {}),
                "candidate_id": None,
                "checkpoint": {"stage": "queued"},
                "error": None,
                "force": bool(force),
                # C4 (FR-C2 p95): the hook path persists a pending stub and defers the heavy
                # transcript parse/redaction to the worker's triage stage.
                "deferred_ingest": bool(deferred_ingest),
                "dir": str(job_dir),
            }
            self.store.write_record("jobs", job_id, job)
            session["job_id"] = job_id
            session["status"] = "queued"
            self.store.write_record("sessions", str(session["id"]), session)
            self._push(job_id)
        self.store.append_log("job_enqueued", job_id=job_id, session_id=session.get("id"))
        return job

    def _has_job(self, session: dict | None) -> bool:
        if not session or not session.get("job_id"):
            return False
        job = self.store.read_record("jobs", str(session["job_id"]))
        return bool(job and job.get("session_id") == session["id"]
                    and job.get("host") == session["host"])

    def handle_session_end(
        self,
        context: SessionContext,
        *,
        source_workspace: Path | None = None,
        manual: bool = False,
    ) -> dict:
        self.attention.apply_pending_incognito(context.session_id, context.started_at)
        if self.attention.is_incognito(context.session_id) or self.attention.was_incognito(context.session_id):
            self.attention.consume_incognito(context.session_id)
            self.store.append_log("session_incognito", host=context.host, session_id=context.session_id)
            self.attention.session_ended(context.session_id)
            return {"captured": False, "reason": "incognito", "session_id": context.session_id}
        existing = self.store.read_record("sessions", str(context.session_id))
        if self._has_job(existing):
            self.attention.session_ended(context.session_id)
            return {
                "captured": True,
                "deduplicated": True,
                "session_id": existing.get("id"),
                "job_id": existing.get("job_id"),
                "queued": existing.get("status") in ("queued", "analyzing", "paused"),
            }
        if isinstance(existing, dict) and existing.get("status") in (
            "disabled",
            "paused",
            "project_disabled",
            "sensitive_project",
        ) and not manual:
            self.attention.session_ended(context.session_id)
            return {
                "captured": True,
                "deduplicated": True,
                "session_id": existing.get("id"),
                "queued": False,
                "reason": existing.get("status"),
            }
        settings = self.settings.load()
        paused = self.attention.is_paused()
        project = self.store.read_record(
            "projects", str(ProjectManager(self.store).for_root(Path(context.project_root or context.workspace))["id"])
        ) or {}
        blocked_reason = ""
        if project.get("never_learn"):
            # §5.8: "永不学习此项目" is absolute — never_learn blocks analysis even when
            # manual=True. The session is still recorded with a visible blocked reason
            # (one record per session), but no job is enqueued and no content is stored.
            blocked_reason = "never_learn"
        elif paused:
            blocked_reason = "paused"
            if self.attention.state().get("vacation"):
                self.attention.note_vacation_skip()
        elif not manual:
            if not settings.get("enabled", True):
                blocked_reason = "disabled"
            elif project and not project.get("enabled", True):
                blocked_reason = "project_disabled"
            elif project and project.get("sensitive"):
                blocked_reason = "sensitive_project"
        recording = str(
            settings.get("privacy", {}).get("paused_session_recording", "minimal")
        )
        if blocked_reason == "paused" and recording == "none":
            self.attention.session_ended(context.session_id)
            return {
                "captured": False,
                "reason": "paused_not_recorded",
                "session_id": context.session_id,
                "queued": False,
            }
        metadata_only = blocked_reason == "never_learn" or (
            blocked_reason == "paused" and recording != "full"
        )
        session = save_session(
            self.store,
            context,
            source_workspace=source_workspace or Path(context.workspace),
            session_workspace=self.store.home / "sessions" / context.session_id / "workspace",
            include_content=not metadata_only,
        )
        self.attention.session_ended(context.session_id)
        if blocked_reason:
            session["status"] = blocked_reason
            session["job_id"] = None
            self.store.write_record("sessions", str(session["id"]), session)
            return {
                "captured": True,
                "session_id": session["id"],
                "queued": False,
                "reason": blocked_reason,
            }
        # Only sessions that the product actually learns from count toward a trial.
        try:
            self.analyzer.candidates.observe_session(session)
        except Exception as exc:
            self.store.append_log("trial_update_failed", session_id=session["id"], error=str(exc))
        job = self.enqueue(session, force=manual)
        # C.4.4: an ingest happened, so deferred auto-apply entries get a chance to run
        # now that (possibly different) quiet/custom windows may have opened.
        self._sweep_deferred_candidates()
        return {
            "captured": True,
            "session_id": session["id"],
            "job_id": job.get("id") if job else None,
            "queued": True,
        }

    # --- fast session-end intake (FR-C2 enqueue p95 < 100 ms) -------------------
    def session_end_fast(self, host: str, payload: dict) -> dict:
        """Hook-path intake: validate cheap, spool raw, persist a pending stub, enqueue.

        The transcript parse/redaction (``ingest`` + ``save_session`` content) moves to
        the worker's triage stage so a multi-MB session file can never stall the host's
        SessionEnd hook. Preserved invariants: incognito intercepts before any record,
        host+session_id+session_end_at idempotency, duplicate-SessionEnd job link,
        pause/vacation/never_learn exceptions, and no lost records on host exit (the raw
        payload spool plus the queued stub both survive and recover).
        """
        events_path = str(payload.get("events_path") or "")
        workspace = str(payload.get("workspace") or payload.get("project_root") or "")
        project_root = str(payload.get("project_root") or workspace)
        manual = bool(payload.get("manual"))
        session_id = intake_id(host, payload)
        payload = {**payload, "session_id": session_id}
        ended_at = _iso(payload.get("ended_at")) or _now()
        started_at = _iso(payload.get("started_at")) or ""
        if not started_at:
            active = next(
                (
                    item
                    for item in self.attention.state().get("active_sessions", [])
                    if isinstance(item, dict) and item.get("session_id") == session_id
                ),
                None,
            )
            started_at = str((active or {}).get("started_at") or "") or _now()
        self.attention.apply_pending_incognito(session_id, started_at)
        if self.attention.is_incognito(session_id) or self.attention.was_incognito(session_id):
            self.attention.consume_incognito(session_id)
            self.store.append_log("session_incognito", host=host, session_id=session_id)
            self.attention.session_ended(session_id)
            return {"captured": False, "reason": "incognito", "session_id": session_id}
        existing = self.store.read_record("sessions", session_id)
        if self._has_job(existing) or (
            existing and existing.get("ingest_state") == "pending" and existing.get("spool_path")
            and not manual
        ):
            self.attention.session_ended(session_id)
            return {
                "captured": True,
                "deduplicated": True,
                "session_id": existing.get("id"),
                "job_id": existing.get("job_id"),
                "queued": existing.get("status") in ("queued", "analyzing", "paused"),
            }
        if isinstance(existing, dict) and existing.get("status") in (
            "disabled",
            "paused",
            "project_disabled",
            "sensitive_project",
            "never_learn",
        ) and not manual:
            self.attention.session_ended(session_id)
            return {
                "captured": True,
                "deduplicated": True,
                "session_id": existing.get("id"),
                "queued": False,
                "reason": existing.get("status"),
            }
        settings = self.settings.load()
        paused = self.attention.is_paused()
        project = self.projects.for_root(Path(project_root or workspace or "."))
        blocked_reason = ""
        if project.get("never_learn"):
            blocked_reason = "never_learn"
        elif paused:
            blocked_reason = "paused"
            if self.attention.state().get("vacation"):
                self.attention.note_vacation_skip()
        elif not manual:
            if not settings.get("enabled", True):
                blocked_reason = "disabled"
            elif project and not project.get("enabled", True):
                blocked_reason = "project_disabled"
            elif project and project.get("sensitive"):
                blocked_reason = "sensitive_project"
        if blocked_reason and blocked_reason != "paused":
            # Blocked sessions never enter the p95-critical enqueue path; keep the exact
            # legacy behavior (full parse + record, no job) for them.
            context = ingest(
                host=host,
                events_path=Path(events_path),
                workspace=Path(workspace),
                project_root=Path(project_root or workspace),
                end_reason=payload.get("end_reason"),
                user_turns=payload.get("user_turns"),
            )
            context.session_id = session_id
            return self.handle_session_end(
                context,
                source_workspace=Path(str(payload.get("source_workspace") or workspace)),
                manual=manual,
            )
        recording = str(settings.get("privacy", {}).get("paused_session_recording", "minimal"))
        if blocked_reason == "paused" and recording == "none":
            self.attention.session_ended(session_id)
            return {
                "captured": False,
                "reason": "paused_not_recorded",
                "session_id": session_id,
                "queued": False,
            }
        if blocked_reason == "paused":
            # Metadata-only record (unchanged semantics): cheap, no transcript read.
            stub = self._session_stub(host, payload, session_id, ended_at, started_at, project, settings)
            stub["status"] = "paused"
            stub["job_id"] = None
            self.store.write_record("sessions", session_id, stub)
            self.attention.session_ended(session_id)
            return {
                "captured": True,
                "session_id": session_id,
                "queued": False,
                "reason": "paused",
            }
        # 1) spool the raw payload first so nothing is lost if the host exits mid-request;
        spool_path = self._spool_raw_session_end(host, {
            **payload, "ended_at": ended_at,
        })
        # 2) pending stub SessionRecord (one record per session, immediate, tiny writes);
        stub = self._session_stub(host, payload, session_id, ended_at, started_at, project, settings)
        stub["spool_path"] = str(spool_path)
        # 3) idempotent enqueue; 4) return. Worker triage performs the full ingest.
        job = self.enqueue(stub, force=manual, deferred_ingest=True)
        if stub.get("job_id") != job.get("id"):
            # Another delivery won enqueue. Never leave a second raw copy behind.
            spool_path.unlink(missing_ok=True)
        self.attention.session_ended(session_id)
        return {
            "captured": True,
            "session_id": session_id,
            "job_id": job.get("id") if job else None,
            "queued": True,
        }

    def _spool_raw_session_end(self, host: str, payload: dict) -> Path:
        spool = self.store.home / "spool"
        spool.mkdir(parents=True, exist_ok=True)
        path = spool / f"ingest-{engine_store.utc_stamp()}-{os.getpid()}-{time.time_ns()}.json"
        engine_store.atomic_write_json(
            path,
            {
                "type": "session-end",
                "payload": {**payload, "host": host},
                "at": engine_store.utc_now(),
                "spooled": True,
                "retained_for_ingest": True,
            },
        )
        return path

    def _session_stub(
        self,
        host: str,
        payload: dict,
        session_id: str,
        ended_at: str,
        started_at: str,
        project: dict,
        settings: dict,
    ) -> dict:
        from .session_import import crash_from_exit

        workspace = str(payload.get("workspace") or payload.get("project_root") or "")
        project_root = str(payload.get("project_root") or workspace)
        crash = bool(payload.get("crash")) or crash_from_exit(payload.get("exit_code"))
        end_reason = str(payload.get("end_reason") or "unknown")
        effective = effective_settings(settings, project)
        return {
            "version": 1,
            "id": session_id,
            "host": host,
            "project_id": project.get("id"),
            "project": str(Path(project_root or workspace or ".").resolve()),
            "workspace": str(self.store.home / "sessions" / session_id / "workspace"),
            "source_workspace": str(
                Path(str(payload.get("source_workspace") or workspace or project_root or ".")).resolve()
            ),
            "events_path": str(payload.get("events_path") or ""),
            "started_at": started_at,
            "ended_at": ended_at,
            "end_reason": end_reason,
            # signals.crash (interface contract): derived conservatively from the
            # wrapper/host end_reason + exit code, see crash_from_exit() for the mapping.
            "signals": {"crash": True} if crash else {},
            "user_turns": [],
            "trajectory_summary": "",
            "content_recorded": False,
            "usage": {},
            "cost_usd": None,
            "status": "pending",
            "ingest_state": "pending",
            "job_id": None,
            "redaction": None,
            # C.4.4 / trial baseline: the effective project domain is fixed at intake.
            "domain": str(effective.get("domain") or project.get("domain") or "general"),
            "manual": bool(payload.get("manual")),
            "source": str(payload.get("source") or "host-event"),
            "created_at": _now(),
        }

    def complete_deferred_ingest(self, job: dict, session: dict) -> dict:
        """Worker-side full ingest for a pending stub (C4): parse, redact, complete the
        SessionRecord, then run the trial observation exactly where the sync path runs it.
        """
        if session.get("ingest_state") != "pending":
            return session
        raw = {}
        spool = None
        if session.get("spool_path"):
            path = Path(session["spool_path"])
            if (path.parent == self.store.home / "spool" and path.name.startswith("ingest-")
                    and path.suffix == ".json" and path.is_file() and not path.is_symlink()):
                envelope = engine_store.read_json(path) or {}
                payload = envelope.get("payload") or {}
                if (payload.get("host") == session["host"]
                        and intake_id(session["host"], payload) == session["id"]):
                    raw, spool = payload, path
        context = ingest(
            host=str(session.get("host")),
            events_path=Path(str(session.get("events_path") or "")),
            workspace=Path(str(session.get("source_workspace") or session.get("workspace") or ".")),
            project_root=Path(str(session.get("project") or ".")),
            end_reason=raw.get("end_reason") or (
                session.get("end_reason") if session.get("end_reason") != "unknown" else None
            ),
            user_turns=raw.get("user_turns"),
        )
        if raw.get("user_turns") and session["host"] != "codex":
            supplied = context_from_payload(raw).user_turns
            if supplied:
                context.user_turns = supplied
                context.signals["corrections"] = sum(t["corrective"] for t in supplied[1:])
        # The stub already fixed the idempotency identity (host + session id + end time);
        # the parsed context must not rewrite it.
        context.session_id = str(session.get("id"))
        context.started_at = _iso(raw.get("started_at")) or context.started_at or session["started_at"]
        context.ended_at = _iso(raw.get("ended_at")) or session.get("ended_at") or context.ended_at
        crash = bool((session.get("signals") or {}).get("crash"))
        with self.store.lock("session-intake"):
            pending = self.store.read_record("sessions", context.session_id)
            if (not pending or pending.get("job_id") != job["id"]
                    or pending.get("ingest_state") != "pending" or not self._has_job(pending)):
                raise ConsumerError("JOB_CANCELED", "会话已删除或发生变化。", "请刷新。")
            completed = save_session(
                self.store,
                context,
                source_workspace=Path(str(session.get("source_workspace") or session.get("workspace"))),
                session_workspace=Path(str(session.get("workspace"))),
                include_content=True,
                persist=False,  # Publish content and the job link in one atomic write.
            )
            completed["signals"] = {
                **(completed.get("signals") or {}),
                **({"crash": True} if crash else {}),
            }
            completed["status"] = "queued"
            completed["job_id"] = job.get("id")
            completed["ingest_state"] = "recorded"
            completed["domain"] = str(session.get("domain") or completed.get("domain") or "general")
            self.store.write_record("sessions", str(completed["id"]), completed)
            if spool:
                try:
                    spool.unlink()
                except OSError:
                    pass
        try:
            self.analyzer.candidates.observe_session(completed)
        except Exception as exc:
            self.store.append_log("trial_update_failed", session_id=completed["id"], error=str(exc))
        self._sweep_deferred_candidates()
        return completed

    # --- worker ---------------------------------------------------------------
    def _rescan_queued_jobs(self) -> None:
        """C1: cross-process queue handoff.

        Non-primary host processes enqueue through their own loopback server and write
        ``state == "queued"`` job JSON to the shared store, but they never start a worker.
        The elected primary must therefore discover those on-disk records instead of
        only draining its own in-memory queue, otherwise a second host's sessions stall
        until either process restarts.
        """
        now = time.monotonic()
        if now - self._last_rescan < RESCAN_INTERVAL_S:
            return
        self._last_rescan = now
        if not self._is_primary_worker():
            return
        with self._lock:
            known = set(self._pending)
            running = self._running_id
        for record in self.store.list_records("jobs", limit=200):
            if record.get("state") != "queued":
                continue
            job_id = str(record.get("id"))
            if job_id in known or job_id == running:
                continue
            self._push(job_id)

    def _work(self) -> None:
        _lower_thread_priority()
        while not self._stop.is_set():
            job_id = self._pop(timeout=0.5)
            if job_id == "empty":
                self._rescan_queued_jobs()
                continue
            if job_id is None:
                break
            if self._stop.is_set():
                break
            try:
                self._run(job_id)
            except Exception as exc:  # never let the worker die silently
                self.store.append_log("job_worker_error", job_id=job_id, error=str(exc))
        self.store.append_log("job_worker_exit")

    def _run(self, job_id: str) -> None:
        job = self.store.read_record("jobs", job_id)
        if not isinstance(job, dict) or job.get("state") not in ("queued", "paused"):
            return
        # C2 (stop-vs-cancel race): a queued-but-not-started job must distinguish the
        # user's cancel intent from a host exit. Host exit pauses the job so it resumes
        # on the next start; only an explicit cancel is terminal ``canceled``.
        if job_id in self._cancel:
            self._mark_canceled(job)
            return
        if self._stop.is_set():
            self._mark_paused(job_id, reason="host_exit")
            return
        session = self.store.read_record("sessions", str(job.get("session_id")))
        if not isinstance(session, dict):
            self._fail(job, ConsumerError("NOT_FOUND", "会话记录不存在。", "重新产生一次会话。"))
            return
        project = self.store.read_record("projects", str(session.get("project_id"))) or {}
        if project.get("never_learn"):
            # §5.8: never_learn blocks analysis even for retried/manual jobs; close the
            # job visibly instead of running the model.
            self._finish(job, session, {"state": "noop", "reason": "never_learn", "cost_usd": 0.0})
            return
        with self._lock:
            self._running_id = job_id
        self._cpu_base = time.process_time()
        self._resource_hit = ""
        job["state"] = "running"
        job["attempts"] = int(job.get("attempts", 0) or 0) + 1
        job["started_at"] = job.get("started_at") or _now()
        job["updated_at"] = _now()
        self.store.write_record("jobs", job_id, job)
        session["status"] = "analyzing"
        self.store.write_record("sessions", str(session.get("id")), session)
        violation = self._resource_violation()
        if violation:
            self._fail(job, _resource_error(violation), session=session)
            with self._lock:
                self._running_id = None
            return
        try:
            if job.get("deferred_ingest") or session.get("ingest_state") == "pending":
                # C4: the heavy transcript parse/redaction happens here in the worker,
                # between-stage resource accounting included.
                session = self.complete_deferred_ingest(job, session)
                self._raise_if_resource_hit()
            result = self.analyzer.run(
                job,
                session,
                should_stop=self._stage_gate,
                force=bool(job.get("force")),
            )
            self._raise_if_resource_hit()
            if job_id in self._cancel:
                self._mark_canceled(job)
            elif self._stop.is_set() or self._yield.is_set():
                self._mark_paused(job_id, reason="host_exit")
            else:
                self._finish(job, session, result)
        except ConsumerError as exc:
            if self.store.read_record("jobs", job_id) is None:
                self._release_reservation(job)
                return
            if exc.code == RESOURCE_LIMIT_CODE:
                # FR-C3: resource ceilings are deterministic; fail visibly with the
                # actionable error. The manual retry path (failed → queued) stays open.
                self._fail(job, exc, session=session)
            elif exc.code == "JOB_CANCELED":
                if self._resource_hit:
                    self._fail(job, _resource_error(self._resource_hit), session=session)
                elif self._stop.is_set() or self._yield.is_set():
                    self._mark_paused(job_id, reason="host_exit" if self._stop.is_set() else "worker_handoff")
                else:
                    self._mark_canceled(job)
            elif exc.code == "BUDGET_EXCEEDED":
                self._fail(job, exc, session=session)
            elif exc.code in ("PROVIDER_AUTH_FAILED", "PROVIDER_NOT_CONFIGURED", "PROVIDER_UNAVAILABLE",
                              "PROVIDER_RATE_LIMITED", "BUDGET_UNKNOWN_PRICE"):
                self._fail(job, exc, session=session)
            elif int(job.get("attempts", 0) or 0) < 2:
                # Release the attempt's reservation before re-queuing, or the stale
                # committed amount keeps blocking the session/job tier until restart.
                self._release_reservation(job)
                job["state"] = "queued"
                job["error"] = self.store._redact_field_value(exc.to_dict())
                job["updated_at"] = _now()
                self.store.write_record("jobs", job_id, job)
                self._push(job_id)
            else:
                self._fail(job, exc, session=session)
        except Exception as exc:
            if self.store.read_record("jobs", job_id) is None:
                self._release_reservation(job)
                return
            wrapped = ConsumerError("INTERNAL", f"分析失败：{exc}", "查看诊断信息或重试。")
            # An unexpected failure after the analyzer reserved budget must release that
            # reservation before the retry/failure transition, exactly like the
            # ConsumerError branch above. Otherwise committed spend stays open until the
            # six-hour stale sweep and can block later analyses at $0 actually spent.
            self._release_reservation(job)
            if int(job.get("attempts", 0) or 0) < 2:
                job["state"] = "queued"
                job["error"] = wrapped.to_dict()
                job["updated_at"] = _now()
                self.store.write_record("jobs", job_id, job)
                self._push(job_id)
            else:
                self._fail(job, wrapped, session=session)
        finally:
            with self._lock:
                self._running_id = None
            if self._stop.is_set():
                current = self.store.read_record("jobs", job_id)
                if isinstance(current, dict) and current.get("state") in ("running", "queued"):
                    self._mark_paused(job_id, reason="host_exit")

    def _transition_ok(self, job_id: str, target: str) -> bool:
        """C.4.3: every persisted state write is validated against the shared table."""
        current = self.store.read_record("jobs", str(job_id))
        state = str(current.get("state")) if isinstance(current, dict) else ""
        if not state:
            return False
        if state == target:
            return True
        if target in ALLOWED_TRANSITIONS.get(state, set()):
            return True
        self.store.append_log("job_illegal_transition", job_id=job_id, frm=state, to=target)
        return False

    def _finish(self, job: dict, session: dict, result: dict) -> None:
        self._cancel.discard(str(job["id"]))
        if self._stop.is_set():
            self._mark_paused(str(job["id"]), reason="host_exit")
            return
        state = result.get("state", "failed")
        job["state"] = {
            "noop": "noop",
            "needs_apply": "needs_apply",
            "applied": "applied",
            "paused": "paused",
            # ``needs_confirm`` is a session/UI state, not a job state. The job is safely
            # stopped and can be retried explicitly after the user confirms the preview.
            "needs_confirm": "canceled",
        }.get(state, state)
        if not self._transition_ok(job["id"], str(job["state"])):
            return
        job["candidate_id"] = result.get("candidate_id")
        job["cost_usd"] = result.get("cost_usd", 0.0)
        job["reason"] = result.get("reason", "")
        job["updated_at"] = _now()
        if job["state"] == "paused":
            job["checkpoint"] = {**(job.get("checkpoint") or {}), "stage": "paused"}
        self.store.write_record("jobs", str(job["id"]), job)
        session["status"] = {
            "noop": "noop",
            "needs_apply": "analyzed",
            "applied": "applied",
            "paused": "paused",
            "needs_confirm": "needs_confirm",
        }.get(job["state"], str(job["state"]))
        self.store.write_record("sessions", str(session["id"]), session)
        self.store.append_log(
            "job_finished",
            job_id=job.get("id"),
            state=job["state"],
            candidate_id=job.get("candidate_id"),
            reason=job.get("reason"),
        )

    def _fail(self, job: dict, exc: ConsumerError, *, session: dict | None = None) -> None:
        if not self._transition_ok(job["id"], "failed"):
            return
        self._release_reservation(job)
        job["state"] = "failed"
        # Job/session records flow into the privacy export bundle, so the error text is
        # redacted like every log field (str(exc) can carry paths or session content).
        job["error"] = self.store._redact_field_value(exc.to_dict())
        job["updated_at"] = _now()
        self.store.write_record("jobs", str(job["id"]), job)
        if session is not None:
            session["status"] = "failed"
            session["error"] = {
                "code": exc.code,
                "message": self.store._redact_field_value(exc.message),
            }
            self.store.write_record("sessions", str(session["id"]), session)
        self.store.append_log("job_failed", job_id=job.get("id"), code=exc.code, message=exc.message)

    def _release_reservation(self, job: dict) -> None:
        checkpoint = dict(job.get("checkpoint") or {})
        reservation = checkpoint.get("reservation")
        if not reservation:
            return
        try:
            self.budget.release(str(reservation), reason="job_stopped")
        except Exception:
            # Keep the checkpoint entry so recovery can retry the release.
            return
        checkpoint.pop("reservation", None)
        job["checkpoint"] = checkpoint

    def _mark_paused(self, job_id: str, *, reason: str) -> None:
        job = self.store.read_record("jobs", job_id)
        if not isinstance(job, dict):
            return
        if job.get("state") in ("running", "queued") and self._transition_ok(job_id, "paused"):
            self._release_reservation(job)
            job["state"] = "paused"
            job["reason"] = reason
            job["updated_at"] = _now()
            job["checkpoint"] = {**(job.get("checkpoint") or {}), "stage": "paused"}
            self.store.write_record("jobs", job_id, job)
            self.store.append_log("job_paused", job_id=job_id, reason=reason)

    def _mark_canceled(self, job: dict) -> None:
        self._cancel.discard(str(job["id"]))
        if not self._transition_ok(job["id"], "canceled"):
            return
        self._release_reservation(job)
        job["state"] = "canceled"
        job["updated_at"] = _now()
        self.store.write_record("jobs", str(job["id"]), job)
        session = self.store.read_record("sessions", str(job.get("session_id")))
        if isinstance(session, dict):
            session["status"] = "canceled"
            self.store.write_record("sessions", str(job.get("session_id")), session)
        self.store.append_log("job_canceled", job_id=job.get("id"))

    def retry(self, job_id: str, *, force: bool = False) -> dict:
        job = self.store.read_record("jobs", job_id)
        if not isinstance(job, dict):
            raise ConsumerError("NOT_FOUND", "任务不存在。", "刷新历史页。")
        if job.get("state") in ("queued", "running", "paused"):
            return job
        # C.4.3: retry is only legal from a terminal non-progress state. Jobs whose
        # candidate already advanced the harness (needs_apply/applied/trial/kept/
        # reverted) must never be re-opened through this path.
        if job.get("state") not in RETRYABLE_STATES or not self._transition_ok(job_id, "queued"):
            raise ConsumerError(
                "INVALID_STATE",
                "这个任务已经进入候选生命周期，不能直接重试。",
                "请在历史页查看候选，或重新发起一次分析。",
            )
        job["state"] = "queued"
        job["force"] = bool(force or job.get("force"))
        job["error"] = None
        job["attempts"] = 0
        # A cancellation request against the previous run must not kill the retry.
        self._cancel.discard(str(job_id))
        job["updated_at"] = _now()
        self.store.write_record("jobs", job_id, job)
        session = self.store.read_record("sessions", str(job.get("session_id")))
        if session and session.get("job_id") == job_id:
            session["status"] = "queued"
            self.store.write_record("sessions", session["id"], session)
        self._push(job_id)
        self.store.append_log("job_retry", job_id=job_id)
        return job

    def cancel(self, job_id: str) -> dict:
        job = self.store.read_record("jobs", job_id)
        if not isinstance(job, dict):
            raise ConsumerError("NOT_FOUND", "任务不存在。", "刷新历史页。")
        if job.get("state") in ("queued", "paused"):
            self._mark_canceled(job)
            return job
        if job.get("state") == "running":
            self._cancel.add(job_id)
            self.store.append_log("job_cancel_requested", job_id=job_id)
            return {**job, "cancel_requested": True}
        raise ConsumerError("INVALID_STATE", "这个任务已经结束，不能取消。", "刷新历史页。")

    # --- deferred auto-apply sweep (C.4.4 "窗口外排队，超 7 天过期") --------------
    @staticmethod
    def _auto_apply_window_open(effective: dict) -> bool:
        """Mirror of the analyzer's window gate: the analyzer defers (instead of
        applying) when this returns False, so the sweep applies exactly when the
        original auto-apply decision would have passed. All other guards
        (auto_apply on, trust level, auto_rollback, base hash, policy) are re-checked
        by ``candidates.apply(..., automatic=True)`` itself.
        """
        window = effective.get("auto_apply_window", "any")
        if window == "any":
            return True
        if window == "quiet":
            quiet = (effective.get("cadence") or {}).get("quiet_hours")
            return AttentionManager._in_quiet_hours(quiet, datetime.now().astimezone())
        if window == "custom":
            cadence = effective.get("cadence") or {}
            custom = [
                cadence.get("auto_apply_window_start", "22:00"),
                cadence.get("auto_apply_window_end", "08:00"),
            ]
            return AttentionManager._in_quiet_hours(custom, datetime.now().astimezone())
        return True

    def _sweep_deferred_candidates(self) -> None:
        """Apply or expire candidates the analyzer deferred because the window closed.

        Only the elected primary worker touches harness files; other processes leave the
        deferred entries for the primary's next sweep (worker start or session-end
        ingest). Expired entries keep their history with ``error="auto_apply_expired"``.
        """
        try:
            if not self._is_primary_worker():
                return
        except Exception:
            return
        settings = self.settings.load()
        now = datetime.now(timezone.utc)
        candidates = self.analyzer.candidates
        for record in self.store.list_records("candidates"):
            if not record.get("auto_apply_deferred") or record.get("state") != "needs_apply":
                continue
            candidate_id = str(record.get("id"))
            created = _parse_iso(record.get("created_at"))
            if created and now - created > timedelta(days=DEFERRED_AUTO_APPLY_TTL_DAYS):
                record["auto_apply_deferred"] = False
                record["error"] = "auto_apply_expired"
                record["expired_at"] = _now()
                record["updated_at"] = _now()
                self.store.write_record("candidates", candidate_id, record)
                self.store.append_log("auto_apply_expired", candidate_id=candidate_id)
                continue
            project = self.store.read_record("projects", str(record.get("project_id"))) or {}
            effective = effective_settings(settings, project)
            if not self._auto_apply_window_open(effective):
                continue
            try:
                candidates.apply(candidate_id, confirm=True, automatic=True)
                self.store.append_log("candidate_auto_applied_deferred", candidate_id=candidate_id)
            except ConsumerError as exc:
                if exc.code in ("CANDIDATE_STALE", "APPLY_CONFLICT", "CANDIDATE_UNSAFE", "INVALID_STATE",
                                "CANDIDATE_NOT_FOUND"):
                    # Terminal: retrying every sweep cannot succeed, so stop deferring.
                    fresh = self.store.read_record("candidates", candidate_id)
                    if isinstance(fresh, dict) and fresh.get("auto_apply_deferred"):
                        fresh["auto_apply_deferred"] = False
                        fresh["error"] = exc.code
                        fresh["updated_at"] = _now()
                        self.store.write_record("candidates", candidate_id, fresh)
                    self.store.append_log(
                        "auto_apply_deferred_stopped", candidate_id=candidate_id, code=exc.code
                    )
                else:
                    self.store.append_log(
                        "auto_apply_deferred_failed", candidate_id=candidate_id, code=exc.code
                    )
            except Exception as exc:
                self.store.append_log(
                    "auto_apply_deferred_failed", candidate_id=candidate_id, error=str(exc)
                )
