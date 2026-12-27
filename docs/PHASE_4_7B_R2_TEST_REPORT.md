# Phase 4.7B-R2 — Test & Verification Report

**Date:** 2026-12-26  
**Database Engine:** `PostgreSQL 18.4 on x86_64-windows, compiled by msvc-19.44.35227, 64-bit` (isolated ephemeral cluster)  
**Python Runtime:** `3.12.10` (`backend/.venv`)

---

## 1. Executed Commands & Exact Results

| Step | Working Directory | Command / Target | Collected | Passed | Failed | Skipped | Exit Code |
| --- | --- | --- | :---: | :---: | :---: | :---: | :---: |
| 1. DB version | `backend/` | `psql -tAc "SELECT version();"` | — | PG 18.4 | — | — | `0` |
| 2. Alembic round-trip | `backend/` | `python -m alembic upgrade head` → `downgrade -1` → `upgrade head` | — | head `20261226_0006` | — | — | `0` |
| 3. Alembic check | `backend/` | `python -m alembic check` | — | `No new upgrade operations detected.` | — | — | `0` |
| 4. Focused 4.7B + R1 + R2 | `backend/` | `pytest -v tests/test_phase4_7b_hardening.py tests/test_phase4_7b_r1_worker_and_timeouts.py tests/test_phase4_7b_r2_worker_security.py` | `22` | **`22`** (`6` + `6` + `10`) | `0` | `0` | `0` |
| 5. **Full backend suite (single run)** | `backend/` | `pytest -q --tb=short` | **`639`** | **`639`** | **`0`** | **`0`** | **`0`** |

*Note: Only `backend/app/workers/__main__.py` and backend tests were modified in Phase 4.7B-R2. No frontend files, API routes, middleware, or runtime browser behavior changed; frontend checks (`53/53`, `typecheck`/`lint`/`build`) and Chrome Playwright E2E (`9/9`) were last executed and passed cleanly in Phase 4.7B-R1 and were not re-run for R2.*

---

## 2. New Phase 4.7B-R2 Regression Tests (`10/10` Passed)

Module: `backend/tests/test_phase4_7b_r2_worker_security.py`

- `test_task_a_rejects_fake_noop_and_none_dispatchers_in_protected_envs[staging]` — `PASS`
- `test_task_a_rejects_fake_noop_and_none_dispatchers_in_protected_envs[production]` — `PASS`
- `test_task_a_allows_test_adapters_in_dev_and_test[development]` — `PASS`
- `test_task_a_allows_test_adapters_in_dev_and_test[test]` — `PASS`
- `test_task_a_fake_dispatcher_with_tms_client_cannot_start_worker[staging]` — `PASS` (proves `worker_factory`, `session_factory`, and `fake.calls` remain zero)
- `test_task_a_fake_dispatcher_with_tms_client_cannot_start_worker[production]` — `PASS`
- `test_task_b_worker_factory_cannot_bypass_missing_tms_or_env_guard[staging]` — `PASS` (proves factory never called & worker never started with or without `tms_client`)
- `test_task_b_worker_factory_cannot_bypass_missing_tms_or_env_guard[production]` — `PASS`
- `test_task_b_test_and_dev_dependency_injection_still_works` — `PASS`
- `test_task_c_cli_main_exits_nonzero_without_external_adapters` — `PASS` (`main()` exits `1` in `production`, `staging`, and `development`)

---

## 3. Existing Non-Blocking Warnings

- `StarletteDeprecationWarning`: `TestClient` with `httpx` deprecation notice (pre-existing).
- `StarletteDeprecationWarning`: `HTTP_422_UNPROCESSABLE_ENTITY` in `backend/app/api/v1/metrics.py` and Starlette exception handler (pre-existing; tracked in `GAP-21`).

---

## 4. Not Verified / Deferred

- Live WhatsApp provider (`GAP-04`), live tenant TMS credential vault / polling (`GAP-05`), live TMS webhook signing (`GAP-01`/`GAP-12`), live Supavisor (`port 6543`) role-level `statement_timeout` (`GAP-11`), live POSIX container `SIGTERM` drain (`GAP-03`), and real TLS/reverse-proxy HSTS (`GAP-08`).
