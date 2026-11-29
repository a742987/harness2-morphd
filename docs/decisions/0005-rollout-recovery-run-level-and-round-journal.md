# ADR-0005: Rollout recovery = run-level idempotency + proposal cache + round-journal resume

**Status:** accepted (per-turn rollout checkpointing remains deferred)

## Context

Contract C.3.2 and C.4.4 require that recovery after a crash or host stop "does not replay
already-billed calls". The strict engine originally provided only run-level idempotency
(`.morphd-complete`): a partially finished rollout that crashed mid-run would re-execute and
re-bill all of its turns on resume. The consumer path additionally had a proposal cache keyed
by mission+system+context hash+model+provider, so a re-run of the same proposal stage could
re-hit the cache instead of re-billing, but a crash *during* a live multi-turn proposal left
no way to resume at the turn boundary.

## Decision

Recovery is layered, and this is the binding definition for both paths:

1. **Run-level idempotency** (`.morphd-complete` + run key) prevents any completed run from
   replaying at all (C.3.2).
2. **Proposal cache** (keyed mission+system+context hash+model+provider, `cached=true` on
   hit) means a re-invoked identical proposal is not re-billed (C.3.9).
3. **Proposal round-journal resume** (v0.6): each real model round of a consumer proposal is
   appended to a durable journal; on restart, completed rounds are replayed from the journal
   and only the unfinished round is re-issued. This satisfies "resume does not re-bill" for
   the consumer path (contract C.4.4 revision 2).

True per-turn checkpointing *inside the strict engine's rollout loop* (replay.json-level
resume of injected user turns) is still deferred and stays disclosed as `partial` in
`docs/prd-mapping.md` C.3.2 — a crash during a live engine rollout can repeat that rollout's
remaining turns, bounded by the budget double gate.

## Consequences

- No resumed analysis re-bills completed model calls on the consumer path.
- The engine path's disclosure remains honest: idempotency is at run granularity, not turn
  granularity.
- A per-turn engine checkpoint would need replay.json to become a resumable journal; that is
  a separate design and verification effort, not a silent requirement.
