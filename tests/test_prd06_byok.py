"""PRD v0.6 conformance regressions for the BYOK area (FIX-BYOK).

Covers: anthropic/gemini wire shapes, the JSON probe + recursion gate, test-budget
routing, clear_key, temporary_key spelling + restore, https enforcement, EGRESS_BLOCKED,
content-refusal fallback blocking, max_attempts retry billing, round-journal resume
without re-billing, per-run tool caps, harvest byte-faithfulness and cache meta context.

Safety: every provider here is the loopback fake in tests/fakes/http_provider.py or an
in-process fake client; nothing touches a real host or the network.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from fakes.http_provider import FakeProviderServer

from morphd.consumer.errors import ConsumerError
from morphd.consumer.proposer import BYOKProposer, WorkspaceGuard
from morphd.consumer.providers import (
    ANTHROPIC_VERSION,
    ProviderClient,
    ProvidersManager,
    validate_provider,
)
from morphd.consumer.settings import SettingsManager
from morphd.consumer.store import ConsumerStore


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MORPHD_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MORPHD_VAULT_PASSPHRASE", "test-passphrase")
    monkeypatch.setattr("morphd.consumer.keychain._keyring_available", lambda: False)
    return tmp_path / "home"


@pytest.fixture()
def server_factory():
    made: list[FakeProviderServer] = []

    def _make(**kwargs) -> FakeProviderServer:
        server = FakeProviderServer(**kwargs)
        made.append(server)
        return server

    yield _make
    for server in made:
        server.close()


def _payload(server: FakeProviderServer, provider_id: str = "p_byok", **overrides) -> dict:
    data = {
        "id": provider_id,
        "label": "Fake BYOK",
        "protocol": server.protocol,
        "base_url": server.base_url,
        "model": server.model,
        "context_window": 128_000,
        "max_output": 4096,
        "supports_tools": True,
        "supports_json": True,
        "data_policy_ack": True,
        "data_policy": "local test",
        "price": {"input_per_million": 1.0, "output_per_million": 2.0, "confirmed": True},
    }
    data.update(overrides)
    return data


class FakeClient:
    """In-process stand-in for ProviderClient with a scripted response queue."""

    def __init__(self, *responses, provider_id="p_fake", model="fake-model"):
        self.provider = {"id": provider_id, "model": model, "max_output": 4096}
        self.responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, messages, **kwargs):
        self.calls.append({"messages": copy.deepcopy(messages), "kwargs": kwargs})
        if not self.responses:
            raise AssertionError("unexpected extra model call")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def _completion(text="", tool_calls=None, cost=0.001, provider_id="p_fake", model="fake-model"):
    from morphd.consumer.providers import Completion

    return Completion(
        text=text,
        tool_calls=tool_calls or [],
        usage={"input_tokens": 10, "output_tokens": 2, "present": True},
        cost_usd=cost,
        provider_id=provider_id,
        model=model,
    )


def _tool_call(name, arguments, call_id="call-1"):
    return {"id": call_id, "name": name, "arguments": arguments}


def _seed(tmp_path: Path, files: dict[str, str]) -> Path:
    seed = tmp_path / "seed"
    for rel, text in files.items():
        target = seed / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return seed


def _proposer(tmp_path: Path, clients, *, charges, precalls, store=None, **kwargs) -> BYOKProposer:
    store = store or ConsumerStore(tmp_path / "home")

    def charge(completion, phase):
        charges.append(phase)

    def precall(phase):
        precalls.append(phase)

    return BYOKProposer(
        store=store,
        managers=None,
        clients=clients,
        work_root=tmp_path / "work",
        charge=charge,
        precall=precall,
        **kwargs,
    )


# --- wire shapes ---------------------------------------------------------------
def test_anthropic_wire_shape(home, server_factory):
    server = server_factory(protocol="anthropic", api_key="k")
    spec = validate_provider(_payload(server, protocol="anthropic"))
    client = ProviderClient(spec, "k")
    server.queue(
        200,
        {
            "content": [
                {"type": "text", "text": "noting "},
                {
                    "type": "tool_use",
                    "id": "tu-9",
                    "name": "write_file",
                    "input": {"path": "AGENTS.md", "content": "# X\n"},
                },
            ],
            "stop_reason": "tool_use",
            "usage": {
                "input_tokens": 110,
                "output_tokens": 30,
                "cache_read_input_tokens": 40,
                "cache_creation_input_tokens": 5,
            },
        },
    )
    completion = client.complete(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [_tool_call("read_file", {"path": "a"}, call_id="c1")],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "result"},
        ],
        tools=[{"name": "read_file", "description": "d", "parameters": {"type": "object", "properties": {}}}],
    )
    post = server.requests[-1]
    headers = {k.lower(): v for k, v in post["headers"].items()}
    assert post["path"] == "/v1/messages"
    assert headers["x-api-key"] == "k"
    assert headers["anthropic-version"] == ANTHROPIC_VERSION
    body = post["payload"]
    assert body["system"] == "sys"
    assert body["tools"][0]["name"] == "read_file"
    assert body["tools"][0]["input_schema"]["type"] == "object"
    assert body["messages"][1]["role"] == "assistant"
    assert any(block.get("type") == "tool_use" for block in body["messages"][1]["content"])
    assert body["messages"][2]["content"][0]["type"] == "tool_result"
    assert completion.text == "noting "
    assert completion.tool_calls[0]["name"] == "write_file"
    assert completion.tool_calls[0]["arguments"] == {"path": "AGENTS.md", "content": "# X\n"}
    usage = completion.usage
    assert usage["input_tokens"] == 110
    assert usage["cached_input_tokens"] == 40
    assert usage["cache_write_tokens"] == 5
    assert usage["present"] is True
    assert completion.cost_usd is not None


def test_gemini_wire_shape(home, server_factory):
    server = server_factory(protocol="gemini", api_key="g", model="gemini-x")
    spec = validate_provider(_payload(server, protocol="gemini", model="gemini-x"))
    client = ProviderClient(spec, "g")
    server.queue(
        200,
        {
            "candidates": [
                {
                    "content": {
                        "parts": [{"functionCall": {"name": "read_file", "args": {"path": "a"}}}]
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 120,
                "candidatesTokenCount": 30,
                "cachedContentTokenCount": 10,
                "thoughtsTokenCount": 7,
            },
        },
    )
    completion = client.complete(
        [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [_tool_call("read_file", {"path": "a"})],
            },
            {"role": "tool", "tool_call_id": "call-1", "tool_name": "read_file", "content": "out"},
        ],
        tools=[
            {
                "name": "read_file",
                "description": "d",
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            }
        ],
        response_format="json",
    )
    post = server.requests[-1]
    assert post["path"] == "/v1beta/models/gemini-x:generateContent"
    headers = {k.lower(): v for k, v in post["headers"].items()}
    assert headers["x-goog-api-key"] == "g"
    body = post["payload"]
    assert body["systemInstruction"] == {"parts": [{"text": "sys"}]}
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    declaration = body["tools"][0]["functionDeclarations"][0]
    assert declaration["name"] == "read_file"
    assert "additionalProperties" not in declaration["parameters"]
    assert body["contents"][1]["role"] == "model"
    assert "functionResponse" in body["contents"][2]["parts"][0]
    assert completion.tool_calls[0]["name"] == "read_file"
    usage = completion.usage
    assert usage["input_tokens"] == 120
    assert usage["reasoning_tokens"] == 7
    assert usage["cached_input_tokens"] == 10


# --- connection test: JSON probe, recursion flags, budget -----------------------
def test_provider_test_has_json_step_recursion_and_ledger(home, server_factory):
    server = server_factory(api_key="test-key", tools_mode="text", json_mode="ok")
    store = ConsumerStore(home)
    manager = ProvidersManager(store)
    provider = manager.add(_payload(server), "test-key")
    result = manager.test(provider["id"], None)
    names = [step["name"] for step in result["steps"]]
    assert names == ["endpoint", "auth", "model", "chat", "tools", "json"]
    assert result["ok"] is True
    assert result["tool_mode_possible"] is False
    assert result["json_mode_possible"] is True
    assert result["recursion_ok"] is True
    assert result["budget_cap_usd"] == pytest.approx(0.05)
    # persisted on the provider record and exposed publicly for the UI badge
    assert manager.get(provider["id"])["recursion_ok"] is True
    assert manager.public_providers()[0]["recursion_ok"] is True
    events = [
        event
        for event in manager.budget_events()
        if event.get("event") == "charge" and event.get("kind") == "provider_test"
    ]
    assert len(events) == 3  # chat + tools + json probes all recorded in the same ledger
    assert events[0]["label"] == "provider_test"


def test_provider_test_budget_cap_is_min_of_per_job(home, server_factory):
    server = server_factory(api_key="test-key", tools_mode="text", json_mode="ok")
    store = ConsumerStore(home)
    SettingsManager(store).save({"budget": {"per_job_usd": 0.01}})
    manager = ProvidersManager(store)
    provider = manager.add(_payload(server), "test-key")
    result = manager.test(provider["id"], None)
    assert result["budget_cap_usd"] == pytest.approx(0.01)


def test_provider_test_aborts_with_budget_exceeded(home, server_factory):
    server = server_factory(api_key="test-key")
    store = ConsumerStore(home)
    manager = ProvidersManager(store)
    price = {
        "input_per_million": 1_000_000.0,  # the chat probe alone costs ~0.1 USD > 0.05 cap
        "output_per_million": 0.0,
        "confirmed": True,
    }
    provider = manager.add(_payload(server, price=price), "test-key")
    with pytest.raises(ConsumerError) as exc:
        manager.test(provider["id"], None)
    assert exc.value.code == "BUDGET_EXCEEDED"
    charged = [
        event
        for event in manager.budget_events()
        if event.get("event") == "charge" and event.get("kind") == "provider_test"
    ]
    assert len(charged) == 1  # only the chat probe ran; tools/json were gated before issuing


def test_recursion_gate_rejects_non_recursive_model(home, server_factory):
    server = server_factory(api_key="test-key", tools_mode="text", json_mode="prose")
    store = ConsumerStore(home)
    manager = ProvidersManager(store)
    provider = manager.add(_payload(server), "test-key")
    result = manager.test(provider["id"], None)
    assert result["recursion_ok"] is False
    assert manager.get(provider["id"])["recursion_ok"] is False
    settings = {"models": {"proposer": f"{provider['id']}/fake-model"}, "privacy": {}}
    with pytest.raises(ConsumerError) as exc:
        manager.clients_for_role(settings, "proposer")
    assert exc.value.code == "PROVIDER_NOT_RECURSIVE"
    assert exc.value.http_status == 422
    with pytest.raises(ConsumerError) as exc2:
        manager.clients_for_role(settings, "composer")
    assert exc2.value.code == "PROVIDER_NOT_RECURSIVE"
    # judge/display roles stay allowed for the same model
    assert manager.clients_for_role(settings, "judge")


def test_egress_blocked_when_local_only_filters_everything(home, server_factory):
    store = ConsumerStore(home)
    manager = ProvidersManager(store)
    provider = manager.add(
        _payload(
            server_factory(api_key="test-key"),
            base_url="https://api.invalid.example/v1",
            price={"input_per_million": 1.0, "output_per_million": 2.0, "confirmed": True},
        ),
        "test-key",
    )
    settings = {
        "models": {"proposer": f"{provider['id']}/fake-model"},
        "privacy": {"local_only": True},
    }
    with pytest.raises(ConsumerError) as exc:
        manager.clients_for_role(settings, "proposer")
    assert exc.value.code == "EGRESS_BLOCKED"
    assert exc.value.http_status == 403


# --- keychain lifecycle ----------------------------------------------------------
def test_clear_key_revokes_without_deleting_provider(home, server_factory):
    server = server_factory(api_key="test-key")
    store = ConsumerStore(home)
    manager = ProvidersManager(store)
    provider = manager.add(_payload(server), "old-key")
    ref = manager.get(provider["id"])["key_ref"]
    assert manager.keyvault.get(ref) == "old-key"
    # an update without clear_key keeps the key
    manager.update(provider["id"], {"label": "Renamed"})
    assert manager.public_providers()[0]["has_key"] is True
    updated = manager.update(provider["id"], {"clear_key": True})
    assert updated["key_hint"] == ""
    public = manager.public_providers()[0]
    assert public["has_key"] is False
    assert manager.keyvault.get(ref) is None
    # the provider record itself survives
    assert manager.get(provider["id"])["id"] == provider["id"]


def test_temporary_key_spelling_and_client_key_restored(home, server_factory):
    server = server_factory(api_key="test-key")
    store = ConsumerStore(home)
    manager = ProvidersManager(store)
    provider = manager.add(_payload(server), "stored-key")
    result = manager.test(provider["id"], {"temporary_key": "test-key"})
    assert result["ok"] is True
    # the temporary key was used for the probes but never stored
    assert manager.keyvault.get(manager.get(provider["id"])["key_ref"]) == "stored-key"
    # ProviderClient.test must restore the original key after a temporary one
    client = ProviderClient(manager.get(provider["id"]), "stored-key")
    with pytest.raises(ConsumerError) as exc:
        client.test(temporary_key="wrong-key")
    assert exc.value.code == "PROVIDER_AUTH_FAILED"
    assert client.key == "stored-key"


# --- https enforcement ------------------------------------------------------------
def test_validate_provider_requires_https_for_non_local():
    base = _manual_payload(base_url="https://api.example.com/v1")
    assert validate_provider(base)["base_url"] == "https://api.example.com/v1"
    with pytest.raises(ConsumerError) as exc:
        validate_provider(_manual_payload(base_url="http://api.example.com/v1"))
    assert exc.value.code == "INVALID_REQUEST"
    # loopback may stay on http
    assert validate_provider(_manual_payload(base_url="http://127.0.0.1:11434/v1"))["local"] is True
    # LAN locality is derived server-side from the resolved address (RFC1918) —
    # never from a client-asserted "local" flag, which must not survive on a public host.
    lan = _manual_payload(base_url="http://192.168.5.24:11434/v1")
    assert validate_provider(lan)["local"] is True
    # a public https endpoint stays server-side non-local even if the client claims local
    assert validate_provider(_manual_payload(base_url="https://api.example.com/v1", local=True))["local"] is False


def _manual_payload(**over) -> dict:
    data = {
        "id": "p_tls",
        "label": "TLS",
        "protocol": "openai-compatible",
        "base_url": "https://api.example.com/v1",
        "model": "m",
        "data_policy_ack": True,
        "price": {"input_per_million": 1.0, "output_per_million": 1.0, "confirmed": True},
    }
    data.update(over)
    return data


# --- fallback policy ---------------------------------------------------------------
def test_complete_with_fallback_degrades_only_on_transport_errors():
    c1 = FakeClient(ConsumerError("PROVIDER_AUTH_FAILED", "x", "y"))
    c2 = FakeClient(ConsumerError("PROVIDER_RATE_LIMITED", "x", "y"))
    c3 = FakeClient(_completion(text="ok", provider_id="p3"))
    result = ProvidersManager.complete_with_fallback([c1, c2, c3], [{"role": "user", "content": "hi"}])
    assert result.provider_id == "p3"
    assert result.fallback_used is True

    refused = FakeClient(ConsumerError("PROVIDER_CONTENT_REFUSED", "x", "y"))
    backup = FakeClient(_completion(text="never"))
    with pytest.raises(ConsumerError) as exc:
        ProvidersManager.complete_with_fallback(
            [refused, backup], [{"role": "user", "content": "hi"}]
        )
    assert exc.value.code == "PROVIDER_CONTENT_REFUSED"
    assert backup.calls == []  # a refusal is never resubmitted to another model


def test_content_refusal_never_falls_back_to_patch_mode(tmp_path):
    charges, precalls = [], []
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    client = FakeClient(ConsumerError("PROVIDER_CONTENT_REFUSED", "服务商拒绝", "无"))
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    with pytest.raises(ConsumerError) as exc:
        proposer.call("mission", seed, "job")
    assert exc.value.code == "PROVIDER_CONTENT_REFUSED"
    assert len(client.calls) == 1  # no second (patch-mode) completion


def test_refusal_after_first_round_also_propagates(tmp_path):
    charges, precalls = [], []
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    client = FakeClient(
        _completion(tool_calls=[_tool_call("write_file", {"path": "AGENTS.md", "content": "# a\n"})]),
        ConsumerError("PROVIDER_CONTENT_REFUSED", "服务商拒绝", "无"),
    )
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    with pytest.raises(ConsumerError) as exc:
        proposer.call("mission", seed, "job")
    assert exc.value.code == "PROVIDER_CONTENT_REFUSED"
    assert len(client.calls) == 2  # only the tool round ran; no patch-mode resubmit


def test_round0_invalid_request_is_the_only_no_tool_mode_signal(tmp_path):
    charges, precalls = [], []
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    client = FakeClient(
        ConsumerError("PROVIDER_INVALID_REQUEST", "tools 参数不被支持", "无"),
        _completion(
            text='{"files":[{"path":"AGENTS.md","content":"# New\\n"}],"summary":"s"}'
        ),
    )
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    result = proposer.call("mission", seed, "job")
    assert result["ok"] is True
    assert result["mode"] == "patch"
    assert (Path(result["workspace"]) / "AGENTS.md").read_text(encoding="utf-8") == "# New\n"


def test_round0_model_missing_keeps_stable_code(tmp_path):
    charges, precalls = [], []
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    client = FakeClient(ConsumerError("PROVIDER_MODEL_MISSING", "404", "无"))
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    with pytest.raises(ConsumerError) as exc:
        proposer.call("mission", seed, "job")
    assert exc.value.code == "PROVIDER_MODEL_MISSING"
    assert len(client.calls) == 1


# --- max_attempts --------------------------------------------------------------------
def test_max_attempts_retries_whole_attempt_and_bills_per_call(tmp_path):
    charges, precalls = [], []
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})

    def _sequence():
        # tool round rejected -> patch round returns junk; repeat per attempt
        return [
            ConsumerError("PROVIDER_UNAVAILABLE", "x", "y"),
            _completion(text="not json at all"),
        ]

    client = FakeClient(*_sequence(), *_sequence(), *_sequence())
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    result = proposer.call("mission", seed, "job", max_attempts=3)
    assert result["ok"] is False
    assert result["error"] == "no_valid_patch"
    assert len(client.calls) == 6  # one tool + one patch completion per attempt
    assert charges == ["propose-patch"] * 3  # only real model calls are charged
    assert len(precalls) == 6


def test_max_attempts_never_retries_terminal_codes(tmp_path):
    charges, precalls = [], []
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    client = FakeClient(ConsumerError("PROVIDER_AUTH_FAILED", "x", "y"))
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    with pytest.raises(ConsumerError) as exc:
        proposer.call("mission", seed, "job", max_attempts=3)
    assert exc.value.code == "PROVIDER_AUTH_FAILED"
    assert len(client.calls) == 1  # tool raise -> auth blocked code re-raised, no patch, no retry

    stop_count = {"n": 0}

    def should_stop():
        stop_count["n"] += 1
        return stop_count["n"] > 1  # first round allowed, canceled before the second

    client2 = FakeClient(
        _completion(tool_calls=[_tool_call("write_file", {"path": "AGENTS.md", "content": "# w\n"})])
    )
    proposer2 = _proposer(tmp_path / "second", [client2], charges=[], precalls=[], should_stop=should_stop)
    with pytest.raises(ConsumerError) as exc2:
        proposer2.call("mission", seed, "job", max_attempts=3)
    assert exc2.value.code == "JOB_CANCELED"
    assert len(client2.calls) == 1


def test_bridge_forwards_max_attempts(tmp_path, monkeypatch):
    import morphd.byok_proposer as bridge
    from morphd import budget as engine_budget
    from morphd.consumer.store import ConsumerStore as _CS

    home_dir = tmp_path / "consumer-home"
    store = _CS(home_dir)

    class FakeProviders:
        def clients_for_role(self, settings, role):
            return [object()]

    class FakeConsumer:
        def __init__(self):
            self.store = store
            self.providers = FakeProviders()

    monkeypatch.setattr(bridge, "ConsumerService", lambda _home: FakeConsumer())

    captured: list[dict] = []

    class FakeInner:
        def __init__(self, **kwargs):
            pass

        def call(self, mission, seed, label, **kwargs):
            captured.append(kwargs)
            return {
                "ok": True,
                "summary": "done",
                "workspace": str(seed),
                "cost_usd": 0.0,
                "attempts": 1,
                "cached": False,
                "text": "done",
            }

    monkeypatch.setattr(bridge, "BYOKProposer", FakeInner)
    prop = bridge.BYOKUpstreamProposer(
        spec=object(),
        adapter=None,
        guard=engine_budget.BudgetGuard(limits=engine_budget.Limits(usd=1.0, calls=10)),
        price=object(),
        audit_dir=tmp_path / "audit",
    )
    context = tmp_path / "context"
    harness = context / "context" / "harness"
    harness.mkdir(parents=True)
    (harness / "AGENTS.md").write_text("# Guidance\n", encoding="utf-8")
    prop.call("mission", context, "label.a1", harvest="context/harness", max_attempts=5)
    assert captured[0]["max_attempts"] == 5
    prop.call("mission", context, "label.a2", harvest="context/harness")
    assert captured[1]["max_attempts"] == prop.attempts  # None -> the documented default


# --- round journal: resume without re-billing (C.4.4 / FR-C1) --------------------------
def _journal_paths(proposer: BYOKProposer) -> list[Path]:
    return sorted(proposer.cache_root.glob("*/rounds/journal.json"))


def test_journal_resume_does_not_reissue_or_rebill_completed_rounds(tmp_path):
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    charges1, precalls1 = [], []
    proposer1 = _proposer(
        tmp_path,
        [
            FakeClient(
                _completion(
                    tool_calls=[_tool_call("write_file", {"path": "AGENTS.md", "content": "# journaled\n"})]
                ),
                KeyboardInterrupt(),  # simulates the host dying mid-proposal
            )
        ],
        charges=charges1,
        precalls=precalls1,
    )
    with pytest.raises(KeyboardInterrupt):
        proposer1.call("mission", seed, "job")
    assert charges1 == ["propose-tool-0"]
    journals = _journal_paths(proposer1)
    assert journals, "the completed round must be journaled for resume"
    key_dir = journals[0].parents[1]

    charges2, precalls2 = [], []
    client2 = FakeClient(_completion(text="All done."))
    proposer2 = _proposer(tmp_path, [client2], charges=charges2, precalls=precalls2)
    result2 = proposer2.call("mission", seed, "job")
    assert result2["ok"] is True
    assert len(client2.calls) == 1  # only the continuation round hits the model
    resumed_messages = client2.calls[0]["messages"]
    assert any(m.get("role") == "tool" for m in resumed_messages)  # journaled history replayed
    assert charges2 == ["propose-tool-1"]  # the completed round was not re-charged
    assert (Path(result2["workspace"]) / "AGENTS.md").read_text(encoding="utf-8") == "# journaled\n"
    assert not _journal_paths(proposer2)  # cleared after the proposal fully succeeded
    assert (key_dir / "meta.json").exists()

    charges3, precalls3 = [], []
    client3 = FakeClient()  # any call raises AssertionError
    proposer3 = _proposer(tmp_path, [client3], charges=charges3, precalls=precalls3)
    result3 = proposer3.call("mission", seed, "job")
    assert result3["cached"] is True
    assert client3.calls == []


def test_completed_patch_completion_is_journaled_and_not_rebilled(tmp_path):
    """A crash right after the billed+journaled patch completion must not re-call the model."""
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    charges, precalls = [], []

    class CrashAfterWriteProposer(BYOKProposer):
        def _write_patch_files(self, files, guard, *, state):
            super()._write_patch_files(files, guard, state=state)
            raise RuntimeError("host died right after the writes")

    store = ConsumerStore(tmp_path / "home")
    client1 = FakeClient(
        ConsumerError("PROVIDER_UNAVAILABLE", "no tool support", "x"),
        _completion(text='{"files":[{"path":"AGENTS.md","content":"# patched\\n"}],"summary":"s"}'),
    )
    proposer = CrashAfterWriteProposer(
        store=store,
        managers=None,
        clients=[client1],
        work_root=tmp_path / "work",
        charge=lambda c, p: charges.append(p),
        precall=lambda p: precalls.append(p),
    )
    with pytest.raises(RuntimeError):
        proposer.call("mission", seed, "job")
    assert charges == ["propose-patch"]
    assert _journal_paths(proposer), "the billed patch completion must be journaled"

    resume_client = FakeClient()  # any model call on resume raises AssertionError
    resume_charges: list[str] = []
    resume = _proposer(
        tmp_path,
        [resume_client],
        charges=resume_charges,
        precalls=[],
        store=store,
    )
    result = resume.call("mission", seed, "job")
    assert result["ok"] is True
    assert resume_client.calls == []  # completed round never re-issued
    assert resume_charges == []  # ... and never re-charged
    assert (Path(result["workspace"]) / "AGENTS.md").read_text(encoding="utf-8") == "# patched\n"
    assert not _journal_paths(resume)


def test_tool_round_journal_replays_completed_rounds(tmp_path):
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    charges, precalls = [], []
    client2 = FakeClient(
        _completion(tool_calls=[_tool_call("write_file", {"path": "a.md", "content": "A\n"})]),
        _completion(tool_calls=[_tool_call("write_file", {"path": "b.md", "content": "B\n"})]),
        KeyboardInterrupt(),
    )
    proposer = _proposer(tmp_path / "r2", [client2], charges=charges, precalls=precalls)
    with pytest.raises(KeyboardInterrupt):
        proposer.call("mission", seed, "job")
    assert charges == ["propose-tool-0", "propose-tool-1"]
    resume_client = FakeClient(_completion(text="done"))
    resume = _proposer(tmp_path / "r2", [resume_client], charges=[], precalls=[])
    result = resume.call("mission", seed, "job")
    assert result["ok"] is True
    assert len(resume_client.calls) == 1
    workspace = Path(result["workspace"])
    assert (workspace / "a.md").read_text(encoding="utf-8") == "A\n"
    assert (workspace / "b.md").read_text(encoding="utf-8") == "B\n"


def test_cache_meta_gains_session_job_project_context(tmp_path):
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    charges, precalls = [], []
    store = ConsumerStore(tmp_path / "home")
    proposer = _proposer(
        tmp_path,
        [
            FakeClient(
                _completion(tool_calls=[_tool_call("write_file", {"path": "AGENTS.md", "content": "# new\n"})]),
                _completion(text="done"),
            )
        ],
        charges=charges,
        precalls=precalls,
        store=store,
    )
    proposer.cache_context = {"session_id": "sess-1", "job_id": "job-1", "project_id": "proj-1"}
    result = proposer.call("mission", seed, "job")
    assert result["ok"] is True
    meta_paths = list(proposer.cache_root.glob("*/meta.json"))
    assert len(meta_paths) == 1
    meta = json.loads(meta_paths[0].read_text(encoding="utf-8"))
    assert meta["session_id"] == "sess-1"
    assert meta["job_id"] == "job-1"
    assert meta["project_id"] == "proj-1"
    # a proposer without context keeps the fields nullable
    charges2, precalls2 = [], []
    proposer2 = _proposer(
        tmp_path / "plain",
        [
            FakeClient(
                _completion(tool_calls=[_tool_call("write_file", {"path": "AGENTS.md", "content": "# n2\n"})]),
                _completion(text="done"),
            )
        ],
        charges=charges2,
        precalls=precalls2,
        store=ConsumerStore(tmp_path / "plain-home"),
    )
    result2 = proposer2.call("mission2", seed, "job")
    assert result2["ok"] is True
    meta2 = json.loads(list(proposer2.cache_root.glob("*/meta.json"))[0].read_text(encoding="utf-8"))
    assert meta2["session_id"] is None
    assert meta2["job_id"] is None
    assert meta2["project_id"] is None


# --- tool-mode caps and harvest fidelity --------------------------------------------
def test_workspace_guard_rejects_traversal_absolute_and_symlink(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "link.md").write_text("x", encoding="utf-8")
    guard = WorkspaceGuard(root)
    with pytest.raises(ConsumerError) as exc:
        guard.path("../escape")
    assert exc.value.code == "CANDIDATE_UNSAFE"
    with pytest.raises(ConsumerError) as exc2:
        guard.path("/absolute/path.md")
    assert exc2.value.code == "CANDIDATE_UNSAFE"
    real_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path, "is_symlink", lambda self: True if self.name == "link.md" else real_is_symlink(self)
    )
    with pytest.raises(ConsumerError) as exc3:
        guard.path("link.md")
    assert exc3.value.code == "CANDIDATE_UNSAFE"


def _write_calls(paths: dict[str, str], ids=None):
    calls = []
    ids = ids or [f"c{i}" for i in range(len(paths))]
    for call_id, (path, content) in zip(ids, paths.items()):
        calls.append(_tool_call("write_file", {"path": path, "content": content}, call_id=call_id))
    return calls


def test_tool_caps_count_distinct_files_per_run_not_per_call(tmp_path):
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    charges, precalls = [], []
    eleven = {f"file_{i:02d}.md": f"content {i}\n" for i in range(11)}
    client = FakeClient(_completion(tool_calls=_write_calls(eleven)))
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    with pytest.raises(ConsumerError) as exc:
        proposer.call("mission", seed, "job")
    assert exc.value.code == "CANDIDATE_UNSAFE"

    # 11 rewrites of the SAME file stay within the distinct-file cap
    charges2, precalls2 = [], []
    same_file = [
        _tool_call("write_file", {"path": "one.md", "content": f"v{i}\n"}, call_id=f"c{i}")
        for i in range(11)
    ]
    client2 = FakeClient(_completion(tool_calls=same_file), _completion(text="done"))
    proposer2 = _proposer(tmp_path / "second", [client2], charges=charges2, precalls=precalls2)
    result2 = proposer2.call("mission", seed, "job")
    assert result2["ok"] is True
    assert (Path(result2["workspace"]) / "one.md").read_text(encoding="utf-8") == "v10\n"


def test_write_size_cap_is_cumulative_per_run(tmp_path):
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    big = "x" * 600_000
    charges, precalls = [], []
    client = FakeClient(
        _completion(tool_calls=_write_calls({"big1.md": big + "\n"})),
        _completion(tool_calls=_write_calls({"big2.md": big + "\n"})),
        _completion(text="done"),
    )
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    result = proposer.call("mission", seed, "job")
    workspace = Path(result["workspace"])
    assert (workspace / "big1.md").exists()
    assert not (workspace / "big2.md").exists()  # cumulative 1MB run cap refused the second write


def test_harvest_tree_is_read_byte_faithfully(tmp_path):
    big = "a" * 300_000  # above read_tree's old 256KB default, under the 1MB harness cap
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n", "skills/big.md": big})
    charges, precalls = [], []
    client = FakeClient(
        _completion(tool_calls=_write_calls({"AGENTS.md": "# new\n"})),
        _completion(text="done"),
    )
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    result = proposer.call("mission", seed, "job")
    tree = result["tree"]
    assert "…(truncated)" not in tree["skills/big.md"]
    assert tree["skills/big.md"] == big
    assert tree["AGENTS.md"] == "# new\n"


def test_patch_mode_whole_batch_rejected_on_unsafe_path(tmp_path):
    seed = _seed(tmp_path, {"AGENTS.md": "# old\n"})
    charges, precalls = [], []
    client = FakeClient(
        ConsumerError("PROVIDER_UNAVAILABLE", "no tool support", "x"),
        _completion(
            text=(
                '{"files":[{"path":"AGENTS.md","content":"# New\\n"},'
                '{"path":"../escape.md","content":"bad"}]}'
            )
        ),
    )
    proposer = _proposer(tmp_path, [client], charges=charges, precalls=precalls)
    with pytest.raises(ConsumerError) as exc:
        proposer.call("mission", seed, "job")
    assert exc.value.code == "CANDIDATE_UNSAFE"
    assert not (tmp_path / "escape.md").exists()
    # whole-batch reject: the valid file in the same batch was not written either
    workspace_files = list((tmp_path / "work").rglob("AGENTS.md"))
    for found in workspace_files:
        assert found.read_text(encoding="utf-8") == "# old\n"


def test_provider_local_flag_cannot_disable_gates():
    """Audit P0: a client-supplied "local": true must not disable the HTTPS rule,
    the pricing confirmation, or the data-policy ack. Locality is server-side only."""
    import pytest as _pytest

    from morphd.consumer.errors import ConsumerError
    from morphd.consumer.providers import validate_provider

    with _pytest.raises(ConsumerError) as exc:
        validate_provider(
            {
                "protocol": "openai-compatible",
                "base_url": "http://paid-cloud.example.invalid/v1",
                "model": "gpt",
                "local": True,
                "price": {"input_per_million": 0.0, "output_per_million": 0.0},
            }
        )
    assert exc.value.code == "INVALID_REQUEST"

    ok = validate_provider(
        {"protocol": "openai-compatible", "base_url": "http://localhost:11434/v1", "model": "m"}
    )
    assert ok["local"] is True
    assert ok["price"]["confirmed"] is True
    assert ok["data_policy_ack"] is True
