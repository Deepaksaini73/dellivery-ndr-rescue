# Phase 2 — Critical Correctness Fixes (Completed)

**Status:** COMPLETE (verified on temporary local PostgreSQL 18)  
**Latest Verified Suite:** **`380 passed, 0 failed, 0 skipped, 1 warning`** (`19.69s`)  
**New Migration:** [backend/alembic/versions/20261222_0004_outbox_dispatch_start.py](../backend/alembic/versions/20261222_0004_outbox_dispatch_start.py) *(migrations `0001`, `0002`, and `0003` untouched)*  
**Phase 3 Status:** **NOT STARTED**

---

## 1. Races & Defects Fixed

### 1.1 Manual-Resolution Fencing (`ActionReconciler.resolve_unknown_manually()`)
- **Race:** `resolve_unknown_manually()` changed an `UNKNOWN` action's status and cleared its lease without incrementing `claim_token`. An already-running reconciler `GET` returning afterwards could still match the old `claim_token` and overwrite the operator's decision.
- **Fix ([reconciler.py](../backend/app/services/actions/reconciler.py)):** Under the existing UUID-ordered `FOR UPDATE` lock, `target.claim_token` is now incremented atomically for **all three** resolution categories (`VERIFIED_APPLIED`, `CONFIRMED_NOT_APPLIED`, `STILL_INCONCLUSIVE`). `AuditLog.diff_summary` records `invalidated_prior_claim_token` and `new_claim_token` (zero PII). Existing reconciler fencing check remains unchanged.
- **Regression tests ([test_action_reconciler.py](../backend/tests/test_action_reconciler.py)):** Parametrized PG18 test across all three categories claims `UNKNOWN` (`claim_token=2`), manually resolves (`claim_token=3`), commits stale reconciler result, asserts `STALE_WORKER_FENCED`, and verifies status, `verification_status`, and `claim_token=3` remain unchanged.

### 1.2 Transactional Outbox Dispatch-Start Safety (`TransactionalOutboxService`)
- **Races:**
  1. `dispatch_claimed_message()` previously performed an unlocked `SELECT` for `CLAIMED` without reserving dispatch ownership — two concurrent callers could both invoke the external provider.
  2. `STOP` (or takeover) could commit between `claim_outbound_message()` and the external provider call — the message could still be sent afterwards.
  3. Abandoned `CLAIMED` / `DISPATCH_STARTED` rows had no bounded recovery path.
- **Fix ([outbox/service.py](../backend/app/services/outbox/service.py), [suppression/service.py](../backend/app/services/suppression/service.py), migration `20261222_0004`):**
  - Added `DispatchStatus.DISPATCH_STARTED`, `dispatch_started_at`, `dispatch_claim_token` (`BIGINT NOT NULL DEFAULT 0`, `CHECK >= 0`), `dispatch_lease_expires_at`, and partial sweep index `ix_messages_inflight_lease`.
  - `_begin_dispatch()` performs an atomic one-shot `CLAIMED → DISPATCH_STARTED` transition under strict lock order `phone_suppression_advisory_lock(s) [sorted] → conversation_state → messages`, rechecking local suppression (rotated HMACs), `OPTED_OUT`, and owner/version (or all 5 `OPT_OUT_CONFIRMATION` rules) immediately before provider I/O.
  - **Mandatory claim-token fencing & strict lease expiry (final follow-up fix):** `expected_claim_token` is now required (no `None` default) on both `dispatch_claimed_message()` and `_begin_dispatch()`. Missing, boolean, or non-positive tokens fail closed (`invalid_dispatch_claim_token`) before touching DB or provider. Under the `messages` row lock, `_begin_dispatch()` requires both `msg.dispatch_claim_token == expected_claim_token` **and** `msg.dispatch_lease_expires_at is not None and msg.dispatch_lease_expires_at > now` (expired claims return `dispatch_claim_expired` without reviving/extending the lease or calling the provider). The dispatch-start token increments only after every guard passes.
  - Concurrent callers race atomically; at most one enters `DISPATCH_STARTED` and invokes the provider. All provider I/O stays strictly outside DB transactions/locks.
  - **Post-lock lease timestamp check (final follow-up fix):** `self._utc_clock()` is now sampled strictly **after** acquiring the sorted phone suppression advisory locks, `conversation_state` row lock, and `messages` row lock. Time spent waiting on locks cannot bypass `dispatch_lease_expires_at > now`, and the same fresh post-lock timestamp is used for `dispatch_started_at`, `state.updated_at`, and the new `dispatch_lease_expires_at`.
  - `SuppressionService.apply_explicit_opt_out()` and `TransactionalOutboxService.takeover_conversation()` now cancel `DRAFT`, `READY_TO_DISPATCH`, **and pre-start `CLAIMED`** messages, flagging **only `DISPATCH_STARTED`** messages as truly in flight (`in_flight_*_warning=True`).
  - `record_dispatch_outcome()` is fenced on `dispatch_status == 'DISPATCH_STARTED'` and `dispatch_claim_token`. `DISPATCHED` means provider-accepted, **not** confirmed device delivery.
  - `recover_expired_dispatches()` uses `FOR UPDATE SKIP LOCKED`: `DISPATCH_STARTED` (crash after start) transitions conservatively to `UNKNOWN_DISPATCH` (**never** resends blindly); `CLAIMED` with `dispatch_started_at IS NULL` (proven pre-start) resets safely to `READY_TO_DISPATCH` (and resets `opt_out_confirmation_status` to `NONE` for `OPT_OUT_CONFIRMATION`).
- **Regression tests ([test_suppression_and_outbox.py](../backend/tests/test_suppression_and_outbox.py)):**
  - Claim → commit `STOP` before dispatch-start → `CANCELLED_BEFORE_SEND` / `ALREADY_STARTED_OR_NOT_CLAIMED`, **0** provider calls (both via `SuppressionService` and direct `CustomerSuppression` insert).
  - Concurrent dispatch starters (`Barrier(2)`) → **exactly 1** provider call.
  - Expired `DISPATCH_STARTED` lease → `UNKNOWN_DISPATCH` (no resend); expired pre-start `CLAIMED` → `READY_TO_DISPATCH`.
  - Ambiguous provider timeout → `UNKNOWN_DISPATCH`, lease cleared, second call makes **0** extra calls.
  - Stale worker after reclaim (`test_outbox_stale_worker_after_reclaim_cannot_dispatch`): Worker A's stale token A rejected (`dispatch_claim_token_mismatch`, **0** calls); Worker B succeeds with token B (**1** call).
  - Missing/invalid token (`test_outbox_missing_or_invalid_claim_token_rejected`): omitted keyword raises `TypeError`; `None`, `0`, `-1`, `True` rejected (`invalid_dispatch_claim_token`, **0** calls).
  - Expired claim without recovery (`test_outbox_expired_claim_rejected_without_recovery_or_extension`): rejected (`dispatch_claim_expired`, **0** calls), lease expiry untouched, status stays `CLAIMED`.
  - Normal dispatch with valid token (`test_outbox_normal_dispatch_with_valid_token`): **1** call, `DISPATCHED`, `dispatch_claim_token` bumped `1 → 2`, `dispatch_started_at` set, lease cleared.
  - Lease expiry during lock wait (`test_outbox_lease_expiry_during_lock_wait_rejected`): confirmed blocked on PostgreSQL `pg_locks` advisory lock, clock advanced past expiry before release, rejected post-lock (`dispatch_claim_expired`, **0** calls, `dispatch_started_at=None`, lease expiry unchanged).

### 1.3 Manual Authorization Contract (`reconciler.py`)
- **Defect:** `authorized: bool` implied authentication/authorization that a caller-supplied boolean cannot provide.
- **Fix:** Removed `authorized: bool` from `resolve_unknown_manually()` and explicitly documented it as an **internal-only** service method. Real authentication and role-based permission checks must be enforced by the future operator API layer before invoking it. No API endpoint exposes this method.

### 1.4 Additional Hardening
- **`ActionExecutor` client identity check ([executor.py](../backend/app/services/actions/executor.py)):** `__init__()` verifies `write_service._client is tms_client`, preventing mismatched retry configuration between validator and writer.
- **Preflight failure commit durability ([revisions.py](../backend/app/services/actions/revisions.py), [executor.py](../backend/app/services/actions/executor.py)):** `record_preflight_failure()` refuses an already-open outer transaction unless `allow_nested_savepoint=True`, preventing silent rollback inside an uncommitted outer transaction. `ActionExecutor.execute_action()` now always passes a fresh dedicated session for preflight failures (including the `invalid_action_type` path).

---

## 2. Migration `20261222_0004_outbox_dispatch_start.py`
- **Revises:** `20261222_0003` (`0001`–`0003` untouched).
- **Columns added on `messages`:** `dispatch_started_at TIMESTAMPTZ NULL`, `dispatch_claim_token BIGINT NOT NULL DEFAULT 0` (`CHECK >= 0`), `dispatch_lease_expires_at TIMESTAMPTZ NULL`.
- **CHECK updated (`TEXT + CHECK`, not native PG `ENUM`):** Added `'DISPATCH_STARTED'` to `ck_messages_dispatch_status_valid`.
- **Index added:** `ix_messages_inflight_lease` on `(dispatch_lease_expires_at) WHERE dispatch_status IN ('CLAIMED', 'DISPATCH_STARTED')`.
- **Safe downgrade:** Acquires `LOCK TABLE messages IN ACCESS EXCLUSIVE MODE` before checking for `DISPATCH_STARTED` rows; aborts with explicit `RuntimeError` online (or executable `DO $$` `RAISE EXCEPTION` in offline `--sql` mode) if any exist. Verified online refusal (`INTACT_AFTER_REFUSAL 20261222_0004 1`) and clean `0004 → 0003 → 0004` cycle.

---

## 3. Verification Results (Temporary PostgreSQL 18, `127.0.0.1:55432`)
- **Import check (`app.main`, `app.core.locks`, `app.services.actions`, `app.services.suppression`, `app.services.outbox`):** **PASS**
- **`alembic upgrade head` (`0001 → 0002 → 0003 → 0004`):** **PASS**
- **`alembic check`:** **`No new upgrade operations detected.`**
- **Targeted outbox & suppression suite (`tests/test_suppression_and_outbox.py`):** **`14 passed in 3.53s`** (`0 failed`, `0 skipped`; new test individually: `1 passed in 2.17s`)
- **Full backend suite (`pytest -o addopts="" --tb=short`):** **`380 passed, 1 warning in 19.69s`** (`0 failed`, `0 skipped`; pre-existing `StarletteDeprecationWarning`)
- **Offline migration `0004` downgrade SQL test (`test_migration_0004_downgrade_guard.py`):** **PASS**
- **Online migration `0004` downgrade refusal test:** **`INTACT_AFTER_REFUSAL 20261222_0004 1`**
- **Clean `alembic downgrade -1` → `alembic upgrade head` → `alembic check`:** **PASS** (`No new upgrade operations detected.`)
- **Linters/type-checkers:** `ruff` and `mypy` are **not installed** in `backend/.venv` (not executed; reported honestly).

---

## 4. Remaining Limitations & Honest External Boundaries
- Once `DISPATCH_STARTED` commits and the external provider call begins, PostgreSQL cannot roll back an HTTP request already on the wire; concurrent `STOP`/takeover reports `in_flight_*_warning=True` honestly and blocks all future messages.
- `DISPATCHED` reflects provider acceptance, **not** guaranteed device delivery (live provider & delivery receipts remain unselected/`[UNVERIFIED]`).
- `resolve_unknown_manually()` is internal-only until Phase 3+ adds real operator authentication and RBAC.
- All prior `[UNVERIFIED]` TMS contract items remain unchanged (`Idempotency-Key` TTL, read-after-write lag, live `429 Retry-After` format, `5xx` error body, webhook schema/signing, post-RTO/opt-out write ordering, `payment_link` expiry).
- **No live TMS calls, no live Supabase migrations, and zero Phase 3 work started.**
