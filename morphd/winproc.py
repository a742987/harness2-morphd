"""Windows process invocation helpers shared by hosts and runtime adapters."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def command_line(executable: str | Path, args: list[str]) -> list[str]:
    """Return argv that can launch .exe, .cmd or .bat hosts without shell=True."""
    exe = str(executable)
    if exe.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", exe, *args]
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


def pid_alive(pid: int | str | None, *, image_hint: str | None = None) -> bool:
    """Return whether a process id is still running without sending a signal.

    ``image_hint`` guards against Windows PID REUSE: a crashed host leaves its
    ``workers/<pid>.json`` behind, and once the OS recycles that pid for an unrelated
    process, bare liveness would count it as a live worker forever (permanently blocking
    primary election). With a hint, the recorded image name must also match.
    """
    try:
        value = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", f"PID eq {value}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            stdout = proc.stdout or ""
            if str(value) not in stdout:
                return False
            if image_hint:
                hint = str(image_hint).lower()
                for line in stdout.splitlines():
                    columns = line.split('","')
                    if len(columns) >= 2 and columns[1].strip() == str(value):
                        return columns[0].strip().lower() == hint
                return False
            return True
        except (OSError, subprocess.TimeoutExpired):
            return False
    try:
        os.kill(value, 0)
        return True
    except OSError:
        return False
