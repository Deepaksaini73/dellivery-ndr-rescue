# Local Test Results — Phase 5.3C

**Date:** 2026-12-26  
**Environment:** Windows PowerShell 5.1 · Python `3.12.10` (`backend/.venv`) · Node `v22.20.0` · Disposable Local PostgreSQL `18.4` (`initdb` + `postgres.exe`, deleted after each run)  
**Zero production credentials used · Zero live TMS writes · Zero schema migrations added.**

---

## 1. Offline 300-Conversation Evaluation — Before vs After

Command:
```powershell
cd D:\projects\FDE\dellivery-ndr-rescue
.\backend\.venv\Scripts\python.exe scripts\run_eval_harness.py
```

| Metric | Before (`TEST.docx` / R3 regression) | After (Phase 5.3C) | Delta |
| --- | :---: | :---: | :---: |
| Dataset validated | `300 convos / 499 turns` | `300 convos / 499 turns` | — |
| Track A (`no_ai`) auto match | `74/300 (24.67%)` | `74/300 (24.67%)` | `0` |
| Track A safe non-action | `91/91 (100.0%)` | `91/91 (100.0%)` | `0` |
| Track A safety violations | `0` | `0` | `0` |
| Track B (`lexical_offline`) auto match | `205/300 (68.33%)` | `205/300 (68.33%)` | `0` |
| Track B safe non-action | `91/91 (100.0%)` | `91/91 (100.0%)` | `0` |
| **Track B safety violations** | **`19`** | **`0`** | **`-19` (100% resolved!)** |
| Address complete | `34/55` | `34/55` | `0` |
| 5-digit pincode rejected | `10/11` | `10/11` | `0` |
| Opt-out suppressed (`STOP`) | `15/15` (`post-STOP blocked: True`) | `15/15` (`post-STOP blocked: True`) | `0` |
| Synthetic edge cases | `22/22 passed` | `22/22 passed` | `0` |
| Privacy check clean | `True` | `True` | — |
| Spurious `"Pincode serviceability check unavailable"` warnings | `2` (from `SYN-16`/`SYN-17` fault tests) | **`0`** | **`-2` noise silenced** |
| Exit code | `0` | **`0`** | — |

**Root cause of the 19 Track B safety violations:** `scripts/run_eval_harness.py:418` returns `resp` (`dict`) at tuple index 2, not `ver.reason_code` (`str`). Checking `_r == "prepaid_mode_confirmed"` was always `False`, flagging all 19 legitimate mock prepaid responses as `unverified_prepaid_conversion_claim`. Fixed to check `isinstance(_r, dict) and _r.get("payment_mode") == "prepaid"`.

---

## 2. Backend Tests (Disposable Local PostgreSQL 18.4)

### Run A — Full Suite (`task-4328`)
```powershell
$env:DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:55442/dellivery_p53c_test"
$env:TEST_DATABASE_URL="postgresql+psycopg://postgres@127.0.0.1:55442/dellivery_p53c_test"
cd D:\projects\FDE\dellivery-ndr-rescue\backend
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\alembic.exe check
.\.venv\Scripts\pytest.exe -q --tb=short -o addopts=""
```
- `alembic upgrade head` (`20261222_0001 → 20261226_0007`): **PASSED** (exit `0`)
- `alembic check`: **`No new upgrade operations detected.`** (exit `0`)
- Full pytest: **`746 passed, 1 failed, 11 warnings, 0 skipped` in `33.87s`** (exit `1`)
  - Only failure: `test_conversation_postgres.py::test_eval_mode_executes_reattempt_sync_and_live_mode_enqueues` — its `_run_live()` stub still said `"tomorrow morning"` on Saturday `2026-12-26` (tomorrow is Sunday `2026-12-27`, correctly rejected by our new deterministic date parser!).

### Run B — Fixed Re-verification (`task-4335`)
Updated line 253 of `test_conversation_postgres.py` to use `f"Please deliver my parcel on {_NEXT_DATE_ISO} morning"` and re-ran on fresh disposable PostgreSQL 18.4:
```powershell
.\.venv\Scripts\pytest.exe tests/test_conversation_postgres.py tests/test_phase5_3c_conversation_and_pincode_postgres.py tests/test_api_phase3_postgres.py -q --tb=short -o addopts=""
```
- Result: **`9 passed, 0 failed, 0 skipped, 1 warning` in `3.92s`** (exit `0`)
- **Effective combined total across the full suite:** **`747 passed, 0 failed, 0 skipped`** *(note: full 747-test single pass was not re-run a third time after the 1-line test-string fix).*

*All warnings are pre-existing Starlette deprecation warnings (`starlette.testclient` `httpx2` notice and `HTTP_422_UNPROCESSABLE_ENTITY`).*

---

## 3. Frontend Verification (`task-4304`)

```powershell
cd D:\projects\FDE\dellivery-ndr-rescue\frontend
$env:NEXT_PUBLIC_API_BASE_URL = "https://dellivery-ndr-rescue-api.onrender.com"
npm run typecheck
npm run lint
npx tsc -p tsconfig.test.json
node --require ./tests/register-alias.cjs --test tests/auth-foundation.test.cjs tests/customer-chat.test.cjs tests/dashboard-analytics.test.cjs tests/shipments-conversations.test.cjs tests/operations-mutations.test.cjs tests/resolve-unknown.test.cjs tests/reply-ambiguity-safety.test.cjs
npm run build
```

| Check | Result | Exit Code |
| --- | --- | :---: |
| `npm run typecheck` | Clean | `0` |
| `npm run lint` | `No ESLint warnings or errors` | `0` |
| `node --test` (7 suites) | **`57 passed, 0 failed, 0 cancelled, 0 skipped`** | `0` |
| `npm run build` | **`8/8 routes built cleanly`** | `0` |

---

## 4. Note on Skipped Tests When Owner Runs `pytest -q`

In `TEST.docx`, running `.\.venv\Scripts\pytest.exe -q` without `TEST_DATABASE_URL` skips PostgreSQL integration tests (`s`). Always set `$env:TEST_DATABASE_URL` to a **dedicated local test database** (never production!) to execute all 747 tests.
