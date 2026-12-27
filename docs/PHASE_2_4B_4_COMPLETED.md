# Subphase 2.4B.4 — Fenced Single-Attempt Action Executor (Completed)

**Status:** COMPLETE (verified offline + temporary local PostgreSQL 18)  
**Migrations modified:** None (`20261222_0001`–`20261222_0003` untouched)

## Files Created
- [backend/app/services/actions/executor.py](../backend/app/services/actions/executor.py) — `ActionExecutor`, `ActionExecutionResult`, `ExecutionOutcome`, `compute_lease_duration_seconds()`, `PRE_SEND_ABORT_ERROR_CODES`.
- [backend/tests/test_action_executor.py](../backend/tests/test_action_executor.py) — mocked-TMS + PG18 fencing & lifecycle tests.

## Main Behavior Implemented
- **Single-attempt retry ownership:** Rejects any `TMSClient` where `retry_max_attempts != 1` (exact 1:1 HTTP call per persisted `ActionAttempt`) AND verifies `write_service._client is tms_client` so validator and writer cannot use different clients. Keeps `retry_on_ambiguous_timeout=False`.
- **Preflight failure durability:** Always passes a fresh dedicated session to `record_preflight_failure()` (including invalid `action_type`), preventing silent rollback inside an open outer transaction.
- **Deadline-derived lease:** `compute_lease_duration_seconds(total_deadline_seconds, commit_safety_margin_seconds=45.0)` yields `90.0s` minimum for the default `45.0s` deadline.
- **Zero DB lock during HTTP I/O:** Separate short SQLAlchemy sessions per phase:
  - **Pre-TXN:** Resolve metadata, run external `ADDRESS_UPDATE` pincode check, decrypt phone in memory & compute rotated HMAC candidates.
  - **Phase A:** Strict lock order `phone_suppression_advisory_lock(s) [sorted] -> conversation_state -> action_requests`; revalidate preflight under lock; increment `claim_token`, set `claimed_by`/`claim_expires_at`, insert pre-committed `ActionAttempt(outcome='UNKNOWN')`, set `IN_PROGRESS`, commit.
  - **Phase B:** Pre-send lease guard (aborts cleanly to `PENDING` with `RETRYABLE`, `http_status=NULL`, `lease_insufficient_before_send` — or `_fenced` if stale — without calling TMS). Otherwise dispatches exact `TMSWriteService` method using exact persisted `idempotency_key` and frozen canonical payload.
  - **Phase C:** Locks `action_requests` (plus optional `supersedes_action_id` in ascending UUID order), verifies `claim_token == my_token`. Stale workers finalize only their own attempt and log `stale_worker_fenced`. Active owner maps:
    - Verified `2xx` → `SUCCEEDED` (`VERIFIED`), supersedes prior `SUCCEEDED` row in same transaction, PII-free `ACTION_SUCCEEDED` timeline event.
    - `204` / missing / incomplete / contradictory `2xx` (incl. silent cached HTTP 200 mismatch) → `UNKNOWN` (`MISMATCH` / `UNVERIFIED`), schedules `next_reconcile_at`.
    - Terminal `4xx` (`400/401/403/404/422`) → `FAILED` (`TERMINAL`).
    - Confirmed pre-send (`429`, `ConnectError`/`ConnectTimeout` with `ambiguous=False`) → `RETRYABLE` → `PENDING` (same key/payload/hash) or `FAILED` after `max_presend_retries` (excluding pre-send lease aborts).
    - Ambiguous / `5xx` / read/write/pool timeout / unexpected → `UNKNOWN`, never auto-retried, never mints new key.
- **Payment link safety:** Never fabricated, never persisted, `repr=False`, returned transiently only when verified `PREPAID` receives a real `http://`/`https://` URL.

## Test Results
- `tests/test_action_executor.py`: **5 passed** (multi-attempt rejection & 90s lease, all 5 actions w/ exact key & transient `payment_link`, mismatch/204/422/500/ReadTimeout/429 retry exhaustion, pre-send lease abort & stale `claim_token` fencing, supersede timing).
- Full backend suite (PG18): **367 passed, 0 failed, 0 skipped, 1 warning**.
