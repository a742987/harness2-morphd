"""BYOK recursive proposer with a root-locked tool mode and a JSON patch fallback.

Both modes edit a temporary copy of the current harness. The caller validates the result
against the change-appetite policy before anything reaches the real harness.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from typing import Callable

from .. import store as engine_store
from .errors import ConsumerError
from .providers import Completion, ProviderClient, ProvidersManager
from .util import is_binary, is_secret_path, new_id, read_tree, safe_rel

MAX_TOOL_ROUNDS = 8
MAX_WRITES = 10
MAX_WRITE_BYTES = 1_000_000
MAX_READ_BYTES = 200_000
MAX_LIST_ENTRIES = 2_000
MAX_CONTEXT_CHARS = 180_000
# Harvested trees must be read byte-faithfully: hosts.read_harness_tree admits files up to
# 1MB, so read_tree's default 256KB truncation would fake a "change" for untouched big files.
HARVEST_TREE_LIMIT = 1_000_000

# Errors that must never be papered over by retrying the same content in patch mode:
# PRD §9 -- a content-policy refusal (or any provider-level rejection) is not bypassed.
FALLBACK_BLOCK_CODES = (
    "CANDIDATE_UNSAFE",
    "PROVIDER_AUTH_FAILED",
    "PROVIDER_RATE_LIMITED",
    "PROVIDER_NOT_CONFIGURED",
    "PROVIDER_NOT_RECURSIVE",
    "PROVIDER_MODEL_MISSING",
    "PROVIDER_INVALID_REQUEST",
    "PROVIDER_CONTENT_REFUSED",
    "BUDGET_EXCEEDED",
    "BUDGET_UNKNOWN_PRICE",
    "JOB_CANCELED",
    "VAULT_LOCKED",
)

# Errors that end the whole proposal immediately; upstream transport retries stop here.
# These are deterministic (safety/price/refusal/auth/cancel or a stable 4xx), so re-running
# the whole attempt cannot succeed and would only risk re-billing.
NO_RETRY_CODES = (
    "CANDIDATE_UNSAFE",
    "BUDGET_EXCEEDED",
    "BUDGET_UNKNOWN_PRICE",
    "PROVIDER_CONTENT_REFUSED",
    "PROVIDER_AUTH_FAILED",
    "PROVIDER_MODEL_MISSING",
    "PROVIDER_INVALID_REQUEST",
    "JOB_CANCELED",
    "VAULT_LOCKED",
    "PROVIDER_NOT_RECURSIVE",
)

TOOLS = [
    {
        "name": "list_dir",
        "description": "List files under a directory in the temporary harness.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file in the temporary harness.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "max_bytes": {"type": "integer"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "write_file",
        "description": "Write a complete UTF-8 file (creates parents).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "apply_patch",
        "description": "Apply a unified diff to one file in the temporary harness.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "patch": {"type": "string"},
            },
            "required": ["path", "patch"],
            "additionalProperties": False,
        },
    },
]


class WorkspaceGuard:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def path(self, rel: str, *, must_exist: bool = False) -> Path:
        value = safe_rel(rel)
        if is_secret_path(value):
            raise ConsumerError("CANDIDATE_UNSAFE", "不能读取或写入敏感文件。", "改用普通 harness 文件。")
        target = (self.root / value).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ConsumerError("CANDIDATE_UNSAFE", "路径越过了临时工作区。", "只使用相对路径。") from exc
        if target.is_symlink():
            raise ConsumerError("CANDIDATE_UNSAFE", "不允许符号链接。", "改用常规文件。")
        if must_exist and not target.is_file():
            raise ConsumerError("INVALID_REQUEST", f"文件不存在：{value}", "先用 list_dir 查看。")
        return target


def _apply_hunks(text: str, diff: str, rel: str) -> str:
    """Apply a small unified diff with exact context matching."""
    lines = text.splitlines(keepends=True)
    src = diff.splitlines()
    hunks = []
    index = 0
    while index < len(src):
        line = src[index]
        if not line.startswith("@@"):
            index += 1
            continue
        match = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if not match:
            raise ConsumerError("CANDIDATE_UNSAFE", f"{rel}: 无效的 diff 头", "让模型返回标准 unified diff。")
        old_start = int(match.group(1))
        old_count = int(match.group(2) or 1)
        index += 1
        body = []
        while index < len(src) and not src[index].startswith("@@"):
            body.append(src[index])
            index += 1
        hunks.append((old_start, old_count, body))
    if not hunks:
        raise ConsumerError("CANDIDATE_UNSAFE", f"{rel}: diff 中没有可应用的 hunk", "重试。")
    offset = 0
    for old_start, old_count, body in hunks:
        old_lines = []
        new_lines = []
        for raw in body:
            if raw.startswith("\\"):
                continue
            marker = raw[:1]
            content = raw[1:] if marker in (" ", "+", "-") else raw
            if marker == " ":
                old_lines.append(content + "\n")
                new_lines.append(content + "\n")
            elif marker == "-":
                old_lines.append(content + "\n")
            elif marker == "+":
                new_lines.append(content + "\n")
        if old_count and len(old_lines) != old_count:
            # trailing newline differences are common; keep the content-driven count
            pass
        position = max(0, old_start - 1 + offset)
        window = lines[position : position + len(old_lines)]
        if window != old_lines:
            # search nearby for an exact match before failing
            found = -1
            for candidate in range(max(0, position - 20), min(len(lines), position + 20)):
                if lines[candidate : candidate + len(old_lines)] == old_lines:
                    found = candidate
                    break
            if found < 0:
                raise ConsumerError(
                    "CANDIDATE_UNSAFE",
                    f"{rel}: diff 上下文不匹配，整批改动已拒绝。",
                    "让模型重新生成补丁。",
                )
            position = found
        lines[position : position + len(old_lines)] = new_lines
        offset += len(new_lines) - len(old_lines)
    return "".join(lines)


class BYOKProposer:
    def __init__(
        self,
        *,
        store,
        managers: ProvidersManager,
        clients: list[ProviderClient],
        work_root: Path,
        charge: Callable[[Completion, str], None] | None = None,
        precall: Callable[[str], None] | None = None,
        cache_root: Path | None = None,
        max_rounds: int = MAX_TOOL_ROUNDS,
        should_stop: Callable[[], bool] | None = None,
    ):
        self.store = store
        self.managers = managers
        self.clients = clients
        self.work_root = Path(work_root)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.charge = charge
        self.precall = precall
        self.cache_root = Path(cache_root or (store.home / "runtime" / "cache" / "proposals"))
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self.max_rounds = max_rounds
        self.should_stop = should_stop
        # Optional identity context (session_id/job_id/project_id) merged into cache meta by
        # the analyzer before call(); kept public for wave-2 wiring.
        self.cache_context: dict = {}

    def _cache_key(self, mission: str, system: str, seed_dir: Path, label: str) -> str:
        tree = read_tree(seed_dir)
        digest = hashlib.sha256()
        digest.update(mission.encode("utf-8", errors="replace"))
        digest.update(b"\0")
        digest.update(system.encode("utf-8", errors="replace"))
        digest.update(b"\0")
        digest.update(label.encode("utf-8", errors="replace"))
        for rel, text in sorted(tree.items()):
            digest.update(rel.encode())
            digest.update(b"\0")
            digest.update(hashlib.sha256(text.encode("utf-8", errors="replace")).digest())
        for client in self.clients:
            digest.update(client.provider["id"].encode())
            digest.update(client.provider["model"].encode())
        return digest.hexdigest()

    def _cache_get(self, key: str, output: Path) -> dict | None:
        meta_path = self.cache_root / key / "meta.json"
        tree_dir = self.cache_root / key / "tree"
        meta = engine_store.read_json(meta_path)
        if not isinstance(meta, dict) or not tree_dir.is_dir():
            return None
        if output.exists():
            shutil.rmtree(output)
        shutil.copytree(tree_dir, output)
        return {
            "text": meta.get("text", ""),
            "ok": bool(meta.get("ok")),
            "cost_usd": 0.0,
            "attempts": 0,
            "cached": True,
            "workspace": str(output),
            "tree": read_tree(output, limit_bytes=HARVEST_TREE_LIMIT),
            "summary": meta.get("summary", ""),
            "notes": meta.get("notes", ""),
            "usage": {},
            "mode": meta.get("mode", "cache"),
            "error": None,
        }

    def _cache_put(self, key: str, result: dict, tree_dir: Path) -> None:
        target = self.cache_root / key
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        shutil.copytree(tree_dir, target / "tree")
        context = self.cache_context if isinstance(self.cache_context, dict) else {}
        engine_store.atomic_write_json(
            target / "meta.json",
            {
                "version": 1,
                "text": result.get("text", ""),
                "summary": result.get("summary", ""),
                "notes": result.get("notes", ""),
                "ok": result.get("ok", False),
                "mode": result.get("mode", ""),
                "at": engine_store.utc_now(),
                # FR-C1 traceability: nullable identity context supplied by the analyzer.
                "session_id": context.get("session_id") or None,
                "job_id": context.get("job_id") or None,
                "project_id": context.get("project_id") or None,
            },
        )

    # --- mid-proposal journal (C.4.4: resume without re-billing) ----------------
    def _journal_dir(self, key: str) -> Path:
        return self.cache_root / key / "rounds"

    def _journal_load(self, key: str) -> dict | None:
        meta = engine_store.read_json(self._journal_dir(key) / "journal.json")
        return meta if isinstance(meta, dict) else None

    def _journal_write(self, key: str, payload: dict) -> None:
        directory = self._journal_dir(key)
        directory.mkdir(parents=True, exist_ok=True)
        context = self.cache_context if isinstance(self.cache_context, dict) else {}
        engine_store.atomic_write_json(
            directory / "journal.json", {**payload, "cache_context": dict(context)}
        )

    def _journal_clear(self, key: str) -> None:
        directory = self._journal_dir(key)
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)

    def _journal_restore(self, journal: dict, guard: WorkspaceGuard) -> None:
        """Replay journaled edits so a resumed proposal restores the exact tree state."""
        for edit in journal.get("edits") or []:
            if not isinstance(edit, dict):
                continue
            content = str(edit.get("content", ""))
            target = guard.path(safe_rel(str(edit.get("path", ""))))
            target.parent.mkdir(parents=True, exist_ok=True)
            engine_store.atomic_write_text(target, content)

    def call(
        self,
        mission: str,
        context_dir: Path,
        label: str,
        *,
        system: str = "",
        timeout: float = 1800,
        max_attempts: int = 2,
        harvest: Callable | None = None,
    ) -> dict:
        seed = Path(context_dir).resolve()
        if not seed.is_dir():
            raise ConsumerError("INTERNAL", "提案上下文不存在。", "重试分析。")
        label_slug = safe_rel(label).replace("/", "_")
        probe_output = self.work_root / f"{label_slug}-{new_id('p')}"
        key = self._cache_key(mission, system, seed, label)
        cached = self._cache_get(key, probe_output)
        if cached is not None:
            self.store.append_log("proposal_cache_hit", label=label)
            return cached
        shutil.rmtree(probe_output, ignore_errors=True)
        cost_total = 0.0
        usage_total: dict[str, int] = {}

        def record(completion: Completion, phase: str) -> None:
            nonlocal cost_total
            if completion.usage:
                for k, v in completion.usage.items():
                    if isinstance(v, int):
                        usage_total[k] = usage_total.get(k, 0) + v
            if self.charge is not None:
                self.charge(completion, phase)
            cost_total += float(completion.cost_usd or 0.0)

        # C.3.9 line 393 / upstream: honor max_attempts for the whole tool/patch attempt.
        # Charges happen per real model call, so a retry never double-bills a completed
        # round, and journaled rounds are replayed (not re-issued) after an interrupted run.
        tries = max(1, int(max_attempts or 1))
        run_journal = self._journal_load(key)
        mode = "tool"
        result: dict | None = None
        output = probe_output
        for attempt in range(tries):
            output = self.work_root / f"{label_slug}-{new_id('p')}"
            shutil.copytree(seed, output)
            guard = WorkspaceGuard(output)
            before_hash = engine_store.tree_hash(output)
            journal = run_journal if attempt == 0 else None
            if attempt > 0 or journal is None:
                self._journal_clear(key)
            state: dict = {"written_paths": set(), "bytes_written": 0, "edits": []}
            if journal is not None:
                self._journal_restore(journal, guard)
                state["written_paths"] = set(journal.get("written_paths") or [])
                state["bytes_written"] = int(journal.get("bytes_written") or 0)
                state["edits"] = [
                    edit for edit in (journal.get("edits") or []) if isinstance(edit, dict)
                ]
            try:
                mode, result = self._attempt(
                    mission=mission,
                    system=system,
                    guard=guard,
                    label=label,
                    output=output,
                    before_hash=before_hash,
                    record=record,
                    timeout=timeout,
                    attempt=attempt,
                    key=key,
                    state=state,
                    journal=journal,
                )
            except ConsumerError as exc:
                if exc.code in NO_RETRY_CODES or attempt >= tries - 1:
                    raise
                self.store.append_log(
                    "proposal_attempt_failed", label=label, attempt=attempt, error=exc.message
                )
                continue
            if result.get("ok") or attempt >= tries - 1:
                break
            self.store.append_log(
                "proposal_attempt_retried",
                label=label,
                attempt=attempt,
                reason=str(result.get("error") or "no_candidate"),
            )
        assert result is not None

        result.update(
            {
                "cost_usd": round(cost_total, 8),
                "usage": usage_total,
                "workspace": str(output),
                "tree": read_tree(output, limit_bytes=HARVEST_TREE_LIMIT),
                "cached": False,
                "mode": mode,
            }
        )
        if harvest is not None:
            try:
                harvested = harvest(output)
                if isinstance(harvested, dict):
                    result["harvest"] = harvested
            except Exception as exc:  # harvest failure must not masquerade as success
                result["ok"] = False
                result["error"] = f"harvest failed: {exc}"
        # Cache only after harvest and validation succeeded; a failed result must never be
        # replayed as a successful candidate on the next run. The round journal is cleared
        # once the proposal is fully cached; an interrupted run keeps it for resume.
        if result.get("ok"):
            self._cache_put(key, result, output)
            self._journal_clear(key)
        return result

    def _attempt(
        self,
        *,
        mission: str,
        system: str,
        guard: WorkspaceGuard,
        label: str,
        output: Path,
        before_hash: str,
        record,
        timeout: float,
        attempt: int,
        key: str,
        state: dict,
        journal: dict | None,
    ) -> tuple[str, dict]:
        """Run one tool->patch attempt, honoring the journaled resume point if any."""
        resume_mode = str((journal or {}).get("mode") or "tool")
        patch_kwargs = {
            "mission": mission,
            "system": system,
            "guard": guard,
            "label": label,
            "output": output,
            "before_hash": before_hash,
            "record": record,
            "state": state,
            "key": key,
            "attempt": attempt,
        }
        if resume_mode == "patch":
            return "patch", self._patch_mode(journal=journal, **patch_kwargs)
        try:
            tool_result = self._tool_loop(
                mission=mission,
                system=system,
                guard=guard,
                label=label,
                output=output,
                before_hash=before_hash,
                record=record,
                timeout=timeout,
                attempt=attempt,
                key=key,
                state=state,
                journal=journal,
            )
            if tool_result is not None:
                return "tool", tool_result
            return "patch", self._patch_mode(journal=None, **patch_kwargs)
        except ConsumerError as exc:
            # PRD §9: refusals and provider-level rejections are never bypassed by
            # resubmitting the same mission in patch mode.
            if exc.code in FALLBACK_BLOCK_CODES:
                raise
            self.store.append_log("proposal_tool_mode_failed", label=label, error=exc.message)
            return "patch", self._patch_mode(journal=None, **patch_kwargs)

    def _tool_loop(
        self,
        *,
        mission: str,
        system: str,
        guard: WorkspaceGuard,
        label: str,
        output: Path,
        before_hash: str,
        record,
        timeout: float,
        attempt: int,
        key: str,
        state: dict,
        journal: dict | None = None,
    ) -> dict | None:
        tree = read_tree(guard.root)
        names = sorted(tree)
        file_list = "\n".join(f"- {rel}" for rel in names[:400])
        if len(names) > 400:
            file_list += f"\n… {len(names) - 400} more files (not listed)"
        context_chunks = []
        remaining = MAX_CONTEXT_CHARS
        for rel in names:
            text = tree[rel]
            if remaining <= 0:
                context_chunks.append("\n…[remaining files omitted: context limit]")
                break
            body = text[:remaining]
            suffix = "\n…[truncated: context limit]" if len(text) > len(body) else ""
            piece = f"\n===== {rel} =====\n{body}{suffix}"
            context_chunks.append(piece)
            remaining -= len(piece)
        messages = [
            {
                "role": "system",
                "content": system
                or (
                    "You improve an agent harness. Edit only the temporary harness with the "
                    "provided tools. Never touch permissions, sandbox, hooks, settings, MCP, "
                    "credentials or paths outside the workspace. Make the smallest effective "
                    "change, then stop. Do not explain at length."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"{mission}\n\nHarness files:\n{file_list}\n\nCurrent contents:"
                    f"{''.join(context_chunks)}\n\nUse tools to edit the harness. When finished, "
                    "reply with a short summary. Files you did not edit stay unchanged."
                ),
            },
        ]
        resume_rounds = 0
        final_text = ""
        if journal and journal.get("mode") == "tool":
            stored_messages = journal.get("messages")
            if isinstance(stored_messages, list) and stored_messages:
                # C.4.4: replay the journaled conversation; completed rounds are never
                # re-issued or re-charged on resume.
                messages = stored_messages
            resume_rounds = max(0, min(self.max_rounds, int(journal.get("rounds") or 0)))
            final_text = str(journal.get("final_text") or "")
        deadline = time.monotonic() + max(1.0, float(timeout))
        finished_cleanly = bool(journal and journal.get("mode") == "tool" and journal.get("finished"))
        round_index = resume_rounds - 1

        def journal_round(current: int, *, finished: bool, last_text: str) -> None:
            self._journal_write(
                key,
                {
                    "version": 1,
                    "mode": "tool",
                    "attempt": attempt,
                    "rounds": current + 1,
                    "finished": finished,
                    "messages": messages,
                    "final_text": last_text,
                    "edits": state["edits"],
                    "written_paths": sorted(state["written_paths"]),
                    "bytes_written": state["bytes_written"],
                    "at": engine_store.utc_now(),
                },
            )

        # If the journal already recorded the final (no-tool-call) round, the model has
        # nothing left to do; skip straight to the tree comparison (no re-billing).
        for round_index in range(resume_rounds, self.max_rounds) if not finished_cleanly else []:
            if self.should_stop and self.should_stop():
                raise ConsumerError("JOB_CANCELED", "任务已取消。", "下次宿主启动时可重新分析。")
            if time.monotonic() >= deadline:
                return {
                    "text": "",
                    "ok": False,
                    "summary": "",
                    "notes": "提案超时，已停止且没有生成候选。",
                    "attempts": round_index,
                    "error": "timeout",
                }
            if self.precall is not None:
                self.precall(f"propose-tool-{round_index}")
            try:
                completion = ProvidersManager.complete_with_fallback(
                    self.clients,
                    messages,
                    tools=TOOLS,
                    max_tokens=min(8192, int(self.clients[0].provider.get("max_output", 8192))),
                    temperature=0.0,
                )
            except ConsumerError as exc:
                # C.3.9 line 382 / PRD §9: only a round-0 request rejection genuinely
                # signals missing tool support; every other code keeps its stable code
                # so refusals and auth failures can never be retried in patch mode.
                if round_index == 0 and exc.code == "PROVIDER_INVALID_REQUEST":
                    raise ConsumerError(
                        "PROVIDER_UNAVAILABLE",
                        "模型没有接受工具模式。",
                        "将使用补丁模式重试。",
                    ) from exc
                raise
            record(completion, f"propose-tool-{round_index}")
            if not completion.tool_calls:
                text = completion.text or ""
                if not state["written_paths"] and text.strip().startswith("{"):
                    self._apply_json_patch(text, guard, state)
                final_text = text
                finished_cleanly = True
                journal_round(round_index, finished=True, last_text=text)
                break
            for call in completion.tool_calls:
                try:
                    payload = self._execute_tool(call, guard, label=label, state=state)
                except ConsumerError as exc:
                    payload = {"ok": False, "error": exc.message}
                messages.append(
                    {
                        "role": "assistant",
                        "content": completion.text or "",
                        "tool_calls": [call],
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id", ""),
                        "tool_name": call.get("name", ""),
                        "content": json.dumps(payload, ensure_ascii=False)[:200_000],
                    }
                )
            # C.3.9 lines 386-387: caps are per proposal run -- distinct files and
            # cumulative written bytes, not per call. A breached distinct-file cap
            # (state["cap_hit"]) is terminal even though the oversized write was refused.
            if (
                state.get("cap_hit")
                or len(state["written_paths"]) > MAX_WRITES
                or state["bytes_written"] > MAX_WRITE_BYTES
            ):
                raise ConsumerError(
                    "CANDIDATE_UNSAFE",
                    "提案改动的文件数量或累计大小超过上限，已拒绝。",
                    "选择更保守的变更幅度。",
                )
            journal_round(round_index, finished=False, last_text="")
        if not finished_cleanly:
            return {
                "text": "",
                "ok": False,
                "summary": "",
                "notes": f"超过 {self.max_rounds} 轮工具调用上限，已停止且没有生成候选。",
                "attempts": self.max_rounds,
                "error": "tool_round_limit",
            }
        after_hash = engine_store.tree_hash(guard.root)
        if after_hash == before_hash:
            return {
                "text": "",
                "ok": False,
                "summary": "",
                "notes": "模型没有修改任何文件。",
                "attempts": round_index + 1,
                "error": "no_changes",
            }
        # Tree hash comparison above is the source of truth (per-run caps live in state).
        summary = final_text.strip()[:800]
        return {
            "text": summary,
            "ok": True,
            "summary": summary or "Updated the harness.",
            "notes": "",
            "attempts": round_index + 1,
            "error": None,
        }

    def _apply_json_patch(self, text: str, guard: WorkspaceGuard, state: dict) -> int:
        files = self._parse_patch_json(text)
        if files is None:
            return 0
        self._write_patch_files(files, guard, state=state)
        return len(files)

    @staticmethod
    def _parse_patch_json(text: str) -> list[dict] | None:
        raw = text.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
        try:
            payload = json.loads(raw)
        except ValueError:
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                return None
            try:
                payload = json.loads(match.group(0))
            except ValueError:
                return None
        files = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(files, list):
            return None
        out = []
        for item in files:
            if not isinstance(item, dict):
                return None
            path = item.get("path")
            content = item.get("content")
            if not isinstance(path, str) or not isinstance(content, str):
                return None
            out.append({"path": path, "content": content})
        return out

    def _write_patch_files(self, files: list[dict], guard: WorkspaceGuard, *, state: dict) -> None:
        """Whole-batch validate-then-write with per-run caps (C.3.9 lines 386-388, 390).

        Caps are tracked per proposal run: at most MAX_WRITES distinct files and at most
        MAX_WRITE_BYTES cumulative written bytes. Nothing is written until the whole
        batch validates; a mid-write failure rolls the batch back.
        """
        new_paths: set[str] = set()
        new_bytes = 0
        validated = []
        for item in files:
            rel = safe_rel(item["path"])
            content = item["content"]
            data = content.encode("utf-8", errors="replace")
            if is_binary(data):
                raise ConsumerError("CANDIDATE_UNSAFE", f"{rel}: 不允许二进制内容。", "改用文本。")
            target = guard.path(rel)
            if target.is_symlink():
                raise ConsumerError("CANDIDATE_UNSAFE", f"{rel}: 不允许符号链接。", "改用常规文件。")
            if rel not in state["written_paths"]:
                new_paths.add(rel)
            new_bytes += len(data)
            validated.append((rel, target, content))
        if len(state["written_paths"]) + len(new_paths) > MAX_WRITES:
            # A breached distinct-file cap ends the run (matching the old per-run abort);
            # a breached byte cap only refuses that write so the model can shrink it.
            state["cap_hit"] = True
            raise ConsumerError(
                "CANDIDATE_UNSAFE",
                "提案改动的文件数超过上限（最多 10 个不同文件），整批已拒绝。",
                "减少改动。",
            )
        if state["bytes_written"] + new_bytes > MAX_WRITE_BYTES:
            raise ConsumerError(
                "CANDIDATE_UNSAFE",
                "提案累计写入大小超过 1MB，本批改动已拒绝。",
                "减少改动。",
            )
        written: list[tuple[Path, bytes | None]] = []
        try:
            for rel, target, content in validated:
                previous = target.read_bytes() if target.is_file() else None
                target.parent.mkdir(parents=True, exist_ok=True)
                engine_store.atomic_write_text(target, content)
                written.append((target, previous))
        except Exception:
            for target, previous in reversed(written):
                try:
                    if previous is None:
                        target.unlink()
                    else:
                        engine_store.atomic_write_bytes(target, previous)
                except OSError:
                    pass
            raise
        state["written_paths"] |= new_paths
        state["bytes_written"] += new_bytes
        for rel, _target, content in validated:
            state["edits"].append({"path": rel, "content": content})

    def _patch_mode(
        self,
        *,
        mission: str,
        system: str,
        guard: WorkspaceGuard,
        label: str,
        output: Path,
        before_hash: str,
        record,
        state: dict,
        key: str,
        attempt: int,
        journal: dict | None = None,
    ) -> dict:
        if journal and journal.get("mode") == "patch":
            # C.4.4: the patch completion was already billed and journaled before the
            # interruption; replay its stored text instead of re-issuing or re-charging.
            completion_text = str(journal.get("completion_text") or "")
        else:
            tree = read_tree(guard.root)
            names = sorted(tree)
            file_list = "\n".join(f"- {rel}" for rel in names[:400])
            if len(names) > 400:
                file_list += f"\n… {len(names) - 400} more files (not listed)"
            contents = []
            remaining = MAX_CONTEXT_CHARS
            for rel in names:
                if remaining <= 0:
                    contents.append("\n…[remaining files omitted: context limit]")
                    break
                text = tree[rel]
                body = text[:remaining]
                suffix = "\n…[truncated: context limit]" if len(text) > len(body) else ""
                chunk = f"\n===== {rel} =====\n{body}{suffix}"
                contents.append(chunk)
                remaining -= len(chunk)
            messages = [
                {
                    "role": "system",
                    "content": system
                    or (
                        "You improve an agent harness. Return ONLY JSON with complete file "
                        "contents. Never touch permissions, sandbox, hooks, settings, MCP or "
                        "credentials."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"{mission}\n\nHarness files:\n{file_list}\n\nCurrent contents:"
                        f"{''.join(contents)}\n\nReturn JSON exactly like "
                        '{"files":[{"path":"AGENTS.md","content":"..."}],"summary":"...","notes":"..."} '
                        "with the complete new content for each changed file. Change as few files as "
                        "possible. Do not include unchanged files."
                    ),
                },
            ]
            if self.precall is not None:
                self.precall("propose-patch")
            completion = ProvidersManager.complete_with_fallback(
                self.clients,
                messages,
                response_format="json",
                max_tokens=min(8192, int(self.clients[0].provider.get("max_output", 8192))),
                temperature=0.0,
            )
            record(completion, "propose-patch")
            completion_text = completion.text or ""
            self._journal_write(
                key,
                {
                    "version": 1,
                    "mode": "patch",
                    "attempt": attempt,
                    "rounds": 1,
                    "completion_text": completion_text,
                    "edits": state["edits"],
                    "written_paths": sorted(state["written_paths"]),
                    "bytes_written": state["bytes_written"],
                    "at": engine_store.utc_now(),
                },
            )
        files = self._parse_patch_json(completion_text)
        summary = ""
        notes = ""
        if not files:
            try:
                payload = json.loads(completion_text or "{}")
                summary = str(payload.get("summary", ""))[:800]
                notes = str(payload.get("notes", ""))[:2000]
            except ValueError:
                pass
            return {
                "text": completion_text,
                "ok": False,
                "summary": summary,
                "notes": notes or "模型没有返回有效的文件补丁。",
                "attempts": 1,
                "error": "no_valid_patch",
            }
        self._write_patch_files(files, guard, state=state)
        after_hash = engine_store.tree_hash(guard.root)
        try:
            payload = json.loads(completion_text or "{}")
            summary = str(payload.get("summary", ""))[:800]
            notes = str(payload.get("notes", ""))[:2000]
        except ValueError:
            pass
        return {
            "text": completion_text,
            "ok": after_hash != before_hash,
            "summary": summary or "Updated the harness.",
            "notes": notes,
            "attempts": 1,
            "error": None if after_hash != before_hash else "no_changes",
        }

    # --- tools ---------------------------------------------------------------
    def _execute_tool(self, call: dict, guard: WorkspaceGuard, *, label: str, state: dict) -> dict:
        name = call.get("name")
        args = call.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        if name == "list_dir":
            rel = str(args.get("path", "") or "")
            target = guard.path(rel) if rel else guard.root
            if not target.is_dir():
                return {"ok": False, "error": "not a directory"}
            entries = []
            for child in sorted(target.iterdir())[:MAX_LIST_ENTRIES]:
                if child.is_symlink():
                    continue
                entries.append(
                    {
                        "path": child.relative_to(guard.root).as_posix(),
                        "type": "dir" if child.is_dir() else "file",
                        "size": child.stat().st_size if child.is_file() else None,
                    }
                )
            return {"ok": True, "entries": entries}
        if name == "read_file":
            rel = str(args.get("path", ""))
            target = guard.path(rel, must_exist=True)
            limit = min(MAX_READ_BYTES, int(args.get("max_bytes", MAX_READ_BYTES) or MAX_READ_BYTES))
            data = target.read_bytes()[:limit]
            if is_binary(data):
                return {"ok": False, "error": "binary file"}
            return {
                "ok": True,
                "path": rel,
                "content": data.decode("utf-8", errors="replace"),
                "truncated": target.stat().st_size > limit,
            }
        if name == "write_file":
            rel = safe_rel(str(args.get("path", "")))
            content = str(args.get("content", ""))
            self._write_patch_files([{"path": rel, "content": content}], guard, state=state)
            return {"ok": True, "path": rel}
        if name == "apply_patch":
            rel = safe_rel(str(args.get("path", "")))
            patch = str(args.get("patch", ""))
            target = guard.path(rel, must_exist=True)
            text = target.read_text(encoding="utf-8", errors="replace")
            updated = _apply_hunks(text, patch, rel)
            self._write_patch_files([{"path": rel, "content": updated}], guard, state=state)
            return {"ok": True, "path": rel}
        return {"ok": False, "error": f"unknown tool {name!r}"}
