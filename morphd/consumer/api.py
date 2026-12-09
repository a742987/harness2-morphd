"""Loopback-only HTTP API and static Web UI server."""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .. import store as engine_store
from . import API_VERSION, APP_VERSION
from .errors import ConsumerError, StoreError
from .privacy import import_bundle
from .service import ConsumerService
from .settings import effective_settings

MAX_BODY = 5 * 1024 * 1024
# Match the cookie Max-Age in _exchange; a session that outlives its cookie is dead
# weight, and the dict was previously never pruned for the life of the process.
SESSION_TTL_S = 12 * 3600
MAX_SESSIONS = 64
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _ui_root() -> Path:
    return Path(__file__).resolve().parent / "webui"


def _confirmed(payload: dict) -> bool:
    if payload.get("confirm") is not True:
        raise ConsumerError("INVALID_REQUEST", "这个操作需要再次确认。", "勾选确认后重试。")
    return True


def _learning_settings(service: ConsumerService) -> dict:
    """C.4.3: pause/resume/vacation respond with the Settings object (+_runtime sidecar)."""
    payload = service.get_settings()
    state = service.attention.state()
    runtime = dict(payload.get("_runtime") or {})
    runtime["last_vacation_skipped"] = int(state.get("last_vacation_skipped", 0) or 0)
    payload["_runtime"] = runtime
    return payload


def _preview_response(preview: dict) -> dict:
    """C.4.3: POST /api/privacy/preview → {payload, redactions} (labels list at top level)."""
    redactions = preview.get("redactions") or {}
    text_labels = set(redactions.get("text") or [])
    for turn in preview.get("user_turns") or []:
        text_labels.update(turn.get("redactions") or [])
    labels: list[str] = []
    if text_labels:
        labels.append("turns/trajectory: " + ", ".join(sorted(text_labels)))
    for item in redactions.get("files") or []:
        labels.append(f"{item.get('path')}: " + ", ".join(item.get("labels") or []))
    return {"payload": preview, "redactions": labels}


def _newest_server(root: Path) -> dict | None:
    from .. import winproc

    candidates = []
    if root.is_dir():
        for path in root.glob("*.json"):
            info = engine_store.read_json(path)
            if not isinstance(info, dict):
                continue
            if not winproc.pid_alive(info.get("pid")):
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            candidates.append(info)
    if not candidates:
        return None
    return max(candidates, key=lambda item: str(item.get("started_at") or ""))


def _loopback_origin(origin: str | None, port: int) -> bool:
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS and parsed.port == port


class _ApiServer(ThreadingHTTPServer):
    # The dashboard fires ten requests in parallel on refresh; the stdlib default backlog
    # of 5 can reset connections on a busy loopback queue.
    request_queue_size = 32
    daemon_threads = True


class LocalServer:
    def __init__(self, service: ConsumerService, *, port: int = 0):
        self.service = service
        self.port = port
        self.bootstrap_token = secrets.token_urlsafe(32)
        self.host_token = secrets.token_urlsafe(32)
        self._sessions: dict[str, dict] = {}
        self._lock = threading.Lock()
        self.httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.started_at = engine_store.utc_now()

    @property
    def url(self) -> str:
        port = self.httpd.server_address[1] if self.httpd else self.port
        return f"http://127.0.0.1:{port}/#bootstrap={self.bootstrap_token}"

    @property
    def base_url(self) -> str:
        port = self.httpd.server_address[1] if self.httpd else self.port
        return f"http://127.0.0.1:{port}"

    def start(self) -> str:
        server_ref = self

        class Handler(ApiHandler):
            pass

        Handler.server_ref = server_ref
        self.httpd = _ApiServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="morphd-api", daemon=True)
        self._thread.start()
        runtime = self.service.store.home / "runtime"
        servers = runtime / "servers"
        servers.mkdir(parents=True, exist_ok=True)
        info = {
            "version": 1,
            "app_version": self.service.status().get("app_version"),
            "api_version": API_VERSION,
            "port": self.httpd.server_address[1],
            "url": self.url,
            "base_url": self.base_url,
            "host_token": self.host_token,
            "pid": os.getpid(),
            "started_at": self.started_at,
        }
        self._server_file = servers / f"{os.getpid()}-{self.httpd.server_address[1]}.json"
        engine_store.atomic_write_json(self._server_file, info)
        try:
            os.chmod(self._server_file, 0o600)
        except OSError:
            pass
        engine_store.atomic_write_json(runtime / "server.json", info)
        try:
            os.chmod(runtime / "server.json", 0o600)
        except OSError:
            pass
        self.service.store.append_log("api_started", port=self.httpd.server_address[1])
        return self.url

    def stop(self) -> None:
        own_url = self.url if self.httpd else ""
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        runtime = self.service.store.home / "runtime"
        own = getattr(self, "_server_file", None)
        if own is not None:
            try:
                Path(own).unlink()
            except FileNotFoundError:
                pass
        pointer = runtime / "server.json"
        current = engine_store.read_json(pointer)
        if isinstance(current, dict) and own_url and current.get("url") == own_url:
            replacement = _newest_server(runtime / "servers")
            if replacement is not None:
                engine_store.atomic_write_json(pointer, replacement)
            else:
                try:
                    pointer.unlink()
                except FileNotFoundError:
                    pass
        self.service.store.append_log("api_stopped")

    def check_bootstrap(self, token: str) -> bool:
        return hmac.compare_digest(str(token or ""), self.bootstrap_token)

    def _prune_sessions(self, now: float) -> None:
        expired = [
            key for key, value in self._sessions.items() if now - float(value.get("at", 0)) > SESSION_TTL_S
        ]
        for key in expired:
            self._sessions.pop(key, None)
        if len(self._sessions) >= MAX_SESSIONS:
            oldest = sorted(self._sessions.items(), key=lambda item: float(item[1].get("at", 0)))
            for key, _value in oldest[: len(self._sessions) - MAX_SESSIONS + 1]:
                self._sessions.pop(key, None)

    def new_session(self) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._prune_sessions(now)
            self._sessions[token] = {"csrf": csrf, "at": now}
        return token, csrf

    def session(self, token: str | None) -> dict | None:
        if not token:
            return None
        now = time.time()
        with self._lock:
            value = self._sessions.get(token)
            if value is None:
                return None
            if now - float(value.get("at", 0)) > SESSION_TTL_S:
                self._sessions.pop(token, None)
                return None
            return value


class ApiHandler(BaseHTTPRequestHandler):
    server_ref: LocalServer
    server_version = f"morphd/{APP_VERSION}"
    sys_version = ""
    # A stalled local client must not pin a handler thread forever.
    timeout = 30

    # --- plumbing -------------------------------------------------------------
    def log_message(self, fmt, *args):  # keep logs free of tokens and query strings
        # A garbage request line means parse_request failed BEFORE self.command/self.path
        # were set — this logger runs even on that path, so it must never raise itself.
        method = getattr(self, "command", "") or "?"
        raw_path = getattr(self, "path", "") or "?"
        self.server_ref.service.store.append_log("http", method=method, path=raw_path.split("?", 1)[0])

    def _send(self, status: int, payload, *, content_type: str = "application/json", headers: dict | None = None):
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        elif isinstance(payload, bytes):
            body = payload
        else:
            body = str(payload).encode("utf-8")
        headers = headers or {}
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        if not any(key.lower() == "cache-control" for key in headers):
            self.send_header("Cache-Control", "no-store")
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload, *, status: int = 200, headers: dict | None = None):
        if isinstance(payload, dict) and "version" not in payload:
            payload = {"version": API_VERSION, **payload}
        self._send(status, payload, headers=headers)

    def _error(self, exc: ConsumerError):
        self._json(exc.to_dict(), status=exc.http_status)

    def _security_headers(self):
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                         "form-action 'self'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")

    def _loopback_request(self) -> bool:
        client = self.client_address[0] if self.client_address else ""
        if client not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return False
        host = self.headers.get("Host", "")
        if not host:
            return False
        try:
            hostname = urlsplit("http://" + host).hostname
        except ValueError:
            return False
        return hostname in _LOOPBACK_HOSTS

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ConsumerError("INVALID_REQUEST", "Content-Length 无效。", "刷新页面后重试。")
        # A negative value would reach rfile.read(-1) = read-until-EOF (unbounded body,
        # pre-auth on /api/auth/exchange); only 0..MAX_BODY may be read.
        if length < 0 or length > MAX_BODY:
            raise ConsumerError("INVALID_REQUEST", "请求体过大或无效。", "缩小输入后重试。")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            raise ConsumerError("INVALID_REQUEST", "请求体不是有效 JSON。", "刷新页面后重试。")
        if not isinstance(payload, dict):
            raise ConsumerError("INVALID_REQUEST", "请求体必须是 JSON 对象。", "刷新页面后重试。")
        return payload

    def _cookie(self) -> str | None:
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "morphd_session":
                return unquote(value)
        return None

    def _internal_token(self) -> bool:
        token = self.headers.get("X-Morphd-Host-Token", "")
        return bool(token) and hmac.compare_digest(token, self.server_ref.host_token)

    def _authenticated(self, *, write: bool) -> bool:
        if self._internal_token():
            return True
        session = self.server_ref.session(self._cookie())
        if session is None:
            return False
        if write:
            csrf = self.headers.get("X-Morphd-CSRF", "")
            if not csrf or not hmac.compare_digest(csrf, session["csrf"]):
                raise ConsumerError("CSRF_INVALID", "请求缺少有效的 CSRF 令牌。", "刷新页面后重试。")
            if not _loopback_origin(self.headers.get("Origin"), self.server_ref.httpd.server_address[1]):
                raise ConsumerError("FORBIDDEN", "拒绝跨站请求。", "从本地 morphd 页面操作。")
        return True

    def _route(self, method: str):
        if not self._loopback_request():
            self._send(HTTPStatus.FORBIDDEN, {"error": {"code": "FORBIDDEN", "message": "仅允许本机访问。"}})
            return
        parsed = urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            if path.startswith("/api/"):
                if path == "/api/auth/exchange" and method == "POST":
                    self._exchange()
                    return
                write = method != "GET"
                if not self._authenticated(write=write):
                    raise ConsumerError("AUTH_REQUIRED", "需要访问令牌。", "从 harness2-morphd 启动时打印的本地地址打开页面。")
                self._api(method, path, parse_qs(parsed.query))
                return
            if method != "GET":
                raise ConsumerError("NOT_FOUND", "接口不存在。", "刷新页面。")
            self._static(path)
        except StoreError as exc:
            # C.4.3: an unsafe record id (e.g. /api/sessions/%2e%2e) is a client error;
            # StoreError's default INTERNAL code must not surface as HTTP 500.
            self._error(
                ConsumerError(
                    "NOT_FOUND",
                    "没有找到该记录。",
                    "刷新页面后重试。",
                    details={"reason": type(exc).__name__},
                )
            )
        except ConsumerError as exc:
            self._error(exc)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as exc:
            self.server_ref.service.store.append_log("api_error", path=path, error=type(exc).__name__)
            self._error(ConsumerError("INTERNAL", "本地服务发生错误。", "打开诊断页查看脱敏日志。", details={}))

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    # --- auth -----------------------------------------------------------------
    def _exchange(self):
        payload = self._body()
        if not self.server_ref.check_bootstrap(str(payload.get("bootstrap_token") or "")):
            raise ConsumerError("AUTH_REQUIRED", "启动令牌无效或已过期。", "使用本次启动打印的地址。")
        token, csrf = self.server_ref.new_session()
        cookie = (
            f"morphd_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL_S}"
        )
        self._json({"csrf_token": csrf, "user": "local"}, headers={"Set-Cookie": cookie})

    # --- API ------------------------------------------------------------------
    def _api(self, method: str, path: str, query: dict):
        service = self.server_ref.service
        parts = [unquote(part) for part in path.strip("/").split("/")][1:]  # drop 'api'

        if parts == ["status"] and method == "GET":
            payload = service.status()
            # C.4.4: the learning block exposes the EFFECTIVE auto-apply flag — with the
            # assistant trust level a non-conservative appetite disables auto-apply, and
            # the UI must display what the engine will actually do, not the raw setting.
            effective = effective_settings(service.settings_manager.load(), {})
            learning = payload.setdefault("learning", {})
            learning["auto_apply"] = bool(effective.get("auto_apply"))
            learning["auto_apply_window"] = str(effective.get("auto_apply_window", "any"))
            self._json(payload)
            return
        if parts == ["settings"]:
            if method == "GET":
                self._json(service.get_settings())
                return
            if method == "PUT":
                self._json(service.put_settings(self._body()))
                return
        if parts == ["settings", "reset"] and method == "POST":
            self._json(service.reset_settings(confirm=_confirmed(self._body())))
            return

        if parts == ["providers"]:
            if method == "DELETE":
                payload = self._body()
                self._json(service.providers_delete_all(confirm=_confirmed(payload)))
                return
            if method == "GET":
                self._json(service.providers_list())
                return
            if method == "POST":
                self._json(service.provider_add(self._body()), status=201)
                return
        if parts == ["providers", "catalog"] and method == "GET":
            self._json(service.providers_catalog())
            return
        if parts == ["providers", "test"] and method == "POST":
            payload = self._body()
            self._json(service.provider_test(None, payload))
            return
        if len(parts) == 3 and parts[0] == "providers" and parts[2] == "test" and method == "POST":
            payload = self._body()
            self._json(service.provider_test(parts[1], payload))
            return
        if len(parts) == 2 and parts[0] == "providers":
            if method == "PUT":
                self._json(service.provider_update(parts[1], self._body()))
                return
            if method == "DELETE":
                self._json(service.provider_delete(parts[1]))
                return

        if parts == ["hosts"] and method == "GET":
            self._json(service.hosts_discover())
            return
        if parts == ["hosts", "discover"] and method == "POST":
            self._json(service.hosts_discover(force=True))
            return
        if parts == ["hosts", "adapt"] and method == "POST":
            payload = self._body()
            self._json(service.hosts_adapt(payload, confirm=_confirmed(payload)), status=201)
            return
        if parts == ["hosts", "uninstall"] and method == "POST":
            payload = self._body()
            host = str(payload.get("host") or "")
            self._json(service.host_uninstall(host, confirm=_confirmed(payload)))
            return
        if parts == ["hosts", "pick-folder"] and method == "POST":
            payload = self._body()
            self._json(service.pick_folder(str(payload.get("kind") or "install")))
            return
        if parts == ["hosts", "restore-original"] and method == "POST":
            self._json(service.restore_original(self._body()))
            return

        if parts == ["sessions"] and method == "GET":
            raw_limit = (query.get("limit") or ["100"])[0]
            try:
                limit = max(1, min(1000, int(raw_limit)))
            except (TypeError, ValueError):
                raise ConsumerError("INVALID_REQUEST", "limit 必须是整数。", "刷新页面后重试。")
            project_id = (query.get("project") or [None])[0]
            self._json(service.sessions_list(limit=limit, project_id=project_id))
            return
        if parts == ["sessions", "incognito"] and method == "POST":
            payload = self._body()
            session_id = payload.get("session_id")
            state = service.incognito(bool(payload.get("active")), session_id)
            # C.4.3: respond with the {active} contract shape; the full runtime state
            # stays available (additively) so a client never has to re-poll /api/status.
            active = bool(
                service.attention.is_incognito(str(session_id))
                if session_id
                else state.get("incognito_next")
            )
            self._json(
                {
                    "active": active,
                    "state": {
                        "next": bool(state.get("incognito_next")),
                        "sessions": list(state.get("incognito_sessions") or []),
                    },
                }
            )
            return
        if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "analyze" and method == "POST":
            payload = self._body()
            self._json(service.session_analyze(parts[1], confirm=bool(payload.get("confirm"))))
            return
        if len(parts) == 2 and parts[0] == "sessions" and method == "GET":
            self._json(service.public_session(service.session_get(parts[1])))
            return

        if parts == ["jobs"] and method == "GET":
            state = (query.get("state") or [None])[0]
            self._json(service.jobs_list(state=state))
            return
        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel" and method == "POST":
            self._json(service.job_cancel(parts[1]))
            return

        if parts == ["candidates"] and method == "GET":
            state = (query.get("state") or [None])[0]
            project_id = (query.get("project") or [None])[0]
            self._json(service.candidates_list(state=state, project_id=project_id))
            return
        if len(parts) == 3 and parts[0] == "candidates" and parts[2] in (
            "apply",
            "revert",
            "feedback",
        ) and method == "POST":
            payload = self._body()
            if parts[2] == "apply":
                self._json(service.candidate_apply(parts[1], confirm=_confirmed(payload)))
            elif parts[2] == "revert":
                self._json(service.candidate_revert(parts[1], confirm=_confirmed(payload)))
            else:
                # §5.9: feedback also carries the presentation controls (mute_project /
                # unmute_kind with an explicit kind). Wired straight to the manager so the
                # extra `kind` field reaches attention.record_feedback.
                result = service.candidates.feedback(
                    parts[1],
                    str(payload.get("reason") or ""),
                    note=str(payload.get("note") or ""),
                    kind=str(payload.get("kind") or ""),
                )
                self._json(
                    {
                        "ok": True,
                        "attention": result.get("attention"),
                        "candidate": service.public_candidate(result["candidate"]),
                    }
                )
            return
        if len(parts) == 3 and parts[0] == "candidates" and parts[2] == "diff" and method == "GET":
            diff = service.candidate_diff(parts[1])
            self._send(200, diff, content_type="text/plain; charset=utf-8")
            return
        if len(parts) == 2 and parts[0] == "candidates" and method == "GET":
            self._json(service.candidate_get(parts[1]))
            return

        if parts == ["budget"] and method == "GET":
            project_id = (query.get("project") or [None])[0]
            self._json(service.budget_get(project_id=project_id))
            return

        if parts == ["learning", "pause"] and method == "POST":
            payload = self._body()
            service.pause(payload.get("until"))
            self._json(_learning_settings(service))
            return
        if parts == ["learning", "resume"] and method == "POST":
            service.resume()
            self._json(_learning_settings(service))
            return
        if parts == ["learning", "vacation"] and method == "POST":
            payload = self._body()
            service.vacation(bool(payload.get("active")))
            self._json(_learning_settings(service))
            return
        if parts == ["learning", "pause-and-restore"] and method == "POST":
            payload = self._body()
            self._pause_and_restore(payload)
            return

        if parts == ["privacy", "preview"] and method == "GET":
            session_id = (query.get("session_id") or [""])[0]
            self._json(_preview_response(service.privacy_preview(session_id)))
            return
        if parts == ["privacy", "preview"] and method == "POST":
            payload = self._body()
            self._json(
                _preview_response(service.privacy_preview(str(payload.get("session_id") or "")))
            )
            return
        if parts == ["privacy", "delete"] and method == "POST":
            payload = self._body()
            removed = service.privacy_delete(payload, confirm=_confirmed(payload))
            # C.4.3: {ok, removed}.
            self._json({"ok": True, "removed": removed})
            return
        if parts == ["privacy", "import"] and method == "POST":
            payload = self._body()
            # C.4.2: schema-validated, version-migrated import with conflict confirmation.
            self._json(
                import_bundle(
                    service.store,
                    payload.get("bundle"),
                    confirm=bool(payload.get("confirm")),
                )
            )
            return
        if parts == ["privacy", "export"] and method == "POST" and self._internal_token():
            self._json(service.privacy_export())
            return
        if parts == ["privacy", "export"] and method == "GET":
            self._json(service.privacy_export())
            return
        if len(parts) == 2 and parts[0] == "exports" and method == "GET":
            self._download_export(parts[1])
            return
        if parts == ["privacy", "retention"] and method == "POST":
            self._json(service.privacy_retention())
            return

        if parts == ["diagnostics"] and method == "GET":
            self._json(service.diagnostics())
            return
        if parts == ["diagnostics", "reset-learning"] and method == "POST":
            self._json(service.reset_learning(confirm=_confirmed(self._body())))
            return
        if parts == ["onboarding", "complete"] and method == "POST":
            marker = service.store.home / "runtime" / "setup-complete"
            engine_store.atomic_write_text(marker, engine_store.utc_now())
            try:
                os.chmod(marker, 0o600)
            except OSError:
                pass
            self._json({"ok": True})
            return

        if parts == ["feedback", "respond"] and method == "POST":
            payload = self._body()
            self._json(
                service.feedback_respond(
                    str(payload.get("project_id") or ""), str(payload.get("reason") or "")
                )
            )
            return

        if parts == ["manual-projects"]:
            if method == "GET":
                self._json({"projects": service.manual_projects_list()})
                return
            if method == "POST":
                self._json(service.manual_project_register(self._body()), status=201)
                return
        if len(parts) == 2 and parts[0] == "manual-projects" and method == "DELETE":
            self._json(service.manual_project_delete(parts[1]))
            return
        if (
            len(parts) == 3
            and parts[0] == "manual-projects"
            and parts[2] == "import"
            and method == "POST"
        ):
            self._json(service.manual_project_import(parts[1]))
            return

        if parts == ["projects"] and method == "GET":
            self._json(service.projects_list())
            return
        if len(parts) == 2 and parts[0] == "projects":
            if method == "GET":
                self._json(service.project_get(parts[1]))
                return
            if method == "PUT":
                self._json(service.project_put(parts[1], self._body()))
                return

        if parts == ["vault", "unlock"] and method == "POST":
            payload = self._body()
            self._json(service.vault_unlock(str(payload.get("passphrase") or "")))
            return
        if parts == ["vault", "lock"] and method == "POST":
            self._json(service.vault_lock())
            return

        if parts and parts[0] == "host":
            if not self._internal_token():
                raise ConsumerError("FORBIDDEN", "宿主桥需要内部令牌。", "通过 harness2-morphd 启动宿主。")
            if parts[1:] == ["session-start"] and method == "POST":
                self._json(service.session_start(self._body()))
                return
            if parts[1:] == ["session-end"] and method == "POST":
                self._json(service.session_end(self._body()))
                return
            if parts[1:] == ["status"] and method == "GET":
                self._json(service.status())
                return

        raise ConsumerError("NOT_FOUND", "接口不存在。", "刷新页面或更新 harness2-morphd。")

    # --- composite actions ------------------------------------------------------
    def _pause_and_restore(self, payload: dict):
        """FR-C9 one-click escape hatch: pause learning AND restore original harnesses.

        One confirmed action; learning is disabled first so nothing new is generated,
        then every adapted host/project gets its pre-morphd harness back. Per-project
        restore failures (e.g. no snapshot yet) are reported without aborting the pause.
        """
        service = self.server_ref.service
        _confirmed(payload)
        service.settings_manager.save({"enabled": False})
        host = str(payload.get("host") or "")
        project_root = str(payload.get("project_root") or "")
        restored: list[dict] = []
        errors: list[dict] = []
        try:
            records = service.hosts.install_records()
        except Exception:
            records = []
        if host:
            records = [r for r in records if str(r.get("host") or "") == host]
        for record in records:
            kind = str(record.get("host") or "")
            root = project_root or str(record.get("project_root") or "")
            if not kind or not root:
                continue
            try:
                result = service.candidates.restore_original(
                    host=kind, project_root=root, confirm=True
                )
                restored.append({"host": kind, "snapshot_id": result.get("snapshot_id")})
            except ConsumerError as exc:
                errors.append({"host": kind, "code": exc.code, "message": exc.message})
        response = _learning_settings(service)
        response["_restore"] = {"restored": restored, "errors": errors}
        self._json(response)

    # --- static ---------------------------------------------------------------
    def _static(self, path: str):
        root = _ui_root()
        index = root / "index.html"
        if not index.is_file():
            html = (
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<title>harness2-morphd</title></head><body>"
                "<h1>morphd</h1><p>Web UI 尚未构建。运行 "
                "npm --prefix consumer/web run build 后重启本地服务。</p>"
                "<p>API is available; this fallback page loads no external resources.</p>"
                "</body></html>"
            )
            self._send(200, html, content_type="text/html; charset=utf-8")
            return
        rel = path.lstrip("/")
        if not rel or rel == "index.html":
            target = index
        else:
            target = (root / rel).resolve()
            try:
                target.relative_to(root.resolve())
            except ValueError:
                raise ConsumerError("NOT_FOUND", "资源不存在。", "刷新页面。")
            if not target.is_file():
                if "." in Path(rel).name:
                    raise ConsumerError("NOT_FOUND", "资源不存在。", "刷新页面。")
                target = index
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        data = target.read_bytes()
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable"
            if "/assets/" in str(target) or target.name != "index.html"
            else "no-store"
        }
        self._send(200, data, content_type=content_type, headers=headers)

    def _download_export(self, name: str):
        path = (self.server_ref.service.store.home / "exports" / unquote(name)).resolve()
        try:
            path.relative_to(self.server_ref.service.store.home / "exports")
        except ValueError:
            raise ConsumerError("NOT_FOUND", "导出文件不存在。", "重新导出。")
        if not path.is_file():
            raise ConsumerError("NOT_FOUND", "导出文件不存在。", "重新导出。")
        self._send(
            200,
            path.read_bytes(),
            content_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{path.name}"'},
        )
