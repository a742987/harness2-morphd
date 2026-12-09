"""Versioned, atomic local storage for consumer records.

The on-disk layout follows PRD C.4.2. Every record carries a top-level ``version`` and is
written with an atomic replace. Unknown fields are preserved when a record is updated.

C.4.2 "默认仅当前用户可读" is enforced per platform: POSIX mode bits (0700/0600) where
they are authoritative, and an NTFS DACL via ``icacls`` on Windows — ``os.chmod`` on
Windows only toggles the read-only bit and never restricts ACLs. Enforcement is
best-effort and its outcome is recorded honestly (exFAT/FAT media such as the portable
mode's USB stick cannot store NTFS ACLs).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .. import sanitize
from .. import store as engine_store
from . import migrations
from .errors import StoreError

RECORD_DIRS = (
    "projects",
    "sessions",
    "jobs",
    "candidates",
    "diffs",
    "snapshots",
    "logs",
    "exports",
    "spool",
    "runtime",
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ROTATED_LOG_KEEP = 5
_LOG_ROTATE_BYTES = 100 * 1024 * 1024
_ACL_MARKER = "runtime/permissions.json"
# Grantees that make a directory readable beyond the current user; SYSTEM/Administrators
# are always acceptable (OS maintenance), but broad group grants are not.
_BROAD_ACE_GRANTEES = (
    "everyone",
    "authenticated users",
    "nt authority\\authenticated users",
    "builtin\\users",
    "domain users",
    "nt authority\\interactive",
)


def _chmod_private(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _no_window_flags() -> int:
    # subprocess must never flash a console window (create_no_window on Windows).
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_icacls(args: list[str]) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["icacls", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
            creationflags=_no_window_flags(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _broad_ace_grantees(icacls_output: str) -> list[str]:
    """Parse `icacls <dir>` output; return broad grantees that can read the tree."""
    broad: list[str] = []
    for line in icacls_output.splitlines():
        stripped = line.strip()
        if "(" not in stripped:
            continue  # header/summary lines ("Successfully processed …") carry no ACEs
        grantee = stripped.split("(", 1)[0].strip().rstrip(":")
        if not grantee:
            continue
        lowered = grantee.lower()
        if any(lowered == g or lowered.endswith("\\" + g.split("\\")[-1]) for g in _BROAD_ACE_GRANTEES):
            broad.append(grantee)
    return broad


def _enforce_windows_acl(home: Path) -> dict:
    """Restrict the data directory DACL to the current user (best effort, once)."""
    if os.name != "nt":
        return {"status": "skipped", "detail": "非 Windows 平台：使用 POSIX 0700/0600 权限位。", "ok": None}
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if not user:
        return {"status": "unknown", "detail": "无法确定当前用户名，未强制 ACL。", "ok": None}
    result = _run_icacls(
        [str(home), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F"]
    )
    if result is None:
        return {"status": "unknown", "detail": "icacls 不可用或被拒绝，权限状态未验证。", "ok": None}
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode == 0 and "successfully processed 1 file" in output.lower():
        return {"status": "enforced", "detail": f"NTFS ACL 已限制为仅 {user} 可访问（icacls）。", "ok": True}
    # exFAT/FAT targets (portable mode on a USB stick) cannot store ACLs; report honestly.
    return {
        "status": "unsupported",
        "detail": "icacls 未能设置 ACL（目标文件系统可能不支持 NTFS ACL，例如 exFAT/U 盘）。",
        "ok": False,
    }


def _probe_windows_acl(home: Path) -> dict:
    if os.name != "nt":
        try:
            mode = home.stat().st_mode & 0o777
            return {
                "ok": (mode & 0o077) == 0,
                "detail": f"POSIX 权限位 {oct(mode)}",
            }
        except OSError:
            return {"ok": None, "detail": "无法读取权限位。"}
    result = _run_icacls([str(home)])
    if result is None or result.returncode != 0:
        return {"ok": None, "detail": "无法查询 ACL（icacls 不可用或文件系统不支持）；权限状态未知。"}
    broad = _broad_ace_grantees(result.stdout or "")
    if broad:
        return {
            "ok": False,
            "detail": "目录 ACL 包含宽泛授权：" + ", ".join(sorted(set(broad))[:4]),
        }
    return {"ok": True, "detail": "NTFS DACL 仅授权当前用户（及系统/管理员）。"}


def _tail_jsonl(path: Path, count: int, *, chunk_bytes: int = 64 * 1024, max_bytes: int = 4 * 1024 * 1024) -> list[dict]:
    """Parse only the last ``count`` JSONL records.

    ``events.jsonl`` may grow to the 100 MB rotation threshold; reading and parsing the
    whole file on every diagnostics/status refresh was a multi-megabyte I/O spike. Seek
    from the end in chunks until enough newlines are collected.
    """
    records: list[dict] = []
    try:
        with open(path, "rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            if size <= 0:
                return []
            block = b""
            position = size
            while position > 0 and block.count(b"\n") <= count and size - position < max_bytes:
                read = min(chunk_bytes, position)
                position -= read
                fh.seek(position)
                block = fh.read(read) + block
    except OSError:
        return []
    lines = block.split(b"\n")
    if position > 0:
        lines = lines[1:]  # first line may be cut mid-record
    for raw in reversed(lines):
        raw = raw.strip()
        if not raw:
            continue
        try:
            item = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        if isinstance(item, dict):
            records.append(item)
            if len(records) >= count:
                break
    records.reverse()
    return records


class ConsumerStore:
    """Filesystem store rooted at ``~/.morphd`` (or ``MORPHD_HOME``)."""

    def __init__(self, home: Path):
        self.home = Path(home).expanduser().resolve()
        self.config_path = self.home / "config.json"
        self.providers_path = self.home / "providers.json"
        self.install_path = self.home / "install.json"
        self.runtime_state_path = self.home / "state.json"
        self.budget_journal = self.home / "_budget" / "consumer.jsonl"
        self.last_migration_report: migrations.MigrationReport | None = None
        self._disk_cache: tuple[float, dict] | None = None
        self.ensure()

    def ensure(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        _chmod_private(self.home, 0o700)
        for name in RECORD_DIRS:
            path = self.home / name
            path.mkdir(parents=True, exist_ok=True)
            _chmod_private(path, 0o700)
        (self.home / "_budget").mkdir(parents=True, exist_ok=True)
        _chmod_private(self.home / "_budget", 0o700)
        self._enforce_private_acl()
        self.run_migrations()

    def _enforce_private_acl(self) -> None:
        """Run icacls enforcement once per data directory; remember the outcome.

        C.4.2: on Windows the mode bits are decorative — the only thing that actually
        restricts reads is the DACL. Enforcement is best-effort (portable mode may sit on
        exFAT where NTFS ACLs cannot be stored) and the recorded result is surfaced by
        diagnostics instead of being hidden behind an unconditional green check.
        """
        if os.name != "nt":
            return
        marker = self.home / _ACL_MARKER
        try:
            if marker.is_file() and engine_store.read_json(marker) is not None:
                return
        except OSError:
            pass
        outcome = _enforce_windows_acl(self.home)
        payload = {"version": 1, "at": engine_store.utc_now(), **outcome}
        try:
            engine_store.atomic_write_json(marker, payload)
            _chmod_private(marker, 0o600)
        except OSError:
            pass
        try:
            self.append_log(
                "storage_acl_enforced",
                status=outcome.get("status"),
                detail=outcome.get("detail"),
            )
        except OSError:
            pass

    def run_migrations(self) -> migrations.MigrationReport:
        """Bring existing data files to ``CURRENT_VERSION``; safe to call repeatedly."""
        report = migrations.run_migrations(self.home)
        self.last_migration_report = report
        for issue in (*report.warnings, *report.errors):
            try:
                self.append_log(
                    "migration_warning",
                    path=issue.get("path"),
                    reason=issue.get("reason"),
                )
            except OSError:
                pass
        return report

    # --- generic JSON ---------------------------------------------------------
    def read_json(self, path: Path, default=None):
        payload = engine_store.read_json(Path(path), default=None)
        return default if payload is None else payload

    def write_json(self, path: Path, payload) -> Path:
        path = Path(path)
        if not isinstance(payload, dict):
            raise StoreError("stored records must be JSON objects")
        if "version" not in payload:
            payload = {**payload, "version": migrations.CURRENT_VERSION}
        engine_store.atomic_write_json(path, payload)
        _chmod_private(path, 0o600)
        return path

    def read_record(self, collection: str, record_id: str, default=None):
        return self.read_json(self.record_path(collection, record_id), default)

    def write_record(self, collection: str, record_id: str, payload: dict) -> Path:
        return self.write_json(self.record_path(collection, record_id), payload)

    def delete_record(self, collection: str, record_id: str) -> None:
        path = self.record_path(collection, record_id)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise StoreError(f"cannot delete {path}: {exc}") from exc

    def record_path(self, collection: str, record_id: str) -> Path:
        if collection not in RECORD_DIRS:
            raise StoreError(f"unknown record collection {collection!r}")
        if not _ID_RE.match(str(record_id)):
            raise StoreError(f"unsafe record id {record_id!r}")
        return self.home / collection / f"{record_id}.json"

    def list_records(self, collection: str, *, limit: int | None = None) -> list[dict]:
        if collection not in RECORD_DIRS:
            raise StoreError(f"unknown record collection {collection!r}")
        root = self.home / collection
        records: list[dict] = []

        def _mtime(path: Path) -> float:
            # A concurrent delete_scope/retention sweep can unlink a record between
            # glob() and the sort key — an unguarded .stat() used to crash every reader.
            try:
                return path.stat().st_mtime
            except OSError:
                return 0.0

        cap = None if limit is None else max(0, int(limit))
        if cap == 0:
            return []
        for path in sorted(root.glob("*.json"), key=_mtime, reverse=True):
            if collection == "snapshots" and path.parent != root:
                continue
            payload = engine_store.read_json(path)
            if isinstance(payload, dict):
                payload.setdefault("id", path.stem)
                records.append(payload)
                if cap is not None and len(records) >= cap:
                    break
        return records

    def delete_collection(self, collection: str) -> int:
        if collection not in RECORD_DIRS:
            raise StoreError(f"unknown record collection {collection!r}")
        count = 0
        for path in sorted((self.home / collection).glob("*.json"), reverse=True):
            try:
                path.unlink()
                count += 1
            except OSError:
                pass
        return count

    # --- locks / logs ---------------------------------------------------------
    @contextmanager
    def lock(self, name: str) -> Iterator[None]:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", name)
        with engine_store.file_lock(self.home / "runtime" / f"{safe}.lock"):
            yield

    @staticmethod
    def _redact_field_value(value):
        """PRD §8.5: log fields are redacted — str(exc) call sites can carry secrets."""
        if isinstance(value, str):
            cleaned, _labels = sanitize.redact_text(value)
            return cleaned
        if isinstance(value, dict):
            return {k: ConsumerStore._redact_field_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [ConsumerStore._redact_field_value(v) for v in value]
        return value

    def append_log(self, event: str, **fields) -> None:
        logs = self.home / "logs" / "events.jsonl"
        logs.parent.mkdir(parents=True, exist_ok=True)
        try:
            if logs.exists() and logs.stat().st_size > _LOG_ROTATE_BYTES:
                rotated = logs.with_name(f"events.{engine_store.utc_stamp()}.jsonl")
                os.replace(logs, rotated)
                # Rolling cap: rotation alone keeps every historical file forever.
                for old in sorted(logs.parent.glob("events.*.jsonl"))[:-_ROTATED_LOG_KEEP]:
                    try:
                        old.unlink()
                    except OSError:
                        pass
        except OSError:
            pass
        payload = {"at": engine_store.utc_now(), "event": event}
        payload.update(
            {
                k: self._redact_field_value(v)
                for k, v in fields.items()
                if v is not None
            }
        )
        engine_store.append_jsonl(logs, payload)
        _chmod_private(logs, 0o600)

    def log_tail(self, lines: int = 80) -> list[dict]:
        return _tail_jsonl(self.home / "logs" / "events.jsonl", max(1, int(lines)))

    # --- metadata -------------------------------------------------------------
    def disk_usage(self, *, ttl_s: float = 60.0) -> dict:
        # /api/diagnostics is polled while the UI is open; walking every session
        # workspace on each poll can mean tens of thousands of stat calls.
        now = time.monotonic()
        if self._disk_cache is not None and now - self._disk_cache[0] < ttl_s:
            return dict(self._disk_cache[1])
        total = 0
        files = 0
        for root, _dirs, names in os.walk(self.home):
            for name in names:
                path = Path(root) / name
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    total += path.stat().st_size
                    files += 1
                except OSError:
                    continue
        payload = {"bytes": total, "files": files}
        self._disk_cache = (now, dict(payload))
        return payload

    def invalidate_metadata_caches(self) -> None:
        self._disk_cache = None

    def cleanup_temp(self, *, age_seconds: int = 86400) -> int:
        removed = 0
        cutoff = time.time() - age_seconds
        for root, _dirs, names in os.walk(self.home):
            for name in names:
                if not name.endswith(".tmp"):
                    continue
                path = Path(root) / name
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                        removed += 1
                except OSError:
                    continue
        return removed

    def permissions_status(self) -> dict:
        """Probe the real protection state instead of trusting the mode bits.

        Returns ``{"ok": True|False|None, "detail": str}`` — ``None`` means "could not
        verify" (no icacls, exotic filesystem), which diagnostics must surface as unknown
        rather than as a green check (C.4.2 / PRD §8.5). The probe stays uncached so a
        permission change is reflected on the next diagnostics refresh; only the much
        heavier disk walk is cached.
        """
        if not self.home.is_dir():
            return {"ok": False, "detail": "数据目录不存在。"}
        probe = _probe_windows_acl(self.home)
        marker = None
        try:
            stored = engine_store.read_json(self.home / _ACL_MARKER)
            marker = stored if isinstance(stored, dict) else None
        except OSError:
            marker = None
        detail = str(probe.get("detail") or "")
        if marker:
            detail = f"{detail} · 初始化时：{marker.get('detail')}" if detail else str(marker.get("detail"))
        return {"ok": probe.get("ok"), "detail": detail}

    def permissions_ok(self) -> bool:
        # Unknown is reported as "not ok" so the UI shows "需要检查" rather than a
        # fabricated pass (audit: the old stub returned True unconditionally).
        return self.permissions_status().get("ok") is True
