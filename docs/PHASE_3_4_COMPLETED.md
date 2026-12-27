# Phase 3.4 — Background Processing & Worker (Completed)

**Status:** **`COMPLETE`** · **Migrations Added:** **None** · **Redis Added:** **None**

## 1. Files Created
- [queue.py](../backend/app/workers/queue.py) — `PostgresJobQueue` (`FOR UPDATE SKIP LOCKED`, dedup, bounded retry/backoff, `recover_expired_jobs()`, `locked_at` fencing, `health_snapshot()`).
- [handlers.py](../backend/app/workers/handlers.py) — `LocalNoOpDispatcher` and `WorkerJobHandlers` for all 7 job types (`INITIATE_CONTACT`, `PROCESS_INBOUND`, `EXECUTE_ACTION`, `RECONCILE_ACTION`, `DISPATCH_OUTBOX`, `REMINDER`, `NO_REPLY_CHECK`).
- [runner.py](../backend/app/workers/runner.py) — `BackgroundWorker` with bounded concurrency, periodic recovery sweeps, and graceful shutdown (`request_shutdown()`).
- [__init__.py](../backend/app/workers/__init__.py) — public exports.
- [test_worker_postgres.py](../backend/tests/test_worker_postgres.py) — 2 real PG18 concurrency & lifecycle tests.

## 2. Verified Behavior
- Concurrent two-worker `SKIP LOCKED` claims produce disjoint job sets (zero double-claims).
- Expired lease recovery requeues under `max_attempts`, fences stale worker completions (`STALE_FENCED`), and transitions terminal failures to `FAILED`.
- `INITIATE_CONTACT` → greeting + `DISPATCH_OUTBOX` + strictly **one** `REMINDER` (second reminder blocked!) → `NO_REPLY_CHECK` escalates to `HUMAN_HANDOFF`.
- Graceful shutdown exits promptly.
- Included in full suite: **497 passed, 1 warning, 0 skipped**.

## 3. Limitations
- No live WhatsApp/SMS provider adapter is configured (`LocalNoOpDispatcher` is local/test only).
- `background_jobs` uses `locked_at` for lease fencing (no separate numeric claim token column needed without a migration).
