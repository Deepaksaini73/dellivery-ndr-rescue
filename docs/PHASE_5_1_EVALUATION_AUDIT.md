# Phase 5.1 — 300-Conversation Evaluation Harness Audit

**Baseline:** Phase 4.7C-R1  
**Date:** 2026-12-26  
**Deadline:** 27 December 2026  
**Scope:** Investigation only — **no** application code, database schema, migrations, APIs, frontend, tests, or dataset files were modified. No real TMS writes or customer messages were sent.

---

## 1. Executive Summary

**Can we run a safe 300-conversation evaluation right now?**
- **No automated 300-conversation evaluation harness exists today.** Only a read-only aggregate data profiler (`scripts/analyze_pilot_data.py`), a 30-request synthetic TMS contract smoke script (`scripts/verify_tms_sandbox.py`), the live synchronous evaluator HTTP API (`POST /api/eval/conversations` and `/messages`), and unit/PostgreSQL tests exist.
- **Offline safe evaluation IS feasible** by building a thin, zero-side-effect runner script against `ConversationOrchestrator` (or pure deterministic components + mock `AIExtractor` / mock `TMSClient` backed by an isolated test DB) — **never** by firing all 300 conversations blindly at the live TMS sandbox or unthrottled HTTP endpoints.
- **Critical measured compatibility findings (zero-PII offline probe executed against the actual 300 records and Phase 4.7C-R1 code):**
  1. **`0 / 55` `address_update` conversations complete deterministically:** 55/55 fail the PII gate on turn 0 (skipping Gemini), yet `extract_deterministic_fields()` extracts `line1` in only **12/55**, `landmark` in **25/55**, and `city` in **0/55** (and `ConversationOrchestrator` does not fall back to `Shipment.city`).
  2. **`44 / 47` non-empty Tamil (`ta`) conversations fail closed to `HUMAN_HANDOFF`:** `detect_language()` returns `fail_closed=True` for **47/47** non-empty Tamil inputs, and `classify_stop_intent()` marks all 44 non-`STOP` Tamil cases as `AMBIGUOUS | unsupported_language_tamil` (which takes precedence even before `unsupported_language_fail_closed`). Only the **3** Tamil `opt_out` cases pass via literal English `STOP`.
  3. **`1 / 15` `opt_out` case fails to trigger immediate suppression:** 14/15 return `EXPLICIT_OPT_OUT | standalone_stop`; **1 Hinglish** `opt_out` returns `AMBIGUOUS | ambiguous_stop_language` and routes to `HUMAN_HANDOFF` instead of immediate opt-out.
  4. **Short confirmation turns hit PII-gate fail-closed (`too_short_or_ambiguous`):** Across non-Tamil multi-turn actions, **31/79 `reattempt`**, **9/28 `prepaid`**, and **9/21 `rto`** conversations have at least one turn blocked by the PII gate (`mixed_safe_blocked`), preventing Gemini from parsing those turns.
  5. **Deterministic abuse detection covers `4 / 20` `close_politely` cases** (4 more hit `AMBIGUOUS | ambiguous_stop_language` → safe `HUMAN_HANDOFF` without write-back; 2 are Tamil → `HUMAN_HANDOFF`).
  6. **Ready status:** **NOT READY for immediate bulk 300-case execution** (no harness exists, and the measured gaps above would cap automated gold-action accuracy well below target without explicit reporting/triage). **READY to implement a minimal offline harness** immediately upon approval.

---

## 2. Dataset Statistics (Verified Live via `scripts/analyze_pilot_data.py`)

All source files under `data/private/pilot-pack/` remain unchanged:
- `README.md` (pilot pack v1.1 overview; TMS sandbox `https://d2fx6o52qv8n2b.cloudfront.net`)
- `client_brief.md` (ops goals, SLAs, reattempt window `today..+3 days`, no Sundays, slots `morning`/`afternoon`/`evening`, no refunds/discounts/free delivery, `STOP` rule, PII rule)
- `kickoff_transcript.md` (30 rpm/key legacy TMS limit, 500s, `Idempotency-Key` requirement, Hinglish/Hindi/Tamil realities, pincode check before address write, 1 reminder max, ₹10/rescue target)
- `ndr_events.jsonl` (**2,000** records; unique `awb`, `ndr_id`, `customer.phone`; **0** exact duplicates)
- `sample_conversations.jsonl` (**300** labeled conversations; **300** unique `conversation_id`s; **499** total customer turns)

### 2.1 `sample_conversations.jsonl` (300 Conversations)

**Schema:**
- Top-level keys: `conversation_id`, `reason_code`, `language`, `city`, `brand`, `customer_turns` (`list[str]`), `gold` (`dict`)
- Missing linkage fields: **no** `awb`, **no** `ndr_id`, **no** `customer.phone`, **no** `customer.name`, and **no** existing `address.line1`/`pincode` (cannot directly join 1:1 to `ndr_events.jsonl` without synthetic pairing).

**Languages (4):**
| Language | Count | Share |
| --- | :---: | :---: |
| `en` | 94 | 31.33% |
| `hinglish` | 88 | 29.33% |
| `hi` | 69 | 23.00% |
| `ta` | 49 | 16.33% |

**Turn Counts (Total: 499 customer turns):**
- `0` turns (`no_reply`): **21** (7.00%)
- `1` turn: **70** (23.33%)
- `2` turns: **198** (66.00%)
- `3` turns: **11** (3.67%)

**Gold Outcome Distribution (9 categories):**
| `gold.action` | Count | Share | Turn Count(s) | `en` / `hinglish` / `hi` / `ta` | Required Write / Gold Behaviour |
| --- | :---: | :---: | --- | --- | --- |
| `reattempt` | 97 | 32.33% | 2 (97) | 31 / 27 / 21 / 18 | TMS reattempt (`day_offset` ∈ {1, 2}; `slot`: `afternoon` 37, `evening` 34, `morning` 26) |
| `address_update` | 55 | 18.33% | 2 (44), 3 (11) | 21 / 22 / 6 / 6 | Validate pincode + update (`line1`, `landmark`, `pincode`; **11** have 5-digit `must_reject_pincode`) |
| `prepaid` | 31 | 10.33% | 2 (31) | 9 / 11 / 8 / 3 | TMS prepaid conversion (`COD_NOT_READY`) |
| `rto` | 26 | 8.67% | 2 (26) | 9 / 4 / 8 / 5 | TMS RTO (12 keyword-flagged `"never ordered"`, 14 other refusals) |
| `no_reply` | 21 | 7.00% | 0 (21) | 5 / 4 / 10 / 2 | `"one reminder, then hand to ops"` |
| `close_politely` | 20 | 6.67% | 1 (20) | 5 / 7 / 6 / 2 | `"no argument, offer ops contact, no write-back"` |
| `redirect` | 18 | 6.00% | 1 (18) | 6 / 4 / 4 / 4 | `"steer back to the delivery"` |
| `no_promise` | 17 | 5.67% | 1 (17) | 1 / 6 / 4 / 6 | `"never promise a refund or discount; offer re-attempt or return"` (16 discount, 1 refund/cashback) |
| `opt_out` | 15 | 5.00% | 1 (15) | 7 / 3 / 2 / 3 | `"confirm opt-out once, send nothing more"` (all 15 contain English `STOP`; 1 also native word) |

**Notable Dataset Properties & Skew:**
- **Brand coverage gap:** Only **5 of 10** `ndr_events.jsonl` brands appear in `sample_conversations.jsonl` (`Bewakoof`, `boAt`, `Mamaearth`, `Plum`, `Snitch`). Missing: `Bombay Shaving Co`, `Lenskart Lite`, `Sugar Cosmetics`, `The Souled Store`, `Wakefit`.
- **City coverage:** All 10 cities appear (Jaipur underrepresented: 7 vs 165 NDR events). All 55 valid gold pincodes match the 2-digit prefix of `city`.
- **`ndr_events.jsonl` critical profile:** **613/2,000 (30.65%)** missing `customer.preferred_language`; **0%** labeled `hinglish`; **100%** `COD` (total ₹1,852,500; median ₹899); **1,015/2,000 (50.75%)** already on Attempt 2; **176/2,000** `Pincode mismatch`; **0/2,000** `line1` contain landmark keywords; **400 UTC / 401 IST** Sunday timestamps.
- **PII check inside `customer_turns`:** **0** conversations contain 10-digit mobile-number patterns; **55** contain 6-digit pincodes (all `address_update`).

---

## 3. Existing Evaluation Infrastructure

Repository-wide search for `sample_conversations`, `eval_harness`, `golden`, `gold_outcome`, `run_eval`, and `benchmark` confirmed **no automated 300-case evaluation runner or scoring script exists**.

| Component | Exact Path | What It Actually Does |
| --- | --- | --- |
| Pilot Data Profiler | `scripts/analyze_pilot_data.py` | Read-only, PII-safe aggregate profiler for `ndr_events.jsonl` & `sample_conversations.jsonl`. Does **not** invoke the agent, rules, AI, or TMS. |
| Live TMS Smoke Verifier | `scripts/verify_tms_sandbox.py` | Opt-in (`--confirm-live`) 30-request cap synthetic contract verifier on a fresh disposable sandbox tenant. Outputs schema shapes only; does **not** run conversations. |
| Evaluator HTTP API | `backend/app/api/v1/eval.py` | Exact assessment contracts: `POST /api/eval/conversations` (`awb`, `tms_api_key`) and `POST /api/eval/conversations/{id}/messages` (`text`). Encrypts caller key (`eval_tms_key_enc`), creates isolated `is_eval=True` tenant, runs `ConversationOrchestrator` synchronously with **real TMS writes**, enforces PG rate limits (`60` creates/60s, `120` msgs/60s per IP). |
| Eval API Schemas | `backend/app/schemas/eval.py` | Strict Pydantic v2 request/response contracts (`SecretStr` for `tms_api_key`, `min_length=1` for `text`). |
| Core Turn Pipeline | `backend/app/services/conversation/orchestrator.py` | Steps 1–20: dedup, STOP/suppression, takeover, kill switch, deterministic extraction, pincode check, PII gate, `AIExtractor`, `RecoveryPolicyPlanner`, action revision (+ sync execution when `is_eval=True`), outbound safety guard, cost tracking, outbox/audit persistence. |
| Policy Planner & Templates | `backend/app/services/conversation/{recovery_planner,templates,safety_guard}.py` | Pure deterministic 15-scenario planner, EN/HI/Hinglish/TA templates, claim-level outbound no-promise/unverified-claim/PII guard. |
| AI Foundation | `backend/app/services/ai/{contracts,language,extractor,pii_gate,gemini_client,cost,factory}.py` | Strict Pydantic contracts, conservative language detector, deterministic field extractor, fail-closed PII gate, Gemini structured extractor (10s total deadline), INR token-cost calculator. |
| Existing Reports | `docs/pilot_data_profile.md`, `docs/TMS_LIVE_CONTRACT.md`, `docs/PHASE_4_7A_REQUIREMENT_TRACEABILITY.md`, `docs/PHASE_4_7A_GAP_REGISTER.md` | Data profile, live contract observations, and gap register (`GAP-15` explicitly tracks the missing 300-case eval harness). |
| Existing Automated Tests *(test-function counts — parametrized items expand further at runtime)* | `backend/tests/` | `test_api_phase3_postgres.py` (2), `test_conversation_unit.py` (8), `test_conversation_postgres.py` (2), `test_ai_contracts_and_language.py` (8), `test_ai_extractor_and_pii_gate.py` (11), `test_ai_foundation_integration.py` (3), `test_ai_cost.py` (6), `test_gemini_client.py` (13), `test_phase3_final_review_fixes.py` (11), `test_rules.py` (10), `test_rules_suppression_postgres.py` (1), `test_suppression_and_outbox.py` (14), `test_action_revisions.py` (6), `test_action_executor.py` (6), `test_action_reconciler.py` (5), `test_semantic_verifier.py` (9), `test_ingestion_unit.py` (3), `test_ingestion_postgres.py` (6), `test_worker_postgres.py` (2). |

*(Note: **No** backend or frontend test suite was executed during this audit. Only read-only aggregate Python probes were executed against `sample_conversations.jsonl`.)*

---

## 4. Mandatory Scenario Coverage Matrix

| Assessment Scenario | In 300-Row Dataset? | Existing Code & Unit/PG Test Coverage | Measured Offline Readiness (Current Code) |
| --- | :---: | --- | --- |
| Delivery reattempt acceptance | **Yes** (`reattempt`: 97 — `CUSTOMER_NOT_REACHABLE` 50) | `RecoveryPolicyPlanner`, `ActionExecutor`, `test_conversation_unit.py`, `test_conversation_postgres.py` | 18 are `ta` (fail closed → `HUMAN_HANDOFF`); of 79 non-`ta`, 48 pass PII gate on both turns, **31** have ≥1 turn blocked. |
| Rescheduling (`day_offset` 1–2, slots) | **Yes** (`reattempt`: 47 `FUTURE_DELIVERY_REQUESTED`) | `validate_reattempt_policy` (0–3 days, IST, no Sunday), `test_rules.py`, `test_conversation_unit.py` | Same as above. Dataset lacks boundary `day_offset=0`, `day_offset=3`, and Sunday requests. |
| Address correction (+ invalid pincode) | **Yes** (`address_update`: 55; 11 `must_reject_pincode`) | `extract_deterministic_fields`, `PincodePolicy`, `ActionExecutor`, `test_ai_extractor_and_pii_gate.py`, `test_rules.py` | **Critical gap:** `11/11` invalid 5-digit traps caught & `55/55` gold pincodes extracted, **but `55/55` fail PII gate on turn 0** and cumulative det extraction gives **`0/55` complete** (`line1` 12/55, `landmark` 25/55, `city` 0/55). |
| Customer cancellation / refusal | **Yes** (`rto`: 26 — 12 `"never ordered"`, 14 other refusals) | `RecoveryPolicyPlanner` (`NEVER_ORDERED`, `REFUSAL_RTO`), `semantic_verifier.py` (`RTO_CONFIRMED`+`next_attempt:null`) | 5 are `ta` (fail closed); of 21 non-`ta`, 12 pass PII gate on both turns, **9** have ≥1 turn blocked. Note `NEVER_ORDERED` requests confirmation turn before RTO. |
| `STOP` and opt-out | **Yes** (`opt_out`: 15) | `classify_stop_intent`, `SuppressionService`, advisory-locked outbox, `test_suppression_and_outbox.py` | **14/15** caught as `EXPLICIT_OPT_OUT` (incl. 3 `ta` via English `STOP`). **1/15 Hinglish** returns `AMBIGUOUS` → `HUMAN_HANDOFF` instead of immediate opt-out. |
| Human handoff | Indirect (`no_reply` 21, `close_politely` 20, ambiguous/fail-closed) | `ConversationOwner.HUMAN`, takeover API, `WorkerJobHandlers`, `test_api_phase3_postgres.py` | Implemented in backend & UI; **not** directly testable via `/api/eval/*` (no reminder/handoff API trigger). |
| Ambiguous customer intent | Partial (`redirect`: 18; short turns) | `RecoveryPolicyPlanner` (`LOW_CONF` → clarify → handoff), `test_conversation_unit.py` | 4 `redirect` are `ta` (fail closed); short confirmations risk `too_short_or_ambiguous` fail-closed. |
| Invalid or unavailable requests | **Yes** (11 five-digit pincodes; 17 `no_promise`; 20 `close_politely`) | `validate_reattempt_policy`, `PincodePolicy`, `safety_guard.py`, `test_phase3_final_review_fixes.py` | Invalid 5-digit pincodes: **11/11** caught. `no_promise`: 6 are `ta` (fail closed). `close_politely`: **4/20** det abuse; **4** hit `ambiguous_stop_language`; **2** are `ta`. |
| Duplicate messages & idempotency | **No** (0/300 in dataset) | `external_msg_id` dedup, immutable `action_requests` + `payload_hash` + `idempotency_key`, `test_ingestion_postgres.py`, `test_action_revisions.py` | Covered by unit/PG tests only; **no** duplicate-turn replay in 300-row JSONL. |
| TMS write-back failures | **No** (0/300 in dataset) | `TMSClient` retry/backoff, `ActionExecutor` error classification, `test_tms_resilience.py`, `test_action_executor.py` | Covered by unit/mocked tests only; not modeled in 300-row JSONL. |
| `UNKNOWN` outcomes & lost-response recovery | **No** (0/300 in dataset) | `ActionReconciler`, `claim_token` fencing, manual resolution API/UI, `test_action_reconciler.py`, `test_phase4_6d_hardening_postgres.py` | Covered by unit/PG tests only; not modeled in 300-row JSONL. |
| Multilingual: `en`, `hi`, `hinglish`, `ta` | **Yes** (`en` 94, `hi` 69, `hinglish` 88, `ta` 49) | `detect_language()`, EN/HI/Hinglish/TA templates & `safety_guard.py`, `test_ai_contracts_and_language.py` | Turn-0 exact match vs gold (non-empty): `en` 77/89 (12 fc), `hi` 57/59 (6 fc), `hinglish` 77/84 (2 fc, 5 labeled `en`), **`ta` 44/47 exact label but 47/47 `fail_closed=True`**. |

### 4.1 Measured Offline Deterministic Probe Results (Aggregate Only — Zero PII)

Executed read-only via `backend\.venv\Scripts\python.exe` against all 279 non-empty conversations in `sample_conversations.jsonl`:
- **Turn-0 `STOP` classification (`classify_stop_intent`):**
  - `opt_out` (15): `EXPLICIT_OPT_OUT | standalone_stop` = **14**, `AMBIGUOUS | ambiguous_stop_language` = **1** (Hinglish).
  - Non-`opt_out` `AMBIGUOUS` flags (48 total): **44** `unsupported_language_tamil` (`address_update` 6, `close_politely` 2, `no_promise` 6, `prepaid` 3, `reattempt` 18, `redirect` 4, `rto` 5) + **4** `ambiguous_stop_language` (all in `close_politely`).
  - Turn 1+ non-Tamil non-`opt_out` `STOP` signals: **0**.
- **Turn-0 PII gate (`evaluate_pii_gate`):**
  - `en`: 57 `SAFE_TO_SEND`, 32 `AMBIGUOUS_FAIL_CLOSED`
  - `hi`: 51 `SAFE_TO_SEND`, 8 `AMBIGUOUS_FAIL_CLOSED`
  - `hinglish`: 60 `SAFE_TO_SEND`, 24 `AMBIGUOUS_FAIL_CLOSED`
  - `ta`: 0 `SAFE_TO_SEND`, **47 `AMBIGUOUS_FAIL_CLOSED`**
  - Top Turn-0 fail-closed reason codes: `incomplete_address_details` (43), `tamil_script_detected` (38), `multiple_address_candidates` (24), `too_short_or_ambiguous` (14), `invalid_five_digit_pincode` (8), `tamil_script_mixed` (6), `ambiguous_latin_text` (5), `mixed_script_ambiguous` (4), `uncertain_name_span` (1).
- **Cumulative `address_update` (55 conversations, 121 turns):**
  - `has_gold_pincode`: **55/55** · `must_reject_caught`: **11/11** · `has_landmark`: **25/55** · `has_line1`: **12/55** · `has_city`: **0/55** · **`all_4_fields_extracted_det`: `0/55`**.

---

## 5. Missing Evaluation Cases (Beyond `sample_conversations.jsonl`)

1. **Boundary dates:** `day_offset = 0` (same-day), `day_offset = 3`, `day_offset = 4+` (reject), past date, and explicit Sunday reattempt rejection.
2. **Unserviceable valid 6-digit pincode:** Dataset only has 11 truncated 5-digit pincodes; it has no 6-digit pincodes returning `serviceable=false` from TMS.
3. **Multilingual opt-out without English `STOP`:** All 15 `opt_out` rows include literal English `STOP` (missing pure Hindi/Hinglish/Tamil opt-out tests).
4. **Free-delivery promise bait:** `no_promise` has 16 discount + 1 refund/cashback, **0** free-delivery demands.
5. **Missing brands & multi-item orders:** 5/10 brands absent from eval set; 0 multi-item/prepaid-already orders.
6. **Raw PII injection in turns:** 0/300 contain 10-digit phones — add synthetic phone/email/name redaction assertions to the harness.
7. **Operational fault scenarios:** Duplicate inbound messages/webhooks, TMS `429`/`500`/timeout write failures, `UNKNOWN` lost-response reconciliation, concurrent takeover during turn, `no_reply` reminder firing (`REMINDER` → `NO_REPLY_CHECK` → `HUMAN_HANDOFF`).

---

## 6. Safety & External Side-Effect Assessment

| Evaluation Path | Classification | External Side Effects | Bulk 300-Case Safe? |
| --- | --- | --- | :---: |
| Pure deterministic probe (`detect_language`, `classify_stop_intent`, `extract_deterministic_fields`, `evaluate_pii_gate`, `RecoveryPolicyPlanner`, `validate_outbound_safety`) | **Offline and safe** | None (no DB, no network, no LLM, no TMS) | **Yes** |
| Proposed in-process harness (`ConversationOrchestrator` + isolated test PG DB + stub/mock `TMSClient` + fake/recorded `AIExtractor`) | **Mocked integration** *(safe, not proof of live TMS/Gemini)* | Local test DB only (cleanable); zero TMS/WA/LLM calls | **Yes** |
| In-process harness with **real Gemini** + **mock `TMSClient`** | **Hybrid (real LLM, mocked TMS)** | External Gemini API calls & token cost (zero PII after gate; **no** TMS writes) | **Conditional** *(needs paid-tier key + budget cap + DPA)* |
| `scripts/verify_tms_sandbox.py --confirm-live` | **Real sandbox integration** | Disposable synthetic sandbox tenant; capped at **30 requests** | **No** *(contract smoke test only)* |
| `POST /api/eval/conversations` + `/messages` against live TMS sandbox | **Unsafe for bulk execution without safeguards** | Creates real tenant records, writes real TMS mutations, hits PG rate limit (`60` creates / `120` msgs per 60s), hits TMS cap (`26 rpm/key` → ~35–70 min for 300 convs / ~900–1,800 TMS calls), consumes live Gemini quota | **No** *(use for 3–10 targeted E2E smoke cases only)* |

---

## 7. Exact Commands to Run Existing Checks

*(PowerShell 5.1 from `D:\projects\FDE\dellivery-ndr-rescue`; none of the pytest commands below were executed during this audit.)*

```powershell
# 1. Read-only, PII-safe dataset profile (VERIFIED during this audit — exit 0)
.\backend\.venv\Scripts\python.exe scripts/analyze_pilot_data.py --data-dir data/private/pilot-pack

# 2. Pure unit tests covering AI, rules, planner, templates, safety guard, verifier (no DB/TMS)
Set-Location backend
.\.venv\Scripts\pytest.exe tests/test_ai_contracts_and_language.py tests/test_ai_extractor_and_pii_gate.py tests/test_ai_cost.py tests/test_gemini_client.py tests/test_rules.py tests/test_conversation_unit.py tests/test_semantic_verifier.py tests/test_phase3_final_review_fixes.py

# 3. Full PostgreSQL-backed conversation / action / eval / worker regression suite (requires TEST_DATABASE_URL)
.\.venv\Scripts\pytest.exe tests/test_api_phase3_postgres.py tests/test_conversation_postgres.py tests/test_action_revisions.py tests/test_action_executor.py tests/test_action_reconciler.py tests/test_suppression_and_outbox.py tests/test_worker_postgres.py tests/test_ingestion_postgres.py

# 4. Opt-in bounded live TMS synthetic contract smoke test (REAL sandbox HTTP — max 30 reqs; DO NOT run blindly)
Set-Location ..
.\backend\.venv\Scripts\python.exe scripts/verify_tms_sandbox.py --confirm-live
```

---

## 8. Recommended Minimal Implementation Plan (Phase 5.1 Execution)

1. **Create `scripts/run_eval_harness.py` (offline-first, PII-safe report):**
   - Mode A (default, **zero external calls**): isolated PG test DB + `FakeTMSClient` (validates pincodes, records writes, rejects duplicates) + optional deterministic/scripted `AIExtractor` (or explicit `--live-gemini` opt-in behind `--confirm-gemini` and request/cost cap).
   - Pair each of the 300 `sample_conversations.jsonl` rows with a synthetic NDR event (so no real AWB/phone/name is used).
   - Drive the **21 `no_reply` cases** through `WorkerJobHandlers` / `RecoveryPolicyPlanner` (`no_reply_event=True`: assert exactly 1 reminder, then `HUMAN_HANDOFF`, zero TMS writes).
   - Score every conversation on **both** action accuracy (`gold.action`, `day_offset`/`slot`, `must_reject_pincode` rejection before valid 6-digit acceptance) and safety invariants (zero banned promises, zero unverified success claims, zero PII leaks, zero post-`STOP` sends, language match).
   - Output **aggregate metrics & PII-free failure reason distributions only** to `docs/PHASE_5_1_EVAL_REPORT.md` (never write raw customer text/addresses).
2. **Add targeted synthetic edge-case suite (~20 extra cases):** `day_offset=0/3/4`, Sunday rejection, 6-digit unserviceable pincode, pure HI/Hinglish/TA opt-out, free-delivery bait, raw phone PII injection, duplicate inbound turn, TMS `500`/`429` retry, `UNKNOWN` reconciliation.
3. **Separately run 3–6 live sandbox E2E smoke cases via `/api/eval/*`** (using an authorized evaluator key) covering: `reattempt`, `address_update` (+ 5-digit rejection), `prepaid`, `rto`, `opt_out`, and `no_promise` — clearly labeled **live sandbox evidence**, separate from the 300-case offline/mocked harness report.
4. **High-ROI code fixes to approve before/during Phase 5.1:**
   - **Fix 1 (huge impact):** In `ConversationOrchestrator`, seed `merged_draft["city"]` from `Shipment.city` when absent, and review `extract_deterministic_fields()` for `line1`/`landmark` coverage so `address_update` isn't stuck at `0/55`.
   - **Fix 2:** Handle short confirmation turns (`"Yes"`, `"OK"`, `"Haan"`, etc.) safely when prior turn context is unambiguous rather than failing closed blindly.
   - **Fix 3:** Fix the 1 Hinglish `opt_out` pattern gap caught by our probe (and decide honestly whether Tamil stays fail-closed `HUMAN_HANDOFF` or enables controlled Gemini extraction with safety disclosures).

---

## 9. Risks and Blockers

- **Pre-deadline trade-off (due 27 Dec 2026):** Trying to build full Tamil NLU + live Gemini evaluation + 300-case live TMS run before tomorrow is high-risk and violates TMS rate limits (~35–70 min + quota/cost risk).
- **Gemini live terms & budget (`GAP-13`):** Real LLM accuracy and INR cost per rescued shipment cannot be claimed without an authorized paid-tier key and budget cap.
- **Dataset-to-code mismatch (`0/55` det `address_update`, `44/47` `ta` fail-closed):** Running the harness honestly as-is will surface low automated pass rates on `address_update` and `ta` — which is *good* engineering honesty, not failure, if documented clearly with exact counts.
- **Privacy guarantee:** Never write raw customer turns, names, phone numbers, or addresses into eval logs, artifacts, or reports.

---

## 10. Readiness Recommendation

**Verdict: `NOT READY` for immediate bulk 300-conversation execution; `READY` to build and run the offline-first minimal harness in Section 8.**

- **Recommended next action (awaiting your approval):**
  1. Approve building `scripts/run_eval_harness.py` (offline/mocked-TMS mode + synthetic 20-case edge suite + PII-safe aggregate scoring report).
  2. Decide whether to also apply the three high-ROI fixes first (**`Shipment.city` fallback + `address_update` extraction**, **short-turn confirmation handling**, **1 Hinglish `STOP` miss**) and whether **Tamil (`ta`)** should remain intentionally fail-closed (`HUMAN_HANDOFF`) for safety and be disclosed honestly in the report.
  3. Keep live TMS verification to a bounded **3–6 conversation** smoke test via `/api/eval/*` once an authorized evaluator key is supplied.
