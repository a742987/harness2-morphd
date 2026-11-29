# ADR-0004: Candidate apply scope is pinned to the candidate's current project

**Status:** accepted

## Context

A candidate is generated from one project's harness (base hash, surfaces, files) and one
session's evidence. PRD §5.4/FR-C7 describe apply/revert at the granularity of "the harness",
but say nothing about spreading an applied change to other projects. Because experiences,
candidates, budgets and snapshots are strictly isolated per host/project/device (contract
C.3.10, PRD §10.4), silently copying one project's candidate into another project's harness
would cross that isolation boundary and could not be explained or reverted project-by-project.

## Decision

Applying a candidate is fixed to the project it was generated for. Revert restores only that
project's files (only the changed/added files the candidate touched). The UI exposes no
"apply to all projects" control. A multi-project apply would require a separate reviewed
design (per-project base-hash verification, per-project snapshots, per-project revert and
conflict semantics) before it can be offered.

## Consequences

- A change that would help several projects must be suggested per project, each with its own
  evidence, diff, cost and undo path; this is deliberate friction in exchange for traceability.
- The `n/a` register in `docs/verification.md` tracks "Apply to all projects" as not
  implemented (owner: design) rather than treating it as passing.
- Cross-project drift is impossible by construction, which keeps trial/rollback baselines
  honest (C.4.4).
