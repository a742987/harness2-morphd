# ADR-0010: Autopilot binds change appetite to conservative

**Status:** accepted

## Context

PRD §5.9 defines 自动驾驶 as "自动应用所有通过安全扫描的候选；需二次确认与预算锁". Read
literally, that would auto-write balanced or bold candidates (new skills, new scripts, up to
10 files / 300 lines) without human review. The safety principles ("先解释，再行动", "默认
建议，不默认改生产", non-goal "不做无人监管的全自动上线") and C.9's "更安全、更少打扰、
可逆" rule argue for the narrower reading: the *trust level* controls automation, the
*appetite* controls blast radius, and the two must be multiplied — never one overriding the
other.

## Decision

When `trust_level == "autopilot"`, the engine force-overrides `change_appetite` to
`conservative` in both `validate_settings` and `effective_settings`, and project-level
overrides may not widen it. Autopilot therefore auto-applies all *scan-passing candidates
within conservative scope* (1 file / 30 lines, existing instruction files only, no new
scripts), on top of the mandatory explicit enable, secondary confirmation, budget lock,
snapshot, trial and hard-rollback machinery. No documented way combines autopilot with
balanced/bold appetite in v0.6; if the PRD's literal wording is ever intended, it requires a
PRD revision plus a new ADR — not a code-side silent change.

## Consequences

- The most aggressive automation tier still cannot produce large or script-adding changes
  unreviewed; worst case remains small and trivially revertible.
- The Learning UI disables the appetite cards under autopilot instead of pretending the
  choice is live.
- Disclosed in `docs/prd-mapping.md` §5.9 deviations and PRD traceability.
