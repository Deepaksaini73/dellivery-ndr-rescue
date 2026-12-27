# Phase 4.6D-R2 — Verification & Test Report

**Environment:** Windows, PowerShell 5.1, Python 3.12.10, Node v22.20.0, PostgreSQL 18 (ephemeral isolated clusters), System Chrome via Playwright 1.64.1.  
**Live TMS / Customer Messaging:** None executed.

---

## 1. Alembic Verification (PostgreSQL 18, Port `55475`)

| Command | Exit | Result |
| --- | :---: | --- |
| `alembic upgrade head` | `0` | Clean through `20261226_0006` |
| `alembic downgrade -1` | `0` | Clean downgrade to `20261225_0005` |
| `alembic upgrade head` | `0` | Clean re-upgrade to `20261226_0006` |
| `alembic check` | `0` | Zero drift detected |

---

## 2. Backend Tests (PostgreSQL 18)

| Run | Collected | Passed | Failed | Skipped | Notes |
| --- | :---: | :---: | :---: | :---: | --- |
| Focused R2 (`test_phase4_6d_r2_mandatory_idempotency_postgres.py`) | `2` | **`2`** | `0` | `0` | `3.58s`, 1 Starlette deprecation warning |
| Full backend suite from `backend/` cwd (`pytest -q --tb=short`) | `617` | **`616`** | `1` | `0` | Only failure: `test_db_models.py::test_get_engine_fails_safely_without_database_url` (local `.env`/`../.env` leakage in `backend/` cwd) |
| Clean-cwd run of `test_get_engine_fails_safely_without_database_url` (`DATABASE_URL`/`TEST_DATABASE_URL` unset) | `1` | **`1`** | `0` | `0` | `CLEAN_CWD_EXIT=0` |

**Effective backend PG18 total:** **`617 / 617` verified, `0` functional failures, `0` skipped.**

### Mandatory Idempotency Coverage (A–E)
- **A:** Missing `Idempotency-Key` → HTTP `422` (`missing_idempotency_key`), `Cache-Control: private, no-store`, `(0, 0, 0, 0)` DB writes.
- **B:** Empty, whitespace, short, malformed (spaces/slashes), and >128-char keys → HTTP `422` (`invalid_idempotency_key`), `(0, 0, 0, 0)` DB writes.
- **C:** Valid key creates `(1, 1, 1, 1)`; replay returns `Idempotency-Replayed: true`; payload mismatch returns `409 idempotency_key_payload_mismatch`; 4-thread race creates strictly 1 new row of each record.
- **D:** Injected `enqueue_in_session` failure rolls back all 4 records `(0, 0, 0, 0)`; same-key retry succeeds atomically `(1, 1, 1, 1)`.
- **E:** Worker dispatches once (`AMBIGUOUS_TIMEOUT` → `UNKNOWN_DISPATCH`, zero auto-retry); replay after `release` and after `STOP` returns original response with zero new writes.

---

## 3. Frontend Verification (`frontend/`)

| Check | Exit | Result |
| --- | :---: | --- |
| `npx tsc -p tsconfig.test.json` | `0` | Clean |
| `node --require ./tests/register-alias.cjs --test` (6 files / 20 suites) | `0` | **`53 passed, 0 failed, 0 cancelled, 0 skipped`** (`647.3553 ms`) |
| `npm run typecheck` | `0` | Clean |
| `npm run lint` | `0` | `No ESLint warnings or errors` *(harmless Next.js 16 deprecation notice)* |
| `npm run build` | `0` | 7 routes compiled cleanly (`/`, `/_not-found`, `/conversations`, `/conversations/[id]`, `/login`, `/shipments`, `/shipments/[awb]`) |

Includes new frontend assertion proving `sendOperatorReply()` rejects `undefined`, `""`, whitespace-only, `"short"`, and malformed keys **before** `fetch()` is called (`fetchCalls === 0`).

---

## 4. Real Chromium Playwright Regression (System Chrome, Playwright 1.64.1)

Executed against the rebuilt R2 Next.js production build (`localhost:3020`) + isolated FastAPI (`127.0.0.1:8020`) + ephemeral PG18 (`127.0.0.1:55474`):
- **Result:** **`9 / 9` grouped scenarios passed (all `10` checklist items verified), `0` failed, `0` skipped.**
  1. Operator login (`Cookie` + `CSRF`).
  2. Takeover w/ in-flight AI warning & `OPERATOR` RBAC.
  3. Operator reply replay & honest `READY_TO_DISPATCH` copy even on failed follow-up `GET`.
  4. Reply timeout lock (`Start New Reply` disabled, exact draft & key preserved).
  5. Failed vs successful manual refresh recovery (`Start New Reply` unlocked w/ zero auto-submit).
  6. `Start New Reply` safety guard.
  7. `MANAGER` release permissions w/ reason.
  8. All 3 `UNKNOWN` resolution categories (refresh-failure persistence, timeout form preservation, `+05:30 → UTC`).
  9. `ConfirmDialog` focus trap, `Escape`, focus restore.
  10. Responsive viewports `1280×800`, `768×1024`, `390×844` (zero overflow, dialog fits viewport).
