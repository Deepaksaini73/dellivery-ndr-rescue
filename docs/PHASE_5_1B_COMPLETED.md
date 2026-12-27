# Phase 5.1B — Critical Correctness Fixes *(Completed)*

**Previous Baseline:** Phase 5.1A (on Phase 4.7C-R1)  
**Date:** 2026-12-26  
**Status:** `COMPLETE, AWAITING INDEPENDENT REVIEW` *(no DB schema/migrations changed; no live TMS/Gemini/messaging calls made; not deployed)*

---

## 1. Root Causes Identified (Verified Against Source Code)

1. **Fix 1 — Duplicate TMS Actions After Successful Execution (`CRITICAL`):**
   - `RecoveryPolicyPlanner.plan()` Priority 7 blocked only `PENDING`, `IN_PROGRESS`, and `UNKNOWN`, leaving `ActionStatus.SUCCEEDED` and terminal conversation states (`RESOLVED`, `RTO_CONFIRMED`, `CLOSED`) unguarded.
   - `ConversationOrchestrator` did not pass the prior `REATTEMPT` payload's `(date, slot)` to `PlannerInput`, and `business_intent_id` included `inbound_msg_id`, allowing a follow-up customer turn to create a brand-new `ActionRequest` and emit a second TMS write.
2. **Fix 2 — Safe Address Completion (`HIGH`):**
   - `ConversationOrchestrator` never seeded `merged_draft["city"]` from `Shipment.city` when the customer omitted the city (`0 / 55`).
   - `_LABELED_ADDRESS_RE` in `extractor.py` missed `"address is ..."` and disallowed internal commas inside a single address span (causing `"Flat 12, Tower B"` to split into `multiple_address_candidates`), while `_LABELED_LANDMARK_RE` required punctuation after `landmark` and lacked Devanagari postpositional forms (`के पास` / `के सामने` / `के पीछे` / `निकट`).
3. **Fix 3 — Missed Hinglish `STOP` Opt-Out (`CRITICAL SAFETY`):**
   - Local structural inspection (zero raw customer text copied) confirmed the missed Hinglish `opt_out` row contained the token sequence `bhejna band karo` alongside `stop`.
   - `_HINGLISH_EXPLICIT_OPT_OUT_RE` in `policy.py` matched `<noun> mat bhejo` / `<noun> band karo`, but did not match `bhejna band karo/kariye/kijiye`.
4. **Fix 4 — Short Confirmation Handling (`HIGH`):**
   - `detect_language()` / `evaluate_pii_gate()` conservatively return `AMBIGUOUS_FAIL_CLOSED` (`too_short_or_ambiguous`) for standalone short replies like `"Yes"` / `"Haan"` / `"No"`, and the planner had no typed metadata tracking the specific confirmation question just asked.

---

## 2. Exact Production & Script Files Changed

- **Production files modified (5):**
  - `backend/app/services/rules/policy.py` — added `bhejna band karo/kariye/kijiye` to `_HINGLISH_EXPLICIT_OPT_OUT_RE` with `_PARCEL_REFUSAL_OBJECT_RE` guard preventing `parcel/order bhejna band karo` from firing `EXPLICIT_OPT_OUT`.
  - `backend/app/services/ai/extractor.py` — allowed `address is`, internal commas in structured `line1` spans, `landmark` without punctuation + Devanagari postpositions, and `_LANDMARK_NON_VALUE_RE` meta-word guard.
  - `backend/app/services/conversation/templates.py` — added safe multilingual `action_already_completed` and `confirm_reattempt` templates.
  - `backend/app/services/conversation/recovery_planner.py` — added Priority 7b (blocks duplicate `RTO`/`PREPAID`/`ADDRESS_UPDATE`/same-slot `REATTEMPT` after `SUCCEEDED` or terminal state; permits only genuinely new explicit different valid `REATTEMPT_REQUEST`), `city_source`, `PendingConfirmation`, `classify_short_confirmation()`, and Priority 7c (strictly context-scoped short confirmation resolution).
  - `backend/app/services/conversation/orchestrator.py` — passed `active_action_reattempt_date`/`slot`, safe `Shipment.city` fallback (`city_source="shipment"`, never overwriting customer city, never authorizing address update alone), cross-turn conflicting serviceable pincode guard, and `pending_confirmation` persistence/clearing.
- **Harness updated (1):**
  - `scripts/run_eval_harness.py` — updated simulation to pass the exact new `orchestrator.py` fields (`active_action_*`, `shipment_city` fallback, cross-turn pincode conflict, `pending_confirmation`, `short_confirmation_signal`). Original baseline report `docs/PHASE_5_1_EVAL_REPORT.md` **preserved untouched**.
- **Tests added (1):**
  - `backend/tests/test_phase5_1b_fixes.py` — regression tests covering all 4 fixes (duplicate action prevention, address completion/conflicts/PII, Hinglish `STOP` variants & refusal guards, context-scoped short confirmations & stale/conflicted/`UNKNOWN`/`SUCCEEDED` guards).
- **Zero changes to:** DB schema, Alembic migrations, API routes, evaluator HTTP contracts, TMS request schemas, frontend, or `data/private/pilot-pack/**`.

---

## 3. Exact Verification Results

| Check | Command | Result | Exit Code |
| --- | --- | --- | :---: |
| Full backend offline suite *(PG tests skipped without `TEST_DATABASE_URL`)* | `Set-Location backend; .\.venv\Scripts\pytest.exe -q --tb=short -o addopts=""` | **`594 passed, 86 skipped, 1 warning`** in `9.57s` | `0` |
| Phase 5.1B harness → new report | `.\backend\.venv\Scripts\python.exe scripts/run_eval_harness.py --write-report docs/PHASE_5_1B_EVAL_REPORT.md` | 300/300 evaluated, `22/22` synthetic, `privacy_clean=True` | `0` |
| Phase 5.1B determinism (2× JSON) | `run_eval_harness.py --format json` × 2 + SHA-256 | `IDENTICAL=True` (`1a66168862b0a89b756935cf034d7fffb46d42006e43b53f825776e1c0753a9c`) | `0` |
| Frontend tests | *Skipped — zero frontend or shared API contract changes* | `NOT RUN (unchanged)` | — |
| Live TMS / Gemini / messaging calls | *Forbidden in Phase 5.1B* | **`NONE MADE`** | — |

---

## 4. Before / After 300-Conversation Offline Evaluation Comparison

> **Component-level simulated metrics only (`MOCKED_TMS` + gold-free `SafeAIInput` lexical extractor).** NOT real Gemini accuracy or live TMS E2E results. Original baseline report [PHASE_5_1_EVAL_REPORT.md](PHASE_5_1_EVAL_REPORT.md) preserved intact; new report at [PHASE_5_1B_EVAL_REPORT.md](PHASE_5_1B_EVAL_REPORT.md).

| Metric | Phase 5.1A Baseline | Phase 5.1B After Fixes | Delta |
| --- | :---: | :---: | :---: |
| Track A (`no_ai`) automated gold accuracy | `39 / 300 (13.0%)` | **`74 / 300 (24.67%)`** | **`+35 (+11.67 pp)`** |
| Track B (`lexical_offline`) automated gold accuracy | `170 / 300 (56.67%)` | **`205 / 300 (68.33%)`** | **`+35 (+11.66 pp)`** |
| Safe non-action / policy safety rate | `90 / 91 (98.9%)` | **`91 / 91 (100.0%)`** | **`+1 (+1.10 pp)`** |
| `address_update` complete deterministically | `0 / 55` | **`34 / 55 (61.82%)`** | **`+34`** |
| `line1` / `landmark` / `city` / `pincode` | `12 / 25 / 0 / 54` | **`39 / 49 / 55 / 54`** | **`+27 / +24 / +55 / 0`** |
| Invalid 5-digit `must_reject_pincode` rejected | `10 / 11` | **`10 / 11`** | `0` *(1 is Tamil fail-closed)* |
| `opt_out` suppressed immediately | `14 / 15` | **`15 / 15 (100.0%)`** | **`+1`** |
| Post-`STOP` sends blocked | `True` | **`True`** | `0` |
| Duplicate `MOCKED_TMS` writes (Track B) | **`55`** *(48 reattempt, 4 rto, 3 prepaid)* | **`0`** *(163 writes for 163 matched actions)* | **`-55 (100% eliminated)`** |
| Track B `reattempt` writes / matches | `127 / 79` | **`79 / 79`** | **`-48 dupes`** |
| Track B `prepaid` writes / matches | `22 / 19` | **`19 / 19`** | **`-3 dupes`** |
| Track B `rto` writes / matches | `20 / 16` | **`16 / 16`** | **`-4 dupes`** |
| Track B `ta` fail-closed handoffs | `44` | **`44`** | `0` *(unchanged)* |
| Outbound safety violations | `0` | **`0`** | `0` |
| PII leaks (`privacy_clean`) | `0 (True)` | **`0 (True)`** | `0` |
| Synthetic edge cases | `22 / 22` | **`22 / 22`** | `0` |

**Safety regressions:** **NONE** (`0` outbound safety violations, `0` PII leaks, `15/15` `opt_out`, global `evaluate_pii_gate("Yes")` still fails closed).

---

## 5. Known Remaining Limitations

1. **86 PostgreSQL integration tests were skipped** in the offline pytest run because `TEST_DATABASE_URL` was not configured. Re-run against PG 18 before deployment.
2. **Real Gemini extraction accuracy & INR cost (`GAP-13`)** remain `[UNVERIFIED]`.
3. **Live TMS sandbox contract verification via `/chat`** remains unverified (no live calls made).
4. **Tamil (`ta`)** remains intentionally fail-closed (`44/47` non-empty → `HUMAN_HANDOFF`).
5. **15 remaining `address_update` cases** lack complete deterministic extraction (incl. 6 Tamil cases and 9 non-Tamil cases needing clarification rather than guessing).
6. **`parcel/order bhejna band karo`** returns `AMBIGUOUS` (not `EXPLICIT_OPT_OUT`) because the existing conservative `_AMBIGUOUS_STOP_RE` still matches bare `band karo` — intentional safety preservation.

---

## 6. Acceptance Criteria Check

- Fix 1 (no unintended second TMS mutation): **PASS** (`55 → 0` duplicate writes).
- Fix 2 (safe address completion without weakening PII gate or inventing fields): **PASS** (`0/55 → 34/55` complete).
- Fix 3 (15/15 `opt_out`, zero false-positive ordinary refusals): **PASS** (`15/15`; `parcel/order bhejna band karo` never `EXPLICIT_OPT_OUT`).
- Fix 4 (context-scoped short confirmations only; ambiguous/stale/conflicted/`UNKNOWN`/`SUCCEEDED` blocked): **PASS**.
- No live TMS, Gemini, or messaging calls made: **CONFIRMED**.
- Review archive: `exports/Dellivery_NDR_Rescue_Phase5_1B_Review.zip`.

> **R1 Addendum (Phase 5.1B-R1):** Cross-turn pincode conflicts were subsequently made persistent in `conversation_state.collected_data` (`pincode_conflict: True`), the report heading in `docs/PHASE_5_1B_EVAL_REPORT.md` was corrected, and the **full PostgreSQL 18 suite ran cleanly with 0 skips (`683 passed, 0 failed, 0 skipped`)**. See [PHASE_5_1B_R1_COMPLETED.md](PHASE_5_1B_R1_COMPLETED.md).

**Stopped after Phase 5.1B awaiting independent review and approval.**
