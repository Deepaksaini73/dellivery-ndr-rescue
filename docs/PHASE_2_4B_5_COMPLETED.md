# Subphase 2.4B.5 — `UNKNOWN` Reconciler & Expired-Lease Recovery (Completed)

**Status:** COMPLETE (verified offline + temporary local PostgreSQL 18)  
**Migrations modified:** None (`20261222_0001`–`20261222_0003` untouched)

## Files Created
- [backend/app/services/actions/reconciler.py](../backend/app/services/actions/reconciler.py) — `ActionReconciler`, `ReconciliationConfig`, `ClaimedReconciliation`, `ReconciliationOutcome`, `ReconciliationResult`, `ManualResolutionCategory`, `ManualResolutionResult`.
- [backend/tests/test_action_reconciler.py](../backend/tests/test_action_reconciler.py) — PG18 crash scenarios, concurrency recovery, fencing, and manual resolution tests.

## Main Behavior Implemented
- **Expired `IN_PROGRESS` recovery (`recover_expired_in_progress()`):** Uses `FOR UPDATE SKIP LOCKED`, increments `claim_token`, transitions `IN_PROGRESS -> UNKNOWN`, preserves pre-committed `ActionAttempt`, commits before any `GET`. Concurrent recovery workers cannot both win.
- **Due `UNKNOWN` claiming (`claim_due_unknown()`):** `FOR UPDATE SKIP LOCKED`, tenant-filterable, increments `claim_token`, commits before `GET`.
- **Read-only reconciliation (`reconcile_claimed_action()`):** Re-verifies `payload_hash`, calls `TMSReadService.get_shipment(awb)` strictly outside any DB lock, runs `verify_single_evidence(..., expected_awb=awb)`.
  - Verified → `SUCCEEDED` (`RECONCILED_FROM_READ`), clears lease & `next_reconcile_at`, supersedes prior `SUCCEEDED` row if set, emits `ACTION_RECONCILED_SUCCEEDED`.
  - Missing/stale/mismatch/`GET` error → stays `UNKNOWN` (never `FAILED`), increments `reconciliation_attempts`, exponential backoff, escalates after `max_reconcile_attempts` (`next_reconcile_at=NULL`, `reconciliation_exhausted_needs_human`, zero-PII audit + timeline alert).
- **Replay policy:** `allow_ambiguous_replay` defaults strictly to `False`; setting `True` without documented contract attestation raises `ValueError`.
- **Internal-only manual resolution (`resolve_unknown_manually()`):** Does **not** authenticate callers via a boolean flag; callers (future authenticated operator API routes) MUST enforce real authentication and role-based authorization before calling it. Atomically increments `claim_token` under row lock across **all three** categories (`VERIFIED_APPLIED`, `CONFIRMED_NOT_APPLIED`, `STILL_INCONCLUSIVE`) so any in-flight reconciler returning later is fenced out (`STALE_WORKER_FENCED`). Supports:
  - `VERIFIED_APPLIED` → `SUCCEEDED` + `MANUALLY_VERIFIED` (not `RECONCILED_FROM_READ`), supersedes prior `SUCCEEDED` if set.
  - `STILL_INCONCLUSIVE` → stays `UNKNOWN` with audit note.
  - `CONFIRMED_NOT_APPLIED` → requires explicit `confirmed_not_applied=True` + `evidence_ref` → `FAILED` (`manually_confirmed_not_applied`).

## Test Results
- `tests/test_action_reconciler.py`: **7 passed** (includes parametrized fencing regressions across all 3 manual resolution categories).
- Full backend suite (PG18, post-critical-fixes): **375 passed, 0 failed, 0 skipped, 1 warning**.
