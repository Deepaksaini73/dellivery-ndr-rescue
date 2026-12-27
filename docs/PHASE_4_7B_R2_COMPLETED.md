# Phase 4.7B-R2 — Completed Report: Production Adapter Fail-Closed Boundary & Worker Bootstrap Hardening

**Status:** `COMPLETE, READY FOR INDEPENDENT REVIEW`  
**Date:** 2026-12-26  
**Database Migrations Added:** **None** *(head remains `20261226_0006_operator_reply_idempotency`)*  
**Dependencies Added:** **None**

---

## 1. Exact Defects Found & Corrected

Repository scan across `backend/app/` confirmed exactly three `*Dispatcher` definitions: `MessageDispatcher(Protocol)` (`services/outbox/service.py`), `FakeMessageDispatcher` (`services/outbox/service.py`), and `LocalNoOpDispatcher` (`workers/handlers.py`).

### Task A — Reject All Known Fake/No-Op Dispatchers in Staging & Production
- **Defect:** `resolve_worker_dispatcher()` in `backend/app/workers/__main__.py` rejected `LocalNoOpDispatcher` and `None` in `staging`/`production`, but **did not** reject `FakeMessageDispatcher`.
- **Correction:** Added `_FORBIDDEN_PROD_DISPATCHERS = (LocalNoOpDispatcher, FakeMessageDispatcher)` and `_PROTECTED_ENVS = frozenset({"production", "staging"})`. `resolve_worker_dispatcher()` now rejects `None`, `LocalNoOpDispatcher`, and `FakeMessageDispatcher` in both `staging` and `production` without rejecting future legitimate `MessageDispatcher` adapters, while keeping test/dev adapters valid in `test` and `development`.

### Task B — Close `worker_factory` Production/Staging Bypass
- **Defect:** `run_worker_daemon()` checked `if worker_factory is None and tms_client is None`, allowing a caller supplying `worker_factory` in `staging`/`production` to bypass missing `tms_client` and AI configuration checks.
- **Correction:**
  - `validate_worker_settings()` (including `resolve_worker_dispatcher()`) runs **first**, before any factory/TMS/DB call.
  - `worker_factory` injection is now **unconditionally rejected** (`return 1` before calling `worker_factory` or `get_session_factory()`) when `app_env in ("production", "staging")`.
  - Both `tms_client` and AI checks apply unconditionally in protected environments (`if (resolved.app_env in _PROTECTED_ENVS or worker_factory is None)`).
  - Test/development dependency injection via `worker_factory` continues to work cleanly.

### Task C — CLI Startup Boundary Clarified
- `main()` invokes `asyncio.run(run_worker_daemon())` with **no** `tms_client` and **no** real messaging `dispatcher` because `GAP-04` (real WhatsApp/SMS adapter) and `GAP-05` (tenant TMS credential vault resolver) remain unresolved.
- Verified via `test_task_c_cli_main_exits_nonzero_without_external_adapters` that `main()` exits with status `1` across `production`, `staging`, and `development` without starting any worker.
- **Explicit distinction:**
  - **Implemented & tested locally:** Worker loop resilience, signal wiring, drain timeout, cancellation propagation, engine disposal, real `build_background_worker()` graph construction (via dependency-injected tests), and fail-closed startup guards.
  - **Blocked by missing external integrations:** Live production worker execution (`GAP-04` messaging provider, `GAP-05` tenant TMS credential resolver & poller).
  - **Not verified in staging/production:** Live POSIX container `SIGTERM` drain, live Supavisor (`port 6543`) role-level `statement_timeout`, and real TLS/HSTS reverse-proxy termination.

---

## 2. Files Changed

- [backend/app/workers/__main__.py](../backend/app/workers/__main__.py)
- [backend/tests/test_phase4_7b_r1_worker_and_timeouts.py](../backend/tests/test_phase4_7b_r1_worker_and_timeouts.py)
- [backend/tests/test_phase4_7b_r2_worker_security.py](../backend/tests/test_phase4_7b_r2_worker_security.py) *(new)*
- [docs/PHASE_4_7A_GAP_REGISTER.md](PHASE_4_7A_GAP_REGISTER.md), [README.md](../README.md), [PROJECT_STATUS.md](../PROJECT_STATUS.md)
- [docs/PHASE_4_7B_R2_COMPLETED.md](PHASE_4_7B_R2_COMPLETED.md), [docs/PHASE_4_7B_R2_TEST_REPORT.md](PHASE_4_7B_R2_TEST_REPORT.md), [docs/PHASE_4_7B_R2_SECURITY_REVIEW.md](PHASE_4_7B_R2_SECURITY_REVIEW.md), [docs/PHASE_4_7B_R2_REMAINING_GAPS.md](PHASE_4_7B_R2_REMAINING_GAPS.md)

---

## 3. Additional Issues Discovered

No additional P0/P1 defects were found during the focused R2 scan (`backend/app/` contains no other `*Dispatcher` implementations). Pre-existing deferred items (`GAP-01`–`GAP-22`) remain accurately tracked in [PHASE_4_7B_R2_REMAINING_GAPS.md](PHASE_4_7B_R2_REMAINING_GAPS.md).
