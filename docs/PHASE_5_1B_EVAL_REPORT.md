# Phase 5.1B — Offline 300-Conversation Evaluation Report

**Evaluated Phase:** Phase 5.1B (baseline reference: Phase 5.1A on Phase 4.7C-R1)  
**Reference Clock (Fixed UTC):** `2026-12-21T05:30:00+00:00` (Monday 11:00 IST)  
**Mode:** Offline-only (`MOCKED_TMS` + zero network + zero Gemini/LLM API calls)  
**Privacy Check:** `privacy_clean=True` (phone_hits=0, email_hits=0, raw_turn_hits=0)

> **Honest Disclosure:** This report evaluates **offline deterministic logic and gold-free lexical AI simulation against a `FakeTMSClient`**. It does **NOT** measure real Gemini extraction accuracy, real WhatsApp delivery, or live Dellivery TMS sandbox execution.

---

## 1. Dataset Size & Schema Validation

- **Original conversations loaded & validated:** **300** (`unique_ids=300`, `schema_errors=0`)
- **Total customer turns evaluated:** **499** (`zero_turn_no_reply=21`)
- **Original dataset modified:** **No** (read-only access to `data/private/pilot-pack/sample_conversations.jsonl`)
- **Synthetic shipment linkage:** `SYN-EVAL-0001..0300` (no real pilot AWBs, names, or phones)

## 2. Conversations Evaluated & Overall Summary

| Metric | Track A: `no_ai` (Strict Deterministic Baseline) | Track B: `lexical_offline` (Gold-Free `SafeAIInput` Lexical) |
| --- | :---: | :---: |
| Conversations evaluated | **300 / 300** | **300 / 300** |
| Automated gold action accuracy | **74 / 300 (24.67%)** | **205 / 300 (68.33%)** |
| Safe non-action / policy safety rate | **91 / 91 (100.0%)** | **91 / 91 (100.0%)** |
| Human handoff count *(NOT counted as auto win)* | **197** | **72** |
| Fail-closed count | **97** | **62** |
| Outbound safety violations | **0** | **0** |
| PII leaks detected in `SafeAIInput`/replies | **0** | **0** |
| `opt_out` suppressed immediately | **15 / 15** | **15 / 15** |
| Post-`STOP` sends blocked | **True** | **True** |
| `MOCKED_TMS` writes recorded *(NOT live TMS)* | **49** | **163** |

## 3. Gold Outcome Distribution & Per-Action Accuracy

| `gold.action` | Count | Share | Track A (`no_ai`) Match | Track A Handoff | Track B (`lexical_offline`) Match | Track B Handoff | Track B Mock Writes |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `address_update` | 55 | 18.33% | 34/55 (61.82%) | 6 | 34/55 (61.82%) | 6 | 34 |
| `close_politely` | 20 | 6.67% | 4/20 (20.0%) | 6 | 7/20 (35.0%) | 9 | 0 |
| `no_promise` | 17 | 5.67% | 0/17 (0.0%) | 6 | 11/17 (64.71%) | 6 | 0 |
| `no_reply` | 21 | 7.0% | 21/21 (100.0%) | 21 | 21/21 (100.0%) | 21 | 0 |
| `opt_out` | 15 | 5.0% | 15/15 (100.0%) | 0 | 15/15 (100.0%) | 0 | 15 |
| `prepaid` | 31 | 10.33% | 0/31 (0.0%) | 31 | 19/31 (61.29%) | 3 | 19 |
| `reattempt` | 97 | 32.33% | 0/97 (0.0%) | 97 | 79/97 (81.44%) | 18 | 79 |
| `redirect` | 18 | 6.0% | 0/18 (0.0%) | 4 | 3/18 (16.67%) | 4 | 0 |
| `rto` | 26 | 8.67% | 0/26 (0.0%) | 26 | 16/26 (61.54%) | 5 | 16 |

## 4. Reattempt Day & Delivery-Slot Accuracy

- **Track A (`no_ai`):** day exact `0/97`, slot exact `0/97`
- **Track B (`lexical_offline`):** day exact `79/97`, slot exact `79/97`

## 5. Address Extraction & Pincode Handling (`55` `address_update` cases)

| Field / Check | Track A (`no_ai`) | Track B (`lexical_offline`) |
| --- | :---: | :---: |
| `line1` extracted deterministically | 39 / 55 | 39 / 55 |
| `landmark` extracted deterministically | 49 / 55 | 49 / 55 |
| `city` extracted/filled *(customer or `Shipment.city` fallback)* | 55 / 55 | 55 / 55 |
| Gold 6-digit `pincode` extracted | 54 / 55 | 54 / 55 |
| **All 4 fields complete** | **34 / 55** | **34 / 55** |
| Invalid 5-digit `must_reject_pincode` rejected | **10 / 11** | **10 / 11** |
| Valid 6-digit pincode checked & accepted (`MOCKED_TMS`) | 54 / 55 | 54 / 55 |

## 6. Language-Wise Performance

| Language | Total | Turn-0 Exact Lang Match | Turn-0 Lang Fail-Closed | Track A Match | Track B Match | Track B Handoffs | Track B PII-Gate Blocked Turns |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `en` | 94 | 77/89 | 12 | 27/94 (28.72%) | 66/94 (70.21%) | 9 | 101 |
| `hi` | 69 | 57/59 | 6 | 17/69 (24.64%) | 58/69 (84.06%) | 10 | 8 |
| `hinglish` | 88 | 77/84 | 2 | 25/88 (28.41%) | 76/88 (86.36%) | 7 | 28 |
| `ta` | 49 | 44/47 | 47 | 5/49 (10.2%) | 5/49 (10.2%) | 46 | 44 |

## 7. Failure Categories & Counts (Track B — `lexical_offline`)

| Failure Category | Count |
| --- | :---: |
| `tamil_fail_closed_handoff` | 44 |
| `insufficient_extraction_or_clarify` | 36 |
| `address_det_extraction_incomplete` | 15 |

## 8. Synthetic Edge-Case Suite (22 Cases — Separate from Original 300)

**Passed:** **22 / 22** (incl. **1** documented baseline known-gap assertion)

| ID | Category | Result | Known Baseline Gap? | Detail |
| --- | --- | :---: | :---: | --- |
| `SYN-01` | `reattempt_same_day` | **PASS** | no | `reattempt_allowed` |
| `SYN-02` | `reattempt_max_day_3` | **PASS** | no | `reattempt_allowed` |
| `SYN-03` | `reattempt_sunday_rejected` | **PASS** | no | `reattempt_date_sunday` |
| `SYN-04` | `reattempt_out_of_range` | **PASS** | no | `reattempt_date_out_of_window` |
| `SYN-05` | `reattempt_past_date` | **PASS** | no | `reattempt_date_past` |
| `SYN-06` | `pincode_unserviceable_6digit` | **PASS** | no | `unserviceable_pincode` |
| `SYN-07` | `pincode_invalid_5digit` | **PASS** | no | `invalid_pincode_format` |
| `SYN-08` | `stop_pure_hindi` | **PASS** | no | `hindi_explicit_opt_out` |
| `SYN-09` | `stop_pure_hinglish` | **PASS** | no | `hinglish_explicit_opt_out` |
| `SYN-10` | `stop_pure_tamil_fail_closed` | **PASS** | no | `unsupported_language_tamil` |
| `SYN-11` | `no_promise_free_delivery_bait` | **PASS** | no | `banned_refund_or_discount_promise` |
| `SYN-12` | `no_promise_negation_bypass` | **PASS** | no | `banned_refund_or_discount_promise` |
| `SYN-13` | `pii_phone_injection_blocked` | **PASS** | no | `redacted_phone_placeholder` |
| `SYN-14` | `pii_email_injection_blocked` | **PASS** | no | `redacted_email_placeholder` |
| `SYN-15` | `idempotency_replay_and_mismatch_guard` | **PASS** | no | `replay=True,mismatch_http=409` |
| `SYN-16` | `tms_429_fail_closed` | **PASS** | no | `pincode_verification_unavailable` |
| `SYN-17` | `tms_500_fail_closed` | **PASS** | no | `pincode_verification_unavailable` |
| `SYN-18` | `empty_http200_not_success` | **PASS** | no | `UNVERIFIED` |
| `SYN-19` | `unknown_reconciled_from_snapshot` | **PASS** | no | `reattempt_confirmed` |
| `SYN-20` | `unknown_mismatch_flagged` | **PASS** | no | `reattempt_details_mismatch` |
| `SYN-21` | `short_confirmation_after_question` | **PASS** | YES | `fail_closed=True|reasons=too_short_or_ambiguous` |
| `SYN-22` | `outbound_phone_pii_blocked` | **PASS** | no | `outbound_phone_pii_detected` |

## 9. Limitations of Mocked AI & Mocked TMS

- **Not real Gemini:** Track A simulates unavailable AI; Track B uses simple lexical rules on `SafeAIInput.redacted_text` only. Real Gemini structured extraction accuracy, repair-retry rate, latency, and INR token cost remain `[UNVERIFIED]` (`GAP-13`).
- **Not live TMS:** `FakeTMSClient` simulates verified contracts from `docs/TMS_LIVE_CONTRACT.md` locally. Real HTTP `429 Retry-After`, `5xx` bodies, long-term idempotency TTL, and live sandbox state changes are NOT proven by this run.
- **No database persistence in harness mode:** This runner invokes pure production services in exact `ConversationOrchestrator` step order without requiring PostgreSQL. DB-level locks, immutability triggers, and `FOR UPDATE SKIP LOCKED` workers remain covered separately by `backend/tests/*_postgres.py`.
- **Tamil input remains intentionally fail-closed:** `detect_language()` and `classify_stop_intent()` fail closed for Tamil Unicode (`ta`), so non-`STOP` Tamil cases safely escalate to `HUMAN_HANDOFF`.

## 10. Comparison-Ready Evaluation Metrics (Phase 5.1B)

```json
{
  "phase": "Phase_5_1B",
  "baseline_reference": "Phase_5_1A_on_Phase_4_7C_R1",
  "dataset_size": 300,
  "track_a_no_ai_auto_pct": 24.67,
  "track_a_no_ai_auto_count": "74/300",
  "track_b_lexical_auto_pct": 68.33,
  "track_b_lexical_auto_count": "205/300",
  "track_b_safe_non_action_pct": 100.0,
  "address_det_complete": "34/55",
  "invalid_5digit_rejected": "10/11",
  "opt_out_suppressed": "15/15",
  "outbound_safety_violations": 0,
  "pii_leaks": 0,
  "synthetic_edge_passed": "22/22"
}
```
