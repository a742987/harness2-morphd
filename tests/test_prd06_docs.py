"""PRD v0.6 conformance regression tests for docs / contract / CI (area N, FIX-DOCS).

These assert the *structure and wording* obligations that the audit findings turned into
documentation requirements (C.5 CI stages, C.6 n/a rule with owners, C.8 coverage lists,
contract revision 2 amendments, ADR set 0004-0016, portable/offline user docs). They read
only files owned by the docs area, never touch product code, and fail loudly if a required
disclosure is dropped in a later edit.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# --- docs/help.md (C.8 帮助覆盖 + FR-C15 portable + FR-C14 offline + R6 npx primary) ---


def test_help_has_portable_and_support_matrix_and_offline_sections():
    text = read("docs/help.md")
    assert "## 便携版使用" in text
    assert "## 支持矩阵" in text
    assert "## 离线安装 / 内网镜像" in text


def test_help_step_one_is_npx_setup():
    text = read("docs/help.md")
    section = text.split("## 3 分钟上手", 1)[1].split("## ", 1)[0]
    assert "npx @harness2-morphd/cli@latest setup" in section
    # PRD §4.4 用户确认才适配 is documented in step 1.
    assert "--yes" in section


def test_help_portable_documentation():
    text = read("docs/help.md")
    portable = text.split("## 便携版使用", 1)[1].split("## ", 1)[0]
    for token in (
        "harness2-morphd-portable.exe",
        "harness2-morphd-setup.exe",
        "U 盘",
        "MORPHD_HOME",
        "--data-dir",
        "--portable",
        "morphd-data",
        "--home",
        "删除即卸载",
        "uninstall",
        "注册表",
    ):
        assert token in portable, token
    assert "`--data-dir` > `--portable` > `MORPHD_HOME`" in portable


def test_help_support_matrix_links_compatibility():
    text = read("docs/help.md")
    matrix = text.split("## 支持矩阵", 1)[1].split("## ", 1)[0]
    assert "compatibility.md" in matrix
    assert "Windows 10 / 11 x64" in matrix
    assert ">=20" in matrix
    for pin in ("0.2.1-rc.2", "2.1.302", "0.144.6"):
        assert pin in matrix, pin


def test_help_offline_install_commands():
    text = read("docs/help.md")
    offline = text.split("## 离线安装 / 内网镜像", 1)[1].split("## ", 1)[0]
    assert "npm install -g harness2-morphd-cli-" in offline
    assert "harness2-morphd-win32-x64-" in offline
    assert "--registry=" in offline


# --- docs/release-notes.md (C.5 发布说明要求) ---


def test_release_notes_v061_is_first_and_keeps_history():
    text = read("docs/release-notes.md")
    assert text.startswith("# Release notes — v0.6.1")
    assert "# Release notes — v0.6.0" in text
    assert "# Release notes — v0.5.0" in text
    assert text.index("# Release notes — v0.6.1") < text.index("# Release notes — v0.6.0") < text.index("# Release notes — v0.5.0")


def test_release_notes_v060_required_content():
    text = read("docs/release-notes.md")
    section = text.split("# Release notes — v0.5.0", 1)[0]
    for token in (
        "npx",
        "harness2-morphd-portable.exe",
        "harness2-morphd-setup.exe",
        "-PortableOnly",
        "## Support matrix",
        "## Migration 0.5 → 0.6",
        "## Known limitations (v0.6)",
        "--data-dir",
        "--portable",
        "morphd-data",
        "用户确认才适配",
        "--yes",
        "verification pending",
        "Authenticode",
        "telemetry",
        "no-op",
    ):
        assert token in section, token


def test_release_notes_migration_mentions_idempotent_migrations_and_rollback():
    text = read("docs/release-notes.md")
    migration = text.split("## Migration 0.5 → 0.6", 1)[1].split("## ", 1)[0]
    for token in ("idempotent", "re-run", "setup", "uninstall", "restore-original-harness",
                  "Downgrade"):
        assert token in migration, token


# --- docs/compatibility.md (accepted ranges agree with the code gate) ---


def test_compatibility_documents_accepted_ranges():
    text = read("docs/compatibility.md")
    assert "## Accepted version ranges" in text
    assert "major.minor" in text
    for token in ("`0.2.x`", "`2.1.x`", "`0.144.x`", "0.2.1-rc.2", "2.1.302", "0.144.6",
                  "COMPATIBLE_MINORS"):
        assert token in text, token


def test_compatibility_marks_portable_required():
    text = read("docs/compatibility.md")
    assert "harness2-morphd-portable.exe" in text
    assert "optional" in text.split("harness2-morphd-portable.exe", 1)[1][:200].lower()


# --- docs/architecture.md (Finding 16) ---


def test_architecture_is_v06_with_distribution_line():
    text = read("docs/architecture.md")
    assert "harness2-morphd v0.6 has two layers" in text
    assert "harness2-morphd-portable.exe" in text
    assert "diagnostic" in text
    assert "v0.5 has two layers" not in text


# --- docs/verification.md (Findings 14, 15, 7, 20 + honest visual wording) ---


def test_verification_na_register_has_owner_column():
    text = read("docs/verification.md")
    assert "| Item | Why | Owner | Follow-up |" in text
    for owner in ("Release owner", "Host-integration owner", "Legal", "Design"):
        assert owner in text, owner


def test_verification_registers_portability_na_rows():
    text = read("docs/verification.md")
    assert "arbitrary directory / removable disk" in text
    assert "--data-dir" in text and "morphd-data" in text
    assert "Delete-to-uninstall zero residue" in text


def test_verification_visual_matrix_wording_is_gates_not_baseline_diff():
    text = read("docs/verification.md")
    assert "advisory" in text
    assert "deterministic capture pipeline" in text
    # the n/a register carries the baseline-diff gap with owner/follow-up
    assert "Pixel baseline-diff screenshot regression" in text


def test_verification_artifact_rows_use_v06_names_and_current_release_state():
    text = read("docs/verification.md")
    assert "harness2-morphd-portable.exe" in text
    assert "harness2-morphd-setup.exe" in text
    assert "rebuilt 2026-11-28" in text.lower()
    assert "rebuild pending" not in text.lower()


def test_verification_provider_mock_coverage_and_real_gap_are_disclosed():
    text = read("docs/verification.md")
    lower = text.lower()
    assert "retired 2026-11-18" in lower
    assert "local threaded http fake provider" in lower
    assert "real model calls through byok" in lower
    # The old overclaim wording must be gone.
    assert "no dedicated mock coverage" not in lower
    assert "content-policy refusals are not bypassed by a fallback model" not in lower


def test_verification_privacy_contact_na_row_has_owner():
    text = read("docs/verification.md")
    assert "Privacy contact / data-controller" in text


def test_verification_v06_note_records_the_rerun_refresh():
    text = read("docs/verification.md")
    # The 2026-11-18 "implemented, verification pending" state must be resolved by an
    # executed refresh, not silently dropped.
    assert "Refreshed 2026-11-28" in text
    assert "2026-11-28 conformance fixes" in text


# --- docs/implementation-contract.md revision 2 (Findings 2, 3, 5, 6, 8) ---


def test_contract_header_marks_revision_2():
    text = read("docs/implementation-contract.md")
    assert "v0.6 修订 2（2026-11-18）" in text


def test_contract_preload_whitelist_includes_pick_folder():
    text = read("docs/implementation-contract.md")
    block = text.split("### C.4.6", 1)[1]
    assert "pickFolder(kind" in block
    assert "morphd:pick-folder" in block


def test_contract_key_ref_example_matches_live_format():
    text = read("docs/implementation-contract.md")
    assert '"key_ref": "keychain:morphd:provider:p_01"' in text
    assert '"key_ref": "keychain:morphd:p_01"' not in text


def test_contract_status_codes_and_version_idempotency_conventions():
    text = read("docs/implementation-contract.md")
    c43 = text.split("### C.4.3", 1)[1].split("### C.4.4", 1)[0]
    assert "423" in c43 and "502" in c43
    assert "VAULT_LOCKED" in c43 and "PROVIDER_UNAVAILABLE" in c43
    assert "Idempotency-Key" in c43
    assert "每条记录带" in c43
    assert "EGRESS_BLOCKED" in c43


def test_contract_notes_round_journal_resume():
    text = read("docs/implementation-contract.md")
    c44 = text.split("### C.4.4", 1)[1].split("### C.4.5", 1)[0]
    assert "round-journal" in c44


# --- docs/prd-mapping.md (Tasks 6; Findings 4, 7, 9, 10, 11) ---


def test_prd_mapping_provider_rows_match_mock_coverage():
    text = read("docs/prd-mapping.md")
    assert "| C5 | BYOK providers | done" in text
    assert "| C.3.9 BYOK proposer | done" in text
    assert "real provider credentials and endpoint runs remain" in text


def test_prd_mapping_deviation_bullets_and_adr_links():
    text = read("docs/prd-mapping.md")
    assert "Autopilot binds the conservative appetite" in text
    assert "Telemetry toggle is a reserved no-op" in text
    assert "Weekly cap is enforced globally" in text
    assert "read-only status" in text
    assert "`Idempotency-Key` is optional" in text
    assert "round-journal" in text
    assert "Hidden-term leak-scan" in text
    assert "foreground entry" in text
    assert "focus ring" in text.lower()
    assert "icons are exempt" in text
    for num in range(4, 17):
        assert f"ADR-{num:04d}" in text, f"ADR-{num:04d}"


def test_prd_mapping_adr_links_resolve():
    """Every docs/decisions/*.md link used in prd-mapping points to an existing file."""
    text = read("docs/prd-mapping.md")
    targets = re.findall(r"\(decisions/([^)]+\.md)\)", text)
    assert targets, "expected ADR links in prd-mapping"
    for target in targets:
        assert (ROOT / "docs" / "decisions" / target).is_file(), target


# --- docs/decisions ADR set (Finding 19, Task 7) ---

ADR_NUMBERS = list(range(4, 17))


@pytest.mark.parametrize("number", ADR_NUMBERS)
def test_adr_files_exist_and_follow_format(number):
    files = sorted((ROOT / "docs" / "decisions").glob(f"{number:04d}-*.md"))
    assert len(files) == 1, f"expected exactly one ADR-{number:04d} file"
    text = files[0].read_text(encoding="utf-8")
    assert text.startswith(f"# ADR-{number:04d}:")
    assert "**Status:**" in text
    for heading in ("## Context", "## Decision", "## Consequences"):
        assert heading in text, heading


# --- READMEs (Task 9, Finding 1) ---


def test_root_readme_distribution_offline_portable():
    text = read("README.md")
    assert "harness2-morphd-portable.exe" in text
    assert "harness2-morphd-setup.exe" in text
    assert "--registry=" in text
    assert "npm install -g harness2-morphd-cli-" in text
    assert "npx @harness2-morphd/cli@latest setup" in text
    # offline section references, portable flags documented
    for token in ("--data-dir", "--portable", "--yes"):
        assert token in text, token


def test_cli_readme_offline_and_yes():
    text = read("packages/cli/README.md")
    assert "Offline / intranet-mirror install" in text
    assert "--registry=" in text
    assert "npm install -g harness2-morphd-cli-" in text
    assert "--yes" in text
    assert "confirm" in text.lower()


def test_electron_readme_launch_args():
    text = read("consumer/electron/README.md")
    for token in ("--data-dir", "--portable", "morphd-data", "harness2-morphd-portable.exe",
                  "harness2-morphd-setup.exe", "-PortableOnly"):
        assert token in text, token


# --- docs/runbook.md (Task 10) ---


def test_runbook_artifact_policy_and_gate():
    text = read("docs/runbook.md")
    assert "harness2-morphd-portable.exe" in text
    assert "harness2-morphd-setup.exe" in text
    assert "-PortableOnly" in text
    assert "verify_release.ps1" in text
    assert "morphd/__init__.py" in text
    assert "--data-dir" in text


# --- .env.example (comment-only documentation) ---


def test_env_example_documents_portable_precedence():
    text = read(".env.example")
    assert "--data-dir" in text
    assert "--portable" in text
    assert "morphd-data" in text
    assert "--home" in text
    assert "--data-dir > --portable > MORPHD_HOME" in text


# --- workflows (Tasks 11/12; Findings 17, 18) ---


def _load_workflow(name: str) -> dict:
    return yaml.safe_load(read(f".github/workflows/{name}"))


def _step_runs(job: dict) -> str:
    return "\n".join(str(step.get("run", "")) for step in job["steps"])


def test_windows_workflow_is_valid_and_blocks_required_stages():
    doc = _load_workflow("windows.yml")
    job = doc["jobs"]["test"]
    runs = _step_runs(job)
    # C.5 blocking stages: web design lint, visual matrix, packaging smoke + verify
    assert "npm --prefix consumer/web run lint" in runs
    assert "npm run web:visual" in runs
    assert "npm run release -- -SkipTests" in runs
    assert "npm run verify:release" in runs


def test_windows_workflow_matrix_is_broadened():
    doc = _load_workflow("windows.yml")
    matrix = doc["jobs"]["test"]["strategy"]["matrix"]
    assert matrix["python-version"] == ["3.12", "3.13"]
    assert matrix["node-version"] == ["20", "22", "24"]
    # full-suite gating uses the MORPHD_FULL_SUITE env flag documented in a comment
    text = read(".github/workflows/windows.yml")
    assert "MORPHD_FULL_SUITE" in text
    assert "tractable" in text  # documented trade-off comment


def test_release_workflow_version_gate_covers_new_version_sites():
    doc = _load_workflow("release.yml")
    runs = _step_runs(doc["jobs"]["build"])
    assert "morphd/__init__.py" in runs
    assert "__version__ =" in runs or "__version__" in runs
    assert "packages/cli/src/index.ts" in runs
    assert 'const VERSION' in runs
    # existing gate stays
    assert "APP_VERSION" in runs
    assert "pyproject.toml" in runs


def _workflow_trigger(doc: dict) -> dict:
    # PyYAML 1.1 resolves the bare `on` key to True; accept either spelling.
    return doc["on"] if "on" in doc else doc[True]


def test_release_workflow_yaml_parses_and_keeps_tag_gate():
    doc = _load_workflow("release.yml")
    assert "v*" in _workflow_trigger(doc)["push"]["tags"]
    runs = _step_runs(doc["jobs"]["build"])
    assert "GITHUB_REF_NAME" in runs
