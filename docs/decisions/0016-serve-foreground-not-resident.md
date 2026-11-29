# ADR-0016: `morphd serve` (non-config-only) is an explicit advanced foreground entry

**Status:** accepted

## Context

R2/FR-C3 forbid residency: no daemon, no auto-start, no脱离宿主的后台. The CLI exposes
`morphd serve`, and without `--config-only` it starts the elected job worker alongside the
loopback UI server and blocks until Ctrl+C, the `runtime/shell-quit` marker or the parent
launcher exits. The audit asked how that squares with "no resident mode". The product paths
never use it as one: the supported automatic flow binds the service to the host process via
`morphd host run`/the wrapper, the Electron shell attaches to the host-owned server, and the
installer UI runs `serve --config-only` (no worker, no learning) and quits on completion.
Only `host run` owns lifecycle end-to-end; `serve` is a *manual, foreground* developer/
diagnostic entry that keeps the UI + queue drainable while a terminal stays open — the moment
it ends, nothing continues in the background.

## Decision

`morphd serve` (advanced/diagnostic help text says so) is documented as an explicit
foreground entry: it is started by a human in a terminal, stops when that terminal stops,
registers no task scheduler/service/startup entry, and is never invoked for staying resident.
The worker election means a manual `serve` may pick up the shared queue while it lives, which
is equivalent to the host-bound server — not a second background system. `--config-only`
remains the no-worker, no-learning mode used by installers and the portable configuration
window.

## Consequences

- FR-C3 "不存在常驻模式入口" holds: there is no command that detaches, forks or schedules
  itself; `serve` is the opposite — a visible foreground process.
- Docs consistently label `serve` as advanced/diagnostic; normal users follow npx setup or
  the host wrapper.
- If a detached supervisor is ever wanted, it violates R2 and would need a PRD change — this
  ADR records the boundary.
