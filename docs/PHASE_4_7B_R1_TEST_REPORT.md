# Phase 4.7B-R1 — Test & Verification Report

**Date:** 2026-12-26  
**Database Engine:** `PostgreSQL 18.4 on x86_64-windows, compiled by msvc-19.44.35227, 64-bit` (isolated ephemeral cluster)  
**Runtimes:** Python `3.12.10` (`backend/.venv`) · Node `v22.20.0` · System Chrome + Playwright `1.64.1`

---

## 1. Exact Commands & Final Results

| Step | Working Directory | Exact Command / Target | Collected | Passed | Failed | Skipped | Exit Code |
| --- | --- | --- | :---: | :---: | :---: | :---: | :---: |
| 1. DB version | `backend/` | `psql -tAc "SELECT version();"` | — | PG 18.4 | — | — | `0` |
| 2. Alembic round-trip | `backend/` | `python -m alembic upgrade head` → `downgrade -1` → `upgrade head` | — | head `20261226_0006` | — | — | `0` |
| 3. Alembic drift check | `backend/` | `python -m alembic check` | — | `No new upgrade operations detected.` | — | — | `0` |
| 4. Focused env-isolation test | `backend/` | `pytest -v tests/test_db_models.py -k test_get_engine_fails_safely_without_database_url` | `1` selected (`10` total) | `1` | `0` | `0` | `0` |
| 5. Focused 4.7B + 4.7B-R1 | `backend/` | `pytest -v tests/test_phase4_7b_hardening.py tests/test_phase4_7b_r1_worker_and_timeouts.py` | `12` | `12` | `0` | `0` | `0` |
| 6. **Full backend suite (single run)** | `backend/` | `pytest -q --tb=short` | **`629`** | **`629`** | **`0`** | **`0`** | **`0`** |
| 7. Frontend unit/API tests | `frontend/` | `npx tsc -p tsconfig.test.json` + 6 `node:test` suites | `53` (20 suites) | `53` | `0` | `0` | `0` |
| 8. Frontend typecheck | `frontend/` | `npm run typecheck` (`tsc --noEmit`) | — | Clean | — | — | `0` |
| 9. Frontend lint | `frontend/` | `npm run lint` (`next lint`) | — | `0 warnings / 0 errors` | — | — | `0` |
| 10. Frontend build | `frontend/` | `npm run build` (`next build`) | 7 routes | Compiled | — | — | `0` |
| 11. Chrome Playwright E2E | scratch script | `python verify_browser_46d_r1.py` (ephemeral PG18 + FastAPI + `next start`) | `9` | `9` | `0` | `0` | `0` |

*Note: No combined-run workaround was needed for step 6 — all `629` backend tests passed in one single run directly inside `backend/` cwd with exit code `0`.*

---

## 2. Issues Caught & Fixed During R1 Verification

1. **`validate_worker_settings()` missing dispatcher check:** Caught by `test_gap03_worker_entrypoint_fails_closed_in_prod_and_handles_signals`; restored `resolve_worker_dispatcher(settings, dispatcher=dispatcher)` inside `validate_worker_settings()`.
2. **Real graph constructor safety checks in `test_build_background_worker_constructs_real_graph()`:**
   - First caught `ActionExecutor.__init__` rejecting a mock client without `RetryPolicy(max_attempts=1)` — updated test to construct a real `TMSClient(TMSClientConfig(..., retry_policy=RetryPolicy(max_attempts=1)))`.
   - Then caught `ConversationOrchestrator.__init__` enforcing `isinstance(ai_extractor, AIExtractor)` — updated test to pass a real `FakeAIExtractor([AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, error_code="stub")])`.
3. **Concurrent Playwright vs `next build` race:** First Playwright run (`task-3196`) timed out while `next build` rebuilt `frontend/.next` concurrently; re-running cleanly after `next build` completed (`task-3210`) passed `ALL_R1_BROWSER_SCENARIOS_PASSED=9` (`51s`, exit `0`).

---

## 3. Existing Non-Blocking Warnings

- `StarletteDeprecationWarning`: `TestClient` with `httpx` deprecation notice (pre-existing).
- `StarletteDeprecationWarning`: `HTTP_422_UNPROCESSABLE_ENTITY` in `backend/app/api/v1/metrics.py` and Starlette exception handler (pre-existing; tracked in `GAP-21`).

---

## 4. What Was NOT Tested (Honest Scope)

- Live Supabase Supavisor transaction pooling (`port 6543`) and role-level `ALTER ROLE ... SET statement_timeout`.
- Live Linux/POSIX container `SIGTERM` signal delivery & graceful drain.
- Live WhatsApp/messaging provider (`GAP-04`), live tenant TMS credential vault / polling (`GAP-05`), live TMS webhook signing (`GAP-01`/`GAP-12`), live Gemini paid-tier accuracy/cost (`GAP-13`), and real TLS/reverse-proxy HSTS (`GAP-08`).
