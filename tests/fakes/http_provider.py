"""Threaded loopback HTTP fake provider for BYOK tests (FIX-BYOK).

Safety (CLAUDE.md): binds 127.0.0.1 on a random port only; it never touches real
hosts or the network. Tests script each wire protocol (openai-compatible,
anthropic, gemini) and capture every request for shape assertions.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHAT_TEXT = "Added a build verification reminder to AGENTS.md."


class _HttpRefuse(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


class FakeProviderServer:
    """Fake model endpoint with per-POST scripted or default behavior.

    tools_mode: "calls" | "text" | "refusal" | "invalid" | "missing" | "ratelimited"
    json_mode:  "ok" | "prose" | "invalid"
    responses:  optional FIFO list of (status, body) consumed before defaults per POST.
    """

    def __init__(
        self,
        *,
        protocol: str = "openai-compatible",
        api_key: str | None = None,
        model: str = "fake-model",
        tools_mode: str = "calls",
        json_mode: str = "ok",
        chat_text: str = CHAT_TEXT,
        tool_name: str = "ping",
        tool_arguments: dict | None = None,
    ):
        self.protocol = protocol
        self.api_key = api_key
        self.model = model
        self.tools_mode = tools_mode
        self.json_mode = json_mode
        self.chat_text = chat_text
        self.tool_name = tool_name
        self.tool_arguments = tool_arguments or {"value": 1}
        self.responses: list[tuple[int, dict]] = []
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _auth_ok(self) -> bool:
                if outer.api_key is None:
                    return True
                if outer.protocol == "anthropic":
                    return self.headers.get("x-api-key") == outer.api_key
                if outer.protocol == "gemini":
                    return self.headers.get("x-goog-api-key") == outer.api_key
                return self.headers.get("Authorization") == f"Bearer {outer.api_key}"

            def _json(self, status: int, payload: dict):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._record("GET", None)
                if not self._auth_ok():
                    self._json(401, {"error": {"message": "bad key"}})
                    return
                if self.path.endswith("/models"):
                    self._json(200, outer.models_body())
                    return
                self._json(404, {"error": {"message": "not found"}})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except ValueError:
                    payload = {}
                self._record("POST", payload)
                if not self._auth_ok():
                    self._json(401, {"error": {"message": "bad key"}})
                    return
                if outer.responses:
                    status, body = outer.responses.pop(0)
                    self._json(status, body)
                    return
                try:
                    self._json(200, outer.default_completion(payload))
                except _HttpRefuse as refuse:
                    self._json(refuse.status, refuse.body)

            def _record(self, method: str, payload):
                outer.requests.append(
                    {
                        "method": method,
                        "path": self.path,
                        "headers": dict(self.headers.items()),
                        "payload": payload,
                    }
                )

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._httpd_thread.start()
        api_suffix = "/v1beta" if protocol == "gemini" else "/v1"
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}{api_suffix}"

    # --- response builders -----------------------------------------------------
    def models_body(self) -> dict:
        if self.protocol == "gemini":
            return {"models": [{"name": f"models/{self.model}"}]}
        return {"data": [{"id": self.model}]}

    def default_completion(self, payload: dict) -> dict:
        if payload.get("tools"):
            return self._tools_response()
        flat = json.dumps(payload, ensure_ascii=False).replace("\\", "")
        if (
            '"ok": true' in flat
            or '"ok":true' in flat
            or "response_format" in flat
            or '"responseMimeType": "application/json"' in flat
        ):
            return self._json_response()
        return self._text_response()

    def _tools_response(self) -> dict:
        if self.tools_mode == "refusal":
            raise _HttpRefuse(400, {"error": {"message": "content_policy_violation"}})
        if self.tools_mode == "invalid":
            raise _HttpRefuse(400, {"error": {"message": "tools not supported"}})
        if self.tools_mode == "missing":
            raise _HttpRefuse(404, {"error": {"message": "model not found"}})
        if self.tools_mode == "ratelimited":
            raise _HttpRefuse(429, {"error": {"message": "slow down"}})
        if self.tools_mode == "text":
            return self._text_response()
        return self._tool_call_response()

    def _json_response(self) -> dict:
        if self.json_mode == "invalid":
            raise _HttpRefuse(400, {"error": {"message": "response_format unsupported"}})
        if self.json_mode == "ok":
            return self._text_response('{"ok": true}')
        return self._text_response("I cannot produce structured JSON on this endpoint.")

    def _usage(self) -> dict:
        if self.protocol == "anthropic":
            return {
                "input_tokens": 110,
                "output_tokens": 30,
                "cache_read_input_tokens": 40,
                "cache_creation_input_tokens": 5,
            }
        if self.protocol == "gemini":
            return {
                "usageMetadata": {
                    "promptTokenCount": 120,
                    "candidatesTokenCount": 30,
                    "cachedContentTokenCount": 10,
                    "thoughtsTokenCount": 7,
                }
            }
        return {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 10},
        }

    def _text_response(self, text: str | None = None) -> dict:
        body_text = self.chat_text if text is None else text
        if self.protocol == "anthropic":
            return {
                "content": [{"type": "text", "text": body_text}],
                "stop_reason": "end_turn",
                "usage": self._usage(),
            }
        if self.protocol == "gemini":
            return {
                "candidates": [
                    {"content": {"parts": [{"text": body_text}]}, "finishReason": "STOP"}
                ],
                **self._usage(),
            }
        return {
            "choices": [
                {"message": {"role": "assistant", "content": body_text}, "finish_reason": "stop"}
            ],
            "usage": self._usage(),
        }

    def _tool_call_response(self) -> dict:
        name = self.tool_name
        args = self.tool_arguments
        if self.protocol == "anthropic":
            return {
                "content": [
                    {"type": "text", "text": ""},
                    {"type": "tool_use", "id": "tu-1", "name": name, "input": args},
                ],
                "stop_reason": "tool_use",
                "usage": self._usage(),
            }
        if self.protocol == "gemini":
            return {
                "candidates": [
                    {
                        "content": {"parts": [{"functionCall": {"name": name, "args": args}}]},
                        "finishReason": "STOP",
                    }
                ],
                **self._usage(),
            }
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call-1",
                                "type": "function",
                                "function": {"name": name, "arguments": json.dumps(args)},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": self._usage(),
        }

    def queue(self, status: int, body: dict) -> None:
        self.responses.append((status, body))

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
