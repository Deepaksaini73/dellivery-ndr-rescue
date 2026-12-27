# Phase 4.7B-R2 — Security Review

**Date:** 2026-12-26  
**Scope:** Worker production adapter boundary (`FakeMessageDispatcher` / `LocalNoOpDispatcher` / `None`) and `worker_factory` bypass closure in `backend/app/workers/__main__.py`.  
**Verdict:** `PASS (scoped to Phase 4.7B-R2; overall platform remains NOT PRODUCTION-READY until Phase 4.7C–4.7F close)`

---

## 1. Security Controls Reviewed

| Control | Status | Verification Evidence |
| --- | --- | --- |
| Reject `FakeMessageDispatcher` in `staging` & `production` | `PASS` | `_FORBIDDEN_PROD_DISPATCHERS = (LocalNoOpDispatcher, FakeMessageDispatcher)`; `test_task_a_rejects_fake_noop_and_none_dispatchers_in_protected_envs` + `test_task_a_fake_dispatcher_with_tms_client_cannot_start_worker` |
| Reject `LocalNoOpDispatcher` & `None` in `staging` & `production` | `PASS` | Same parameterized tests; `validate_worker_settings()` calls `resolve_worker_dispatcher()` |
| Do not reject legitimate future `MessageDispatcher` implementations | `PASS` | `_LegitimateProviderAdapter` accepted by `resolve_worker_dispatcher()` in both `staging` & `production` |
| Close `worker_factory` bypass in `staging` & `production` | `PASS` | `worker_factory is not None` unconditionally returns `1` before invoking factory, `get_session_factory()`, or creating any worker (`factory_called is False`, `worker_started is False`) |
| Unconditional TMS & AI checks in `staging` & `production` | `PASS` | Guarded by `(resolved.app_env in _PROTECTED_ENVS or worker_factory is None)` |
| CLI fail-closed without external adapters | `PASS` | `test_task_c_cli_main_exits_nonzero_without_external_adapters` confirms `main()` exits `1` across `production`, `staging`, `development` |
| No other fake/noop dispatcher classes in `backend/app/` | `PASS` | Repo scan found only `MessageDispatcher(Protocol)`, `FakeMessageDispatcher`, and `LocalNoOpDispatcher` |
| Signal handling, bounded drain, cancellation, engine disposal | `PASS` | Preserved unchanged from Phase 4.7B-R1; `22/22` focused 4.7B/R1/R2 tests pass |
| No PII or credentials in error logs | `PASS` | Logs emit only `exception_type` and `environment` |
| Existing Phase 0–4.7B invariants preserved | `PASS` | Tenant isolation, auth/RBAC/CSRF, STOP suppression, PII/HMAC rotation, outbox fencing, reply idempotency, TMS idempotency/`UNKNOWN` reconciliation, webhook fail-closed gate all untouched (`639/639` PG18 pass) |

## 2. Secrets & Hygiene

- Zero `.env` files read, printed, modified, or archived.
- Zero live customer messaging, live TMS writes, invented provider contracts, or deployments performed.
