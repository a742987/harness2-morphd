# Release notes — v0.6.1 (Windows 10/11 x64)

Patch release: hardening, correctness and performance. It is a drop-in replacement for
v0.6.0 — the local data format stays at `version: 1`, no migration is required, and every
setting, key reference and candidate remains readable.

## Security and reliability

- `.cmd`/`.bat` host launch quotes cmd.exe metacharacters, closing an argument-injection
  path where session text such as `build&calc` could run as a second command.
- BYOK HTTP refuses cross-host redirects (no `Authorization`/`x-api-key` replay), caps
  response bodies, and only loopback/RFC1918/link-local endpoints may use plain HTTP.
  Proxy TUN fake-IP ranges (`198.18.0.0/15`) are no longer mistaken for a LAN.
- Fixes a budget-reservation leak when a job fails with an unexpected error; enqueue,
  attention, settings and project read-modify-write paths now run under shared locks.
- Snapshot pruning keeps snapshots referenced by applied/trial/kept candidates, so manual
  revert and trial auto-rollback no longer fail with `NOT_FOUND`.
- Harness files are decoded/encoded preserving GBK, UTF-8 BOM and CRLF; legacy candidate
  hashes remain accepted, so pre-upgrade candidates can still be applied/reverted.
- Ctrl+C termination (`0xC000013A`) is treated as an interrupted session, not a crash.
- Session transcript decompression and deliverable capture are size-bounded.
- Engine evidence verification now checks task count, run identity, per-run metrics and
  recomputed deltas/CI; over-budget evaluations cannot be promoted.
- Hidden-term scanning covers nested `json_equals` answers, UTF-16 files and larger
  trajectories; sanitize leak paths are case-insensitive on Windows.
- Promotion/rollback verification launches npm `.cmd` shims correctly.

## Performance

- Host discovery is cached for five minutes (the explicit refresh button still rescans),
  so the dashboard no longer runs host `--version` probes on every refresh.
- Process liveness uses `OpenProcess`/`QueryFullProcessImageNameW` instead of spawning
  `tasklist`; log tails read only the tail; budget-journal parses are cached until an
  append; diagnostics caches the disk walk; limited record scans stop after the limit.
- Web UI requests have timeouts and stale-response sequencing; the duplicate
  `/api/status` call on each refresh was removed.

## Fixes

- The setup wizard no longer closes when a provider is saved mid-flow.
- Electron honors `start_minimized`, shows the degraded-tray banner reliably, and reloads
  the window after an engine restart changes port.
- CI checks that the CLI/tray platform `optionalDependency` matches the workspace version.

## Verification

380 pytest, 30 web, 7 CLI, 2 tray and 20 Electron tests pass; the visual/a11y/keyboard
matrix passes 47 axe scans, 50 screenshots and 13/13 keyboard checks; vendor SHA256 is OK;
unsigned artifacts pass `verify_release.ps1 -AllowUnsigned`.

## Known limitations

Unchanged from v0.6.0: artifacts remain unsigned (SmartScreen may warn); real-host,
real-model, clean-VM, signing and portable-from-USB acceptance remain `n/a` in
[`verification.md`](verification.md).

---

# Release notes — v0.6.0 (Windows 10/11 x64)

## Audience and positioning

- The product now targets everyday **AI developers** who write code with dsh / Claude Code /
  Codex (PRD v0.6 §0.1), replacing the v0.5 "general users (P1)" framing. Quiet defaults and
  safety guarantees are unchanged; the CLI is no longer deliberately hidden — developers can
  use `morphd` and the NPM launcher for diagnostics, but every setting remains completable in
  the Web UI.

## Distribution: npx primary / portable required / NSIS optional

- **Primary entry**: `npx @harness2-morphd/cli@latest setup` (+ `doctor` / `update` /
  `uninstall`). One command, Node >=20, no Python, no compiler, no administrator rights, no
  global residue.
- **Required desktop artifact**: the install-free `harness2-morphd-portable.exe`.
- **Optional artifact**: `harness2-morphd-setup.exe` (per-user NSIS). The release pipeline now
  treats NSIS as optional (`-PortableOnly` skips it) and `verify_release.ps1` fails if the
  required portable artifact is missing.
- **Offline / intranet mirror**: the packages never download at runtime, so
  `npm install -g harness2-morphd-cli-<ver>.tgz` plus the `win32-x64` tarball, or
  `npm install --registry=<mirror>`, work fully offline (see README and docs/help.md).

## Portability guarantees (PRD §4.3 / FR-C15)

- Runs from any directory including removable disks; no registry writes, no system-directory
  writes, no elevation.
- Data directory precedence: `--data-dir <path>` > `--portable` (`morphd-data` next to the
  exe) > `MORPHD_HOME` > `%USERPROFILE%\.morphd`. The CLI launcher `serve` accepts the
  equivalent `--home <dir>`.
- Delete-to-uninstall: removing the exe and the data directory leaves nothing behind; host
  adaptations are still restored precisely by `uninstall` from the install record.
- Same engine, config format, data directory and UI as the npx path — no per-shell feature
  drift is allowed.

## Setup confirms before adapting

- `npx setup` (and the portable first-run flow) now confirms host adaptation **before any
  write**, per PRD §4.4 用户确认才适配: interactive y/N prompt describing what will be backed
  up, changed and how to revert; `--yes` for non-interactive runs; without a TTY the UI opens
  for confirmation. Implemented in this release; clean-machine acceptance is tracked as `n/a`
  in `docs/verification.md`.

## Binding defaults unchanged

Advisor + Conservative + auto-apply off + in-app notifications only (system notifications off)
+ weekly cap 2 suggestions + quiet hours 22:00–08:00 + 30-day retention + telemetry off +
three colors + radii 4/6/8/10 (primary 8, max 10).

## Support matrix

| Component | Baseline | Accepted range / notes |
|---|---|---|
| Platform | Windows 10/11 x64 | Only supported platform |
| Node (NPM installer) | `>=20` | Portable exe needs no Node |
| Python (source build only) | 3.12 / 3.13 | End users need no Python |
| Harness² | `1cfe254e8d25` | Pinned, vendored unmodified |
| dsh | `0.2.1-rc.2` | Any `0.2.x` (major.minor gate); native plugin beta |
| Claude Code | `2.1.302` | Any `2.1.x` |
| Codex | `0.144.6` | Any `0.144.x`; never bypass flags |

See [`compatibility.md`](compatibility.md) for upgrade rules and host limitations.

## Migration 0.5 → 0.6

- Local data format stays at `version: 1`; migrations are idempotent, run on load, back up
  before writing and roll back on failure, and preserve unknown fields. No manual data
  migration is required.
- After upgrading, re-run `npx @harness2-morphd/cli@latest setup` (or start the portable exe
  once) to refresh wrapper/hook registration and the install record. Keychain references keep
  the same `keychain:morphd:provider:<id>` format; keys are never migrated in plaintext.
- Downgrade / rollback procedure: first use Hosts → restore-original-harness (earliest pinned
  snapshot) if you want applied candidates reverted, then run `uninstall` to restore host
  backups and remove wrappers/hooks, then install the 0.5 package or older portable exe. The
  data directory stays readable by 0.5 (schema version unchanged); delete `%USERPROFILE%\.morphd`
  (or the portable `morphd-data`) only if you accept losing history.

## Known limitations (v0.6)

- Artifacts remain **unsigned by default** (Authenticode pending); SmartScreen may warn. Real
  signed-release, clean-machine install/uninstall and GUI evidence stay `n/a` — see
  [`verification.md`](verification.md).
- Portability acceptance on a real machine — running the portable exe from an arbitrary
  directory / removable disk, the data directory next to the exe via `--data-dir`/`--portable`,
  and delete-to-uninstall zero residue — is implemented but **verification pending** (no clean
  VM/GUI automation in this environment; `n/a` rows registered in `docs/verification.md`).
- Optional telemetry is a **reserved toggle**: this release implements no outbound telemetry at
  all, so enabling it is a no-op (default off; see ADR-0011 and `docs/prd-mapping.md`).
- dsh native plugin integration and Claude/Codex lifecycle remain beta pending real-host
  evidence; wrapper fallbacks are used without pretending native support.
- Anthropic/Gemini wire formats, JSON patch mode, fallback ordering, refusal non-bypass and
  `max_attempts` retry charging are covered by the local fake provider in
  `tests/test_prd06_byok.py`; real provider credentials/endpoints remain `n/a`.

## Packaging / release status (v0.6)

- Engine version is now `0.6.0`; the local API stays v1.
- The release version gate checks all five package.json files, `pyproject.toml`,
  `APP_VERSION`, `morphd/__init__.py` `__version__` and the CLI `VERSION` constant
  (build_release.ps1 and CI mirror each other).

---

# Release notes — v0.5.0 (Windows 10/11 x64)

## Added

- Local-first consumer layer: host discovery/adaptation, session observation, in-host job
  runner, three-tier budget, attention manager, privacy center, local API and Web UI.
- Three-color NVIDIA Green/Mono design system with build-time lint and Playwright/axe evidence.
- BYOK providers (OpenAI-compatible, Anthropic, Gemini), tool/patch proposer, encrypted vault
  fallback, connection testing and fallbacks.
- Candidate snapshots, apply/revert conflict detection, trials, automatic rollback and
  restore-original.
- NPM launcher (`setup`/`doctor`/`update`/`uninstall`), optional Windows tray helper, Electron
  shell with sandbox/preload/validated IPC/tray, and a single `@harness2-morphd/win32-x64`
  platform package.
- Windows-native store locking, `.cmd` host wrappers and process invocation for npm-installed
  hosts.
- PowerShell build/release pipeline: PyInstaller engine, SHA256SUMS, npm pack, Electron
  NSIS/portable installers and a combined checksum file.
- Dangerous writes (`apply`, `revert`, adapt/uninstall, delete/reset, provider delete-all)
  require an explicit `confirm: true` in the local API.
- Single-worker election and a singleton tray helper keep multiple concurrently running hosts
  on one job queue and one tray; a small optional dot badge replaces numeric/flashing badges.
- Candidate apply writes only the changed/added files; revert restores only those files and
  never rewrites Claude settings/hooks or unrelated user edits.
- Engine security: hidden terms are scanned in workspace files; nested network imports,
  `os.exec*`/`spawn*`, credential/absolute-path reads and risk terms are rejected; failed runs
  report outcome fields as `null`.
- `morphd run --proposer-channel byok` injects the BYOK proposer into upstream `run_sweep`
  with the engine budget guard; the adapter uses a legal placeholder channel.
- The launcher verifies the platform engine SHA-256, refuses production Python fallback,
  treats repeated `setup` idempotently and can open the UI when no host was found for manual
  folder selection. The NSIS uninstaller is configured to run the bundled engine to remove host wrappers/hooks; execution is pending a clean-VM test.
- Visual evidence now includes 125%/150% simulated display scaling for Home, Hosts, History and
  Models, plus a 35-scan axe matrix and keyboard apply/revert flows.
- Legacy hand-edited plaintext provider fields are removed on load and migrated into the
  keychain/vault where possible.
- Vacation mode reports how many sessions were skipped without re-running or charging them.

## Changed (breaking)

- **Platform support is now Windows 10/11 x64 only.** macOS/Linux platform packages, installers,
  POSIX runtime branches and the Linux container deployment were removed. Builds and tests run
  on Windows.
- NPM and Electron are the only distribution paths. `@harness2-morphd/cli` and
  `@harness2-morphd/tray` depend only on `@harness2-morphd/win32-x64`.
- Codex no longer defaults to `--dangerously-bypass-approvals-and-sandbox` or hook bypass;
  it uses native `workspace-write` sandbox and `never` approvals.
- Engine real-run isolation is opt-in (`MORPHD_CONTAINER_REQUIRED=1`) with host-native
  sandboxing as the consumer default. Container/egress now requires an external container
  runtime; no image is shipped.
- Cron/nightly scheduling and the residential trigger plugin were removed from the product
  path; scheduling is tied to host lifecycle (enterprise may use external schedulers).
- Engine version is now `0.5.0`; local API is v1.
- Product and published package names are now `harness2-morphd` (npm scope
  `@harness2-morphd/*`, PyPI distribution `harness2-morphd`, Electron `productName`).
  Technical identifiers keep the short form: the `morphd` Python package and console
  command, `MORPHD_*` environment variables, the `%USERPROFILE%\.morphd` data directory,
  `morphd:*` IPC channels and the `morphd-engine.exe` binary.

## Packaging / release status

- Release artifacts: npm tarballs for `win32-x64`, `cli` and `tray`; Electron NSIS and portable
  `.exe`; `SHA256SUMS-windows.txt`.
- **Artifacts are unsigned by default.** Release CI can sign them when Authenticode certificate
  secrets are configured; SmartScreen reputation and signed-update evidence remain pending.
- npm publication with provenance and GitHub Release are driven from this repository for the
  tag matching the package version `0.5.0`.

## Known limitations

- Real host/model evidence, a real certificate-signed release, tray GUI matrix and
  container/egress validation are pending. See `docs/verification.md`.
- dsh native plugin integration is beta; wrapper + idle fallback is used.
- Applying a candidate is fixed to its current project; “apply to all projects” awaits a
  reviewed multi-project apply/revert design.
- Per-stage rollout checkpointing in the strict engine is not implemented; the consumer path
  reuses proposal caches and persisted job checkpoints after a host stop.
