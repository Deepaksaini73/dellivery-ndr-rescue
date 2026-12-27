# Phase 4.6D-R1 — Verification & Test Report

**Environment:** Windows, PowerShell 5.1, Python 3.12.10, Node v22.20.0, PostgreSQL 18 (ephemeral isolated clusters), System Chrome via Playwright 1.64.1.  
**Live TMS / Customer Messaging:** None executed.  
**`.env` Files Read/Modified:** None.

---

## 1. Alembic & Database Verification (PostgreSQL 18, Port `55473`)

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
| Focused 4.6D-R1 + 4.6D (`test_phase4_6d_r1_atomic_dispatch_postgres.py`, `test_phase4_6d_hardening_postgres.py`) | `7` | **`7`** | `0` | `0` | `9.73s`, 2 Starlette deprecation warnings |
| Full backend suite from `backend/` cwd (`pytest -q --tb=short`) | `615` | **`614`** | `1` | `0` | Only failure: `test_db_models.py::test_get_engine_fails_safely_without_database_url` (local `.env`/`../.env` leakage in `backend/` cwd) |
| Clean-cwd run of `test_get_engine_fails_safely_without_database_url` (`DATABASE_URL`/`TEST_DATABASE_URL` unset) | `1` | **`1`** | `0` | `0` | `CLEAN_CWD_EXIT=0` |

**Effective backend PG18 status:** **`615 / 615` verified, `0` functional failures, `0` skipped.**

### Task 1 & Task 3 Backend Coverage Verified
- **A:** Successful reply commits exactly `1 Message`, `1 AuditLog`, `1 ShipmentTimeline`, `1 BackgroundJob` (`dispatch_outbox:{msg_id}`, `PENDING`, `attempts=0`, `max_attempts=5`).
- **B:** Injected `PostgresJobQueue.enqueue_in_session` failure returns safe `500 internal_server_error` (`Cache-Control: private, no-store`) and rolls back **all 4 records** `(0, 0, 0, 0)`. Same-key retry after restoring succeeds atomically `(1, 1, 1, 1)`.
- **C:** 4-thread concurrent duplicate POST race creates strictly `(1, 1, 1, 1)` with 3 replays.
- **D:** Same key + different payload → `409 idempotency_key_payload_mismatch`.
- **E & F:** Replay after lost response, after `release`, and after `STOP` returns original logical message with `Idempotency-Replayed: true` and zero new rows/jobs.
- **G & H:** Worker claims the atomically created job and dispatches `body_raw` once; `AMBIGUOUS_TIMEOUT` moves message to `UNKNOWN_DISPATCH` with zero auto-retry.
- **Orphan diagnostic:** `find_orphaned_ready_operator_messages()` returns `[]` for healthy sends and accurately detects a simulated legacy orphan row without auto-enqueuing.
- **Redaction matrix (cases 1–12):** Contiguous 16-digit ID, grouped 12/16-digit IDs, unlabelled/reversed OTP codes, Indian & international phones (spaces/hyphens/parens), labelled & unlabelled secrets/API keys/high-entropy tokens, JWTs, private-key markers, control chars, multi-entity message, and harmless ordinary message preservation.

---

## 3. Frontend Verification (`frontend/`)

| Check | Exit | Result |
| --- | :---: | --- |
| `npx tsc -p tsconfig.test.json` | `0` | Clean |
| `node --require ./tests/register-alias.cjs --test` (6 files / 20 suites) | `0` | **`52 passed, 0 failed, 0 cancelled, 0 skipped`** (`502.9508 ms`) |
| `npm run typecheck` | `0` | Clean |
| `npm run lint` | `0` | `No ESLint warnings or errors` *(harmless Next.js 16 deprecation notice)* |
| `npm run build` | `0` | 7 routes compiled cleanly (`/`, `/_not-found`, `/conversations`, `/conversations/[id]`, `/login`, `/shipments`, `/shipments/[awb]`) |

Includes new [reply-ambiguity-safety.test.cjs](file:///d:/projects/FDE/dellivery-ndr-rescue/frontend/tests/reply-ambiguity-safety.test.cjs) verifying scenarios A–G and 5-stage dispatch status wording.

---

## 4. Real Chromium Browser Verification (Playwright 1.64.1, System Chrome)

Isolated ephemeral stack: PG18 (`127.0.0.1:55474`), FastAPI (`127.0.0.1:8020`), `next start` (`localhost:3020`). Ports `3000`/`8000` untouched.

| Scenario | Result | Observed Evidence |
| --- | :---: | --- |
| **1. Operator login** | **PASS** | Cookie session + CSRF established via `/login` |
| **2. Takeover** | **PASS** | In-flight AI warning visible; `Release to AI` hidden for `OPERATOR` |
| **3. Operator reply & honesty** | **PASS** | Same-key retry confirmed `READY_TO_DISPATCH` (*not started / not confirmed*) even after injected failed follow-up `GET` |
| **4. Reply timeout lock** | **PASS** | Draft & `Idempotency-Key` locked; `Start New Reply` **disabled** while unresolved |
| **5 & 6. Manual refresh & Start New Reply safety** | **PASS** | Failed manual refresh kept draft, key, and disabled `Start New Reply`; successful refresh unlocked `Start New Reply` with **zero auto-submit** |
| **7. Release permissions** | **PASS** | `MANAGER` released with reason; honest non-revival / non-guaranteed AI copy shown |
| **8. `UNKNOWN` resolution** | **PASS** | `OPERATOR` read-only; `MANAGER` verified all 3 categories (refresh-failure banner persistence, timeout form preservation, `+05:30 → 2026-12-28T14:30:00.000Z`) |
| **9. Keyboard & dialog** | **PASS** | Focus trapped in `ConfirmDialog`, `Escape` dismisses, focus restored to trigger |
| **10. Responsive viewports** | **PASS** | `1280×800`, `768×1024`, `390×844` — zero horizontal overflow, dialog fits cleanly |

**Total browser scenarios:** `9` grouped assertions covering all `10` requested checklist items (`9/9 PASS`, `0` skipped).

---

## 5. Skipped Tests & Remaining Warnings

- **Skipped tests:** **`0`** (across both PostgreSQL 18 backend and frontend `node:test` suites).
- **Known env-dependent test note:** `test_db_models.py::test_get_engine_fails_safely_without_database_url` fails only when executed inside `backend/` where local `.env`/`../.env` sets `DATABASE_URL`; verified `1/1 PASS` in clean temporary cwd.
- **Non-failing warnings:** Starlette deprecation warnings for `HTTP_422_UNPROCESSABLE_ENTITY` (vs `HTTP_422_UNPROCESSABLE_CONTENT`) and `httpx` with `starlette.testclient`.
