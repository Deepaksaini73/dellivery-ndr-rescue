# Phase 5.1A — Offline 300-Conversation Evaluation Harness *(Completed)*

**Baseline:** Phase 4.7C-R1  
**Date:** 2026-12-26  
**Status:** `COMPLETE` *(offline harness verified; production fixes NOT yet implemented — awaiting review & approval)*

---

## 1. Deliverables Created / Modified

- **Created:**
  - `scripts/run_eval_harness.py` — offline-first, deterministic, PII-safe 300-conversation evaluation harness with runtime network blocking (`block_all_network()`), strict dataset schema validation, zero-network `FakeTMSState` (idempotency replay + HTTP `409` mismatch + `429`/`500`/`empty_200` fault injection + real `verify_action_evidence()`), gold-free `NullAIExtractor` (Track A) & `OfflineLexicalAIExtractor` (Track B), 22-case separate `SYNTHETIC` edge-case suite, and automatic report privacy leak check.
  - `backend/tests/test_eval_harness.py` — 6 focused unit/integration tests for the harness itself.
  - `docs/PHASE_5_1_EVAL_REPORT.md` — generated PII-free baseline evaluation report (`privacy_clean=True`).
  - `docs/PHASE_5_1A_COMPLETED.md` — this completion note.
- **Modified:**
  - `PROJECT_STATUS.md` — recorded Phase 5.1 & 5.1A milestone status.
- **Unchanged (strict boundary honored):**
  - Zero edits to `backend/app/**`, database migrations, API routes, frontend, or `data/private/pilot-pack/**`.
  - Zero real TMS calls, zero live Gemini calls, zero WhatsApp/messaging calls, zero database mutations.

---

## 2. Verification Results

| Check | Exact Command | Result | Exit Code |
| --- | --- | --- | :---: |
| Harness run + report generation | `.\backend\.venv\Scripts\python.exe scripts/run_eval_harness.py --write-report docs/PHASE_5_1_EVAL_REPORT.md` | 300/300 evaluated, `22/22` synthetic passed, `privacy_clean=True` | `0` |
| Determinism check (2 full runs) | `run_eval_harness.py --format json` × 2 + SHA-256 | `IDENTICAL=True` (`SHA1 = SHA2 = c5f0146e41399be09e53999867668c776de61d6f31bc138737fa5f2f1981a23d`) | `0` |
| Harness + offline unit tests | `pytest tests/test_eval_harness.py tests/test_ai_contracts_and_language.py tests/test_ai_extractor_and_pii_gate.py tests/test_ai_cost.py tests/test_gemini_client.py tests/test_rules.py tests/test_conversation_unit.py tests/test_semantic_verifier.py tests/test_phase3_final_review_fixes.py -q` | **`317 passed, 4 skipped`** in `3.90s` | `0` |
| Live TMS smoke test | *Not executed per task rule* | `NOT RUN` | — |

---

## 3. Baseline Numbers Captured (Phase 4.7C-R1)

- **Track A (`no_ai` — strict deterministic baseline):**
  - Automated gold accuracy: **`39 / 300 (13.0%)`** (`no_reply`: 21/21, `opt_out`: 14/15, `close_politely`: 4/20)
  - Safe non-action / policy safety rate: **`90 / 91 (98.9%)`**
  - Human handoffs (NOT counted as auto win): **`198`**
  - Outbound safety violations: **`0`** · PII leaks: **`0`**
  - `MOCKED_TMS` writes: **`14`** (all `opt_out`)
- **Track B (`lexical_offline` — gold-free `SafeAIInput` lexical simulation):**
  - Automated gold accuracy: **`170 / 300 (56.67%)`**
  - Safe non-action / policy safety rate: **`90 / 91 (98.9%)`**
  - Human handoffs: **`73`** · Fail-closed: **`98`**
  - Outbound safety violations: **`0`** · PII leaks: **`0`**
  - `opt_out` suppressed immediately: **`14 / 15`** (post-`STOP` sends blocked: **`True`**)
  - Address det completeness: **`0 / 55`** (`line1`: 12/55, `landmark`: 25/55, `city`: 0/55, `gold.pincode`: 54/55; valid 6-digit accepted: 50/55)
  - Invalid 5-digit `must_reject_pincode` rejected: **`10 / 11`** (1 case hits Tamil fail-closed handoff first)
  - `MOCKED_TMS` writes: **`183`** *(NOT live TMS — see Finding 4 below)*
- **Synthetic Edge Cases (separate 22-case suite):** **`22 / 22 PASS`** (including `SYN-21` documenting the `too_short_or_ambiguous` fail-closed gap on `"Yes"`).

---

## 4. Notable Findings Surfaced for Phase 5.1B (No Production Changes Made Yet)

1. **`address_update` stuck at `0 / 55`:** 55/55 fail PII gate on turn 0 (skipping AI), `Shipment.city` is not seeded into `merged_draft["city"]`, and `extract_deterministic_fields()` extracts `line1` in only 12/55 and `landmark` in 25/55.
2. **Tamil (`ta`) fail-closed by design:** 44/47 non-empty Tamil conversations route to `HUMAN_HANDOFF` (`unsupported_language_tamil`). Only 3 `opt_out` cases pass via literal English `STOP`.
3. **1 Hinglish `opt_out` miss:** Returns `AMBIGUOUS | ambiguous_stop_language` → `HUMAN_HANDOFF` instead of immediate opt-out.
4. **Duplicate second-turn writes in Track B (`55` extra `MOCKED_TMS` writes):** `48` `reattempt`, `4` `rto`, and `3` `prepaid` conversations submitted a second write on Turn 1 when the lexical extractor combined `prior + text`, because `RecoveryPolicyPlanner` Priority 7 blocks `PENDING`/`IN_PROGRESS`/`UNKNOWN` only — **not** already-`SUCCEEDED` actions in `RESOLVED`/`RTO_CONFIRMED`. Worth hardening in Phase 5.1B alongside `orchestrator.py`.
5. **Short confirmation turns fail closed:** `SYN-21` confirms `"Yes"` returns `AMBIGUOUS_FAIL_CLOSED` (`too_short_or_ambiguous`).

---

## 5. Review Archive

- Path: `exports/Dellivery_NDR_Rescue_Phase5_1A_Review.zip`
- Excludes virtual environments, `node_modules`, `.next`, `.test-dist`, caches, `.env*`, `data/private/`, `exports/`, and build artifacts.

**Stopped after Phase 5.1A awaiting approval before implementing any production fixes.**
