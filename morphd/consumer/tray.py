"""Runtime tray helper for the NPM/browser path.

The tray is optional and exists only while the host server is alive. It reads the host
token from the 0600 runtime file, never caches keys/session text, and exits on its own
when the host disconnects. All non-GUI decisions (singleton handoff, double-confirm,
badge gating, incognito payloads, watcher timing budget) live in module-level helpers so
they are unit-testable without pystray or a desktop session (FR-C17).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from .. import store as engine_store
from ..platform_support import require_windows
from .lifecycle import _live_tray_pid, _tray_pid_path, server_info
from .service import ConsumerService

# C.4.6: crash → tray gone within 5 s. The watcher liveness-checks the host every
# LIVENESS_INTERVAL_S; a refresh iteration gets at most REFRESH_BUDGET_S of wall time
# (each loopback HTTP call is additionally capped by a short per-call timeout), so a
# hung server cannot push the next liveness check past the 5 s contract bound.
LIVENESS_INTERVAL_S = 1.0
REFRESH_INTERVAL_S = 4.0
REFRESH_BUDGET_S = 3.0
HTTP_CALL_TIMEOUT_S = 1.5
SETTINGS_ROUTE = "#/learning"


def _http(home: Path, method: str, path: str, payload: dict | None = None, *, timeout: float = 5.0) -> dict | None:
    info = server_info(home)
    if not info:
        return None
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        str(info.get("base_url", "")).rstrip("/") + path,
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "X-Morphd-Host-Token": str(info.get("host_token", "")),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def acquire_tray_singleton(home: Path) -> bool:
    """J1: honor the same lock + live pid file the host auto-spawn path uses.

    A directly launched ``morphd tray`` / ``npx @harness2-morphd/tray`` must not stack a
    second tray icon next to the host-spawned one (§4.5 single-instance aggregation).
    """
    home = Path(home)
    (home / "runtime").mkdir(parents=True, exist_ok=True)
    try:
        with engine_store.file_lock(home / "runtime" / "tray.spawn.lock"):
            pid = _live_tray_pid(home)
            if pid is not None and pid != os.getpid():
                return False
            try:
                _tray_pid_path(home).write_text(str(os.getpid()), encoding="utf-8")
            except OSError:
                pass
            return True
    except Exception:
        # Lock infrastructure problems must not wedge the helper; fall back to running.
        return True


def release_tray_singleton(home: Path) -> None:
    try:
        pid_path = _tray_pid_path(home)
        if pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_path.unlink()
    except OSError:
        pass


def should_show_badge(cadence: dict | None, candidates: list | None) -> bool:
    """§4.5 badge gating: only when the user opted in AND a presented suggestion waits."""
    if not (cadence or {}).get("suggestion_badge"):
        return False
    return any(
        isinstance(item, dict) and item.get("id") and item.get("presented")
        for item in (candidates or [])
    )


def incognito_targets(status: dict | None, active_session: str) -> dict:
    """J3: the tray exposes explicit this-session and next-session incognito entries,
    each with its own cancel state (parity with the Electron tray menu)."""
    learning = (status or {}).get("learning") or {}
    sessions = learning.get("incognito_sessions") or []
    return {
        "this_session": bool(active_session),
        "this_active": bool(active_session) and active_session in set(sessions),
        "next_active": bool(learning.get("incognito_next")),
    }


class ConfirmGate:
    """Two-click confirmation window for the destructive tray action (§4.5)."""

    def __init__(self, window_seconds: float = 5.0):
        self.window_seconds = window_seconds
        self.armed_at: float | None = None

    def click(self, now: float | None = None) -> bool:
        """Return True only on the SECOND click inside the confirmation window."""
        now = time.monotonic() if now is None else now
        if self.armed_at is not None and now - self.armed_at <= self.window_seconds:
            self.armed_at = None
            return True
        self.armed_at = now
        return False


def request_shell_quit(home: Path) -> Path:
    """Stop learning and exit: write the quit marker the host loop polls.

    It touches only ``runtime/shell-quit``; host install records, sessions and settings
    are never modified here (undo is explicit in the UI).
    """
    marker = Path(home) / "runtime" / "shell-quit"
    marker.parent.mkdir(parents=True, exist_ok=True)
    engine_store.atomic_write_text(marker, engine_store.utc_now())
    try:
        os.chmod(marker, 0o600)
    except OSError:
        pass
    return marker


def settings_url(info: dict) -> str:
    """J2: the settings entry must land on the settings route, not the bare root."""
    base = str(info.get("url", info.get("base_url", "")))
    if "#" in base:
        return base
    return base.rstrip("/") + "/" + SETTINGS_ROUTE if not base.endswith("/") else base + SETTINGS_ROUTE


def _icon_image(*, badge: bool = False):
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=14, fill="#76B900", outline="#000000", width=5)
    draw.rounded_rectangle((18, 16, 46, 48), radius=8, fill="#000000")
    if badge:
        # A single small dot, never a number or a flashing/red badge.
        draw.ellipse((46, 6, 58, 18), fill="#76B900", outline="#000000", width=2)
    return image


def run_tray(home: Path) -> int:
    require_windows()
    try:
        settings = ConsumerService(home).settings_manager.load()
        if not settings.get("cadence", {}).get("tray_enabled", True):
            print("morphd tray: disabled in settings; using the browser UI only.", file=sys.stderr)
            return 0
    except Exception:
        pass
    if not acquire_tray_singleton(home):
        print("morphd tray: another tray is already running; exiting (single instance).", file=sys.stderr)
        return 0
    try:
        import pystray  # type: ignore
    except Exception:
        print(
            "morphd tray: optional pystray/Pillow dependencies are not installed; "
            "using the browser UI only. Install morphd[tray] for a tray helper.",
            file=sys.stderr,
        )
        release_tray_singleton(home)
        return 0
    info = server_info(home)
    if not info:
        print("morphd tray: no running host server; nothing to attach to.", file=sys.stderr)
        release_tray_singleton(home)
        return 0
    state = {
        "confirm_stop": 0.0,
        "text": "",
        "status": {},
        "active_session": "",
        "badge": False,
        "cadence": {},
    }
    stop_gate = ConfirmGate()

    def refresh_status(*, deadline: float | None = None) -> None:
        def budget(timeout: float) -> float:
            if deadline is None:
                return timeout
            return max(0.2, min(timeout, deadline - time.monotonic()))

        status = _http(home, "GET", "/api/status", timeout=budget(HTTP_CALL_TIMEOUT_S))
        state["status"] = status or {}
        learning = state["status"].get("learning") or {}
        current = (learning.get("active_sessions") or [{}])[0] or {}
        state["active_session"] = str(current.get("session_id") or "")
        settings = _http(home, "GET", "/api/settings", timeout=budget(HTTP_CALL_TIMEOUT_S)) or {}
        cadence = settings.get("cadence") or {}
        state["cadence"] = cadence
        badge = False
        if cadence.get("suggestion_badge") is True and (deadline is None or time.monotonic() < deadline):
            candidates = _http(home, "GET", "/api/candidates?state=needs_apply", timeout=budget(HTTP_CALL_TIMEOUT_S))
            badge = should_show_badge(cadence, candidates if isinstance(candidates, list) else [])
        state["badge"] = bool(badge)

    refresh_status(deadline=time.monotonic() + REFRESH_BUDGET_S)

    def status_label() -> str:
        status = state.get("status") or {}
        tray = (status.get("tray") or {}).get("status") or "not_connected"
        labels = {
            "learning": "学习中",
            "paused": "已暂停",
            "incognito": "本次隐身",
            "budget_exhausted": "预算用完",
            "needs_setup": "需要配置模型",
            "needs_attention": "需要处理",
            "model_error": "模型错误",
            "not_connected": "未连接宿主",
            "idle": "待命",
        }
        return labels.get(tray, "未连接宿主")

    def refresh_text() -> str:
        status = state.get("status") or {}
        budget = (status.get("budget") or {}).get("monthly") or {}
        return (
            f"harness2-morphd · {status_label()}\n"
            f"本月 ${float(budget.get('spent') or 0):.2f} / ${float(budget.get('limit') or 0):.2f}"
        )

    def open_ui(icon, item):
        webbrowser.open(str(info.get("url", info.get("base_url", ""))))

    def open_settings(icon, item):
        # J2: route to settings explicitly (parity with the Electron tray).
        webbrowser.open(settings_url(info))

    def call_pause(until: str):
        _http(home, "POST", "/api/learning/pause", {"until": until})
        refresh_status(deadline=time.monotonic() + REFRESH_BUDGET_S)
        icon.update_menu()

    def call_resume(icon=None, item=None):
        _http(home, "POST", "/api/learning/resume", {})
        refresh_status(deadline=time.monotonic() + REFRESH_BUDGET_S)
        icon.update_menu()

    def _incognito_targets():
        return incognito_targets(state.get("status"), state.get("active_session") or "")

    def incognito_this(icon, item):
        targets = _incognito_targets()
        active_session = state.get("active_session") or ""
        if not active_session:
            return
        state["text"] = "harness2-morphd · 正在切换本次会话隐身"
        _http(
            home,
            "POST",
            "/api/sessions/incognito",
            {"active": not targets["this_active"], "session_id": active_session},
        )
        refresh_status(deadline=time.monotonic() + REFRESH_BUDGET_S)
        icon.update_menu()

    def incognito_next(icon, item):
        targets = _incognito_targets()
        state["text"] = "harness2-morphd · 正在切换下个会话隐身"
        _http(home, "POST", "/api/sessions/incognito", {"active": not targets["next_active"]})
        refresh_status(deadline=time.monotonic() + REFRESH_BUDGET_S)
        icon.update_menu()

    def incognito_this_label(icon, item):
        targets = _incognito_targets()
        return "取消本次会话隐身" if targets["this_active"] else "本次会话隐身"

    def incognito_this_enabled(icon, item):
        return _incognito_targets()["this_session"]

    def incognito_next_label(icon, item):
        targets = _incognito_targets()
        return "取消下个会话隐身" if targets["next_active"] else "下个会话隐身"

    def quit_shell(icon, item):
        icon.stop()

    def stop_learning(icon, item):
        if not stop_gate.click():
            state["text"] = "harness2-morphd · 再次点击“停止学习并退出”确认"
            icon.update_menu()
            return
        request_shell_quit(home)
        icon.stop()

    def status_text(icon, item):
        refresh_status(deadline=time.monotonic() + REFRESH_BUDGET_S)
        state["text"] = refresh_text()
        return state["text"]

    def budget_label(icon, item):
        status = state.get("status") or {}
        budget = (status.get("budget") or {}).get("monthly") or {}
        return f"本月花费 ${float(budget.get('spent') or 0):.2f}"

    def host_menu():
        import pystray

        hosts = (state.get("status") or {}).get("hosts") or []
        items = [
            pystray.MenuItem(
                f"{item.get('label') or item.get('host')} · "
                f"{'已连接' if item.get('connected') else '未连接'}",
                lambda icon, entry: None,
                enabled=False,
            )
            for item in hosts
            if isinstance(item, dict)
        ]
        return pystray.Menu(*(items or [pystray.MenuItem("未连接宿主", lambda icon, entry: None, enabled=False)]))

    def build_menu():
        import pystray

        return pystray.Menu(
            pystray.MenuItem(lambda icon, item: refresh_text(), lambda icon, item: None, enabled=False),
            pystray.MenuItem("打开 harness2-morphd", open_ui, default=True),
            pystray.MenuItem("打开设置", open_settings),
            pystray.MenuItem("打开宿主（请在任务栏切换）", lambda icon, item: None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("状态", status_text, submenu=host_menu()),
            pystray.MenuItem(budget_label, lambda icon, item: None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("暂停 1 小时", lambda icon, item: call_pause("1h")),
            pystray.MenuItem("暂停 1 天", lambda icon, item: call_pause("1d")),
            pystray.MenuItem("暂停 1 周", lambda icon, item: call_pause("1w")),
            pystray.MenuItem("恢复学习", call_resume),
            pystray.MenuItem(incognito_this_label, incognito_this, enabled=incognito_this_enabled),
            pystray.MenuItem(incognito_next_label, incognito_next),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出托盘（宿主继续运行）", quit_shell),
            pystray.MenuItem("停止学习并退出（二次确认）", stop_learning),
        )

    icon = pystray.Icon("morphd", _icon_image(), refresh_text(), build_menu())
    stop = threading.Event()

    def watcher():
        # J4/C.4.6: liveness first, every iteration (a local file+pid check — it costs
        # nothing and bounds crash detection at LIVENESS_INTERVAL_S even if every HTTP
        # call hangs until its budget expires).
        next_refresh = 0.0
        while not stop.wait(LIVENESS_INTERVAL_S):
            current = server_info(home)
            if current is None:
                icon.stop()
                return
            now = time.monotonic()
            if now < next_refresh:
                continue
            refresh_status(deadline=now + REFRESH_BUDGET_S)
            next_refresh = time.monotonic() + REFRESH_INTERVAL_S
            try:
                icon.icon = _icon_image(badge=bool(state.get("badge")))
                icon.update_menu()
            except Exception:
                pass

    thread = threading.Thread(target=watcher, name="morphd-tray-watch", daemon=True)
    thread.start()
    try:
        icon.run()
    finally:
        stop.set()
        release_tray_singleton(home)
    return 0
