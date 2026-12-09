# PRD v0.6 traceability

`PRD-v0.6.md` is the only product PRD (v0.5 archived at `docs/archive/PRD-v0.5.md`). This file
maps its requirements to implementation and evidence. R1–R9 and FR-C1–C18 numbering is unchanged
from v0.5; the former Appendix C implementation contract now lives in
[`implementation-contract.md`](implementation-contract.md) with the same C.1–C.9 numbering.
> **Platform scope (2026-10-23)**: Windows 10/11 x64 only. macOS/Linux requirements in the
> historical PRD are out of scope. The delivered package set is `@harness2-morphd/cli`,
> `@harness2-morphd/tray` and the single `@harness2-morphd/win32-x64` engine package.
> **v0.6 (2026-11-17)**: audience is AI developers; `npx` is the primary entry point and the
> install-free portable `.exe` is the required desktop artifact; the NSIS installer is optional.
> Statuses below are unchanged by the re-scoping — no new verification is claimed.
> **v0.6 conformance pass (2026-11-18)**: docs/CI/contract alignment landed in this pass;
> statuses are refreshed against the repository's current automated evidence. C5/C.3.9 are
> `done` for the local mock-provider coverage; real provider credentials and endpoint runs remain
> explicit `n/a` items in [`verification.md`](verification.md). The deliberate deviations below
> are each backed by an ADR ([`decisions/`](decisions/), ADR-0001–0016).
> **2026-11-28 rerun**: all automated suites re-executed green (335 pytest / 30 web / 7 CLI /
> 2 tray / 20 Electron; visual matrix PASS with deterministic captures); the Electron
> `pickFolder` bridge return shape was aligned to contract C.4.6 and the API response-shape
> items moved from "verification pending" to verified. See [`verification.md`](verification.md).
> **2026-12-09 optimization pass**: 380 pytest / 30 web / 7 CLI / 2 tray / 20 Electron all
> green after hardening cmd.exe argument quoting, provider redirects/response caps,
> reservation and state-write races, transcript size limits, snapshot retention, GBK/CRLF
> harness fidelity, evidence verification, and polling hot spots. See the new note at the
> top of [`verification.md`](verification.md); no branch-level requirement status changed.

Status legend:

- **done** — implemented in this repository and covered by automated tests or browser checks;
- **partial** — implementation exists but one environment-specific acceptance item is
  unverified (host API, packaging/signing, real model);
- **n/a** — not verifiable in this environment; reason and follow-up are listed in
  [`verification.md`](verification.md). `n/a` is never replaced by 0 or a silent pass.

## R1–R9

| # | Requirement | Status | Implementation / evidence |
|---|---|---|---|
| R1 | Session-end auto trigger | partial | `consumer/jobs.py`, `consumer/session_import.py`, dsh idle watcher, Claude `SessionEnd` hook, Codex wrapper exit; 100-session/enqueue idempotency, duplicate-end and incognito tests. Real hosts not installed. |
| R2 | No resident background | done | `consumer/lifecycle.py` stops worker/server on host exit; no cron/systemd/launchd/queue; a single elected worker and singleton tray avoid duplicate host processes. Process-level residue check remains manual. |
| R3 | Lifecycle start/stop with host | partial | wrapper + hook integration, checkpoints/recovery, multi-host worker election, Electron shell. Native dsh plugin API unverified (beta). |
| R4 | Local Web UI + BYOK + model choice | done | React/Vite UI, all pages, provider roles/fallbacks, test-before-save, local Ollama, keyboard/a11y; tests + 47-scan visual matrix. |
| R5 | Humanisation, quiet defaults, caps, feedback | done | Attention manager, trust/appetite policy, pause/vacation/incognito (with start-time guard), weekly cap, quiet hours, feedback down-ranking, inbox, vacation skip summary; tests. |
| R6 | Low-friction portable distribution (npx primary + portable exe) | partial | Windows-only `packages/cli`, `packages/tray`, `packages/platform/win32-x64`, `consumer/electron`, PowerShell build/release; SHA-256 verification, optional release signing wired. v0.6: portable `harness2-morphd-portable.exe` required / NSIS `harness2-morphd-setup.exe` optional; portable `--data-dir`/`--portable` launch arguments implemented (precedence `--data-dir` > `--portable` > `MORPHD_HOME` > `%USERPROFILE%\.morphd`); `npx setup` confirms adaptation before writing (`--yes` / UI fallback); offline tarball/mirror install documented. Artifacts remain unsigned without certificate secrets; SmartScreen/signing evidence and arbitrary-directory/removable-disk + delete-to-uninstall acceptance pending clean-VM runs (n/a register). |
| R7 | Host discovery, adaptation, manual folder | done (fake) / partial (real) | `consumer/hosts.py` PATH/npm/pnpm/yarn/common dirs, registry, identity/version checks, backup/rollback/manual validation, re-adaptation; tests with fake dsh. |
| R8 | Runtime tray | partial | Electron tray controller, optional `@harness2-morphd/tray` + `morphd tray` helper, pid/tray singleton, host status grouping, optional dot badge, lifecycle watcher. Windows GUI E2E pending. |
| R9 | NVIDIA Green / Mono visual system | done | design tokens, build-time lint, light/dark, mobile, 125%/150% DPI layout, XL/high-contrast screenshots and 0 axe serious/critical findings. |

## FR-C1–C18

| ID | Area | Status | Notes |
|---|---|---|---|
| C1 | Host lifecycle binding | partial | wrappers/hooks + local server, single-worker election; dsh native plugin beta. |
| C2 | Session-end trigger/idempotency | done | idempotent job key (host+session_id+session_end_at, host dimension in dedupe); duplicate SessionEnd preserves job link and trial observations; incognito intercept BEFORE any record; no `session/end` assumption; hook fast path spools raw payload + stub record and defers parse/redaction to the worker (p95 <100ms proven on a 5.2MB transcript, `tests/test_prd06_lifecycle.py`); spool + queued stubs survive host exit; queue ordered by `session_end_at`; shared `ALLOWED_TRANSITIONS` table, retry whitelist {failed,canceled,noop}. |
| C3 | No resident background | done | no scheduler/service; local API closes with server; one elected job worker across hosts with ~2s disk rescan so non-primary host processes' queued jobs are picked up without restart; analysis jobs have honest resource caps — process memory watermark (`GetProcessMemoryInfo` WorkingSetSize, default 1024MB) and per-job CPU-seconds (`time.process_time` deltas at stage/round boundaries, default 600s), env-overridable, exceed → actionable `RESOURCE_LIMIT_EXCEEDED` failure; below-normal worker thread priority. Explicitly NOT a Job Object sandbox. |
| C4 | Local Web UI | done | all pages, offline assets, loopback/token/CSRF/CSP, keyboard/reduced motion, confirmed dangerous writes. |
| C5 | BYOK providers | done | OpenAI-compatible/Anthropic/Gemini; keychain/encrypted vault; legacy plaintext migration; test-before-save with tiny budget cap (`TEST_BUDGET_CAP_USD`) ledgered through `ConsumerBudget`; fallback; unknown-price block; content refusal never bypassed (`FALLBACK_BLOCK_CODES`); recursion-capability gate (`recursion_ok`, `PROVIDER_NOT_RECURSIVE`); `clear_key` revocation; https-only non-local endpoints; `temporary_key` restore. Mock coverage: `tests/test_prd06_byok.py` (Anthropic/Gemini wire shapes, JSON patch mode + whole-batch reject, fallback ordering, refusal non-bypass, WorkspaceGuard, `max_attempts` per-call charging, round-journal resume). |
| C6 | Adaptive analysis/cost | done | triage zero-model; light/adaptive/full; preview cost; pre-call budget guard. |
| C7 | Candidate apply/revert | done | snapshot, diff, only changed files, conflict detection, trial/auto-rollback, restore original; apply/revert require explicit confirmation. |
| C8 | Budget visibility | done | three hard limits, alert ratio, per-provider/kind ledger, last spend, unknown price block, project budgets can only tighten. |
| C9 | Privacy/security | partial | redaction/preview/export/delete, secret-bearing harness files skipped, loopback/CSRF/CSP, changed-file-only candidate scans; real egress/container checks n/a. |
| C10 | Host adapters | partial | dsh/Claude/Codex wrappers; Claude hook; beta/unsupported labels; isolation by host/project; real lifecycle n/a. |
| C11 | Diagnostics/recovery | done | checks, redacted logs, last provider test, safety mode, reset learning, checkpoint recovery. |
| C12 | Enterprise strict mode | partial | CLI gates, P2/P3, container/egress config retained; container target validation n/a. |
| C13 | Humanisation/personalisation | done | trust/appetite, quiet/focus, weekly cap, digest, feedback, incognito, project boundaries, pause recording modes, newbie mode, accessibility settings, vacation summary. |
| C14 | NPM setup | partial | launcher, commands, idempotent setup with explicit pre-write confirmation (`--yes` for non-interactive, UI confirmation without a TTY — PRD §4.4 用户确认才适配), manual fallback UI, single win32-x64 optional package, no postinstall, checksum verification; offline tarball/`--registry` mirror install documented (README / packages/cli/README / docs/help.md) and the launcher itself performs no network I/O during setup/doctor. Live clean-machine OIDC/certificate runs pending. |
| C15 | Portable exe / Electron shell | partial | secure shell/tray/IPC/build config, native picker contract, bundled-engine checksum, NSIS uninstall hook; portable `harness2-morphd-portable.exe` (required) + NSIS `harness2-morphd-setup.exe` (optional, `-PortableOnly` skips NSIS, `verify_release.ps1` gates portable presence) under 0.6.0 names — rebuilt 2026-11-28 from current sources and re-verified (`verify_release.ps1` OK, packaged serve smoke green); `--data-dir`/`--portable` data-dir arguments implemented. Authenticode/SmartScreen, GUI E2E and portable-from-any-directory/USB + delete-to-uninstall acceptance remain pending clean-VM evidence. |
| C16 | Discovery/adaptation/manual | partial | identity checks, zero-write errors, rollback, multi-version display, path input + system picker, project-only read-only mode, manual config validation. Real hosts n/a. |
| C17 | Runtime tray | partial | Windows code and helper, singleton/pid/heartbeat, optional dot badge, host grouping; GUI acceptance pending. |
| C18 | Visual constraints | done | three colors, ≤10px radii, no grey/gradient/transparency, hard shadows; build lint + 47 visual/a11y scans including 125/150% DPI. |

## Implementation contract (former Appendix C → [`implementation-contract.md`](implementation-contract.md))

| Contract | Status | Notes |
|---|---|---|
| C.3.1 task_contract:1/checks/splits | done | schema requires `created_at`, provenance accepts any JSON, regex length capped; hidden terms include every marked value. |
| C.3.2 run evidence/idempotency | partial | Engine evidence/idempotency tests pass; failed/interrupted `meta.json` now always carries its required outcome fields as null (C.3.3). Consumer jobs persist JSON checkpoints, reuse the proposal cache, and resume from the proposal **round-journal** after a stopped host, so a resumed analysis re-hits cache/journal boundaries instead of re-billing completed model calls (contract C.4.4 revision 2; ADR-0005). Per-stage *engine rollout* checkpointing is still not implemented; a crash during a live rollout can repeat that rollout's turns — disclosed, not silently fixed. |
| C.3.3 metrics/statistics | done | failed runs report `delivered`/`correction_messages` as `null`; aggregates exclude unknown values instead of filling 0; an end reason mapped to `other` records an explicit `warnings` entry, and `turns_available` marks when the runtime reported no turn count. |
| C.3.4 budgets/pricing | done | Engine double gate retained; consumer three-tier ledger; evaluation journal is deterministic for resume. |
| C.3.5 evaluation/promotion | done | Strict/enterprise CLI; consumer trial path; promotion no longer writes `.claude/settings.json`. |
| C.3.6 security/redaction/scanning | done | AST/secrets/surface/size/path; nested `urllib.error`/`requests.adapters`, `os.exec*`/`spawn*`, credential and absolute-path reads rejected; module-scope file writes are flagged even as assignment values; workspace hidden-term scan. |
| C.3.7 runtime matrix | partial | Codex native sandbox and resume keep the same non-bypass policy; unknown dsh events are recorded and degraded (`[ERROR] unrecognized dsh event`) instead of being silently dropped. Real CLI evidence missing. |
| C.3.8 scripted replay | done | Fake CLI tests. |
| C.3.9 BYOK proposer | done | Tool + JSON patch modes, root-locked temp tree, budget, cache-after-harvest; `--proposer-channel byok` injects a BYOK proposer into `run_sweep` while the adapter spec uses a legal placeholder channel. `max_attempts` retry reserves/charges per real model call; patch mode whole-batch rejection; byte-faithful harvest (`HARVEST_TREE_LIMIT` 1MB); distinct-file/cumulative-byte tool caps; per-round journal under the cache key so a stopped host resumes without re-billing completed rounds; `cache_context` (session/job/project) in cache meta for targeted deletion. Executed by `tests/test_prd06_byok.py` + `tests/test_byok_bridge.py`. |
| C.3.10 library/report/diagnostics | partial | Engine library is runtime+domain isolated and stale entries quarantine; consumer candidates/experience are project isolated. Cross-device sharing is explicitly disabled. |
| C.4.1 HostAdapter | partial | Python lifecycle interfaces; native dsh plugin beta. |
| C.4.2 local data structures | done | Versioned atomic JSON, 0700/0600 (via enforced `icacls` ACL), unknown fields preserved, legacy secret fields removed on load. Settings/project validation enforces bool/enum types, `provider/model` role refs, cadence booleans, and project budget/cadence shapes. Telemetry (optional): the event schema and names are specified but **no emitter is implemented** — the `privacy.telemetry` toggle is reserved and a no-op (off by default; enabling it sends nothing), disclosed in the Privacy UI copy, runbook §8 and ADR-0011. |
| C.4.3 local API | done | Auth/CSRF/CSP/error codes/array lists/dangerous-write confirmation; `APPLY_CONFLICT` is emitted on apply when a target file was hand-edited (distinct from `CANDIDATE_STALE` on unrelated harness drift); tested. Conventions formalized in contract revision 2 (ADR-0014): object responses carry the envelope `version`, record collections carry per-record `version` (`Idempotency-Key` is optional and intentionally not replayed — duplicate dangerous writes are rejected by the state machine with 409); `423 VAULT_LOCKED` / `502 PROVIDER_UNAVAILABLE` extend the status set; `EGRESS_BLOCKED` is also raised by the consumer local_only switch when no local model is available (enterprise container path included). This pass aligns response shapes to the contract (pause→Settings, incognito→`{active}`, preview→`{payload,redactions}`, delete→`{ok,removed}`, diagnostics versions, top-level budget `spent`/`remaining`, `temporary_key`/`manual_dir` aliases, privacy import endpoint) — verified by the 2026-11-28 rerun (`tests/test_prd06_api.py` green in the full suite). |
| C.4.4 jobs/trial/rollback | done | Triage treats an unknown (`null`) completion signal as a signal rather than a smooth-session noop; enterprise strict is an analyze signal; `never_learn` blocks even manual analysis; per-stage checkpoints, single worker election + cross-process rescan, trial decisions; auto-apply only when an independent (non-self, non-paused/vacation) baseline exists, otherwise the candidate waits for review; baseline excludes paused/vacation/incognito sessions, filters by domain, includes delivered/user_feedback; no-baseline hard-rollback-only rule; trial window expiry; out-of-window auto-apply sets `auto_apply_deferred` and a sweep applies when the window opens / expires >7d (`auto_apply_expired`); hard-rollback producers wired: post-apply re-scan failure → `security_failed` + immediate revert, abnormal host exit → `signals.crash` (2 consecutive under the same candidate); apply/revert under the shared `harness-apply` file lock with in-lock pre-image re-verification (`expected_hashes`); round-journal resume never re-bills completed rounds; tests. |
| C.4.5 installer/InstallRecord | done (fake) | Discovery/adapt/uninstall tests, idempotent setup, re-adaptation rollback, NSIS uninstall hook; signing release pending. |
| C.4.6 tray/Electron IPC | partial | Whitelisted preload/validated IPC, singleton tray, heartbeat polling, loopback-only server validation; GUI E2E pending. Contract revision 2 enumerates the ninth preload method `pickFolder(kind)` + `morphd:pick-folder` channel (required by §4.4/C.4.3 native folder picking; sender and `kind` schema validated in main) — the previous list of 8 was an enumeration/doc mismatch, not a security hole. 2026-11-28: the bridge now resolves `string | null` exactly as C.4.6 specifies (main returns the path or `null`; the web layer keeps the documented `{path}` envelope only for the HTTP fallback). |
| C.5 build/release | partial | Windows PowerShell build/release, SHA256SUMS, SBOM, release verification (portable presence now gated, `-PortableOnly` supported), checksum-verified platform engine, tag/version gate extended to `morphd/__init__.py` and the CLI `VERSION` constant, optional Authenticode and OIDC provenance. CI now runs the blocking visual + packaging stages and a broadened matrix (Python 3.12/3.13, Node 20/22/24; full suite on 3.12/20, smoke on the rest). Live certificate/provenance run and 3.13/Node-24 real runs pending on CI. |
| C.6 Definition of Done | not met | Real host/CLI evidence, signed packages, GUI tray/picker E2E, real model calls and legal review remain. |
| C.7 compatibility/migration | partial | Versions and data migrations; real upgrade batches n/a. |
| C.8 legal/brand/compliance | partial | Privacy/terms/help docs added; legal review, publisher details and Authenticode publisher identity pending. |

## Binding defaults

Advisor + Conservative + auto-apply off + system notifications off + weekly cap 2 + quiet hours
22:00–08:00 + 30-day retention + telemetry off + three colors + radii 4/6/8/10 (max 10) are
implemented as defaults and enforced by settings validation/UI.

## Deliberate deviations / decisions

Each deviation below is recorded as an ADR in [`decisions/`](decisions/) per contract C.9
(ambiguity handling), so the PRD wording and the shipped behaviour never silently diverge.

- **Autopilot binds the conservative appetite.** §5.9 describes 自动驾驶 as “auto-apply all
  candidates that pass the security scan”, but the engine force-overrides `change_appetite` to
  `conservative` whenever `trust_level == autopilot` (in both `validate_settings` and
  `effective_settings`), and a project override cannot widen it. This is a safety tightening:
  autopilot still only auto-applies candidates within the smallest, easiest-to-revert surface.
  Not exposed as a UI combination. See [ADR-0010](decisions/0010-autopilot-conservative-binding.md).
- **Weekly cap is enforced globally *and* per-project.** §4.7/§5.7 say “每周最多 2 条主动建议”
  without scoping; the safer reading of C.7 is that both a global counter and a per-project
  counter must be satisfied before a proactive suggestion is shown, so a single project cannot
  exhaust the whole week for the others. See [ADR-0009](decisions/0009-weekly-cap-global-and-per-project.md).
- **Telemetry toggle is a reserved no-op.** §11/FR-C9 treat telemetry as optional and
  default-off; the persisted `privacy.telemetry` switch exists in Settings/Privacy but **no
  emitter is implemented**, so turning it on sends nothing and produces nothing to
  view/export/delete. Disclosed in the Privacy page hint, runbook §8 and C.4.2. See
  [ADR-0011](decisions/0011-telemetry-reserved-noop.md).
- Applying a candidate is fixed to its current project. A reviewed “apply to all projects”
  design does not exist yet, so the UI does not expose a control that would silently spread a
  change across projects. See [ADR-0004](decisions/0004-apply-scope-current-project.md).
- dsh native plugin integration is beta because the Cordis session-close API is unverified;
  wrapper + conservative idle watcher is used instead of pretending native support. See
  [ADR-0002](decisions/0002-dsh-beta-wrapper.md).
- Codex bypass flags are removed from the default path; Codex may be labelled beta if no
  non-bypass sandbox is available. See [ADR-0003](decisions/0003-codex-native-sandbox.md).
- Tray on the browser path degrades explicitly when `pystray`/`Pillow` or a desktop session is
  unavailable; no fake tray is created. See
  [ADR-0007](decisions/0007-browser-path-tray-degradation.md).
- **Tray hosts are surfaced as read-only status, not per-host action groups.** §4.5 says “菜单
  按宿主分组”; because the job worker and the monthly budget are global (single elected worker,
  one budget ledger), the actionable controls (pause / spend / incognito / stop-learning) operate
  on global state and hosts appear as a per-host connected/not-connected list under 状态. Per
  the audit this is accepted as-is rather than changed. See
  [ADR-0015](decisions/0015-tray-host-grouping-read-only.md).
- Consumer analysis calls the BYOK proposer directly. The strict engine path now also supports
  `--proposer-channel byok`, which injects the same proposer into upstream `run_sweep`. See
  [ADR-0001](decisions/0001-consumer-engine-boundary.md).
- Project-only read-only mode is implemented in `consumer/manual.py` and the Hosts page; it
  never writes host config or project files and never auto-triggers.
- **Hidden-term leak-scan semantics.** The workspace scan checks a *pristine* input tree with a
  high-signal filter: hidden-marked text/regex terms and `file_sha256` hashes are always
  required absent, while `json_equals` values are only enforced when high-signal or explicitly
  hidden — so the contract's own `json_equals .../ok == true` example must scan clean rather
  than tripping a false positive. See
  [ADR-0008](decisions/0008-hidden-term-leak-scan-semantics.md).
- Engine rollout recovery relies on run-level idempotency (`.morphd-complete`) plus the consumer
  proposal cache and a proposal round-journal (so a resumed analysis re-hits the cache or
  journal instead of re-billing the model). True per-turn rollout checkpointing inside a live
  engine rollout is still not implemented and stays a disclosed `partial`. See
  [ADR-0005](decisions/0005-rollout-recovery-run-level-and-round-journal.md).
- `"expensive"` candidate feedback is recorded and folded into the down-ranking counts, but the
  PRD defines no automatic analysis-depth reduction or local-model switch for it, so none is
  invented; the cost signal is visible in Budget/History instead. See
  [ADR-0006](decisions/0006-expensive-feedback-no-auto-depth.md).
- **Dark-theme focus ring.** The double focus ring is rendered with the theme foreground plus
  the green accent, preserving WCAG non-color focus indication in dark mode without introducing
  a fourth color token. See [ADR-0012](decisions/0012-dark-focus-ring.md).
- **OS shell/app icons are exempt from the UI radius tokens.** §7.4 exempts native OS surfaces
  (start-menu tiles, taskbar/tray icons, native folder picker) from the 4/6/8/10px token so the
  design lint does not reject un-roundable OS artwork. See
  [ADR-0013](decisions/0013-os-icon-radius-exemption.md).
- **`serve` (non-config-only) is an explicit advanced foreground entry, not a resident mode.**
  Running `morphd serve` outside `--config-only` starts a host-bound foreground server for
  development/advanced use; it is not a daemon and never auto-starts. See
  [ADR-0016](decisions/0016-serve-foreground-not-resident.md).
- **API version/idempotency/status conventions.** Object responses carry the envelope `version`;
  record collections carry a per-record `version`; `Idempotency-Key` is optional and idempotency
  is realized via state-machine 409 rejection; `423 VAULT_LOCKED`/`502 PROVIDER_UNAVAILABLE`
  extend the base status set. See
  [ADR-0014](decisions/0014-api-conventions-version-idempotency-status.md).

- **`triaging` is folded into `running`.** The contract state enum lists `triaging`; the
  consumer runner performs the zero-model triage as the first step of `running` rather than
  persisting a separate observable state. Job records therefore never show `triaging`; the
  shared `ALLOWED_TRANSITIONS` table enforces the remaining states.
- **`uninstall_token` is schema-complete but not yet consumed.** `install.json` carries a stable
  `uninstall_token` per C.4.2/C.4.5; the uninstall path reconstructs hosts from `hosts[]` and
  does not require the token. Kept for forward compatibility (token-gated uninstall).
- **Enqueue p95 scope.** The <100ms hook fast path is proven for the learning-enqueue path
  (spool + stub + enqueue, `tests/test_prd06_lifecycle.py`). Sessions blocked by
  pause/vacation/disabled/sensitive/never_learn take a cheap synchronous metadata path; the
  legacy full synchronous ingest remains only for blocked non-paused sessions that still record
  metadata — disclosed, off the learning p95.
- **Diagnostics `versions.hosts` is a renderable summary string** with the structured map at
  `versions.hosts_detail` (contract C.4.3 修订 2), so the UI can render it directly; the absolute
  data-dir path is no longer included in the copyable diagnostics payload.

See [`decisions/`](decisions/) for the full ADR set.
