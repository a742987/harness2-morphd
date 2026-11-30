"""PRD v0.6 conformance tests: identity markers, server-side re-inspection, install schema."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from morphd.consumer import hosts as hosts_module
from morphd.consumer.errors import ConsumerError
from morphd.consumer.hosts import HostManager, package_identity_ok
from morphd.consumer.service import ConsumerService
from morphd.consumer.store import ConsumerStore

UNINSTALL_ROOT = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
CONFIG_ENV = {"dsh": "DSH_HOME", "claude-code": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}


class FakeKey:
    def __init__(self, hive: str, path: str):
        self.hive = hive
        self.path = path


class FakeWinreg:
    HKEY_CURRENT_USER = "HKEY_CURRENT_USER"
    HKEY_LOCAL_MACHINE = "HKEY_LOCAL_MACHINE"
    KEY_READ = 0x20019

    def __init__(self):
        self.nodes: dict[tuple[str, str], dict[str, object]] = {}

    @staticmethod
    def _path(path: str) -> str:
        return path.strip("\\").lower()

    def add_uninstall(self, hive: str, name: str, values: dict) -> None:
        full = self._path(f"{UNINSTALL_ROOT}\\{name}")
        parts = full.split("\\")
        for index in range(len(parts)):
            self.nodes.setdefault((hive, "\\".join(parts[: index + 1])), {})
        self.nodes[(hive, full)] = dict(values)

    def OpenKey(self, root, subkey, reserved=0, access=0):  # noqa: N802
        if isinstance(root, FakeKey):
            hive, base = root.hive, root.path
        else:
            hive, base = str(root), ""
        path = self._path(f"{base}\\{subkey}" if base else subkey)
        if not any(h == hive and (p == path or p.startswith(path + "\\")) for h, p in self.nodes):
            raise FileNotFoundError(path)
        return FakeKey(hive, path)

    def EnumKey(self, key, index):  # noqa: N802
        prefix = f"{key.path}\\" if key.path else ""
        children = sorted(
            {
                p[len(prefix) :].split("\\")[0]
                for h, p in self.nodes
                if h == key.hive and p.startswith(prefix) and p != key.path
            }
        )
        if index >= len(children):
            raise OSError("no more keys")
        return children[index]

    def QueryValueEx(self, key, name):  # noqa: N802
        for value_name, value in self.nodes.get((key.hive, key.path), {}).items():
            if value_name.lower() == name.lower():
                return value, 1
        raise FileNotFoundError(name)

    def CloseKey(self, key):  # noqa: N802
        return None


def _isolate(monkeypatch, tmp_path: Path) -> None:
    empty_path = tmp_path / "empty-path"
    empty_path.mkdir()
    appdata = tmp_path / "appdata"
    appdata.mkdir()
    monkeypatch.setenv("PATH", str(empty_path))
    monkeypatch.setenv("MORPHD_HOME", str(tmp_path / "morphd-home"))
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(appdata))
    # Never let discovery fall back to the real user home (~/.dsh, ~/.claude, ~/.codex).
    monkeypatch.setattr(
        hosts_module,
        "DEFAULT_CONFIG_DIR",
        {kind: [tmp_path / f"nohome-{kind}"] for kind in hosts_module.DEFAULT_CONFIG_DIR},
    )
    monkeypatch.setattr(hosts_module, "_common_bin_dirs", lambda: [])
    # CLAUDE.md: never fall back to the real registry in discovery tests.
    monkeypatch.setattr(hosts_module, "winreg", None, raising=False)
    monkeypatch.setattr(hosts_module, "host_running", lambda kind: False)


def _fake_host(path: Path, output: str, *, package: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        (
            "@echo off\r\n"
            f'if "%1"=="--version" (echo {output} & exit /b 0)\r\n'
            "exit /b 0\r\n"
        ).encode("utf-8")
    )
    if package:
        (path.parent / "package.json").write_text(
            json.dumps({"name": package, "version": "0.0.0"}), encoding="utf-8"
        )
    return path


def _dsh_config(tmp_path: Path, monkeypatch, *, structured: bool = True) -> Path:
    config = tmp_path / "dsh-config"
    config.mkdir(parents=True, exist_ok=True)
    if structured:
        (config / "profiles").mkdir(exist_ok=True)
    monkeypatch.setenv("DSH_HOME", str(config))
    return config


def _store(tmp_path: Path) -> ConsumerStore:
    return ConsumerStore(tmp_path / "home")


# --- D1: auto-discovery identity markers (C.3.7) ----------------------------------------


def test_discovery_requires_package_name_marker(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    impostor = _fake_host(tmp_path / "bin" / "dsh.cmd", "dsh 0.2.1")  # version lies
    config = _dsh_config(tmp_path, monkeypatch)
    registry = FakeWinreg()
    registry.add_uninstall(
        registry.HKEY_CURRENT_USER,
        "dsh",
        {"DisplayName": "dsh", "DisplayVersion": "0.2.1", "InstallLocation": str(impostor.parent)},
    )
    manager = HostManager(_store(tmp_path), registry=registry)

    [candidate] = [c for c in manager.discover(force=True) if c["kind"] == "dsh"]

    assert candidate["identity"] == "unknown"
    assert candidate["compatible"] is False
    assert candidate["status"] == "identity_unknown"
    assert "package" in candidate["reason"]
    # zero writes: nothing was added to the discovered config directory
    assert sorted(p.name for p in config.iterdir()) == ["profiles"]
    # with the right package.json the same executable becomes adaptable
    (impostor.parent / "package.json").write_text(
        json.dumps({"name": "@deepseek-ai/dsh", "version": "0.2.1"}), encoding="utf-8"
    )
    [fixed] = [c for c in HostManager(_store(tmp_path), registry=registry).discover(force=True)
               if c["kind"] == "dsh" and c["status"] != "identity_unknown"]
    assert fixed["compatible"] is True


def test_discovery_requires_config_structure_marker(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    exe = _fake_host(tmp_path / "bin" / "dsh.cmd", "dsh 0.2.1", package="@deepseek-ai/dsh")
    # an EXISTING directory that does not look like a dsh config (empty) → identity_unknown
    config = tmp_path / "lookalike"
    config.mkdir()
    monkeypatch.setenv("DSH_HOME", str(config))
    monkeypatch.setenv("PATH", str(exe.parent))

    [candidate] = [c for c in HostManager(_store(tmp_path)).discover(force=True) if c["kind"] == "dsh"]

    assert candidate["identity"] == "unknown"
    assert candidate["status"] == "identity_unknown"
    assert "config_structure" in candidate["reason"]


def test_missing_config_dir_keeps_config_missing_not_identity(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    _fake_host(tmp_path / "bin" / "dsh.cmd", "dsh 0.2.1", package="@deepseek-ai/dsh")
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "does-not-exist"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    [candidate] = [c for c in HostManager(_store(tmp_path)).discover(force=True) if c["kind"] == "dsh"]

    # A nonexistent dir is a configuration problem (repair path), not an impostor.
    assert candidate["identity"] == "dsh"
    assert candidate["status"] == "config_missing"


def test_package_identity_walks_up_and_finds_node_modules_layout(tmp_path):
    pkg_dir = tmp_path / "npm" / "node_modules" / "@deepseek-ai" / "dsh"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "package.json").write_text('{"name": "@deepseek-ai/dsh"}', encoding="utf-8")
    shim = tmp_path / "npm" / "node_modules" / ".bin" / "dsh.cmd"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_bytes(b"@echo off\r\n")
    assert package_identity_ok("dsh", shim) is True
    wrong = tmp_path / "other" / "dsh.cmd"
    wrong.parent.mkdir(parents=True, exist_ok=True)
    wrong.write_bytes(b"@echo off\r\n")
    (wrong.parent / "package.json").write_text('{"name": "some-impostor"}', encoding="utf-8")
    assert package_identity_ok("dsh", wrong) is False
    assert package_identity_ok("codex", wrong) is True  # marker only defined for dsh


# --- D2: adapt() re-inspects server-side --------------------------------------------------


def test_adapt_reinspects_and_ignores_tampered_client_flags(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    exe = _fake_host(tmp_path / "bin" / "dsh.cmd", "dsh 0.2.1", package="@deepseek-ai/dsh")
    _dsh_config(tmp_path, monkeypatch)
    store = _store(tmp_path)
    manager = HostManager(store)
    tampered = {
        "kind": "dsh",
        "executable": str(exe),
        "version": "0.2.1",
        "compatible": True,  # client claim
        "identity": "dsh",
        "config_dir": str(tmp_path / "dsh-config"),
        "id": "host_fake",
    }
    assert manager.adapt(dict(tampered), project_root=str(tmp_path / "proj"))["status"] in (
        "adapted",
        "beta",
    )
    manager.uninstall("dsh")

    # The executable was upgraded to an unsupported line AFTER discovery: the cached /
    # forged compatible=True must not bypass the zero-write guard at adapt time.
    exe.write_bytes(
        b'@echo off\r\nif "%1"=="--version" (echo dsh 9.9.9 & exit /b 0)\r\nexit /b 0\r\n'
    )
    hosts_root = store.home / "hosts"
    before = sorted(p.as_posix() for p in hosts_root.rglob("*"))
    with pytest.raises(ConsumerError) as excinfo:
        manager.adapt(dict(tampered))
    assert excinfo.value.code == "HOST_UNSUPPORTED"
    assert manager.record_for("dsh") is None
    assert sorted(p.as_posix() for p in hosts_root.rglob("*")) == before


def test_adapt_derives_version_from_fresh_probe(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    exe = _fake_host(tmp_path / "bin" / "dsh.cmd", "dsh 0.2.4", package="@deepseek-ai/dsh")
    _dsh_config(tmp_path, monkeypatch)
    manager = HostManager(_store(tmp_path))
    stale = {
        "kind": "dsh",
        "executable": str(exe),
        "version": "0.2.1",  # stale discovery cache
        "compatible": True,
        "identity": "dsh",
        "config_dir": str(tmp_path / "dsh-config"),
    }
    record = manager.adapt(dict(stale))
    assert record["version"] == "0.2.4", "record must carry the freshly inspected version"


# --- E1 / finding 17: InstallRecord schema completeness ---------------------------------


def test_install_record_carries_npm_package_and_stable_uninstall_token(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    exe = _fake_host(tmp_path / "bin" / "dsh.cmd", "dsh 0.2.1", package="@deepseek-ai/dsh")
    _dsh_config(tmp_path, monkeypatch)
    monkeypatch.setenv("MORPHD_NPM_PACKAGE", "@harness2-morphd/cli@0.6.0")
    manager = HostManager(_store(tmp_path))
    candidate = {
        "kind": "dsh",
        "executable": str(exe),
        "version": "0.2.1",
        "compatible": True,
        "identity": "dsh",
        "config_dir": str(tmp_path / "dsh-config"),
    }
    manager.adapt(dict(candidate))
    install = json.loads((manager.store.home / "install.json").read_text(encoding="utf-8"))
    assert install["npm_package"] == "@harness2-morphd/cli@0.6.0"
    token = install["uninstall_token"]
    assert isinstance(token, str) and len(token) >= 32
    manager.adapt(dict(candidate))
    second = json.loads((manager.store.home / "install.json").read_text(encoding="utf-8"))
    assert second["uninstall_token"] == token, "uninstall_token must be stable across re-adapt"
    assert second["npm_package"] == "@harness2-morphd/cli@0.6.0"
    # uninstall removes the host but keeps the document readable
    manager.uninstall("dsh")
    after = json.loads((manager.store.home / "install.json").read_text(encoding="utf-8"))
    assert after["uninstall_token"] == token


def test_portable_build_records_empty_npm_package(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.delenv("MORPHD_NPM_PACKAGE", raising=False)
    monkeypatch.delenv("npm_package_name", raising=False)
    name = Path(sys.executable).name  # python.exe → NOT portable → npm default
    assert HostManager._detect_npm_package() == (
        "" if name.lower().startswith(("morphd-engine", "harness2-morphd"))
        else f"@harness2-morphd/cli@{hosts_module.APP_VERSION}"
    )
    monkeypatch.setenv("MORPHD_NPM_PACKAGE", "explicit@1.2.3")
    assert HostManager._detect_npm_package() == "explicit@1.2.3"
    # a portable engine exe records the empty string (no npm provenance)
    monkeypatch.delenv("MORPHD_NPM_PACKAGE")
    monkeypatch.setattr(hosts_module.sys, "frozen", True, raising=False)
    assert HostManager._detect_npm_package() == ""


# --- finding 16: register_plugin honesty --------------------------------------------------


def test_register_plugin_flag_records_explicit_deviation_note(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    exe = _fake_host(tmp_path / "bin" / "dsh.cmd", "dsh 0.2.1", package="@deepseek-ai/dsh")
    _dsh_config(tmp_path, monkeypatch)
    manager = HostManager(_store(tmp_path))
    candidate = {
        "kind": "dsh",
        "executable": str(exe),
        "version": "0.2.1",
        "compatible": True,
        "identity": "dsh",
        "config_dir": str(tmp_path / "dsh-config"),
    }
    record = manager.adapt(dict(candidate), register_plugin=True)
    assert record["integration"] == "wrapper"
    assert "native plugin not yet supported; wrapper used" in record["notes"]


# --- finding 20: apply_tree file lock + in-lock pre-image re-verification -----------------


def test_apply_tree_reverifies_preimage_inside_the_lock(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    store = _store(tmp_path)
    manager = HostManager(store)
    project = tmp_path / "project"
    project.mkdir()
    target = project / "AGENTS.md"
    target.write_text("original\n", encoding="utf-8")
    install = store.read_json(store.install_path, default={})
    install["hosts"] = [
        {
            "id": "r1",
            "host": "dsh",
            "version": "0.2.1",
            "executable": str(tmp_path / "bin" / "dsh.cmd"),
            "config_dir": str(project),
            "project_root": str(project),
            "wrapper": str(tmp_path / "wrapper.cmd"),
            "integration": "wrapper",
            "status": "adapted",
        }
    ]
    store.write_json(store.install_path, install)
    from morphd import store as engine_store

    expected = engine_store.sha256_text("original\n")
    written = manager.apply_tree(
        "dsh",
        {"AGENTS.md": "updated\n"},
        project_root=str(project),
        expected_hashes={"AGENTS.md": expected},
    )
    assert written == ["AGENTS.md"] and target.read_text(encoding="utf-8") == "updated\n"

    with pytest.raises(ConsumerError) as excinfo:
        manager.apply_tree(
            "dsh",
            {"AGENTS.md": "conflict\n"},
            project_root=str(project),
            expected_hashes={"AGENTS.md": engine_store.sha256_text("original\n")},
        )
    assert excinfo.value.code == "APPLY_CONFLICT"
    assert target.read_text(encoding="utf-8") == "updated\n", "conflicting write must not land"

    # the write happens under the shared harness-apply lock
    lock_path = store.home / "runtime" / "harness-apply.lock"
    manager.apply_tree("dsh", {"AGENTS.md": "again\n"}, project_root=str(project))
    assert lock_path.exists()


# --- service aliases: temporary_key + manual_dir (findings 18/19) --------------------------


def test_provider_test_accepts_contract_temporary_key_alias(home, monkeypatch):
    service = ConsumerService(home)
    seen = {}

    def fake_test(provider_id, payload, temporary_key=None):
        seen["args"] = (provider_id, temporary_key)
        return {"ok": True}

    monkeypatch.setattr(service.providers, "test", fake_test)
    service.provider_test("p1", {"temporary_key": "sk-temp"})
    assert seen["args"] == ("p1", "sk-temp")
    service.provider_test("p1", {"api_key": "sk-legacy"})
    assert seen["args"] == ("p1", "sk-legacy")
    service.provider_test("p1", None)
    assert seen["args"] == ("p1", None)


def test_hosts_adapt_accepts_manual_dir_alias(home, monkeypatch):
    service = ConsumerService(home)
    captured = {}

    def fake_validate_manual(kind, *, install_path, config_path=None, project_root=None):
        captured.update(kind=kind, install_path=install_path)
        return {"kind": kind, "compatible": False, "manual": True}

    monkeypatch.setattr(service.hosts, "validate_manual", fake_validate_manual)
    with pytest.raises(ConsumerError):  # compatible False → HOST_UNSUPPORTED, no writes
        service.hosts_adapt(
            {"kind": "dsh", "manual_dir": "C:/hosts/dsh", "confirm": True}, confirm=True
        )
    assert captured == {"kind": "dsh", "install_path": "C:/hosts/dsh"}


# --- finding 9: Claude hook adapt → SessionEnd → dedupe (fake claude) ----------------------


def _fake_claude(tmp_path: Path, monkeypatch) -> Path:
    bin_dir = tmp_path / "claude-bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude.cmd"
    exe.write_bytes(
        b'@echo off\r\nif "%1"=="--version" (echo claude 2.1.302-fake & exit /b 0)\r\nexit /b 0\r\n'
    )
    config = tmp_path / "claude-home"
    config.mkdir()
    (config / "settings.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    return exe


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MORPHD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MORPHD_VAULT_PASSPHRASE", "test-passphrase")
    monkeypatch.setattr("morphd.consumer.hosts.host_running", lambda kind: False)
    monkeypatch.setattr("morphd.consumer.keychain._keyring_available", lambda: False)
    return tmp_path / "home"


def test_claude_adapt_installs_hook_and_session_end_pipeline_dedupes(home, tmp_path, monkeypatch):
    exe = _fake_claude(tmp_path, monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    (project / "CLAUDE.md").write_text("# Claude\n", encoding="utf-8")
    service = ConsumerService(home)
    candidate = service.hosts.validate_manual("claude-code", install_path=str(exe))
    record = service.hosts_adapt({"candidate": candidate, "project_root": str(project)}, confirm=True)
    assert record["integration"] == "hook" and record["status"] == "adapted"
    hook_file = project / ".claude" / "settings.local.json"
    assert hook_file.is_file()
    hook_payload = json.loads(hook_file.read_text(encoding="utf-8"))
    commands = json.dumps(hook_payload)
    # JSON escaping doubles the Windows path backslashes; compare against the encoded form
    assert "host" in commands and "event" in commands
    assert str(service.store.home).replace("\\", "\\\\") in commands

    # A real SessionEnd event through the fast intake path, then its duplicate.
    events = tmp_path / "transcript.jsonl"
    events.write_text(
        "\n".join(
            json.dumps(row)
            for row in [
                {"type": "user", "session_id": "sess-hook", "cwd": str(project),
                 "timestamp": "2026-10-22T10:00:00Z", "message": {"content": "Fix the build"}},
                {"type": "result", "session_id": "sess-hook", "subtype": "success",
                 "is_error": False, "timestamp": "2026-10-22T10:01:00Z",
                 "usage": {"input_tokens": 2, "output_tokens": 1}},
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    payload = {
        "host": "claude-code",
        "session_id": "sess-hook",
        "events_path": str(events),
        "workspace": str(project),
        "project_root": str(project),
    }
    first = service.session_end(payload)
    second = service.session_end(payload)
    assert first["queued"] is True
    assert second["deduplicated"] is True and second["job_id"] == first["job_id"]
    assert len(service.store.list_records("jobs")) == 1
    # worker completes the deferred ingest and the hook-derived end reason is preserved
    service.jobs.analyzer.run = lambda *a, **k: {"state": "noop", "reason": "no_signal", "cost_usd": 0.0}
    service.jobs._run(first["job_id"])
    done = service.store.read_record("sessions", "sess-hook")
    assert done["ingest_state"] == "recorded" and done["end_reason"] == "completed"

    # uninstall restores the pre-adapt state (hook file removed: we created it)
    result = service.host_uninstall("claude-code", confirm=True)
    assert result["ok"] is True
    assert not hook_file.exists()
    assert service.hosts.record_for("claude-code") is None


def test_normalize_hook_payload_forwards_crash_hints():
    from morphd.consumer.lifecycle import normalize_hook_payload

    payload = normalize_hook_payload(
        "claude-code",
        {
            "transcript_path": "C:/t.jsonl",
            "session_id": "s1",
            "cwd": "C:/p",
            "exit_code": 139,
            "reason": "error",
        },
    )
    assert payload["events_path"] == "C:/t.jsonl"
    assert payload["end_reason"] == "error"
    assert payload["exit_code"] == 139
