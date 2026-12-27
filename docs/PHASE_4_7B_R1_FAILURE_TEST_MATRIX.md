# Phase 4.7B-R1 — Failure Test Matrix

**Date:** 2026-12-26  
**Modules:** `backend/tests/test_phase4_7b_r1_worker_and_timeouts.py` (`6/6` passed) + `backend/tests/test_db_models.py` env-isolation check (`1/1` passed) + `backend/tests/test_phase4_7b_hardening.py` (`6/6` passed).

| Task / Gap | Scenario | Expected Behavior | Test Function | Result |
| --- | --- | --- | --- | :---: |
| **A / GAP-03** | Construct full worker graph with real `TMSClient(max_attempts=1)` & `FakeAIExtractor` | Returns real `BackgroundWorker` wired to `WorkerJobHandlers` and supplied dispatcher | `test_build_background_worker_constructs_real_graph` | `PASS` |
| **A / GAP-03** | `staging`/`production` supplies `dispatcher=None` or `LocalNoOpDispatcher` | Raises `WorkerConfigurationError` | `test_resolve_dispatcher_rejects_noop_and_none_in_prod_staging` | `PASS` |
| **A / GAP-03 / GAP-05** | `production` supplies dispatcher but `tms_client=None` | Fails closed (`exit 1`) and calls `dispose_fn()` once | `test_resolve_dispatcher_rejects_noop_and_none_in_prod_staging` | `PASS` |
| **A / GAP-03** | Register & repeatedly fire `SIGTERM` and `SIGINT` | Both invoke `worker.request_shutdown()` directly; repeated calls are safe/idempotent | `test_install_signal_handlers_wires_sigterm_and_sigint_idempotently` | `PASS` |
| **A / GAP-03** | Repeated shutdown signals arrive while a job is in flight | Stops new job claims (`claim_calls == 1`), drains in-flight job cleanly, exits `0`, disposes engine | `test_worker_daemon_runs_worker_drains_in_flight_and_stops_new_claims` | `PASS` |
| **A / GAP-03** | In-flight job exceeds `shutdown_timeout_seconds` | Cancels remaining work, exits `1`, disposes engine | `test_worker_daemon_enforces_drain_timeout_and_disposes_on_error_and_cancel` | `PASS` |
| **A / GAP-03** | `worker.run_forever()` raises unhandled exception | Logs safely, exits `1`, disposes engine in `finally` | `test_worker_daemon_enforces_drain_timeout_and_disposes_on_error_and_cancel` | `PASS` |
| **A / GAP-03** | External `asyncio.CancelledError` cancels daemon task | Cancels worker task, disposes engine in `finally`, **re-raises** `CancelledError` | `test_worker_daemon_enforces_drain_timeout_and_disposes_on_error_and_cancel` | `PASS` |
| **B / GAP-21** | `get_engine()` called with `DATABASE_URL` unset inside `backend/` cwd with local `.env` present | Raises safe `AppError(503, "database_not_configured")` deterministically | `test_get_engine_fails_safely_without_database_url` | `PASS` |
| **C / GAP-11** | Direct PG 18.4 connection with `db_statement_timeout_ms=100` runs `SELECT pg_sleep(1.0)` | PostgreSQL cancels query (`OperationalError` / `statement timeout`) | `test_direct_pg18_statement_timeout_enforced` | `PASS` |
| **C / GAP-11** | Supavisor transaction-pooler mode (`db_use_transaction_pooler=True`) | Startup `options` omitted; `connect_timeout` preserved | `test_gap11_db_pool_and_timeout_settings` | `PASS` |
