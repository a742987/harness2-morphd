# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Critical safety rules (from AGENTS.md — these override defaults)

**Never launch real hosts, GUI apps, or the user's applications.** An agent once probed the
real `PATH` and repeatedly opened the user's Codex++ GUI window.

- Never run host discovery/validation against the real machine: no `HostManager.discover()`,
  `inspect_executable()`, `hosts_discover(force=True)`, or `--version` probes of real
  `dsh`/`claude`/`codex`/Codex++ binaries.
- Use only the fake hosts in `tests/fakes/` (`dsh`, `claude`, `codex`) with an isolated temp
  `PATH`, `MORPHD_HOME`, `DSH_HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`. Host-discovery tests
  must clear `PATH`, stub `winreg`, and use temp directories.
- Tests needing a real binary must be explicitly marked (`network` marker) and run only with
  the user's approval. Never start a GUI/windowed process; if one starts accidentally, kill
  only that process tree and report it immediately.
- No background agent may read/modify the real user environment, host configuration,
  credentials, or sessions without explicit approval.

## Platform

Windows 10/11 x64 only (enforced by `morphd/platform_support.py:require_windows`). Python
3.12/3.13, Node >= 20. All Python commands must go through the Windows venv, never WSL:

```bash
./.venv-win/Scripts/python.exe -X utf8 -m pytest -q <paths>
```

## Commands

Setup (once): `py -3.12 -m venv .venv-win`, then
`.venv-win/Scripts/python.exe -m pip install -e ".[dev,tray,build]"`, plus
`npm --prefix consumer/web install`, `npm --prefix packages/cli install`,
`npm --prefix consumer/electron install --ignore-scripts`.

| Task | Command |
|---|---|
| Full validation (ruff + pytest + web + CLI + tray + Electron tests) | `npm test` |
| Python tests | `./.venv-win/Scripts/python.exe -X utf8 -m pytest -q` |
| Single Python test | `./.venv-win/Scripts/python.exe -X utf8 -m pytest -q tests/test_consumer.py::test_name` |
| Python lint | `./.venv-win/Scripts/ruff.exe check morphd tests` |
| Web UI lint (design check + tsc) / build / unit tests | `npm --prefix consumer/web run lint` / `run build` / `test` |
| Single web test | `npm --prefix consumer/web test -- src/api.test.ts` |
| Visual/a11y/keyboard matrix (Playwright + Edge) | `npm run web:visual` |
| Vendor SHA256 integrity check | `npm run verify:vendor` |
| Build Windows engine (PyInstaller → `dist/morphd-engine.exe`) | `npm run engine:build` |
| Package platform engine (`packages/platform/win32-x64/bin`) | `npm run package:win` |
| Full release (npm tarballs + Electron NSIS/portable + checksums) | `npm run release` |

Build/release scripts are PowerShell in `scripts/`. Ruff: line-length 100, rules E4/E7/E9/F/I.

## Project direction

See [the RSI design documents](docs/README.md) for the proposed plugin and SDK.
Treat the interface examples as design proposals until implemented.

### Upstream Harness²

`vendor/harness2-src/` is an **unmodified pinned copy** (commit `1cfe254e8d25`, Apache-2.0).
Never edit, patch, or fork it. `morphd/_upstream.py` resolves it (or `MORPHD_HARNESS2_SRC`)
only for the strict engine path; consumer paths must not require it. `npm run verify:vendor`
checks SHA256 integrity.

### Frontend and packaging

- `consumer/web/` (React 18 + Vite + TS) builds **into `morphd/consumer/webui/`**, which is
  shipped as Python package data and served by the local API. Rebuild after UI changes.
- Design constraint enforced by `consumer/web/scripts/check-design.mjs` at lint/build:
  only `#76B900`, `#FFFFFF`, `#000000`; no gray/gradients/transparency; radii 4/6/8/10px.
- `packages/cli/` (`@harness2-morphd/cli`) distributes the engine via
  `@harness2-morphd/win32-x64` `optionalDependencies` — no arbitrary `postinstall`, no
  runtime downloads. `consumer/electron/` wraps the same engine/UI; the engine exe is
  copied into `resources/engine/` at package time.

## Testing conventions

- `tests/conftest.py` provides the `env` fixture: temp `MORPHD_HOME`/`MORPHD_TASKS`,
  confirmed test pricing, and `.cmd` wrappers pointing `MORPHD_*_BIN` at `tests/fakes/`.
  Use these fixtures rather than inventing new isolation.
- Fakes cover single/multi-turn, usage, artifacts, scoring, approvals, budgets, gates,
  promotion/rollback for all three runtimes; behavior toggles via `FAKE_*` env vars.
- Real-runtime tests carry the `network` marker (see safety rules above).
- Report unverified behavior explicitly. Never substitute empty traces for unverified
  real-host behavior.
