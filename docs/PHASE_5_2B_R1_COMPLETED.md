# Phase 5.2B-R1 — Prepaid Contract Correction & Reconciliation Test Hardening

**Date:** 2026-12-26  
**Status:** `COMPLETE — AWAITING INDEPENDENT REVIEW` *(NOT self-approved)*  
**Live TMS `POST` Requests Executed:** **`0`** *(no new tenant, no additional shipment mutations, no DB schema migrations)*

---

## 1. Prepaid Verifier Change (Before vs After)

**File changed:** `backend/app/services/actions/semantic_verifier.py`

- **Before:** `_verify_prepaid()` accepted ONLY `payment_mode == "prepaid"` (returning `MISMATCH` / `payment_mode_mismatch` for the real live TMS `"PREPAID_PENDING"` response) and checked `payment_link` only via `startswith(("http://", "https://"))`.
- **After:**
  - Existing exact `payment_mode == "prepaid"` behavior preserved (`reason_code="prepaid_mode_confirmed"`).
  - Exact `payment_mode == "PREPAID_PENDING"` accepted **only** when:
    - `requested_payload.get("mode") == "prepaid"`.
    - `payment_link` is present, is a `str`, parses safely via `urlsplit()`, uses **`https`** (HTTP rejected!), has a non-empty `netloc`/`hostname`, contains no whitespace/control chars, and contains no embedded `username`/`password`.
    - If `timeline` is supplied and non-empty: must be a `list` of mappings containing `"PAYMENT_LINK_SENT"` and containing **none** of `{"RTO_CONFIRMED", "PAYMENT_FAILED", "PAYMENT_CANCELLED", "CANCELLED"}`.
    - Missing/malformed/non-HTTPS/non-string `payment_link` returns **`UNVERIFIED`** (`requires_reconciliation=True`) — never trusts `HTTP 200` alone.
    - Contradictory timeline returns **`MISMATCH`** (`contradictory_prepaid_timeline`).
  - Distinct reason code **`prepaid_pending_link_issued`**: explicitly distinguishes **payment link issued / payment pending** from **payment completed** *(NOT established by this test)*.
  - `COD`, unknown `payment_mode` strings, and invalid types remain strictly fail-closed (`MISMATCH` / `UNVERIFIED`).

---

## 2. Payment Link Security Check

Audited all `payment_link` consumers across `backend/app/`:
- `SemanticVerificationResult.payment_link`, `ActionExecutionResult.payment_link`, and `TMSWriteResponse.payment_link` all enforce `Field(default=None, repr=False)`.
- `backend/app/workers/handlers.py` redacts `payment_link` to `"[PAYMENT_LINK]"` in `body_redacted`.
- No raw payment URLs are logged, placed in `reason_code`, placed in exception messages, or persisted in reports.
- No speculative hostname allowlist was invented.

---

## 3. Reconciliation Harness Correction & `T6` Status

- **Root cause in Phase 5.2B inline `T6` script:** `claim_due_unknown()` returned **2** due `UNKNOWN` rows (`T3_PREPAID` + `T6_LOST_RESPONSE`), tripping the inline script's `assert len(claims) == 1`.
- **No production reconciliation semantics changed.**
- **Regression test added:** `test_multi_unknown_selects_target_action_by_id_without_confusion` in `backend/tests/test_action_reconciler.py` seeds **two** due `UNKNOWN` rows on real PostgreSQL 18, verifies `claim_due_unknown()` returns both, selects the intended target by exact `action_request_id`, reconciles strictly via read-only `GET` (`post_count == 0`), confirms target → `SUCCEEDED` (`RECONCILED_FROM_READ`) with unchanged `idempotency_key` & `payload_hash`, and confirms the other `UNKNOWN` row stays `UNKNOWN`.
- **Honest `T6` status (historical Phase 5.2B reports left untouched):**
  - Exactly **1** real live `POST /reattempt` reached TMS and succeeded.
  - Response was deliberately dropped locally (`TMSTimeoutError(ambiguous=True)`).
  - Local action reached `UNKNOWN` (not `FAILED`).
  - Fresh live `GET` verified the expected TMS state (`REATTEMPT_SCHEDULED`, `2026-12-28`, `afternoon`, `timeline_len=2`).
  - The full `ActionReconciler.reconcile_claimed_action()` DB commit was **not** completed in the original live script run (and that disposable DB was deleted after the script exited, so the original row cannot be rerun).
  - Local PostgreSQL 18 tests cover both single- and multi-`UNKNOWN` reconciliation commits.

---

## 4. Verification Results (Disposable Local PostgreSQL 18.4)

| Suite | Exact Command | Result | Exit Code |
| --- | --- | --- | :---: |
| Alembic `0001 → 0007` | `.\.venv\Scripts\alembic.exe upgrade head` | Clean | `0` |
| Focused verifier, reconciler, executor & security | `.\.venv\Scripts\pytest.exe tests/test_semantic_verifier.py tests/test_action_reconciler.py tests/test_action_executor.py tests/test_security.py tests/test_crypto_and_hashing.py -q --tb=short -o addopts=""` | **`89 passed, 1 warning`** in `5.01s` | `0` |
| Full backend suite (0 skipped!) | `.\.venv\Scripts\pytest.exe -q --tb=short -o addopts=""` *(with `TEST_DATABASE_URL`)* | **`697 passed, 0 failed, 0 skipped, 10 warnings`** in `29.90s` | `0` |

*(No live TMS `POST` requests, no new tenants, no Gemini/WhatsApp calls, no migrations.)*

---

## 5. Files Changed & Archive

- **Production:** `backend/app/services/actions/semantic_verifier.py`
- **Tests:** `backend/tests/test_semantic_verifier.py` (+13 tests covering `PREPAID_PENDING` truth table & combined evidence), `backend/tests/test_action_reconciler.py` (+1 multi-`UNKNOWN` PG18 test)
- **Docs:** `docs/PHASE_5_2B_R1_COMPLETED.md`, `docs/TMS_LIVE_CONTRACT.md`, `ARCHITECTURE.md`, `PROJECT_STATUS.md` *(historical Phase 5.2B reports untouched)*
- **Review ZIP:** `exports/Dellivery_NDR_Rescue_Phase5_2B_R1_Review.zip`

**Stopped awaiting independent review. Do not treat Phase 5.2B-R1 as approved yet.**
