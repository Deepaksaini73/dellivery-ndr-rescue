# Phase 4.7C — Test & Verification Report

**Date:** 2026-12-26  
**Database Engine:** `PostgreSQL 18.4 on x86_64-windows, compiled by msvc-19.44.35227, 64-bit` (isolated ephemeral cluster)  
**Runtimes:** Python `3.12.10` (`backend/.venv`) · Node `v22.20.0` · System Chrome + Playwright `1.64.1`

---

## 1. Exact Commands & Final Results

| Step | Working Directory | Command / Target | Collected | Passed | Failed | Skipped | Exit Code |
| --- | --- | --- | :---: | :---: | :---: | :---: | :---: |
| 1. DB version | `backend/` | `psql -tAc "SELECT version();"` | — | PG 18.4 | — | — | `0` |
| 2. Alembic round-trip | `backend/` | `python -m alembic upgrade head` → `downgrade -1` → `upgrade head` | — | head `20261226_0007` | — | — | `0` |
| 3. Alembic check | `backend/` | `python -m alembic check` | — | `No new upgrade operations detected.` | — | — | `0` |
| 4. Focused Phase 4.7C | `backend/` | `pytest -v tests/test_phase4_7c_runtime_controls.py` | `7` | **`7`** | `0` | `0` | `0` |
| 5. **Full backend suite (single run)** | `backend/` | `pytest -q --tb=short` | **`653`** | **`653`** | **`0`** | **`0`** | **`0`** |
| 6. Frontend unit/API tests | `frontend/` | `npx tsc -p tsconfig.test.json` + 6 `node:test` suites | `53` (20 suites) | **`53`** | `0` | `0` | `0` |
| 7. Frontend typecheck | `frontend/` | `npm run typecheck` (`tsc --noEmit`) | — | Clean | — | — | `0` |
| 8. Frontend lint | `frontend/` | `npm run lint` (`next lint`) | — | `0 warnings / 0 errors` | — | — | `0` |
| 9. Frontend build | `frontend/` | `npm run build` (`next build`) | 7 routes | Compiled | — | — | `0` |
| 10. Chrome Playwright E2E | scratch script | `python verify_browser_46d_r1.py` (ephemeral PG18 + FastAPI + `next start`) | `9` | **`9`** | `0` | `0` | `0` |

---

## 2. Phase 4.7C New Tests (`7/7` Passed)

Module: `backend/tests/test_phase4_7c_runtime_controls.py`

- `test_gap10_login_rate_limiting_ip_email_no_raw_pii_and_retry_after` — `PASS` (email `429 Retry-After`, IP `429 Retry-After`, normalized case/whitespace, zero account enumeration, SHA-256-only keys in DB)
- `test_gap10_concurrent_rate_limit_and_window_reset` — `PASS` (8-thread concurrent PG18 burst → exact `5` allowed / `5` rejected; window expiry resets to `hit_count=1`)
- `test_gap10_bounded_cleanup_preserves_audit_and_timeline` — `PASS` (deletes expired session & rate-limit bucket, nulls expired `eval_tms_key_enc` while preserving conversation, preserves active session, `audit_logs`, & `shipment_timeline`)
- `test_gap10_eval_rate_limit_returns_429_without_breaking_contract` — `PASS` (zero operator auth; `429 + Retry-After` only after ceiling)
- `test_gap08_gap14_heartbeat_readiness_and_observability_auth_privacy` — `PASS` (honest `None` vs `True` heartbeat, `worker_required=False/True`, `401` unauth, `Cache-Control: private, no-store`, exact counts, zero PII)
- `test_worker_maintenance_failures_never_crash_loop` — `PASS` (cleanup & heartbeat exceptions logged safely, loop exits cleanly)
- `test_gap17_kill_switch_blocks_autonomous_paths_preserves_stop_and_human` — `PASS` (missing tenant fails closed; blocks AI outbox, non-`OPT_OUT` `ActionExecutor`, queued `INITIATE_CONTACT`/`REMINDER`/`NO_REPLY_CHECK`, and orchestrator LLM/mutation; preserves `HUMAN_REPLY` and `STOP` precedence)

---

## 3. Issues Caught & Fixed During Verification

1. Duplicate `RateLimitBucket`/`WorkerHeartbeat` insertion in `models/ops.py` removed before test run.
2. `test_gap08_and_gap09_*` updated for the two new honest `ReadinessResponse` fields (`worker_heartbeat_age_seconds`, `worker_required`).
3. `test_phase4_7c_runtime_controls.py` test-fixture fixes: `owner_version=1`, clearing `rate_limit_buckets` cleanly in `try/finally`, stubs for eval rate-limit test, `create_revision` awaited with valid `TMSReattemptRequest` payload, and `claim_due_jobs` call signature / UTC `run_at`.

---

## 4. Not Tested / Externally Blocked

- Live Supabase PostgreSQL provisioning & migration `0001`–`0007` (`GAP-07`).
- Live Supavisor transaction-pooler (`port 6543`) role-level `statement_timeout` (`GAP-11`).
- Live Linux container `SIGTERM` graceful drain (`GAP-03`).
- Real external alerting/paging integration (`GAP-14` follow-up).
- Live customer-facing `/chat` web page in `frontend/src/app/` (backend `/api/eval/*` tested; standalone UI page not built in Phase 4.7C).
- Live TMS write-back against Dellivery sandbox during this run (offline mocks used; live sandbox verified in Phase 1.5).
- Live WhatsApp provider (`GAP-04`) and tenant TMS credential vault resolver (`GAP-05`).
