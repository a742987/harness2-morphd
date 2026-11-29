# ADR-0015: Tray host grouping is read-only status; actions stay global

**Status:** accepted

## Context

PRD §4.5 says "单实例聚合：多宿主复用一个托盘，菜单按宿主分组". The architecture, however,
has exactly one elected job worker and one global monthly budget ledger shared by all hosts
(C.4.4, `runtime/workers/`), so "pause learning", "this month's spend", "incognito for the
next session" and "stop learning and exit" have no per-host meaning: pausing one host's
analysis pauses the shared queue; spend is aggregated globally by design (FR-C8).

## Decision

The tray groups hosts as a **read-only 状态 submenu** (per-host connected/not-connected
labels, disabled items) while all actionable controls operate on the global learning/budget
state. This is the accepted reading of §4.5: grouping *shows* hosts per the requirement;
per-host action grouping would misrepresent global semantics. Not changed to literal
per-host actions; recorded here as a deliberate deviation with the architecture rationale.

## Consequences

- Users see every running host in the single tray (multi-host aggregation holds), without
  being offered controls the engine cannot honor per host.
- If per-host pause ever ships, it needs per-host queue state, per-host budget split and new
  UI/contract work — superseding this ADR.
- Mirrors the Electron tray and the Python/NPM helper identically (no per-shell drift).
