"""PRD-v0.6 conformance regressions for the engine layer (FIX-ENGINE brief).

Covers: C.3.1 hidden-terms leak semantics (pristine workspace scan + high-signal filter),
C.3.1 relative-only check paths (drive-absolute rejection), C.3.2 controls_hash on
early-failure meta, C.3.4 confirmed:false pricing refusal, C.3.6 `.env*` superset skip
pattern and AST dynamic-execution/module-write heuristics, plus the dead-code minors.
"""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import pytest
import yaml

from morphd import contract, evaluation, pricing, runtimes, sanitize, security, store
from morphd.budget import BudgetGuard, Limits
from morphd.contract import ContractError, TaskContract, UserTurn
from morphd.runtimes.base import BaseAdapter


def _adapter(env, runtime: str = "dsh"):
    return runtimes.build_adapter(
        runtime,
        tasks=contract.TaskStore(env["settings"].tasks_root),
        settings=env["settings"],
        price=env["price"],
        guard=BudgetGuard(limits=Limits(usd=10, calls=100)),
        model="deepseek-flash" if runtime == "dsh" else "fake-model",
    )


def _read_meta(run_dir: Path) -> dict:
    return json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))


# --- Finding 1: C.3.6 `.env*` superset skip pattern ---------------------------------------


def test_dotenv_prefixed_names_are_secret_filenames():
    for name in (".env", ".env.local", ".env_backup", ".envold", ".ENV".lower(), "prod.env"):
        assert sanitize.is_secret_filename(name), name
    for name in ("environment.yml", "env", "notes.txt", "a.envx", "main.py"):
        assert not sanitize.is_secret_filename(name), name


def test_sanitize_tree_skips_dotenv_prefixed_files(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "README.md").write_text("task", encoding="utf-8")
    (src / ".env_backup").write_text("TOKEN=topsecretvalue123\n", encoding="utf-8")
    (src / ".envold").write_text("TOKEN=topsecretvalue123\n", encoding="utf-8")
    dest = tmp_path / "dest"
    report = sanitize.sanitize_tree(src, dest)
    assert ".env_backup" in report.skipped_secret_files
    assert ".envold" in report.skipped_secret_files
    assert not (dest / ".env_backup").exists()
    assert not (dest / ".envold").exists()
    assert (dest / "README.md").is_file()


# --- Finding 2: C.3.6 AST heuristics (builtins.compile, module-scope .write) ---------------


def test_scan_python_flags_builtins_compile_but_not_re_compile():
    violations = security.scan_python(
        "scripts/x.py", "import builtins\npayload = builtins.compile('1+1', '<s>', 'eval')\n"
    )
    assert any("dynamic execution" in v and "compile" in v for v in violations)
    # re.compile is regex compilation, explicitly allowed even at import time.
    assert security.scan_python("scripts/x.py", "import re\nPATTERN = re.compile('x')\n") == []
    assert security.scan_python("scripts/x.py", "compile('1+1', '<s>', 'eval')\n")


def test_scan_python_flags_module_scope_open_write_and_writelines():
    assert security.scan_python("scripts/x.py", "fh = open('data.txt')\nfh.write('boom')\n")
    assert security.scan_python("scripts/x.py", "fh = open('data.txt')\nfh.writelines(['a'])\n")
    assert security.scan_python("scripts/x.py", "pos = open('f.txt').write('x')\n")
    # The same write inside a function (executed under __main__) stays allowed.
    assert (
        security.scan_python(
            "scripts/x.py",
            "\ndef go():\n    fh = open('data.txt')\n    fh.write('ok')\n",
        )
        == []
    )


# --- Finding 3: C.3.1 hidden_terms high-signal filter --------------------------------------


def _terms_for(checks: list[dict]) -> list[str]:
    task = TaskContract.new(
        task_ref="ht-1",
        instruction="do it",
        workspace_sha256="0" * 64,
        domain="demo",
        checks=checks,
    )
    return task.hidden_terms()


def test_hidden_terms_high_signal_rules():
    digest = store.sha256_text("hidden-total")
    terms = _terms_for(
        [
            {"type": "json_equals", "path": "m.json", "pointer": "/ok", "value": True},
            {"type": "json_equals", "path": "m.json", "pointer": "/n", "value": False},
            {"type": "json_equals", "path": "m.json", "pointer": "/z", "value": None},
            {"type": "json_equals", "path": "m.json", "pointer": "/s", "value": "abcdefg"},
            {"type": "json_equals", "path": "m.json", "pointer": "/s", "value": "atleast8!"},
            {"type": "json_equals", "path": "m.json", "pointer": "/i", "value": 12345},
            {"type": "json_equals", "path": "m.json", "pointer": "/i", "value": 123456},
            {"type": "json_equals", "path": "m.json", "pointer": "/i", "value": 100.0},
            {"type": "json_equals", "path": "m.json", "pointer": "/i", "value": 0.000123456},
            {"type": "json_equals", "path": "m.json", "pointer": "/l", "value": [1, 2]},
            {"type": "file_regex", "path": "a.txt", "pattern": "visible-regex"},
            {"type": "file_regex", "path": "b.txt", "pattern": "hidden-regex", "hidden": True},
            {"type": "file_contains", "path": "c.txt", "text": "plain-text"},
            {"type": "file_contains", "path": "d.txt", "text": "hidden-text", "hidden": True},
            {"type": "file_sha256", "path": "e.bin", "sha256": digest},
        ]
    )
    # Booleans/null/containers/small numbers/short strings are never terms unless hidden:true.
    assert "true" not in terms
    assert "false" not in terms
    assert "null" not in terms
    assert "abcdefg" not in terms
    assert "12345" not in terms
    assert "100.0" not in terms
    assert "[1,2]" not in terms
    # High-signal json_equals values are terms.
    assert "atleast8!" in terms
    assert "123456" in terms
    assert "0.000123456" in terms
    # Visible regex/contains material stays out; hidden-marked material is in.
    assert "visible-regex" not in terms
    assert "plain-text" not in terms
    assert "hidden-regex" in terms
    assert "hidden-text" in terms
    # file_sha256 digests are always high-signal; explicit hidden wins for any value.
    assert digest in terms
    assert "true" in _terms_for(
        [{"type": "json_equals", "path": "f.json", "pointer": "/t", "value": True,
          "hidden": True}]
    )


def test_json_equals_true_example_task_runs_clean_end_to_end(env, add_task):
    # C.3.1 contract example: a json_equals /ok true check plus a high-signal expected value
    # that the deliverable legitimately reproduces ("from fake dsh" is what the fake host
    # writes into hello.txt). The run must be done, not security-failed.
    ref = add_task(
        "example-true",
        checks=[
            {"type": "file_exists", "path": "hello.txt"},
            {"type": "json_equals", "path": "out/meta.json", "pointer": "/ok", "value": True},
            {
                "type": "json_equals",
                "path": "hello.txt",
                "pointer": "/greeting",
                "value": "from fake dsh",
            },
        ],
    )
    task = contract.TaskStore(env["settings"].tasks_root).get(ref)
    terms = task.hidden_terms()
    assert "true" not in terms  # trivial boolean never becomes a term
    assert "from fake dsh" in terms  # high-signal string is a term...
    adapter = _adapter(env)
    adapter.preflight()
    run_dir = adapter.execute(ref, None, "example-true-run")
    meta = _read_meta(run_dir)
    # ...but a term contained only in the agent's produced deliverable is not a leak.
    assert meta["status"] == "done"
    assert meta["security"]["leaks"] == []
    content = (run_dir / "workspace" / "hello.txt").read_text(encoding="utf-8")
    assert "from fake dsh" in content
    assert (run_dir / ".morphd-complete").is_file()


def test_hidden_term_planted_in_input_workspace_fails_the_run(env, add_task, tmp_path):
    from morphd.security import SecurityError

    ws = tmp_path / "leaky-input"
    ws.mkdir()
    (ws / "README.md").write_text("Produce hello.txt.", encoding="utf-8")
    (ws / "notes.md").write_text("context Q3eagle91827364 end\n", encoding="utf-8")
    ref = add_task(
        "planted-input",
        instruction="Write hello.txt with the word hello.",
        checks=[
            {
                "type": "file_contains",
                "path": "hello.txt",
                "text": "Q3eagle91827364",
                "hidden": True,
            }
        ],
        ws=ws,
    )
    adapter = _adapter(env)
    adapter.preflight()
    with pytest.raises(SecurityError):
        adapter.execute(ref, None, "planted-input-run")
    run_dir = adapter.runs_root / "rollouts" / "planted-input" / "planted-input-run"
    meta = _read_meta(run_dir)
    assert meta["status"] == "security-failed"
    assert any("workspace file notes.md" in p for p in meta["security"]["leaks"])
    assert not (run_dir / ".morphd-complete").exists()


def test_hidden_term_in_instruction_is_rejected(env, add_task):
    from morphd.security import SecurityError

    ref = add_task(
        "leaky-instruction",
        instruction="Write hello.txt with the marker EAGLE-LANDED-91827364.",
        checks=[
            {
                "type": "file_contains",
                "path": "hello.txt",
                "text": "EAGLE-LANDED-91827364",
                "hidden": True,
            }
        ],
    )
    adapter = _adapter(env)
    adapter.preflight()
    with pytest.raises(SecurityError):
        adapter.execute(ref, None, "leaky-instruction-run")
    run_dir = adapter.runs_root / "rollouts" / "leaky-instruction" / "leaky-instruction-run"
    meta = _read_meta(run_dir)
    assert meta["status"] == "security-failed"
    assert any("instruction exposes" in p for p in meta["security"]["leaks"])


def test_sha256_hidden_term_in_trajectory_fails_the_run(env, add_task):
    from morphd.security import SecurityError

    digest = store.sha256_text("hidden-total-v7")
    turns = [
        UserTurn("FAIL_FIRST: write hello.txt with the totals."),
        UserTurn(
            f"The totals are wrong; the expected digest is {digest}.", corrective=True
        ),
    ]
    ref = add_task(
        "trajectory-digest",
        instruction=turns[0].text,
        turns=turns,
        checks=[{"type": "file_sha256", "path": "out/total.txt", "sha256": digest}],
    )
    task = contract.TaskStore(env["settings"].tasks_root).get(ref)
    assert digest in task.hidden_terms()
    adapter = _adapter(env)
    adapter.preflight()
    with pytest.raises(SecurityError):
        adapter.execute(ref, None, "trajectory-digest-run")
    run_dir = adapter.runs_root / "rollouts" / "trajectory-digest" / "trajectory-digest-run"
    meta = _read_meta(run_dir)
    assert meta["status"] == "security-failed"
    assert any("trajectory exposes" in p for p in meta["security"]["leaks"])
    # The digest was never planted in the input workspace — only in the trajectory.
    assert not any("workspace file" in p for p in meta["security"]["leaks"])


def test_assert_no_leaks_workspace_param_is_input_workspace(env, tmp_path):
    # Interface pin for other agents: the scanned tree must be the pristine input workspace.
    ws = tmp_path / "pristine"
    ws.mkdir()
    (ws / "answer.txt").write_text("zz hidden zz\n", encoding="utf-8")
    problems = security.assert_no_leaks(["hidden"], "solve it", input_workspace=ws)
    assert any("answer.txt" in p for p in problems)


# --- Finding 4: C.3.2 controls_hash present on early-failure meta ---------------------------


def test_early_failure_meta_carries_controls_hash(env, add_task):
    ref = add_task("tamper-meta")
    workspace = contract.TaskStore(env["settings"].tasks_root).workspace_dir(ref)
    (workspace / "README.md").write_text("tampered", encoding="utf-8")
    adapter = _adapter(env)
    adapter.preflight()
    with pytest.raises(ValueError, match="workspace hash mismatch"):
        adapter.execute(ref, None, "tamper-meta-run")
    meta = _read_meta(adapter.runs_root / "rollouts" / "tamper-meta" / "tamper-meta-run")
    assert meta["status"] == "failed"
    assert set(meta) >= {"controls_hash", "achieved", "delivered", "bucket", "reason",
                         "usage", "cost_usd", "security", "approvals", "replay"}
    assert len(str(meta["controls_hash"])) == 64


def test_done_run_controls_hash_matches_controls(env, add_task):
    ref = add_task("controls-meta")
    adapter = _adapter(env)
    adapter.preflight()
    run_dir = adapter.execute(ref, None, "controls-meta-run")
    meta = _read_meta(run_dir)
    assert meta["controls_hash"] == store.payload_hash(adapter.controlled_variables())


# --- Finding 5: C.3.1 drive-absolute paths rejected at the contract boundary ----------------


@pytest.mark.parametrize(
    "bad_path",
    ["C:/Windows/x.txt", "c:\\out\\x.txt", "D:out/report.md", "\\server\\share\\x", "/abs/x"],
)
def test_contract_rejects_absolute_check_paths(bad_path):
    with pytest.raises(ContractError):
        TaskContract.new(
            task_ref="abs-1",
            instruction="do it",
            workspace_sha256="0" * 64,
            domain="demo",
            checks=[{"type": "file_exists", "path": bad_path}],
        )


def test_contract_rejects_absolute_glob_and_deliverable_paths():
    with pytest.raises(ContractError):
        TaskContract.new(
            task_ref="abs-2",
            instruction="do it",
            workspace_sha256="0" * 64,
            domain="demo",
            checks=[{"type": "files_glob", "glob": "C:/tmp/*.md", "min_count": 1}],
        )
    with pytest.raises(ContractError):
        TaskContract.new(
            task_ref="abs-3",
            instruction="do it",
            workspace_sha256="0" * 64,
            domain="demo",
            expected_deliverables=["C:\\out\\report.md"],
        )


def test_relative_backslash_paths_are_normalized_and_accepted():
    # A mid-path backslash normalizes to a relative POSIX path; only leading separators and
    # drive-absolute forms are rejected.
    task = TaskContract.new(
        task_ref="rel-1",
        instruction="do it",
        workspace_sha256="0" * 64,
        domain="demo",
        checks=[{"type": "file_exists", "path": "out\\report.md"}],
    )
    assert task.checks[0]["path"] == "out\\report.md"
    assert contract._safe_path("out\\report.md", "p") == "out/report.md"


def test_safe_path_directly_rejects_drive_paths():
    for bad in ("C:/x", "z:/a/b", "C:\\x"):
        with pytest.raises(ContractError):
            contract._safe_path(bad, "criteria.checks[0].path")
    for good in ("out/report.md", "./x", "a/b.env"):
        contract._safe_path(good, "criteria.checks[0].path")


def test_schema_safe_path_rejects_drive_absolute():
    schema = contract._schema()
    pattern = schema["$defs"]["safePath"]["pattern"]
    import re as _re

    assert _re.match(pattern, "C:/x") is None
    assert _re.match(pattern, "\\\\server\\share") is None
    assert _re.match(pattern, "out/report.md")
    assert _re.match(pattern, "a/../b") is None


# --- Finding 6: C.3.4 confirmed:false blocks real runs ---------------------------------------


def _run_options(**overrides):
    from morphd import runner

    opts = runner.RunOptions(
        runtimes=["dsh"],
        k=1,
        modes=("parallel",),
        split="test",
        budget_usd={"dsh": 10.0},
        budget_calls={"dsh": 100},
        proposer_channel="claude_cli",
        proposer_model="fake-proposer",
        models={"dsh": "deepseek-flash"},
    )
    for key, value in overrides.items():
        setattr(opts, key, value)
    return opts


def _write_unconfirmed_pricing(env):
    price_path = Path(env["settings"].pricing_path)
    table = yaml.safe_load(price_path.read_text(encoding="utf-8"))
    table["confirmed"] = False
    price_path.write_text(yaml.safe_dump(table, sort_keys=False), encoding="utf-8")


def test_unconfirmed_pricing_refuses_real_runs_but_allows_dry_run(env, add_task, monkeypatch,
                                                                  capsys):
    from morphd import runner

    add_task("pricing-1", split="test")
    monkeypatch.setattr(runner, "_check_proposer_ready", lambda channel: None)
    _write_unconfirmed_pricing(env)
    price = pricing.Pricing.load(env["settings"].pricing_path)
    assert price.confirmed is False
    with pytest.raises(pricing.PricingError, match="confirmed: false"):
        price.require_confirmed()
    # A real run refuses before any rollout directory or model call exists.
    with pytest.raises(pricing.PricingError):
        runner.execute(_run_options(), env["settings"])
    assert not (env["settings"].runtime_runs_root("dsh") / "rollouts" / "pricing-1").exists()
    # --dry-run still succeeds and surfaces the warning.
    result = runner.execute(_run_options(dry_run=True), env["settings"])
    captured = capsys.readouterr().out
    assert result["dry_run"] is True
    assert "confirmed:false" in captured
    # And a confirmed table passes the guard.
    table = yaml.safe_load(Path(env["settings"].pricing_path).read_text(encoding="utf-8"))
    table["confirmed"] = True
    Path(env["settings"].pricing_path).write_text(
        yaml.safe_dump(table, sort_keys=False), encoding="utf-8"
    )
    pricing.Pricing.load(env["settings"].pricing_path).require_confirmed()


# --- Finding 7: duplicate _hard_always_on_bytes removed --------------------------------------


def test_hard_always_on_bytes_defined_once_on_base_adapter():
    tree = ast.parse(inspect.getsource(BaseAdapter))
    defs = [
        node
        for node in tree.body[0].body
        if isinstance(node, ast.FunctionDef) and node.name == "_hard_always_on_bytes"
    ]
    assert len(defs) == 1
    assert BaseAdapter._hard_always_on_bytes(None) == 0


# --- Finding 8: evaluation._turn_cost is wired, not dead code --------------------------------


def test_turn_cost_helper_used_for_convergence_cost():
    tree = ast.parse(inspect.getsource(evaluation))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_turn_cost"
    ]
    assert calls, "evaluation._turn_cost must be used, not dead code"
    task = TaskContract.new(
        task_ref="tc-1",
        instruction="u1",
        workspace_sha256="0" * 64,
        domain="demo",
        user_turns=[UserTurn("u1"), UserTurn("u2", corrective=True)],
    )
    assert evaluation._turn_cost({"convergence_turns": 2}, task) == 2
    assert evaluation._turn_cost({"convergence_turns": None}, task) == task.max_turns() + 1
