"""Windows process invocation helpers shared by hosts and runtime adapters."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_CMD_SAFE_ARG = re.compile(r"^[A-Za-z0-9_./:\\@+=,%~-]+$")


def _quote_cmd_arg(value: object) -> str:
    # Simple flags/paths stay bare: batch shims often compare `%1` to `--version`, and a
    # quoted `%1` includes the quotes. Anything with cmd metacharacters or whitespace is
    # quoted (doubled internal quotes), which is what stops &, |, <, >, ^, ( and ) from
    # executing as a second command.
    text = str(value)
    if text and _CMD_SAFE_ARG.fullmatch(text):
        return text
    return '"' + text.replace('"', '""') + '"'


def command_line(executable: str | Path, args: list[str]) -> list[str] | str:
    """Return argv that can launch .exe, .cmd or .bat hosts without shell=True.

    For .cmd/.bat, ``cmd.exe /c`` interprets the remainder as a command line even when
    Popen is called with a list. list2cmdline only quotes whitespace, so an instruction
    containing ``build&calc`` was executed by cmd instead of being passed as one argument.
    The returned string is handed to CreateProcess verbatim; simple flags stay bare so
    batch shims can compare ``%1``, while metacharacter-bearing arguments are quoted.
    """
    exe = str(executable)
    if exe.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        inner = " ".join(_quote_cmd_arg(part) for part in [exe, *args])
        return f'"{comspec}" /v:off /d /s /c "{inner}"'
    return [exe, *args]


class CompletedProcess:
    """Minimal result object so callers can drop in for subprocess.run()."""

    def __init__(self, args, returncode: int):
        self.args = args
        self.returncode = returncode


def run_argv(
    argv,
    *,
    cwd=None,
    env=None,
    stdin_data=None,
    stdout=None,
    stderr=None,
    timeout=None,
    text=False,
    encoding=None,
):
    """subprocess.run() replacement that TREE-KILLS on timeout.

    ``subprocess.run(timeout=...)`` kills only the DIRECT child on expiry. On Windows a
    host is launched via ``cmd.exe /d /s /c host.cmd`` (see command_line), so the real
    host process — and everything it spawned — survives as an orphan that keeps writing
    to the workspace and consuming the user's session. That violates both the runtime
    sandbox contract and the "no persistence beyond the host" rule. This wrapper
    terminates the full process tree via taskkill before re-raising TimeoutExpired.
    """
    popen_kwargs: dict = {"cwd": cwd, "env": env, "stdout": stdout, "stderr": stderr}
    if stdin_data is not None:
        popen_kwargs["stdin"] = subprocess.PIPE
    if text:
        popen_kwargs["text"] = True
    if encoding is not None:
        popen_kwargs["encoding"] = encoding
        popen_kwargs["errors"] = "replace"
    proc = subprocess.Popen(argv, **popen_kwargs)
    try:
        proc.communicate(input=stdin_data, timeout=timeout)
    except subprocess.TimeoutExpired:
        terminate_pid(proc.pid, tree=True)
        try:
            proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate()
            except (OSError, ValueError):
                pass
        raise
    return CompletedProcess(argv, proc.returncode)


def terminate_pid(pid: int | str | None, *, tree: bool = True) -> bool:
    """Terminate a process started by morphd, never an arbitrary user process."""
    try:
        value = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":
        command = ["taskkill", "/PID", str(value)]
        if tree:
            command.append("/T")
        command.append("/F")
        try:
            proc = subprocess.run(
                command, capture_output=True, text=True, timeout=15, check=False
            )
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    try:
        os.kill(value, 15)
        return True
    except OSError:
        return False


def _pid_alive_windows(pid: int, image_hint: str | None) -> bool | None:
    """ctypes liveness check; ``None`` means the API was unavailable and the caller
    should fall back to ``tasklist``."""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        # PROCESS_QUERY_LIMITED_INFORMATION works for processes at the same integrity
        # level without needing PROCESS_VM_READ or debug privileges.
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            # ERROR_INVALID_PARAMETER means the pid no longer exists. Access denied means
            # the process exists but belongs to another security context: without an image
            # hint it is alive, with one we cannot verify identity and must not let a
            # recycled pid block worker election forever.
            return False if error == 87 else (not image_hint)
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            if code.value == 259:  # STILL_ACTIVE
                if not image_hint:
                    return True
                size = wintypes.DWORD(32768)
                buffer = ctypes.create_unicode_buffer(size.value)
                if not kernel32.QueryFullProcessImageNameW(
                    handle, 0, buffer, ctypes.byref(size)
                ):
                    return False
                return os.path.basename(buffer.value).lower() == str(image_hint).lower()
            return False
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, OSError, ValueError):
        return None


def _pid_alive_tasklist(pid: int, image_hint: str | None) -> bool:
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        stdout = proc.stdout or ""
        if str(pid) not in stdout:
            return False
        if image_hint:
            hint = str(image_hint).lower()
            for line in stdout.splitlines():
                columns = line.split('","')
                if len(columns) >= 2 and columns[1].strip() == str(pid):
                    return columns[0].strip().lower() == hint
            return False
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def pid_alive(pid: int | str | None, *, image_hint: str | None = None) -> bool:
    """Return whether a process id is still running without sending a signal.

    ``image_hint`` guards against Windows PID REUSE: a crashed host leaves its
    ``workers/<pid>.json`` behind, and once the OS recycles that pid for an unrelated
    process, bare liveness would count it as a live worker forever (permanently blocking
    primary election). With a hint, the recorded image name must also match.

    Uses ``OpenProcess`` directly instead of spawning ``tasklist``: status polling and the
    worker supervisor call this several times per second, and a subprocess per check was
    a measurable CPU cost.
    """
    try:
        value = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":
        result = _pid_alive_windows(value, image_hint)
        if result is not None:
            return result
        return _pid_alive_tasklist(value, image_hint)
    try:
        os.kill(value, 0)
        return True
    except OSError:
        return False
