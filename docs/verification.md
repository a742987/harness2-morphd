# Verification record (2026-10-24, refreshed 2026-11-28 and 2026-12-09, Windows 10/11 x64)

> **2026-12-09 optimization pass**: a full-repo audit fixed and regression-tested: cmd.exe
> argument injection for `.cmd`/`.bat` hosts, provider redirect credential leaks and
> unbounded response bodies, budget-reservation leaks on unexpected job errors, a
> transcript decompression bomb, enqueue/attention/settings read-modify-write races,
> snapshot pruning that broke revert, GBK/CRLF harness-file corruption on apply, missing
> hidden-term scanning for nested `json_equals` answers and UTF-16 workspace files, and
> polling hot spots (host discovery probes, log-tail parsing, budget-journal parsing,
> disk walks, pid checks). Frontend: request timeouts/sequencing, onboarding no longer
> unmounts mid-wizard, `start_minimized` is honored, and a restarted engine reloads the
> window. Automated counts below are the 2026-12-09 rerun: **380 pytest** plus the same
> 30 web / 7 CLI / 2 tray / 20 Electron suites.

> **v0.6 note (2026-11-18)**: the counts and artifact rows below were the last *executed*
> evidence, captured at v0.5.0. The v0.6 conformance fixes (portable launch arguments, setup
> confirmation, API response-shape alignment, leak-scan semantics, caps, etc.) were marked
> "implemented, verification pending" until the integrator re-ran the suites.
> **Refreshed 2026-11-28**: every automated suite below was re-executed on this workspace at
> 0.6.0 sources (see the Automated results table); the pending *automated* items are now
> verified. Items needing a real host, clean VM, GUI acceptance, code signing, or legal input
> remain open in the n/a register below.
> Per contract C.6/C.7 the n/a register below carries an owner column.

> **2026-11-28 conformance fixes**: the Electron `pickFolder` bridge now resolves
> `string | null` exactly as contract C.4.6 revision 2 specifies (main returns the path or
> `null`; the web layer keeps the documented `{path}` envelope for the HTTP fallback);
> the discovery tests no longer fall back to the real user home (`DEFAULT_CONFIG_DIR` is
> isolated in `tests/test_prd06_hosts.py::_isolate`); the deferred auto-apply test seeds
> `created_at` through the same frozen clock the sweep compares against; session/job/
> candidate list endpoints are sorted deterministically (newest-first by timestamp + id)
> instead of by file mtime; and the visual matrix gained a deterministic capture pipeline
> (fixed run root, frozen seeding/browser clock, reduced motion, hidden scrollbars, stable
> list order) with the screenshot-hash baseline reporting drift as advisory only.

Environment: Windows 11 Pro x64 (10.0.26200), Windows Python 3.12.8, Node 24.12.0,
Windows PowerShell 5.1, Microsoft Edge. The pinned Harness² `1cfe254e8d25` remains vendored
unmodified. WSL is used only for repository editing; every test and build below runs with
Windows binaries. Real hosts are never launched by the test suite: discovery/adaptation tests
use the fake hosts in `tests/fakes/` with an isolated `PATH`, `MORPHD_HOME` and host config
variables.

## Automated results

| Suite | Command | Result |
|---|---|---|
| Engine + consumer | `.venv-win\Scripts\python.exe -X utf8 -m pytest -q` | **380 collected, all pass (2026-12-09 rerun)** |
| Python lint | `.venv-win\Scripts\ruff.exe check morphd tests` | all checks pass (2026-11-28 rerun) |
| Vendor integrity | `powershell scripts\verify_vendor.ps1` | all vendored files OK (2026-11-28 rerun) |
| Web unit | `npm --prefix consumer/web test` | 30 Vitest tests pass (2026-11-28 rerun) |
| Web design lint | `npm --prefix consumer/web run lint` | three-color/radius/lint + tsc pass |
| Web build | `npm --prefix consumer/web run build` | Vite build pass; UI assets emitted |
| Visual/a11y matrix | `npm --prefix consumer/web run test:visual:matrix` | **PASS (2026-11-28; re-run 2026-12-09): 47 axe scans, 50 screenshots, 13/13 keyboard checks; 0 serious/critical/moderate/minor; 0 horizontal overflow. Runs with a deterministic capture pipeline; the screenshot-hash baseline reports drift as advisory (fractional-DPI rasterization noise) — pixel baseline-diff remains an n/a register item.** |
| NPM CLI | `npm --prefix packages/cli test` | 7/7 pass (fake engine, `.cmd` launcher path; 2026-11-28 rerun) |
| Tray helper | `npm --prefix packages/tray test` | 2/2 pass (attach-only, no host spawn) |
| Electron security | `npm --prefix consumer/electron test` | 20/20 pass (sandbox/CSP/IPC/preload/folder picker/checksum/data-dir precedence; 2026-11-28 rerun) |
| Electron typecheck/build | `npm --prefix consumer/electron run build` | tsc pass |
| Full workspace test | `npm test` | ruff + 380 pytest + web + CLI + tray + Electron pass (2026-12-09) |
| Release verification | `powershell scripts\verify_release.ps1 -ReleaseDir release -AllowUnsigned` | **release verification: OK (2026-11-28 rerun)** |

The new regression groups cover:

- dangerous API writes (`apply`, `revert`, `hosts/adapt`, `hosts/uninstall`,
  `privacy/delete`, `settings/reset`, `diagnostics/reset-learning`, provider delete-all)
  rejected without `confirm: true`;
- list endpoints return arrays as documented, and `/api/exports/{name}` returns 404 instead of
  crashing;
- duplicate `SessionEnd` events preserve the existing job link and do not double-count trial
  sessions;
- manual analysis cannot bypass pause/vacation, while a sensitive project remains manual-only
  with a preview;
- project budgets can only tighten, never exceed, the global hard cap;
- the Claude harness surface never includes `.claude/settings*.json` or hooks, and apply writes
  only changed/added files;
- legacy plaintext provider keys are removed from `providers.json` and from public payloads;
- hidden criteria terms are rejected inside workspace files, and nested network imports,
  `os.exec*`/`spawn*`, and credential/absolute-path reads are rejected by the Python scanner;
- failed rollouts report `delivered` and `correction_messages` as `null` rather than fabricated
  `false`/`0`;
- the BYOK proposer bridge returns the upstream `Reply` shape and charges the engine budget guard;
- provider add/test/delete-all runs against the OpenAI-compatible fake endpoint (connection
  test with tool-mode + JSON probes, usage/cost mapping, tiny test-budget cap ledgered through
  `ConsumerBudget`, no plaintext in payload or export); as of the 2026-11-18 v0.6 conformance
  pass, `tests/test_prd06_byok.py` additionally exercises the Anthropic/Gemini wire shapes,
  JSON patch-mode writer + whole-batch reject, fallback ordering (`fallback_used` on
  auth/429/unavailable, never on a content-policy refusal), `max_attempts` retry charging,
  WorkspaceGuard path rejection, and round-journal resume without re-billing (fresh full
  suite green: 191 pytest; the suite grew to 335 collected by the 2026-11-28 rerun);
- tab/radio widgets are arrow-key operable; the visual matrix drives the History tabs and the
  full apply/revert flow with the keyboard;
- a `null` (unknown) completion signal is triaged as a signal and analyzed, not treated as a
  smooth-session no-op;
- auto-apply is skipped when there is no independent baseline (only the just-failed session), and
  is allowed once a prior non-paused session exists for the same host+project;
- the trial baseline excludes paused/vacation sessions;
- applying a candidate after a manual edit to its target file raises `APPLY_CONFLICT` and keeps
  the candidate at `needs_apply` (distinct from `CANDIDATE_STALE` on unrelated harness drift);
- failed/interrupted engine runs still write every required `meta.json` outcome field as `null`;
- an unmapped end reason mapped to bucket `other` records an explicit metric `warning`, and
  `turns_available` marks a runtime that reported no turn count;
- unrecognized dsh session events are recorded and degraded rather than silently dropped;
- `max_attempts` retry charging is implemented (each retry reserves/charges the budget per
  real call) but the bridge test stubs the inner proposer, so the retry path itself is not
  exercised by the automated suite (see n/a register);
- the Python scanner rejects a module-scope file write even when it is the value of an assignment
  (`p = Path("f").write_text(...)`) while leaving the same write inside a function allowed;
- stricter settings/project validation rejects non-boolean cadence flags, model refs that are not
  `provider/model`, and project budgets/cadence out of range.

## Windows packaging results (rebuilt 2026-12-09, v0.6.1)

Executed the full release pipeline locally after the 2026-12-09 suites were green:
`powershell scripts\build_release.ps1 -SkipTests -ElectronMirror … -BuilderMirror …`
(`-SkipTests` skips only the nested repeat; `npm test` and the visual matrix had already
passed). `verify_release.ps1 -ReleaseDir release -AllowUnsigned` → **release verification:
OK**.

| Artifact | Result |
|---|---|
| Engine | PyInstaller `--onefile` → `dist\morphd-engine.exe` (26.5 MB); `version` prints 0.6.1 + pinned runtime versions |
| Platform package | `harness2-morphd-win32-x64-0.6.1.tgz` (27.5 MB, engine + `SHA256SUMS`), sha256 `c5e22517…13603a02` |
| CLI package | `harness2-morphd-cli-0.6.1.tgz` (10,199 bytes) |
| Tray package | `harness2-morphd-tray-0.6.1.tgz` (6,761 bytes) |
| Electron portable (required) | `harness2-morphd-portable.exe` (108,893,143 bytes), sha256 `eebad071…f87cdc52` |
| Electron NSIS (optional) | `harness2-morphd-setup.exe` (109,116,281 bytes), sha256 `89c29ba5…49926bd55` |
| Signing | **Unsigned** — no Authenticode certificate configured; `signing-status.json` records it |
| Checksums / SBOM | `release\SHA256SUMS-windows.txt` (7 files); CycloneDX 1.5 SBOM with 56 components / 5 release artifacts |
| Verification | `verify_release.ps1 -AllowUnsigned` OK (complete checksums, SBOM, portable present, unsigned explicitly allowed) |

## Windows packaging results (rebuilt 2026-11-28, v0.6.0)

> Executed 0.6.0 rebuild via `npm run release -- -SkipTests -ElectronMirror … -BuilderMirror …`
> (npmmirror used because github.com release downloads time out from this network; the mirror
> only affects build-time binary downloads, not the shipped artifacts). The suite was green
> before the build (335 pytest / 30 web / 7 CLI / 2 tray / 20 Electron; visual matrix PASS);
> `-SkipTests` only skipped the in-build repeat. `verify_release.ps1
> -AllowUnsigned` → **release verification: OK** (checksums complete, SBOM CycloneDX 1.5 with
> 5 hashed release artifacts, explicit unsigned status, required portable artifact present).
> Artifacts embed the 2026-11-28 sources (pickFolder bridge shape, home sr-only table fix,
> deterministic list ordering).

| Artifact | Result |
|---|---|
| Engine | PyInstaller `--onefile` → `dist\morphd-engine.exe` (27.9 MB) |
| Engine smoke | `version` prints 0.6.0 and pinned runtime versions from the packaged executable (see below) |
| Packaged local API/UI | `serve --config-only` wrote a loopback `server.json`; UI **200** with CSP, `/api/status` **401** without auth; process exited on the stop marker (re-executed against the 2026-11-28 build: same results, no residue in `tasklist`) |
| Platform package | `harness2-morphd-win32-x64-0.6.0.tgz` (27.6 MB, engine + `SHA256SUMS`) |
| Platform checksum | `SHA256SUMS` inside the tarball covers `bin/morphd-engine.exe`; release-wide `SHA256SUMS-windows.txt` verified by `verify_release.ps1` |
| CLI package | `harness2-morphd-cli-0.6.0.tgz` (verified engine required in production) |
| Tray package | `harness2-morphd-tray-0.6.0.tgz` |
| Electron NSIS (optional artifact in v0.6) | `harness2-morphd-setup.exe` (109.3 MB), sha256 `dbc34d48…1f7701`; skippable via `-PortableOnly` |
| Electron portable (required artifact) | `harness2-morphd-portable.exe` (109.1 MB), sha256 `cdb690cf…436e41`; `verify_release.ps1` fails when this artifact is missing (regression-tested) |
| NSIS uninstall hook | `build/installer.nsh` configures `customUnInstall` to remove host wrappers/hooks through the bundled engine and ask whether to delete local data/keys. **Not executed in this environment.** |
| Signing | **Skipped** — no Authenticode certificate; artifacts are unsigned |
| Checksums | `release\SHA256SUMS-windows.txt`; `verify_release.ps1` checks every published file |
| GitHub Release checksums | Assets are flattened by GitHub; the workflow publishes a regenerated checksum file with basenames |
| SBOM | `release\sbom.cdx.json` (CycloneDX 1.5, 56 components, 5 release artifacts) |

The Electron shell verifies the bundled engine's SHA-256 before launch; the CLI and tray helper
verify the platform package's `SHA256SUMS`. Production engine resolution no longer falls back to
`python -m morphd`; Python source use requires `MORPHD_ALLOW_PYTHON_ENGINE=1` or an explicit
`MORPHD_PYTHON`.

## Covered consumer paths

- Settings defaults, validation, trust/appetite policy, autopilot confirmation, digest modes,
  custom auto-apply window, pause-recording modes and snapshot retention.
- Credential Manager fallback encrypted vault round-trip; no plaintext key in the vault file;
  legacy plaintext provider fields are migrated/removed.
- BYOK OpenAI-compatible completion/test with the fake provider; tool-mode + JSON connection
  probes; cost/usage mapping; settings validation of fallback role references. Anthropic/Gemini
  wire formats, fallback degradation ordering, refusal non-bypass, patch mode, `max_attempts`
  and round-journal resume are covered by `tests/test_prd06_byok.py` (2026-11-18 pass).
- Three-tier budget reservations/charges/hard stops/unknown price; project budgets cannot raise
  the global cap; a pre-call guard stops before the next model call.
- Quiet hours, weekly cap, down-ranking, pause/resume, vacation skip summary, incognito
  tombstone and pre-set next-session incognito with a start-time guard.
- Host discovery/adapt/uninstall with a fake dsh; `.cmd` wrapper creation; identity/version
  checks; backup/restore; re-adaptation from original state; zero writes on invalid directories.
- Claude project/user hook installation with JSON validation and rollback; hook commands carry
  the installer's `MORPHD_HOME`; project-level hooks are preferred when a project root is selected.
- dsh session normalisation, corrections, tool loops, end reasons; Claude unknown top-level
  events are recorded as unsupported and do not enter analysis; Codex unknown items are recorded
  and degraded.
- Candidate generation via fake BYOK provider, policy scan, diff, snapshot, apply, revert,
  conflict detection, trial state; apply writes only changed files; revert restores only the
  files the candidate touched.
- 100 unique sessions enqueue with no duplicates; duplicate session/end is idempotent; trial
  observations ignore duplicate/blocked sessions; a single elected worker processes the shared
  queue across multiple host processes (`tests/test_prd06_lifecycle.py::test_primary_worker_picks_up_jobs_enqueued_by_non_primary_process`);
  Claude hook install/rollback + SessionEnd dedupe (`tests/test_prd06_hosts.py::test_claude_adapt_installs_hook_and_session_end_pipeline_dedupes`);
  checkpoint recovery releases reservations and re-queues without re-billing
  (`tests/test_prd06_lifecycle.py::test_recover_releases_reservation_and_requeues_without_rebilling`).
- Manual analysis preview includes a cost estimate; sensitive-project analysis requires manual
  action; reset learning keeps sessions/snapshots/keys.
- Local API auth exchange, CSRF rejection, Host-header rejection, CSP, static UI, 401 without
  auth, dangerous-write confirmation and array list responses.
- Codex argv uses `--sandbox workspace-write --ask-for-approval never`; the resume path keeps the
  same sandbox/approval policy; bypass flags are removed.
- Engine default isolation is host-native; container/egress is opt-in strict mode.
- Single runtime tray: a pid file + spawn lock ensures one NPM helper; Python/Electron trays
  disappear with the last host; a subtle dot badge is optional and never numeric/flashing.
- Silent-first-tab skip link, arrow-key tabs/radio cards, focus rings, reduced motion, font
  scaling, high contrast, light/dark surfaces, 125%/150% DPI layout and axe AA checks.

## Visual evidence

Screenshots in [`docs/evidence/ui/`](evidence/ui/) were regenerated by the matrix:

- all 10 pages in light and dark modes at 100%;
- `home-125.png`, `home-150.png`, `hosts-125/150.png`, `history-125/150.png`,
  `models-125/150.png` with the CSS viewport reduced to simulate Windows display scaling;
- `home-mobile.png` (375 px), `home-xl-high.png` (xlarge font + high contrast);
- onboarding host/model/budget, candidate modal light/dark and keyboard flows;
- `candidate-modal-keyboard.png`, `keyboard-nav-focus.png`, `keyboard-revert-confirm.png`;
- machine-readable [`axe-report.json`](evidence/axe-report.json) and
  [`visual-a11y-summary.md`](evidence/visual-a11y-summary.md).

## Not verified (explicit n/a / beta)

Per contract C.6/C.7 every unverified item records reason, **owner** and follow-up plan.

| Item | Why | Owner | Follow-up |
|---|---|---|---|
| Real dsh/Claude/Codex lifecycle and session-end APIs | Hosts are not installed/authenticated in this environment. The dsh idle watcher, Claude hook and Codex wrapper have fake-CLI coverage only. | Host-integration owner | Run the compatibility matrix on pinned hosts; record raw events. |
| Native dsh Cordis plugin | Session-close API not evidenced; wrapper is used instead. | Host-integration owner | Validate plugin API on dsh 0.2.1-rc.2; otherwise keep beta. |
| Real model calls through BYOK | No user keys/credentials available; fake provider only. | Host-integration owner | Test each protocol against official endpoints, capture usage/errors. |
| ~~Anthropic/Gemini wire formats, JSON patch mode, fallback ordering, refusal non-bypass, `max_attempts` retry charging~~ | RETIRED 2026-11-18: `tests/test_prd06_byok.py` (27 tests) now exercises all of these against a local threaded HTTP fake provider; fresh full suite green (191 pytest at the time; 335 collected on the 2026-11-28 rerun). C5/C.3.9 restored to `done`. | — | — |
| Authenticode, SmartScreen, clean-machine install/uninstall | No code-signing certificate or clean Windows VM. | Release owner | Sign in release CI; run install/uninstall/SmartScreen matrix. |
| npm provenance/2FA | Local automation token used; not a CI OIDC provenance run. | Release owner | Publish from GitHub Actions with provenance/trusted publishing. |
| Portable exe run from an arbitrary directory / removable disk (FR-C15, R6) | Implemented (NSIS optional, portable required, `harness2-morphd-portable.exe`); no clean VM or GUI automation available in this environment, so the acceptance run is pending. | Release owner | After the 0.6.0 release build, run the portable exe from a non-system directory and a USB disk on a clean Windows 10/11 x64 VM; keep logs/screenshots. |
| Portable data directory next to the exe (`--data-dir` / `--portable` → `morphd-data`; `MORPHD_HOME`; CLI `serve --home`) | Launch arguments are implemented and unit-adjacent code paths exist, but real-machine behaviour (per-exe data isolation, drive-letter moves) is not verified here. | Release owner | Include in the same clean-VM/USB matrix: start portable from a moved directory, confirm data follows the chosen directory and precedence order. |
| Delete-to-uninstall zero residue | No clean VM to snapshot before/after; wrapper restoration itself is covered by fake-host tests only. | Release owner | Clean-VM check: run portable, adapt a fake host, delete exe + data dir, then verify no process/port/registry/scheduled-task/startup residue and `uninstall` restores the host. |
| Tray GUI, high DPI/dark mode, multi-host aggregation | No GUI automation for the Windows notification area in this environment. The singleton/pid/heartbeat logic is unit-level only. | Release owner | Run the tray checklist; verify no orphan tray after crash, one tray for two hosts. |
| Container/egress enforcement | Depends on an external container/firewall. A consumer-path raiser does exist: `privacy.local_only` yields `EGRESS_BLOCKED` when no local model is configured (tested by `tests/test_prd06_byok.py`); the enterprise container enforcement itself remains unverified on real runtimes. | Release owner | Validate with an external container runtime and a network deny test. |
| Real 100-session host run | Fake sessions only. | Host-integration owner | Run the 100-session acceptance on a real host and keep logs. |
| Enterprise P2/P3 gate on real tasks | No real task library/team. | Host-integration owner | Build a task set and run M1/M2 gates. |
| Electron GUI E2E (native picker, close-to-tray, NSIS uninstall hook) | Launching windowed GUI automation is out of scope for this agent session. The security unit test asserts the picker/IPC/preload contract; the NSIS hook is built but not executed. | Release owner | Run Playwright-Electron + a clean VM uninstall test. |
| “Apply to all projects” scope | Not implemented; applying is fixed to the candidate's current project so a change cannot silently spread across projects (ADR-0004). | Design | Add a reviewed multi-project apply/revert design before enabling it. |
| Windows Credential Manager on a real user profile | Tests force the encrypted-vault fallback. | Release owner | Run a manual key save/read/delete test on a clean Windows profile. |
| Real native folder picker via the browser path | Headless/WSL cannot render the OS dialog. Electron path is contract-tested. | Design | Manual click-through on Windows desktop. |
| Pixel baseline-diff screenshot regression (contract C.5 视觉 row "截图回归") | The matrix now captures deterministically (fixed run root, frozen seeding/browser clock, reduced motion, hidden scrollbars, stable list order) and maintains a committed `visual-baseline.json` of per-screenshot sha256 hashes, but Edge's fractional-DPI rasterization is not pixel-stable run to run, so drift is reported as an advisory signal rather than a pass/fail gate. Claiming diff-regression passes would be overstated. | Design | Implement tolerant stored-baseline comparison (perceptual diff with thresholds) in `visual-check.mjs` across 100%/125%/150% DPI and light/dark, then upgrade this row to verified. |
| Privacy contact / data-controller / regulatory complaint channel (C.8) | Pre-GA disclosure: `docs/privacy.md` intentionally carries a publisher-provided placeholder; real identity/legal review has not happened. | Legal | Publisher provides contact and controller details before formal distribution; legal review of privacy/terms brand copy (PRD §12 remaining work). |

`n/a` items are product/release blockers for claiming C.6 Definition of Done; they are not
silently treated as passing. See [`prd-mapping.md`](prd-mapping.md).

## Reproduce

```powershell
.venv-win\Scripts\ruff.exe check morphd tests
.venv-win\Scripts\python.exe -X utf8 -m pytest -q
npm --prefix consumer/web run lint
npm --prefix consumer/web test
npm --prefix consumer/web run build
npm --prefix consumer/web run test:visual:matrix
npm --prefix packages/cli test
npm --prefix packages/tray test
npm --prefix consumer/electron run build
npm --prefix consumer/electron test
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify_vendor.ps1

# build engine, npm tarballs, unsigned Electron installers, SBOM and checksums
npm run release

# verify every published file, SBOM and signing status
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/verify_release.ps1 -AllowUnsigned
```
