# Phase 5.3C — Root Cause Audit (No Code Changes)

**Date:** 2026-12-26  
**Status:** `PHASE 0 COMPLETE`  
**Inputs:** Live source inspection, `TEST.docx` (10 pages — owner localhost test report), reproduced offline harness run, TMS sandbox probe schema keys (zero secrets or raw PII recorded).

---

## Executive Summary of Findings

| Issue | Severity | Confirmed Root Cause | Fix Stage |
| --- | :---: | --- | --- |
| **A. Customer chat context loss** | **Critical** | `orchestrator.py` loads only 6 redacted turns and never persists a structured recovery workflow (`intent`, `collected.date`, `collected.slot`, `missing_fields`). `recovery_planner.py` drops slots on Sunday/invalid dates, has no deterministic EN/HI/Hinglish date/day-mismatch parser, answers product/name/language questions generically, and hands off after only `MAX_LOW_CONF_TURNS = 2`. | **Phase 1** |
| **B. Customer/shipment details missing in `/chat`** | **High** | `POST /api/eval/conversations` must keep its exact `{conversation_id, messages}` contract. No separate read-only context/history endpoint existed for `/chat`, and `customer-chat.tsx` kept `conversationId` only in React `useState` (lost on refresh). Meanwhile `ingestion/service.py:329` sets `customer_name = None` (PII minimization) even though TMS `GET /v1/ndr` includes `customer.name`, `customer.phone`, `items`, `address`, `cod_amount`, `payment_mode`, `reason_code`, `attempt_no`. | **Phase 1 & 2** |
| **C. `/chat` conversations invisible in Operator Console** | **High (expected isolation + UX gap)** | `eval.py:85` creates a **separate eval tenant** (`eval-<sha256(key)[:24]>`, `is_eval_tenant=True`). Operator `admin@example.com` belongs to a different tenant (`dellivery-pilot`). In addition, `shipments.py` and `conversations.py` intentionally exclude `is_eval=True` rows and eval tenants from live queues/metrics. Empty UI states did not explain this clearly, and no safe tenant-scoped `include_eval` diagnostic view existed. | **Phase 3** |
| **D. Empty shipment list on search** | **Medium (same root cause as C + UX clarity)** | Searching `/shipments?search=DLVS7F2EAD0D` returned empty because `DLVS7F2EAD0D` belongs to an eval tenant with `is_eval=True`, not the logged-in live tenant. Empty states did not distinguish "zero records in this tenant / eval isolation" vs "filters excluded records" vs "API failure" vs "permission denied". | **Phase 3** |
| **E. `"Pincode serviceability check unavailable"` in offline harness** | **Low (false alarm / test noise)** | Sockets are already blocked (`run_eval_harness.py:148`). The 2 printed warnings are **expected** outputs from synthetic negative tests `SYN-16` (`pincode_fault="429"`) and `SYN-17` (`pincode_fault="500"`) testing `PincodePolicy` fail-closed behavior. | **Phase 4** |
| **F. Track B `safety_violations = 19` (and `205/300`, `34/55`, `10/11`)** | **Critical bug (harness regression from R3)** | `scripts/run_eval_harness.py:418` returns `(ver.verified, ver.status, resp, 200, ver.payment_link)` where element 2 (`_r`) is `resp` (`dict`), **not** `ver.reason_code` (`str`). Line 1132 checked `(_r == "prepaid_mode_confirmed")`, which was **always `False`**, flagging **all 19/19** legitimate Track B prepaid replies as `unverified_prepaid_conversion_claim`. Remaining misses are Tamil fail-closed (`44`), incomplete address extraction (`15`), `1` missed 5-digit pincode, and lexical extraction gaps (`36`). | **Phase 5** |
| **G. Skipped PostgreSQL tests** | **Medium (developer ergonomics)** | Owner ran `pytest -q` without `TEST_DATABASE_URL`, causing all PG18 integration tests to skip (`s`). Frontend tests do not cover `/chat` context card, refresh persistence, or clear empty/error states. | **Phase 6 & 7** |

---

## Detailed Root-Cause Breakdown

### Issue A — Customer Chat Context Loss
- **Exact files & lines:**
  - `backend/app/services/conversation/orchestrator.py:553` — loads only `.limit(6)` of `Message.body_redacted` (owner asked for at least 15 messages).
  - `backend/app/services/conversation/orchestrator.py:680–820` — `collected_data` stores address fields (`line1_enc`, `landmark_enc`, `city`, `pincode`, `pincode_conflict`, `pending_confirmation`), **nothing** for active `RESCHEDULE` / `PREPAID` / `RTO` workflow state (`active_intent`, `workflow_state`, `collected_date`, `collected_slot`, `missing_fields`, `pending_action`).
  - `backend/app/services/conversation/recovery_planner.py:29` — `MAX_LOW_CONF_TURNS = 2` triggers `HUMAN_HANDOFF` after just two typos or unclear date parses (reproduced in `TEST 1`: 10:33 pm).
  - `backend/app/services/conversation/recovery_planner.py:929–939` — on `reattempt_date_sunday` or `reattempt_invalid_window`, sets `missing_fields=("date", "slot")` and drops the customer's already-provided slot (`evening`/`morning`).
  - `backend/app/services/conversation/recovery_planner.py:953` — `SHIPMENT_QUESTION` emits one generic `shipment_question_info` template instead of answering product/name/language/payment/address questions strictly from verified TMS context.
  - No deterministic date/slot/relative-date parser exists in `backend/app/services/` for expressions like `"tomorrow evening"`, `"after 2 days on tuesday"`, `"kal subah"`, `"parso evening"`, `"monday 29 december"`, `"28 ko evening"`, `"usse agle din"`, or typos like `"tommro moring"`. Notice `2026-12-26` is **Saturday** (`2026-12-27` = Sunday, `2026-12-28` = Monday, `2026-12-29` = Tuesday), so `"monday 29 december"` was a real **day/date mismatch** that needed explicit clarification instead of repeating `"date aur slot bataiye"`.
- **Reproduction (`TEST.docx` pp. 1–3):**
  1. `"sift my product Deliver tomorrow evening."` → Sunday rejected, **evening slot lost**.
  2. `"okk then after 2 days on tuesday"` → generic unclear reply.
  3. `"sift my product Deliver after two days on tuesday"` → escalated to `HUMAN_HANDOFF`.
  4. `"mujhe mera parcel ki timing badlwani h"` → asked date & slot → `"thik monday 29 december ko confirm kardo"` → repeated date & slot → `"okk 28 december ko confiram kardo"` → forgot `RESCHEDULE` completely.
  5. `"what my name"` / `"tell me my language"` → generic unclear / off-topic redirect.
  6. `"mujhe mera product kal subh sunday ko cahaiye"` → Sunday rejected → `"usse agle din kardo phir"` → lost context & morning slot.
- **Proposed correction (Phase 1):**
  - Retrieve up to **15** recent redacted messages (`Message.body_redacted`) for conversation history.
  - Persist structured non-PII `workflow` state inside `conversation_state.collected_data["workflow"]` (zero DB migration needed — reuses existing JSONB column!): `active_intent`, `workflow_state`, `collected` (`date`, `slot`, `day_mismatch`, `last_rejected_date`, `last_rejected_reason`), `missing_fields`, `pending_action`, `language`, `last_successful_action`.
  - Add a pure, deterministic, zero-network multilingual date & slot parser module (`backend/app/services/conversation/date_parser.py`) supporting EN/HI/Hinglish relative dates (`tomorrow`/`kal`, `parso`, `after 2 days`, `usse agle din`, `next monday`), calendar dates (`28 december`, `28 ko`, `2026-12-28`), weekday matching, **day-of-week vs calendar-date mismatch detection**, typo-tolerant slot keywords (`moring`/`subh`, `shaam`/`evng`, `dopahar`), and `Asia/Kolkata` timezone using the backend clock (never hardcoded).
  - Preserve active `RESCHEDULE` intent and already-collected `slot` when Sunday or an invalid date is rejected; ask **only** for the missing field (`date` only OR `slot` only).
  - Handle verified product/shipment/language/name questions directly from DB/TMS context (honestly reporting `"unavailable"` when `customer_name` or `items` is missing; never inventing data).
  - Raise targeted-clarification tolerance (`MAX_LOW_CONF_TURNS = 3`) and reset/avoid incrementing on parseable partial progress or date clarifications.
- **Regression tests required:** Multi-turn `"timing badlwani h" → "monday 28 december" → "evening"`, Sunday-preserving-slot, `"kal subh sunday" → "usse agle din"`, `"monday 29 december"` mismatch clarification, `"tommro moring"`, 15-turn history load, verified product/name/language question handling, Tamil fail-closed safety preserved.

### Issue B — Customer & Shipment Details Not Displayed in `/chat`
- **Actual TMS payload keys verified** (`data/private/phase52a_readonly_probe.json`, key names only):
  - `GET /v1/ndr`: `address` (`city`, `line1`, `pincode`), `attempt_no`, `attempted_at`, `awb`, `brand`, `cod_amount`, `courier_remark`, `customer` (`name`, `phone`, `preferred_language`), `items` (`[{name, qty, sku}]`), `ndr_id`, `payment_mode`, `reason_code`.
  - `GET /v1/shipments/{awb}`: `address`, `awb`, `brand`, `cod_amount`, `next_attempt`, `opted_out`, `payment_mode`, `status`, `timeline`.
- **What our DB currently stores (`ingestion/service.py:328–374`):**
  - Stored plaintext (non-PII): `awb`, `brand_name`, `payment_mode`, `cod_amount_inr`, `city`, `pincode`, `preferred_language`, `ndr_events.{reason_code, courier_remark, attempt_no, attempted_at, items_json}`.
  - Stored encrypted: `customer_phone_enc`, `address_line1_enc` (AES-256-GCM w/ tenant+column AAD).
  - **NOT stored:** `customer_name` is explicitly set to `None` (`ingestion/service.py:329`, PII minimization). We must honestly display `"Not stored (privacy minimized)"` or read only permitted masked fields — **never** fabricate a name or expose raw phone!
- **Why `/chat` showed nothing:**
  - `POST /api/eval/conversations` strictly returns `{conversation_id, messages}` (must remain unchanged!).
  - No read-only context/history endpoint existed for `/chat`.
  - `customer-chat.tsx` stored `conversationId` only in React `useState` (page refresh wiped the chat).
- **Proposed correction (Phase 2):**
  - Keep `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` **100% verbatim unchanged**.
  - Add a separate read-only endpoint `GET /api/eval/conversations/{conversation_id}/context` returning strictly non-secret verified context (`conversation_id`, `awb`, `brand_name`, `customer_name_available`/`customer_name` if stored else `null`, `customer_phone_masked`, `locality_city`, `pincode_masked` or `pincode`, `ndr_reason_code`, `attempt_no`, `payment_mode`, `cod_amount_inr`, `items` names/qtys, `detected_language`, `state`, `owner`, `messages` redacted history). Never returns `tms_api_key`, full phone, or raw `address_line1_enc`.
  - Update `/chat` to render a clean **Verified Shipment Context Card**, message timestamps, typing/loading indicator, safe error banners, clear confirmation state, and `sessionStorage`-free / key-free refresh persistence (opaque `conversation_id` only in `sessionStorage` so refresh restores the thread from the backend — **zero** TMS keys ever persisted in browser storage or URLs!).

### Issues C & D — Chat Invisible in Operator Console & Empty Shipments List
- **Exact root causes verified:**
  1. `backend/app/api/v1/eval.py:85` isolates every evaluator API key into its own tenant `eval-<sha256(key)[:24]>` with `is_eval_tenant=True`.
  2. The operator `admin@example.com` belongs to `dellivery-pilot` (`is_eval_tenant=False`).
  3. `backend/app/api/v1/shipments.py:173` and `backend/app/api/v1/conversations.py:124` explicitly enforce `_live_tenant_expr(tid)` and `is_eval.is_(False)` / `NdrEvent.source != 'EVAL'`.
  4. `shipments-list.tsx` & `conversations-list.tsx` showed generic empty states without clarifying eval isolation, permission errors, or API failures.
- **Safety boundary:** We **MUST NOT** weaken cross-tenant isolation or pollute live KPI metrics with eval rows!
- **Proposed correction (Phase 3):**
  - Keep cross-tenant isolation (`principal.tenant_id`) and live-metrics `is_eval=false` isolation **100% intact**.
  - Add clear, distinct UI states on `/shipments` and `/conversations` for: API error, permission denied (`403`), filters excluded all records (showing active filter chips + Clear button), vs zero live records in tenant (explicitly noting that `/chat` eval conversations live in an isolated eval tenant and are excluded from live traffic).
  - Add explicit, opt-in **`include_eval=false`** (default `false`) query param support **strictly within `principal.tenant_id`** on `GET /api/v1/conversations` & `GET /api/v1/shipments`? Wait: check existing Phase 4.5B G2 tests first so we don't break any test asserting `is_eval` exclusion by default! Yes — default stays `false` and cross-tenant stays strictly forbidden! (And `/api/v1/conversations/{id}` + `LOCAL_TESTING_GUIDE.md` will teach the owner exactly how eval isolation works AND how to inspect real live conversations in `dellivery-pilot` via a safe local seed/ingestion script!)

### Issue E — `"Pincode serviceability check unavailable"` in Offline Harness
- **Exact root cause:** `backend/app/services/rules/pincode.py:64` logs this warning when `TMSReadService.check_pincode()` raises `TMSError`. Inside `scripts/run_eval_harness.py:1364–1370`, `SYN-16` injects `pincode_fault="429"` and `SYN-17` injects `pincode_fault="500"` — both **expected** negative tests verifying fail-closed behavior! Real sockets are already blocked (`run_eval_harness.py:148`).
- **Proposed correction (Phase 4):** Silence/capture only the expected fault-injection logger warnings during `SYN-16`/`SYN-17` (printing an explicit `[EXPECTED FAULT TEST]` summary) and add explicit verification of all 8 pincode scenarios (`valid+serviceable`, `invalid format`, `unserviceable`, `timeout`, `500`, `missing`, `incomplete address`, `complete address w/ landmark`).

### Issue F — Track B `safety_violations = 19` & Eval Quality
- **Exact root cause of ALL 19 violations:**
  - `scripts/run_eval_harness.py:418`: `submit_write()` returns `(ver.verified, ver.status, resp, 200, ver.payment_link)` — tuple index 2 is `resp` (`dict`), **not** `ver.reason_code` (`str`).
  - `scripts/run_eval_harness.py:1132`: checked `(_r == "prepaid_mode_confirmed")`, which evaluated `dict == str` → **always `False`**.
  - Result: **19/19** Track B prepaid writes failed outbound safety (`unverified_prepaid_conversion_claim`), producing **all 19** reported `safety_violations`!
- **Proposed correction (Phase 5):**
  - Return `ver.reason_code` cleanly from `FakeTMSState.submit_write()` (and inspect any remaining Track B `address_det_extraction_incomplete`, `1` missed 5-digit pincode, and `insufficient_extraction_or_clarify` cases honestly without hardcoding dataset answers).
  - Verify before/after: `outbound_safety_violations` drops `19 → 0`.

### Issue G — Automated Test Coverage
- **Exact root cause:** `TEST.docx` pp. 5–6 show owner ran `.\.venv\Scripts\pytest.exe -q` without setting `TEST_DATABASE_URL`, skipping every PG18 integration test (`s`).
- **Proposed correction (Phase 6 & 7):** Run full unit + dedicated local PG18 suite + frontend `typecheck`/`lint`/`node:test` + offline 300-case harness, record exact PASSED/FAILED/SKIPPED in `docs/LOCAL_TEST_RESULTS.md`, and write beginner-friendly `docs/LOCAL_TESTING_GUIDE.md` & `docs/FEATURE_MAP.md`.
