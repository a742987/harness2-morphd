# ADR-0008: Hidden-term leak scan — pristine workspace, high-signal term filter

**Status:** accepted

## Context

Contract C.3.1 requires that high-signal answers (criteria text marked `hidden`, regex
patterns, `file_sha256` hashes, meaningful `json_equals` values) enter `hidden_terms` and
must never appear in the instruction, the workspace or the trajectory. An early workspace
scanner compared terms against the *materialized* run tree *after* harness overlay writes,
and treated every `json_equals` value — including trivial ones like `true` — as a forbidden
literal. Both behaviors were wrong: post-write scanning can flag content the candidate is
entitled to contain (and misses the pristine baseline), and scanning `"true"` would reject
half of all JSON workspaces, including the contract's own example
(`{"path": "out/meta.json", "pointer": "/ok", "value": true}`), making clean tasks fail the
gate.

## Decision

The leak scan (`security.assert_no_leaks`) is defined as follows and this is binding:

1. **Pristine input workspace**: terms are asserted against the sanitized task workspace as
   handed to the runtimes — before any harness overlay or candidate write — so the check is
   about the task packet itself, not the model's output tree.
2. **High-signal filter** for building `hidden_terms`:
   - `file_contains.text` / `file_regex.pattern` with `hidden: true` — always scanned;
   - `file_sha256.sha256` hashes — always scanned (a hash is an answer by construction);
   - `json_equals.value` — scanned only when the value is high-signal (a non-trivial string
     or number) **or** the check is explicitly marked `hidden`. Generic booleans/nulls and
     short common scalars are never terms, so the C.3.1 example (`/ok == true`) runs clean.
3. Bounded, deterministic scanning of text files (size cap), with paths outside the
   workspace, symlinks and binary files skipped per C.3.6.

## Consequences

- The contract's example task contract is a regression fixture: a scan run over it must
  report zero problems.
- Failing to hide an *explicitly* hidden check still fails closed — explicitness always wins.
- Weaker (non-hidden) trivial json values are accepted as not-answer-bearing; genuine answers
  marked `hidden` remain fully enforced.
- Documented in `docs/prd-mapping.md` (C.3.1/C.3.6 rows and the deviations list).
