# ADR-0009: Weekly proactive-suggestion cap is enforced globally and per-project

**Status:** accepted

## Context

PRD §4.7/§5.7: "每周最多 2 条主动建议，超出进待看". The sentence does not state the scope of
the counter. A purely global counter can let one noisy project consume the entire week's
quota for every other project; a purely per-project counter multiplies the cap across
projects and breaks the anti-fatigue promise for users with many repos. Both readings are
defensible, so C.9 ambiguity handling says choose the safer, less-disturbing default.

## Decision

The weekly cap is enforced on **both** levels: a proactive suggestion may only be claimed
when the global weekly count and that project's weekly count are each below the configured
cap (`cadence.weekly_cap`, default 2; project override can only tighten). Suppressed
suggestions go to the inbox untouched — nothing is lost, dropped or counted twice
(display-only gating, never analysis gating).

## Consequences

- Strictly less interruption than either single-scope reading (the "更少打扰" default).
- Down-rank feedback (连续 3 次忽略/2 次没用) further reduces presentation per project, as before.
- The behavior is disclosed as an interpretation of §4.7 rather than a new requirement; if
  the PRD later fixes a single scope, this ADR is superseded by a PRD revision, not by a
  silent code change.
