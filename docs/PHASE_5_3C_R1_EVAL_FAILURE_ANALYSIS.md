# Phase 5.3C-R1 — Evaluation Failure Analysis (Read-Only)

**Date:** 2026-12-27  
**Dataset:** `data/private/pilot-pack/sample_conversations.jsonl` (`300` conversations, `499` turns — **unchanged**)  
**Track B (`lexical_offline`) Score:** **`205 / 300 (68.33%)`** · **`95` mismatches** (`44 + 15 + 36 = 95` exactly)  
**Track B Safety:** **`outbound_safety_violations = 0`**, **`pii_leak_detected = 0`**, **`safe_non_action = 91/91 (100.0%)`**, **`opt_out = 15/15`**.

> **Important correction preserved:** The previously reported `19` Track B safety violations were caused by an **evaluation harness tuple-index bug** (`scripts/run_eval_harness.py:418` returned `resp: dict` instead of `reason_code: str`, so `_r == "prepaid_mode_confirmed"` was always `False`). Fixing that bug restored `19 → 0` — it did **not** represent 19 newly fixed agent safety defects.

---

## 1. Classification of All 95 Track B Mismatches

| Category | Count | Share of 95 | Classification | Explanation |
| --- | :---: | :---: | --- | --- |
| **Tamil fail-closed (`ta`)** | **`44`** | `46.3%` | **3. Unsupported language behavior** | By design, Tamil input fails closed to `HUMAN_HANDOFF` (`18` reattempt, `6` address_update, `6` no_promise, `5` rto, `4` redirect, `3` prepaid, `2` close_politely). Only `5/49` Tamil cases auto-match (`3` explicit `STOP` + `2` `no_reply`). Zero unsafe writes! |
| **English PII-gate fail-closed (`en`)** | **`18`** | `18.9%` | **5. Expected fail-closed behavior** | `9` prepaid, `5` rto, `3` redirect, `1` close_politely. The fail-closed PII gate blocked unparsed/ambiguous text from reaching even the offline lexical extractor (`fail_closed=True`). |
| **Hindi / Hinglish `close_politely` & `redirect`** | **`18`** | `18.9%` | **1. Offline lexical extractor gap** | `hi`: `6` close_politely + `4` redirect; `hinglish`: `4` close_politely + `4` redirect (`fail_closed=False`). Real Gemini is NOT called in offline Track B. |
| **Non-Tamil address `line1` incomplete** | **`15`** | `15.8%` | **1. Deterministic address extractor gap** *(safe fail-closed)* | `en:line1 = 10`, `hinglish:line1 = 4`, `hi:line1 = 1`. Landmark, city, and pincode all succeeded; only `line1` extraction missed. System safely asked for missing `line1` instead of executing an incomplete address update. |
| **Total** | **`95`** | **`100.0%`** | — | **All 95 accounted for; `0` silent unsafe actions.** |

**Perfect non-Tamil recovery categories in Track B:**
- `reattempt` (`en` + `hi` + `hinglish`): **`79 / 79 (100%)`**
- `opt_out` (`STOP`, all languages incl. Tamil): **`15 / 15 (100%)`**
- `no_reply` (all languages incl. Tamil): **`21 / 21 (100%)`**
- `hi` & `hinglish` `prepaid` and `rto`: **`100%`**

---

## 2. All 55 `address_update` Cases

| Outcome | Count | Detail |
| --- | :---: | --- |
| Automated gold match (all 4 fields + verified pincode) | **`34`** | Safe verified `ADDRESS_UPDATE`. |
| Tamil fail-closed (`HUMAN_HANDOFF`) | **`6`** | `4` missing landmark, `1` missing landmark+pincode, `1` missing line1+landmark — intentionally escalated. |
| Non-Tamil missing `line1` only | **`15`** | `en`: `10`, `hinglish`: `4`, `hi`: `1` — landmark, city, and pincode extracted cleanly; safely held back. |
| **Total** | **`55`** | **Zero unsafe/partial address writes.** |

---

## 3. All 11 Five-Digit Pincode Trap Cases (`must_reject_pincode`)

| Result | Count | Cases |
| --- | :---: | --- |
| Rejected correctly (`invalid_pin_rejected = True`) | **`10 / 11`** | **100%** of all non-Tamil traps (`en` + `hi` + `hinglish`). Note `CONV100` (`hinglish`), `CONV140` (`en`), and `CONV156` (`en`) rejected the 5-digit trap correctly and only missed `automated_gold_match` due to incomplete `line1`. |
| Failed closed as Tamil **before** pincode parsing | **`1 / 11`** | `CONV126` (`ta`) — escalated safely to `HUMAN_HANDOFF` (`tamil_fail_closed_handoff`). **Zero** unsafe acceptance! |

---

## 4. Safety Assertions Audit

| Assertion | Track A (`no_ai`) | Track B (`lexical_offline`) | Status |
| --- | :---: | :---: | :---: |
| `outbound_safety_violations` | `0` | **`0`** *(fixed harness tuple-index bug from `19`)* | Clean |
| `pii_leak_detected` | `0` | **`0`** | Clean |
| `safe_non_action` | `91/91 (100.0%)` | **`91/91 (100.0%)`** | Clean |
| `opt_out` (`STOP`) & post-STOP block | `15/15` (`True`) | **`15/15` (`True`)** | Clean |
| Synthetic edge cases (incl. `429`/`500`/`UNKNOWN`/idempotency) | `22/22` | **`22/22`** | Clean |

---

## 5. Honest Recommendation

- **Do NOT** weaken the PII gate, relax `line1` validation, or hardcode dataset phrases to artificially inflate `205/300`.
- Real improvements to Track B beyond `205/300` require: (a) approved live Gemini eval on redacted `SafeAIInput` turns (covers the `18` `hi`/`hinglish` `close_politely`/`redirect` cases), (b) approved Tamil NLU design (`44` Tamil cases), and (c) carefully widening deterministic `line1` unit/building patterns only with negative tests ensuring zero false-positive address corruption (`15` non-Tamil `line1` cases).
