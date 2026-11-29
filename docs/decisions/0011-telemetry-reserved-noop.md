# ADR-0011: Optional telemetry stays a reserved, no-op, off-by-default toggle

**Status:** accepted

## Context

PRD §4.7/FR-C9/§11 make telemetry optional, default-off and aggregate-only; C.4.2 lists
event names and the export/view/delete rights. The repository implements **no** emitter: the
local event log (`logs/events.jsonl`, e.g. `host_adapted`, `job_noop`) is a redacted local
diagnostic log that is never uploaded, and nothing maps the C.4.2 event names to any upload
path. Shipping a toggle that silently does nothing would be misleading; shipping a collector
would add a data-flow no GA requirement asked for.

## Decision

`privacy.telemetry` remains a persisted, UI-toggleable setting that is a **documented no-op**:
default off; turning it on starts no pipeline, sends nothing, and has nothing to view, export
or delete because nothing is collected. The Privacy page states this plainly ("当前版本不会
外发任何遥测 / This release sends no telemetry"), the runbook repeats it, and
`docs/prd-mapping.md` C.4.2 records the deviation so the "telemetry optional" claim is never
read as "implemented".

## Consequences

- 护栏 "遥测默认关 / 0 上传" holds trivially: there is no upload code path to enable.
- When a real (aggregate-only) emitter is implemented, it must satisfy §11 in full —
  viewable, exportable, deletable, no content/paths/keys — and supersede this ADR.
- Alternative considered and rejected: disabling the control in the UI. Kept enabled as a
  forward-compatible settings surface with honest copy; the UI is a pure client, the
  disclosure is engine-side truth.
