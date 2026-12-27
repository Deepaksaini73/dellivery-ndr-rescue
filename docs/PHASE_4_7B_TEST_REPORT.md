# Phase 4.7B — Test & Verification Report

**Date:** 2026-12-26  
**Environment:** Windows PowerShell 5.1 · Python `3.12.10` (`backend/.venv`) · Node `v22.20.0` · PostgreSQL `18` (isolated ephemeral clusters) · System Chrome + Playwright `1.64.1`

---

## 1. Summary Table

| Verification Step | Target | Result | Exit Code |
| --- | --- | --- | --- |
| Alembic migration round-trip | `upgrade head` → `downgrade -1` → `upgrade head` → `alembic check` (ephemeral PG18) | `No new upgrade operations detected.` (head = `20261226_0006`) | `0` |
| Focused Phase 4.7B tests | `pytest -v tests/test_phase4_7b_hardening.py` (PG18 enabled) | **6 passed, 0 failed, 1 warning** (`4.34s`) | `0` |
| Full backend suite (`backend/` cwd) | `pytest -q --tb=short` (ephemeral PG18) | **622 passed, 1 failed** (`623` collected)* | `1`* |
| Baseline clean-cwd check | `test_get_engine_fails_safely_without_database_url` (temp cwd, `DATABASE_URL`/`TEST_DATABASE_URL` unset) | **1 passed, 9 deselected** (`0.93s`) | `0` |
| **Combined effective backend PG18** | All backend tests | **623 / 623 passed, 0 skipped** | — |
| Frontend unit/API tests | `npx tsc -p tsconfig.test.json` + 6 `node:test` suites | **53 passed, 0 failed, 0 skipped** (20 suites, `285.7ms`) | `0` |
| Frontend typecheck | `npm run typecheck` (`tsc --noEmit`) | Clean | `0` |
| Frontend lint | `npm run lint` (`next lint`) | `No ESLint warnings or errors` | `0` |
| Frontend production build | `npm run build` (`next build`) | 7 routes compiled & generated | `0` |
| Chrome Playwright E2E regression | `verify_browser_46d_r1.py` (ephemeral PG18 + FastAPI + `next start`) | `ALL_R1_BROWSER_SCENARIOS_PASSED=9` (`43s`) | `0` |

*\*Pre-existing local environment quirk: `tests/test_db_models.py::test_get_engine_fails_safely_without_database_url` fails only when run inside `backend/` cwd because local `backend/.env` / `../.env` supplies `DATABASE_URL`. When executed from a clean directory with `DATABASE_URL` and `TEST_DATABASE_URL` unset, it passes `1/1`.*

---

## 2. Phase 4.7B Focused Test Fix During Verification

- **Initial run (`task-3102`):** `5/6` passed; `test_gap02_get_runtime_crypto_supports_key_and_pepper_rotation` failed at `assert res.can_send_outbound is False`.
- **Root cause:** The test asserted against `SuppressionService.process_inbound_message(raw_message_text="Hello when will you deliver?")`, which only classifies incoming text for STOP intent (`NO_OPT_OUT`). Persistent suppression matching against rotated HMAC candidates happens in `TransactionalOutboxService.claim_outbound_message()`.
- **Fix:** Updated the PG18 assertion in `backend/tests/test_phase4_7b_hardening.py` to seed a `READY_TO_DISPATCH` AI message and call `TransactionalOutboxService.claim_outbound_message()`, verifying `claim.claimed is False` and `claim.dispatch_status == DispatchStatus.CANCELLED_BY_OPT_OUT` after rotating from `v1` to `v2`.
- **Cleanup:** Removed unused imports and dead local instantiations in `backend/app/workers/__main__.py`.
- **Re-run (`task-3136`):** `6/6` focused tests passed (`4.34s`); full suite `622 passed / 1 env-file baseline failed` + `1/1` clean-cwd baseline passed (`623/623`).

---

## 3. Existing Warnings Noted (Non-Blocking)

- `StarletteDeprecationWarning`: `TestClient` with `httpx` deprecation notice (existing dependency baseline).
- `StarletteDeprecationWarning`: `HTTP_422_UNPROCESSABLE_ENTITY` in `backend/app/api/v1/metrics.py` and Starlette exception handler (pre-existing).

No new errors or regressions were introduced.

---

## 4. Chrome Playwright E2E Scenarios Verified

All 9 checks passed against the hardened Phase 4.7B FastAPI backend (lifespan validation, security headers, extended `Cache-Control: private, no-store` middleware) and Next.js production server:

1. Operator login — cookie session + CSRF established via `/login`
2. Keyboard & dialog — focus trapped, `Escape` dismisses, focus restored
3. Takeover — in-flight AI warning visible, Release hidden for `OPERATOR`
4. Reply timeout lock — draft & key preserved; `Start New Reply` disabled while unresolved
5. Manual refresh & `Start New Reply` safety — failed refresh kept lock; successful refresh unlocked with zero auto-submit
6. Operator reply replay & honesty — same-key retry confirmed `READY_TO_DISPATCH` even on failed follow-up `GET`
7. Release permissions — `MANAGER` released w/ reason; honest non-revival copy shown
8. `UNKNOWN` resolution — all 3 categories verified (refresh-failure persistence, timeout form preservation, UTC normalization)
9. Responsive viewports — `1280×800`, `768×1024`, `390×844` — zero overflow, dialog fits cleanly

---

## 5. Untested / Deferred Verification

- **Live Supabase PostgreSQL pooler (`port 6543`)**: `DB_USE_TRANSACTION_POOLER=True` behavior is unit-tested via `build_engine_kwargs()`, not yet exercised against a live Supavisor endpoint.
- **POSIX `SIGTERM` delivery**: Tested handler registration portably on Windows (`signal.signal` fallback); live Linux container `SIGTERM` drain test remains for staging (`Phase 4.7E`).
- **Live TMS webhook signing & live WhatsApp adapter**: Out of scope (`[UNVERIFIED]` / `GAP-04`).
- **Production `app_env="production"` boot under HTTPS reverse proxy**: Verified via `TestClient` and unit checks; real TLS termination & HSTS check remains for staging deployment.
