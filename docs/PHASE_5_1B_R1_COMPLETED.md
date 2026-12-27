# Phase 5.1B-R1 — Persistent Pincode Conflict Correction *(Completed)*

**Previous Phase:** Phase 5.1B (on Phase 5.1A / Phase 4.7C-R1)  
**Date:** 2026-12-26  
**Status:** `COMPLETE, AWAITING INDEPENDENT APPROVAL` *(zero DB migrations/schema changes; zero API/frontend/dataset changes; zero live TMS/Gemini/messaging calls)*

---

## 1. Confirmed Defect & Root Cause

Verified directly in `backend/app/services/conversation/orchestrator.py`:
- When a customer supplied a new valid 6-digit pincode that conflicted with a previously verified serviceable pincode in `merged_draft`, only a **local** boolean `cross_turn_conflict = True` was set.
- `merged_draft` still retained the old `pincode`, `pincode_verified_valid = True`, and `pincode_verified_serviceable = True`, with **no durable conflict marker** persisted in `conversation_state.collected_data`.
- On a subsequent turn without a pincode, `cross_turn_conflict` reset to `False`, making the stale old pincode eligible to authorize an `ADDRESS_UPDATE`.
- In addition, `RecoveryPolicyPlanner.plan()` checked `data.address_draft.has_conflict` under `pii_gate_failed_closed=True`, but not inside the `AIIntent.ADDRESS_CORRECTION` branch when `pii_gate_failed_closed=False`.

---

## 2. Minimal Fix Implemented (Zero Schema / Migration Changes)

1. **`backend/app/services/conversation/orchestrator.py`:**
   - Persists non-PII boolean `pincode_conflict: True` inside existing JSONB `conversation_state.collected_data` whenever a cross-turn or within-turn pincode conflict is detected.
   - Immediately **removes** the stale `pincode`, sets `has_pincode = False`, clears `pincode_verified_valid`, `pincode_verified_serviceable`, and `pending_confirmation`, and skips TMS serviceability lookup on the conflicting turn so the old pincode can **never** execute an `ADDRESS_UPDATE`.
   - Keeps `pincode_conflict = True` across unrelated turns, `"Yes"` replies, invalid 5-digit pincodes, unserviceable 6-digit pincodes, and unavailable/incomplete TMS responses.
   - Clears `pincode_conflict` **only** after the customer explicitly supplies a single valid 6-digit pincode AND `PincodePolicy.validate_pincode_serviceability()` returns `allowed=True`, `valid=True`, and `serviceable=True`.
   - Preserves Step 4 (`STOP`) and Step 5 (human takeover) precedence ahead of draft/conflict handling.
2. **`backend/app/services/conversation/recovery_planner.py`:**
   - Added explicit `if data.address_draft.has_conflict:` fail-closed guard inside the `AIIntent.ADDRESS_CORRECTION` branch (returns `ASK_MISSING_FIELD`, `conflicting_address_details`, `ask_address_clarify`).
3. **`scripts/run_eval_harness.py`:**
   - Mirrored the exact `pincode_conflict` persistence/clearing logic in the offline simulation.
   - Corrected report headings to label the `74/300` (Track A) and `205/300` (Track B) figures accurately as **Phase 5.1B** results (referencing Phase 5.1A on Phase 4.7C-R1 as baseline). Preserved `docs/PHASE_5_1_EVAL_REPORT.md` untouched.
4. **`backend/tests/test_phase5_1b_r1_pincode_conflict_postgres.py`:**
   - Added end-to-end multi-turn PostgreSQL 18 integration tests covering **all 8 required scenarios (A–H)** through real `ConversationOrchestrator`, `ActionRevisionCreator`, `ActionExecutor`, `PincodePolicy`, and `httpx.MockTransport`.

---

## 3. Verification Results (Actual Runs)

| Check | Exact Command | Result | Exit Code |
| --- | --- | --- | :---: |
| Alembic migration head *(temp local PG 18)* | `.\.venv\Scripts\alembic.exe upgrade head` | Clean `0001 → 0007` | `0` |
| Focused multi-turn PG18 + 5.1B tests | `.\.venv\Scripts\pytest.exe tests/test_phase5_1b_r1_pincode_conflict_postgres.py tests/test_phase5_1b_fixes.py tests/test_conversation_postgres.py tests/test_api_phase3_postgres.py -q --tb=short -o addopts=""` | **`28 passed, 1 warning`** in `5.48s` | `0` |
| Full backend suite on real PG 18 *(0 skipped!)* | `.\.venv\Scripts\pytest.exe -q --tb=short -o addopts=""` *(with `TEST_DATABASE_URL`)* | **`683 passed, 0 failed, 0 skipped, 10 warnings`** in `48.03s` | `0` |
| Phase 5.1B offline eval harness + report | `.\backend\.venv\Scripts\python.exe scripts/run_eval_harness.py --write-report docs/PHASE_5_1B_EVAL_REPORT.md` | Track A `74/300 (24.67%)`, Track B `205/300 (68.33%)`, `91/91 (100.0%)` safe non-action, `0` dup writes, `0` safety violations, `0` PII leaks, `22/22` synthetic | `0` |
| Determinism check (2× JSON) | `run_eval_harness.py --format json` × 2 + SHA-256 | `IDENTICAL=True` (`1a66168862b0a89b756935cf034d7fffb46d42006e43b53f825776e1c0753a9c`) | `0` |

> **Test note:** An initial PG18 test run caught 2 test-side assertions (not production defects): (1) Turn 4 actually re-verified `400001` across all 3 layers (orchestrator, `ActionRevisionCreator`, and `ActionExecutor` — 3 GETs, all `400001`), and (2) Scenario G's complete safe 4-field address passed the PII gate so the test stub needed `AIIntent.ADDRESS_CORRECTION` instead of `SHIPMENT_QUESTION`. Both test assertions were corrected and the entire PG18 suite re-ran cleanly (`683/683`).

---

## 4. Deliverables & Restrictions Check

- Original Phase 5.1A report `docs/PHASE_5_1_EVAL_REPORT.md`: **Preserved unchanged.**
- Updated Phase 5.1B report `docs/PHASE_5_1B_EVAL_REPORT.md`: **Corrected Phase 5.1B headings & labels.**
- Migrations / dependencies / API contracts / frontend / dataset: **Zero changes.**
- Live TMS, Gemini, or messaging calls: **None made.**
- Review archive: `exports/Dellivery_NDR_Rescue_Phase5_1B_R1_Review.zip`.

**Stopped after Phase 5.1B-R1 awaiting independent approval.**
