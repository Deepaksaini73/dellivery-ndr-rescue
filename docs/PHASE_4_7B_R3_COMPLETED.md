# Phase 4.7B-R3 — Completed Report: Tenant TMS Credential Resolver Fail-Closed Enforcement

**Status:** `COMPLETE, READY FOR INDEPENDENT REVIEW`  
**Date:** 2026-12-26  
**Database Migrations Added:** **None** *(head remains `20261226_0006_operator_reply_idempotency`)*  
**Dependencies Added:** **None**

---

## 1. Confirmed Root Cause

- `TMSClientConfig` (`backend/app/services/tms/config.py:17`) stores only a **single** `api_key: SecretStr`.
- `Tenant.tms_api_key_ref` (`backend/app/models/tenant.py:39`) is defined on the ORM model and is **never referenced anywhere else in `backend/app/`**.
- No per-tenant TMS credential vault resolver exists yet (`GAP-05` remains `OPEN`).
- In Phase 4.7B-R2, `run_worker_daemon()` checked `tms_client is None`, meaning a caller passing a non-null single-key `TMSClient` (plus a non-fake `MessageDispatcher`) could pass the `staging`/`production` check without proving tenant-aware credential isolation. Similarly, `build_background_worker()` had no `staging`/`production` guard.

---

## 2. Exact Code Changes

File: [backend/app/workers/__main__.py](../backend/app/workers/__main__.py)

1. **`build_background_worker()`:** Raises `WorkerConfigurationError` unconditionally when `settings.app_env in _PROTECTED_ENVS` (`staging`, `production`) while `GAP-05` remains unresolved.
2. **`run_worker_daemon()`:** Fails closed unconditionally (`dispose_fn()` + `return 1`) whenever `resolved.app_env in _PROTECTED_ENVS` — **even if a non-null `tms_client` and legitimate-looking `MessageDispatcher` are supplied** — before calling `build_background_worker()`, `worker_factory`, `get_session_factory()`, `BackgroundWorker.run_forever()`, or any TMS method.
3. Kept `development`/`test` dependency injection, `worker_factory` prod/staging rejection, `FakeMessageDispatcher`/`LocalNoOpDispatcher`/`None` rejection, signal handling, bounded draining, cancellation propagation, and `finally` engine disposal unchanged.

New test file: [backend/tests/test_phase4_7b_r3_gap05_boundary.py](../backend/tests/test_phase4_7b_r3_gap05_boundary.py) (`7/7` passed).

---

## 3. Adjacent Worker / TMS Startup Paths Audited (Task C)

| Path | Location | Tenant Credential Isolation Behavior |
| --- | --- | --- |
| `python -m app.workers` → `main()` → `run_worker_daemon()` | `backend/app/workers/__main__.py` | Fails closed (`exit 1`) unconditionally in `staging`/`production`; exits `1` in `development` without external adapters |
| `build_background_worker()` | `backend/app/workers/__main__.py:112` | Fails closed (`WorkerConfigurationError`) unconditionally in `staging`/`production` |
| Direct `BackgroundWorker(...)` | `backend/app/workers/runner.py:26` | Internal class boundary; requires caller-supplied handlers/executors. **Zero** production callers outside `__main__.py` |
| `POST /api/eval/conversations` & `/{id}/messages` | `backend/app/api/v1/eval.py:144,252` + `api/deps.py:55` | Per-request evaluator-supplied `tms_api_key` scoped strictly to that single eval request (not a shared worker key) |
| `POST /api/v1/conversations/{id}/messages` | `backend/app/api/v1/conversations.py:481` | Only enqueues `JOB_DISPATCH_OUTBOX` into PostgreSQL `background_jobs`; cannot start a worker or call TMS |
| `ConversationOrchestrator._enqueue_job()` / `workers/handlers.py` | `orchestrator.py:274,444,860,978` | Enqueues tenant-scoped rows in `background_jobs`; execution requires a worker daemon (blocked in `staging`/`production`) |

**Architectural note:** Because `ActionExecutor`, `ActionReconciler`, and `PincodePolicy` currently hold a single `TMSClient`, multi-tenant worker execution remains unsafe until `GAP-05` implements a real per-tenant credential resolver. No credential vault or fake resolver was invented.
