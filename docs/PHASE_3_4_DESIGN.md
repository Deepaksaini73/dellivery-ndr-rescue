# Phase 3.4 — Background Processing & Worker Design

**Modules:** `backend/app/workers/{__init__,queue,handlers,runner}.py` · **No Redis · Zero New Migrations**

## 1. Architecture
- Reuses existing `background_jobs` table with `SELECT ... FOR UPDATE SKIP LOCKED` atomic claiming (`PENDING → RUNNING`, `locked_at = now`, `attempts += 1`).
- Completion/cancellation/retry updates are fenced on `locked_at == claim.locked_at` (`STALE_FENCED` if reclaimed).
- Bounded exponential retry backoff until `attempts >= max_attempts` → terminal `FAILED`.
- Periodic sweeps reclaim expired `background_jobs` leases, expired `action_requests` `IN_PROGRESS` leases (`ActionReconciler.recover_expired_in_progress()`), and expired outbox leases (`TransactionalOutboxService.recover_expired_dispatches()`).
- Zero DB transactions or row locks held during external Gemini, TMS, or messaging HTTP calls.

## 2. Job Types
- `INITIATE_CONTACT`, `PROCESS_INBOUND`, `EXECUTE_ACTION`, `RECONCILE_ACTION`, `DISPATCH_OUTBOX`, `REMINDER` (strictly `reminder_count <= 1`), `NO_REPLY_CHECK`.

## 3. Messaging Provider Abstraction
- Reuses `MessageDispatcher` protocol (`app/services/outbox/service.py`) + `LocalNoOpDispatcher` (clearly marked test/local adapter — zero claim of live WhatsApp delivery).
