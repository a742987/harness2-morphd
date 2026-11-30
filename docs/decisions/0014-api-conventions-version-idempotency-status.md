# ADR-0014: Local API conventions — version placement, idempotency via 409, extended statuses

**Status:** accepted

## Context

C.4.3 states "所有响应带 `version`" and "写操作幂等（`Idempotency-Key` 可选）", while its own
endpoint table specifies array responses (`ProviderProfile[]`, `HostCandidate[]`, …) and lists
HTTP 200/400/401/403/404/409/422/429/500. Literal compliance conflicts internally: a bare
JSON array cannot carry an envelope version without wrapping, and the Web UI consumes those
endpoints as arrays. No handler reads an `Idempotency-Key` header; repeated dangerous writes
(second apply of an applied candidate, double adapt, double delete) are instead rejected by
the state machine with 409 (`INVALID_STATE`/`APPLY_CONFLICT`/`CANDIDATE_STALE`/`HOST_RUNNING`
— tests cover the confirm + state-machine paths). The implementation also returns two codes
outside the listed set: 423 `VAULT_LOCKED` and 502 `PROVIDER_UNAVAILABLE`.

## Decision

These conventions are binding (and C.4.3 is amended by contract revision 2 to say so):

1. **Version placement.** Object responses carry the envelope `version` (the `_json` helper
   injects the API version into dicts lacking one). Record collections stay raw arrays and
   carry a **per-record `version`**; on-disk files keep their own `version` (C.4.2). No
   endpoint is wrapped solely for a version envelope — the UI's array contract wins.
2. **Idempotency.** `Idempotency-Key` remains *optional* and is intentionally not
   implemented as a replay mechanism. Idempotency of dangerous writes is provided by the
   state machine: a duplicate apply/revert/adapt/delete is a 409 conflict on current state,
   never a silent re-execution and never a replayed success. Callers treat 409 as "already
   done or conflicting; re-read state".
3. **Status extensions.** The stable set is extended with `423` (`VAULT_LOCKED` — vault is
   passphrase-locked; unlock required) and `502` (`PROVIDER_UNAVAILABLE` — upstream provider
   down after backoff). Both map from stable codes in `ERROR_STATUS`.
4. **Shared code.** `EGRESS_BLOCKED` (403) is raised by the enterprise container/egress
   enforcement path AND by the consumer `privacy.local_only` switch when no local model is
   available (`ProvidersManager._clients_for`, pinned by `tests/test_prd06_byok.py`) — it is
   not a reserved-only code.

## Consequences

- Clients get one predictable rule (object → envelope version; array → per-record version)
  instead of a breaking wrapper migration.
- Retry-after-409 + GET state is the documented recovery pattern; no server-side key/TTL
  store is needed for a loopback single-user API.
- The 2026-11 audit findings on these mismatches close as documented conventions, not code
  defects.
