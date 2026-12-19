"""Documentation links, package manifests, environment examples and CI workflows."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "document",
    [
        "README.md",
        "docs/README.md",
        "docs/morphd-evolution-draft.md",
        "docs/rsi/plugin.md",
        "docs/rsi/sdk.md",
        "docs/rsi/evaluation.md",
    ],
)
def test_local_document_links(document):
    body = read(document)
    assert body.startswith("# ")
    assert body.count("```") % 2 == 0
    for link in re.findall(r"\]\(([^)]+)\)", body):
        if link.startswith(("https://", "http://", "mailto:")):
            continue
        path, _, anchor = link.partition("#")
        source = ROOT / document
        target = source.parent / path if path else source
        assert target.exists(), f"{document} links to missing {link}"
        if anchor:
            headings = re.findall(
                r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.MULTILINE
            )
            slugs = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
            assert anchor in slugs, f"{document} links to missing heading {link}"


def test_rsi_docs_reachable_from_both_indexes():
    for index in ("README.md", "docs/README.md"):
        paths = re.findall(r"\]\(([^)]+)\)", read(index))
        for page in ("plugin", "sdk", "evaluation"):
            assert any(path.endswith(f"rsi/{page}.md") for path in paths)


@pytest.mark.parametrize("package", ["cli", "platform/win32-x64", "tray"])
def test_package_documentation_files_exist(package):
    directory = ROOT / "packages" / package
    manifest = json.loads((directory / "package.json").read_text(encoding="utf-8"))
    assert {"LICENSE", "NOTICE"} <= set(manifest["files"])
    for name in manifest["files"]:
        if name in ("LICENSE", "NOTICE") or name.endswith(".md"):
            assert (directory / name).is_file()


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
