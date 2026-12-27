# Phase 5.2B-R2 — `PREPAID_PENDING` Customer-Flow Correction

**Date:** 2026-12-26  
**Status:** `COMPLETE — AWAITING INDEPENDENT REVIEW` *(NOT self-approved)*  
**Live TMS `POST` Requests Executed:** **`0`** *(no new tenant, no additional shipment mutations, no real customer messages, no DB schema migrations)*

---

## 1. Root Cause Found

Following Phase 5.2B-R1 (`semantic_verifier.py` recognizing `payment_mode == "PREPAID_PENDING"` as **payment link issued / payment pending**, not payment completed), independent review identified that the downstream customer conversation flow still treated `ActionType.PREPAID` execution success as a resolved prepaid conversion:

1. **`backend/app/services/conversation/orchestrator.py`:** `_build_post_execution_reply()` returned `ConversationStateCode.RESOLVED` and legacy `prepaid_verified` / `prepaid_verified_no_link` templates for `ActionType.PREPAID` upon `ExecutionOutcome.SUCCEEDED`.
2. **`backend/app/workers/handlers.py`:** `_finalize_succeeded_action_reply()` unconditionally set `conv.resolved_at = conv.resolved_at or now` regardless of whether `next_state` was terminal (`RESOLVED` / `RTO_CONFIRMED`), and only replaced the exact `payment_link` string (not arbitrary `https?://\S+` URLs) in `body_redacted`.
3. **`backend/app/services/conversation/templates.py`:** Lacked explicit link-issued / payment-pending templates stating that payment is still pending.
4. **`backend/app/services/conversation/safety_guard.py`:** `OutboundVerificationContext` lacked a distinct `payment_completed_verified` flag to block unverified claims that payment is completed / order is fully prepaid / delivery is recovered.
5. **`backend/app/services/actions/semantic_verifier.py`:** `_extract_valid_https_url()` did not validate `parsed.port`, allowing malformed ports such as `:99999` or `:abc` to pass parsing.

---

## 2. Changes Applied (Before vs After)

| File | Before | After |
| --- | --- | --- |
| `backend/app/services/actions/semantic_verifier.py` | `_extract_valid_https_url()` checked scheme/netloc/hostname/credentials/whitespace but skipped `parsed.port`. | Explicitly reads `parsed.port` inside `try/except ValueError` and rejects `port <= 0` (invalid ports return `None` → `UNVERIFIED`). No hostname allowlist invented. |
| `backend/app/services/conversation/templates.py` | Only `prepaid_verified` / `prepaid_verified_no_link` ("converted to prepaid") existed. | Added `prepaid_link_pending` and `prepaid_pending_no_link` in all 4 languages (`en`, `hi`, `hinglish`, `ta`) explicitly stating that a payment link/request was recorded and **payment is still pending**. Legacy keys preserved untouched for existing tests. |
| `backend/app/services/conversation/safety_guard.py` | `prepaid_verified` covered all prepaid claims; no separate flag for completed payment. | Added `payment_completed_verified: bool = False` on `OutboundVerificationContext`. Added `_UNVERIFIED_SUCCESS_CLAIMS` patterns matching `prepaid_link_pending` (`"prepaid"` claim) and multilingual `"payment_completed"` / `"order is fully prepaid"` / `"delivery recovered"` / `"shipment delivered"` claims (blocked with `unverified_payment_completed_claim` unless `payment_completed_verified=True`). |
| `backend/app/services/conversation/orchestrator.py` | `_build_post_execution_reply()` emitted `prepaid_verified` / `prepaid_verified_no_link` and transitioned to `ConversationStateCode.RESOLVED` (setting `conv_row.resolved_at`). | Validates `payment_link` via `_extract_valid_https_url()`. Emits `prepaid_link_pending` (with valid HTTPS link) or `prepaid_pending_no_link` (if missing/invalid, including legacy `"prepaid"` without link). Returns **`ConversationStateCode.WAITING_FOR_CUSTOMER`** (`resolved_at` remains `None`) with `prepaid_verified=True, payment_completed_verified=False`. Other action types unchanged. |
| `backend/app/workers/handlers.py` | `_finalize_succeeded_action_reply()` set `conv.resolved_at = conv.resolved_at or now` unconditionally and only replaced exact `payment_link` in `body_redacted`. | Sets `conv.resolved_at = conv.resolved_at or now` **only** when `next_state in (ConversationStateCode.RESOLVED, ConversationStateCode.RTO_CONFIRMED)`. Redacts all `https?://\S+` URLs (plus `payment_link`) to `"[PAYMENT_LINK]"` in `body_redacted`. |
| `backend/tests/test_phase5_2b_r2_prepaid_flow_postgres.py` | No R2 regression coverage. | New unit + real PostgreSQL 18.4 test suite covering malformed HTTPS URLs/ports/creds/whitespace/HTTP, all 4 multilingual templates, unverified URL blocking, unverified payment-completed claims, full orchestrator eval path (`WAITING_FOR_CUSTOMER`, `resolved_at=None`, `ActionRequest.status=SUCCEEDED`, `body_redacted` sanitized), full worker finalizer path (including `HUMAN` takeover blocking AI message), and legacy `"prepaid"` without link staying `WAITING_FOR_CUSTOMER`. |
| `backend/tests/test_phase3_final_review_fixes.py` | `full_verified_ctx` template sweep list did not include the two new template keys. | Added `"prepaid_link_pending"` and `"prepaid_pending_no_link"` to `full_verified_ctx` in `test_all_templates_pass_outbound_safety_in_all_supported_languages`. |

---

## 3. State & Safety Guarantees

- **`ActionRequest.status == SUCCEEDED` vs Conversation State:** The TMS write (`POST /v1/shipments/{awb}/payment-mode`) still records `ActionRequest.status = SUCCEEDED` with semantic verification reason `prepaid_pending_link_issued` (or `prepaid_mode_confirmed`), while `ConversationState.state` remains **`WAITING_FOR_CUSTOMER`** and `Conversation.resolved_at` stays **`None`**.
- **Duplicate write prevention preserved:** `RecoveryPolicyPlanner` Priority 7b continues blocking duplicate `PREPAID` writes/payment links whenever `ActionRequest.status == SUCCEEDED`, even though the conversation stays in `WAITING_FOR_CUSTOMER`.
- **No false completion claims:** Automated replies across `en`, `hi`, `hinglish`, and `ta` state that payment is pending; `safety_guard.py` blocks payment-completed / recovered / delivered claims unless `payment_completed_verified=True`.
- **URL privacy:** Raw payment links are validated strictly as HTTPS without credentials/whitespace/invalid ports, excluded from `repr`, and redacted to `"[PAYMENT_LINK]"` in `messages.body_redacted` in both `orchestrator.py` and `workers/handlers.py`.
- **No DB migrations:** Zero schema changes required.

---

## 4. Verification Results (Disposable Local PostgreSQL 18.4)

| Suite | Exact Command | Result | Exit Code |
| --- | --- | --- | :---: |
| Alembic `0001 → 0007` | `.\.venv\Scripts\alembic.exe upgrade head` | Clean | `0` |
| Focused R2 + action + conversation + security regression | `.\.venv\Scripts\pytest.exe tests/test_phase5_2b_r2_prepaid_flow_postgres.py tests/test_semantic_verifier.py tests/test_action_executor.py tests/test_conversation_unit.py tests/test_conversation_postgres.py tests/test_suppression_and_outbox.py tests/test_phase3_final_review_fixes.py tests/test_security.py tests/test_crypto_and_hashing.py -q --tb=short -o addopts=""` | **`215 passed, 1 warning`** in `7.46s` | `0` |
| Full backend suite (0 skipped) | `.\.venv\Scripts\pytest.exe -q --tb=short -o addopts=""` *(with `TEST_DATABASE_URL`)* | **`716 passed, 0 failed, 0 skipped, 10 warnings`** in `32.00s` | `0` |

*(Disposable local PostgreSQL 18.4 instance was stopped and deleted after test execution. Zero live TMS `POST` requests, zero new sandbox tenants, zero Gemini/WhatsApp calls, zero migrations.)*

---

## 5. Remaining Limitations & Historical Integrity

- **Payment completion webhook/polling not implemented:** There is currently no verified TMS event or API contract confirming when a customer actually finishes paying a `PREPAID_PENDING` link. Therefore `payment_completed_verified` defaults to `False` and conversations wait in `WAITING_FOR_CUSTOMER` until an operator intervenes or future payment-confirmation integration is verified.
- **No invented hostname allowlist:** `_extract_valid_https_url()` validates HTTPS scheme, hostname, port, credentials, and whitespace/control characters without hardcoding an unverified payment-provider domain list.
- **Historical reports preserved untouched:** `docs/PHASE_5_2B_LIVE_WRITE_REPORT.md`, `docs/PHASE_5_2B_LOST_RESPONSE_REPORT.md`, `docs/PHASE_5_2B_COMPLETED.md`, and `docs/PHASE_5_2B_R1_COMPLETED.md` were not modified.
- **Review ZIP:** `exports/Dellivery_NDR_Rescue_Phase5_2B_R2_Review.zip`

**Stopped awaiting independent review. Do not treat Phase 5.2B-R2 as approved yet.**
