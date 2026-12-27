# Phase 5.2B-R3 — Separate Payment-Link Evidence from Prepaid Conversion Claims

**Date:** 2026-12-26  
**Status:** `COMPLETE — AWAITING INDEPENDENT REVIEW` *(NOT self-approved)*  
**Live TMS `POST` Requests Executed:** **`0`** *(no new tenant, no additional shipment mutations, no real customer messages, no DB schema migrations)*

---

## 1. Blocking Safety Issue Found

Independent review of Phase 5.2B-R2 identified two items:

1. **Evidence conflation in `safety_guard.py` / `orchestrator.py` / `handlers.py`:**
   - `PREPAID_PENDING` set the single flag `prepaid_verified=True`.
   - `_UNVERIFIED_SUCCESS_CLAIMS` grouped both `"Your payment link has been generated"` and legacy `"Your order has been converted to prepaid"` under `claim_kind = "prepaid"`.
   - Therefore, in a pending-payment context, the misleading conversion claim (`"Your order has been converted to prepaid"`) could still pass outbound validation.
   - Additionally, the English completion regex did not match `"Your payment has been completed"` (with `has been`).
2. **Missing real PostgreSQL `OPTED_OUT` worker-finalizer regression:**
   - Phase 5.2B-R2's `test_r2_worker_finalizer_prepaid_pending_leaves_resolved_at_null_and_respects_stop_takeover` only tested `HUMAN` takeover, not `ConversationStateCode.OPTED_OUT`.

---

## 2. Changes Applied (Before vs After)

| File | Before | After |
| --- | --- | --- |
| `backend/app/services/conversation/safety_guard.py` | Single `prepaid_verified: bool` covered both link-issued and mode-conversion claims, and backed the embedded URL check. English completion regex omitted `has been`. | Replaced `prepaid_verified` with three distinct flags on `OutboundVerificationContext`: **`payment_link_issued_verified`**, **`prepaid_mode_converted_verified`**, and **`payment_completed_verified`** (all default `False`). Split `_UNVERIFIED_SUCCESS_CLAIMS` into `"payment_link_issued"` (`unverified_payment_link_claim`), `"prepaid_mode_converted"` (`unverified_prepaid_conversion_claim`), and `"payment_completed"` (`unverified_payment_completed_claim`). Embedded URL check uses `payment_link_issued_verified` + exact `verified_payment_link`. Expanded EN/HI/Hinglish/TA completion patterns (including `"has been completed"`, `"fully prepaid"`, `"recovered"`, `"delivered"`). |
| `backend/app/services/conversation/orchestrator.py` | `_build_post_execution_reply()` did not accept `exec_reason_code` and set `prepaid_verified=True` for all `ActionType.PREPAID` successes. | Added `exec_reason_code: str | None = None` and passes `exec_res.reason_code`. For `PREPAID_PENDING` (`exec_reason_code == "prepaid_pending_link_issued"`): sets **`payment_link_issued_verified=(safe_https_link is not None)`**, **`prepaid_mode_converted_verified=False`**, **`payment_completed_verified=False`**. Only exact legacy `prepaid_mode_confirmed` sets `prepaid_mode_converted_verified=True` (never `payment_completed_verified`). Missing/unknown reason code fails closed (`False`). Keeps `WAITING_FOR_CUSTOMER` and `resolved_at = None`. |
| `backend/app/workers/handlers.py` | `_handle_execute_action()` did not forward `exec_res.reason_code` to `_finalize_succeeded_action_reply()`; dispatch-time recheck passed `prepaid_verified=True`. | Forwards `exec_reason_code=exec_res.reason_code` through `_finalize_succeeded_action_reply()` to `_build_post_execution_reply()`. Dispatch-time recheck now passes `payment_link_issued_verified=True, prepaid_mode_converted_verified=False, payment_completed_verified=False` so stale conversion/completion claims remain blocked at dispatch time. |
| `scripts/run_eval_harness.py` | Mock prepaid branch passed removed `prepaid_verified=True`. | Updated to pass distinct flags derived from verifier result (`payment_link_issued_verified=bool(pay_link)`, `prepaid_mode_converted_verified=(_r == "prepaid_mode_confirmed")`, `payment_completed_verified=False`). |
| `backend/tests/test_phase5_2b_r3_prepaid_evidence_postgres.py` | Not present. | Added focused unit + real PostgreSQL 18.4 regression tests covering: `PREPAID_PENDING` allowing link-issued while blocking conversion, payment-completed (`"has been completed"`), fully-prepaid, recovered, and delivered claims across EN/HI/Hinglish/TA; URL & link-claim gating strictly by `payment_link_issued_verified`; legacy `prepaid_mode_confirmed` conversion allowed without authorizing URLs or completion; missing `exec_reason_code` failing closed; unchanged reattempt/address/RTO/opt-out safety; and separate real PostgreSQL **`OPTED_OUT` worker-finalizer test** asserting zero AI messages, zero `dispatch_outbox` jobs, state remains `OPTED_OUT`, and `resolved_at is None`. |
| `backend/tests/test_conversation_unit.py`, `backend/tests/test_phase3_final_review_fixes.py`, `backend/tests/test_phase5_2b_r2_prepaid_flow_postgres.py` | Used removed `prepaid_verified` kwarg and old `unverified_prepaid_claim` reason string. | Updated to the three distinct flags and `unverified_prepaid_conversion_claim`. |

*(No changes needed in `semantic_verifier.py` — it already emits distinct `prepaid_pending_link_issued` vs `prepaid_mode_confirmed` reason codes. No frontend or API contract changes.)*

---

## 3. Evidence Separation Matrix

| Evidence / Context | `payment_link_issued_verified` | `prepaid_mode_converted_verified` | `payment_completed_verified` | Embedded URL Allowed |
| --- | :---: | :---: | :---: | :---: |
| `PREPAID_PENDING` + valid HTTPS link | `True` | `False` | `False` | Exact verified link only |
| Legacy `prepaid_mode_confirmed` + valid HTTPS link | `True` | `True` | `False` | Exact verified link only |
| Legacy `prepaid_mode_confirmed` (no link) | `False` | `True` | `False` | **No** (`unverified_or_fabricated_url`) |
| Missing / unknown `exec_reason_code` + valid HTTPS link | `True` | `False` | `False` | Exact verified link only |
| Missing / invalid link | `False` | *(per reason code)* | `False` | **No** (`unverified_or_fabricated_url`) |

Payment completion is **not implemented** and **never inferred** from `PREPAID_PENDING`, payment-link issuance, or `payment_mode` changes.

---

## 4. Verification Results (Disposable Local PostgreSQL 18.4)

| Check | Exact Command / Scope | Result | Exit Code |
| --- | --- | --- | :---: |
| Alembic upgrade (`0001 → 0007`) | `.\.venv\Scripts\alembic.exe upgrade head` | Clean | `0` |
| Alembic drift check | `.\.venv\Scripts\alembic.exe check` | `No new upgrade operations detected.` | `0` |
| Focused R3 + safety + prepaid + worker + eval suite | `.\.venv\Scripts\pytest.exe tests/test_phase5_2b_r3_prepaid_evidence_postgres.py tests/test_phase5_2b_r2_prepaid_flow_postgres.py tests/test_phase3_final_review_fixes.py tests/test_semantic_verifier.py tests/test_action_executor.py tests/test_action_reconciler.py tests/test_conversation_unit.py tests/test_conversation_postgres.py tests/test_worker_postgres.py tests/test_suppression_and_outbox.py tests/test_eval_harness.py -q --tb=short -o addopts=""` | **`237 passed in 17.34s`** (0 warnings) | `0` |
| Full backend suite (0 skipped) | `.\.venv\Scripts\pytest.exe -q --tb=short -o addopts=""` *(with `TEST_DATABASE_URL`)* | **`738 passed, 10 warnings in 49.85s`** | `0` |
| Frontend typecheck / lint / build | *Skipped* — zero frontend files or API contracts changed. | N/A | — |

The 10 warnings in the full backend suite are pre-existing Starlette deprecation warnings (`starlette.testclient` `httpx2` notice and `HTTP_422_UNPROCESSABLE_ENTITY` deprecation in `metrics.py` / exception handler).

*(Disposable local PostgreSQL 18.4 instance was stopped and deleted immediately after verification. Zero live TMS `POST` requests, zero new sandbox tenants, zero real customer messages, zero migrations.)*

---

## 5. Historical Integrity & Remaining Limitations

- **Payment completion is NOT implemented:** No verified TMS webhook/polling contract exists to confirm payment settlement. `payment_completed_verified` defaults to `False` everywhere.
- **Historical reports preserved untouched:** `docs/PHASE_5_2B_LIVE_WRITE_REPORT.md`, `docs/PHASE_5_2B_LOST_RESPONSE_REPORT.md`, `docs/PHASE_5_2B_COMPLETED.md`, `docs/PHASE_5_2B_R1_COMPLETED.md`, and `docs/PHASE_5_2B_R2_COMPLETED.md` were not modified.
- **Review ZIP:** `exports/Dellivery_NDR_Rescue_Phase5_2B_R3_Review.zip`

**Stopped awaiting independent review. Do not treat Phase 5.2B-R3 as approved yet.**
