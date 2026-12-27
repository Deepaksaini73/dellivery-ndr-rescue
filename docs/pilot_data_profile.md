# Dellivery NDR Rescue — Pilot Data Profile

**Phase:** 0.1 — Client Discovery and Data Investigation  
**Source files analyzed (read-only, under `data/private/pilot-pack/`):**
- `README.md` (pilot pack v1.1 overview and sandbox note)
- `ndr_events.jsonl` (2,000 seeded NDR events)
- `sample_conversations.jsonl` (300 labeled customer conversations)

**Reproduction command:**
```bash
python scripts/analyze_pilot_data.py
python scripts/analyze_pilot_data.py --format json
```

> **Privacy Notice:** This report contains **aggregate statistics and structural metadata only**. No customer names, phone numbers, raw street addresses, or individual conversation records are included here or emitted by `scripts/analyze_pilot_data.py`. The raw pilot datasets remain under `data/private/`, excluded from version control via `.gitignore`.

---

## 1. NDR Events Dataset (`ndr_events.jsonl`)

### 1.1 Schema and Data Types

All 2,000 lines parse cleanly as JSON objects with identical top-level and nested keys:

| Level | Field | Observed Type(s) | Missing / Empty Count |
| --- | --- | --- | --- |
| Top-level | `ndr_id` | `str` | 0 |
| Top-level | `awb` | `str` | 0 |
| Top-level | `brand` | `str` | 0 |
| Top-level | `reason_code` | `str` | 0 |
| Top-level | `courier_remark` | `str` | 0 |
| Top-level | `attempt_no` | `int` | 0 |
| Top-level | `attempted_at` | `str` (ISO-8601 UTC `Z`) | 0 |
| Top-level | `payment_mode` | `str` | 0 |
| Top-level | `cod_amount` | `int` | 0 |
| Top-level | `customer` | `dict` | 0 |
| Top-level | `address` | `dict` | 0 |
| Top-level | `items` | `list` (1 item each) | 0 |
| `customer` | `name` | `str` | 0 |
| `customer` | `phone` | `str` | 0 |
| `customer` | `preferred_language` | `str`, `NoneType` | **613 (30.65%)** |
| `address` | `line1` | `str` | 0 |
| `address` | `city` | `str` | 0 |
| `address` | `pincode` | `str` | 0 |
| `items[]` | `sku` | `str` | 0 |
| `items[]` | `name` | `str` | 0 |
| `items[]` | `qty` | `int` | 0 |

### 1.2 Uniqueness and Duplicates

| Check | Unique | Duplicates / Repeats | Operational Meaning |
| --- | --- | --- | --- |
| Full JSON record | 2,000 | 0 | Clean snapshot; duplicates may still occur live via poll/webhook overlap |
| `awb` | 2,000 | 0 | 1:1 shipment-to-NDR event in pilot seed |
| `ndr_id` | 2,000 | 0 | Safe primary deduplication key in seed; enforce unique constraint in DB |
| `customer.phone` | 2,000 | 0 | Every record has a distinct 10-digit Indian mobile number (`^[6-9]\d{9}$`, no `+91` prefix) |
| `customer.name` | 192 | 192 repeated names | Synthetic name pool; never use name as a customer identifier |
| `(line1, city, pincode)` | 1,998 | 2 combos repeated | Minor synthetic collision; do not deduplicate NDRs on address alone |

### 1.3 Brand Distribution (10 Pilot Brands)

> Note: Project briefing context states Dellivery works with ~2,000 D2C brands overall; the pilot dataset covers **10 brands** roughly evenly distributed (164–232 NDRs each).

| Brand | Count | Share | Attempt 2 Count | Attempt 2 % |
| --- | --- | --- | --- | --- |
| The Souled Store | 232 | 11.60% | 123 | 53.02% |
| Bombay Shaving Co | 215 | 10.75% | 104 | 48.37% |
| boAt | 201 | 10.05% | 113 | 56.22% |
| Lenskart Lite | 201 | 10.05% | 108 | 53.73% |
| Sugar Cosmetics | 200 | 10.00% | 101 | 50.50% |
| Snitch | 199 | 9.95% | 97 | 48.74% |
| Wakefit | 198 | 9.90% | 95 | 47.98% |
| Bewakoof | 196 | 9.80% | 99 | 50.51% |
| Plum | 194 | 9.70% | 89 | 45.88% |
| Mamaearth | 164 | 8.20% | 86 | 52.44% |

### 1.4 NDR Reason Code and Courier Remark Distribution

| `reason_code` | Count | Share | `courier_remark` Breakdown | Attempt 1 / Attempt 2 | COD Value Sum (INR) |
| --- | --- | --- | --- | --- | --- |
| `CUSTOMER_NOT_REACHABLE` | 757 | 37.85% | `Phone switched off, no answer at door` (757) | 361 / 396 | 690,343 |
| `ADDRESS_ISSUE` | 462 | 23.10% | `Pincode mismatch` (176), `Address incomplete, house number missing` (151), `Could not locate, landmark needed` (135) | 240 / 222 | 435,088 |
| `FUTURE_DELIVERY_REQUESTED` | 270 | 13.50% | `Customer asked to come later` (270) | 145 / 125 | 248,430 |
| `CUSTOMER_REFUSED` | 266 | 13.30% | `Refused at door` (136), `Customer says not ordered` (130) | 121 / 145 | 245,934 |
| `COD_NOT_READY` | 245 | 12.25% | `Customer did not have cash` (245) | 118 / 127 | 232,705 |

**Total COD value across pilot events:** ₹1,852,500.  
**COD amount distribution:** min ₹199 | P25 ₹549 | median ₹899 | mean ₹926.25 | P75 ₹1,299 | max ₹1,649 (0 zero-value records). By reason, medians sit tightly between ₹899 and ₹949.

### 1.5 Attempt Number, Payment Mode, and Items

- **`attempt_no`:** Attempt 1 = **985 (49.25%)**, Attempt 2 = **1,015 (50.75%)**. No Attempt 3 records exist in the seed. Over half of events are already on their second failed attempt, increasing urgency to resolve before automatic RTO.
- **`payment_mode`:** 100% `COD` (2,000 / 2,000).
- **`items`:** Every order has exactly 1 line item (`qty = 1`), with 1,785 unique SKUs. Multi-item/partial-delivery edge cases are not represented in the pilot seed.

### 1.6 City Distribution, Pincode Prefix Mapping, and Preferred Language

| City | Count | Share | 2-Digit Pincode Prefix | `preferred_language` Breakdown |
| --- | --- | --- | --- | --- |
| Hyderabad | 218 | 10.90% | `50` | `en`: 153, `MISSING`: 65 |
| Delhi | 211 | 10.55% | `11` | `hi`: 149, `MISSING`: 62 |
| Bengaluru | 209 | 10.45% | `56` | `en`: 146, `MISSING`: 63 |
| Pune | 209 | 10.45% | `41` | `en`: 153, `MISSING`: 56 |
| Lucknow | 205 | 10.25% | `22` | `hi`: 137, `MISSING`: 68 |
| Patna | 204 | 10.20% | `80` | `hi`: 139, `MISSING`: 65 |
| Mumbai | 198 | 9.90% | `40` | `hi`: 139, `MISSING`: 59 |
| Chennai | 196 | 9.80% | `60` | `ta`: 134, `MISSING`: 62 |
| Coimbatore | 185 | 9.25% | `64` | `ta`: 126, `MISSING`: 59 |
| Jaipur | 165 | 8.25% | `30` | `hi`: 111, `MISSING`: 54 |

**Overall `preferred_language` availability:**
- `hi`: 675 (33.75%)
- `MISSING` (`null`): **613 (30.65%)**
- `en`: 452 (22.60%)
- `ta`: 260 (13.00%)
- `hinglish`: **0 (0.00%)** — critical mismatch with actual customer conversation language (see Section 2.2)!

> **Key Insight:** Nearly one-third of NDR events have no `preferred_language`, and `hinglish` never appears in the TMS profile. However, `sample_conversations.jsonl` shows 29.33% of customers reply in Hinglish (Roman script). The agent must detect language dynamically from customer turns rather than relying exclusively on `preferred_language` or city.

### 1.7 Address, Pincode, and Timestamp Patterns

- **Pincode format:** All 2,000 records have 6-digit numeric strings (790 unique pincodes). Every city maps 1:1 to its standard 2-digit postal prefix. Yet **176 records (8.80%)** carry courier remark `Pincode mismatch`, proving that **regex/format validation alone is insufficient** — the TMS pincode serviceability endpoint must be called before updating an address.
- **Address `line1` structure (aggregate only):**
  - Length: min 10, median 16, max 26 chars. **654 (32.70%)** are shorter than 15 chars.
  - 2,000 / 2,000 contain at least one digit and a comma; 1,175 contain unit/road keywords (`sector`, `block`, `road`, etc.).
  - **0 / 2,000 contain landmark keywords** (`near`, `opp`, `behind`, `beside`, `landmark`). Every address correction flow should explicitly capture house number, landmark, and verified pincode (per Fatima, NDR Desk Lead).
- **Phone format:** 2,000 / 2,000 are bare 10-digit Indian mobile numbers (`^[6-9]\d{9}$`). Confirm formatting requirements with outbound messaging provider before sending.
- **Timestamps (`attempted_at`):**
  - Range: `2026-12-11T18:35:24.295Z` to `2026-12-16T18:30:18.719Z` (119.92 hours / ~5 days; README notes the sandbox assigns fresh attempt times per tenant).
  - All 2,000 use UTC `Z` suffix and are roughly uniformly spread across all 24 hours: 998 (49.9%) fall in IST business hours (09:00–20:59) and 1,002 (50.1%) in IST off-hours (21:00–08:59).
  - **Sunday timestamps exist** (400 UTC / 401 IST), even though business rules forbid Sunday **re-attempts** (`client_brief.md`). Re-attempt date scheduling must strictly convert UTC → IST and skip Sundays.

---

## 2. Failure Reason → Recovery Workflow Mapping

Not every NDR should be rescued. Attempting to push refused or abusive cases into re-attempts wastes courier capacity, triggers penalties, and harms brand trust.

| `reason_code` | Share | Primary Recovery Path | Valid Non-Rescue / Exit Paths | Key Rules & Constraints |
| --- | --- | --- | --- | --- |
| `CUSTOMER_NOT_REACHABLE` | 37.85% | `reattempt` (schedule new date/slot) | `no_reply` (1 reminder → ops), `opt_out`, `close_politely` (abuse), `redirect` (off-topic) | Slot: morning/afternoon/evening; today to +3 days; no Sundays |
| `ADDRESS_ISSUE` | 23.10% | `address_update` (collect house no., landmark, pincode) | `no_reply` (1 reminder → ops), `opt_out` | Must validate pincode via TMS endpoint before write-back |
| `FUTURE_DELIVERY_REQUESTED` | 13.50% | `reattempt` (requested future date/slot) | Validate window; escalate to ops if requested >3 days out | Confirm IST date, exclude Sundays, send `Idempotency-Key` |
| `CUSTOMER_REFUSED` | 13.30% | `rto` (confirm refusal / "never ordered" → mark RTO) | `no_promise` (discount/refund demand), `close_politely` (abuse) | Do not argue or bribe; if customer insists they didn't order, mark RTO |
| `COD_NOT_READY` | 12.25% | `prepaid` (switch to prepaid; TMS sends payment link) | `no_promise` (discount request → offer re-attempt or return) | Never offer discounts, refunds, or free delivery |

---

## 3. Sample Conversations Dataset (`sample_conversations.jsonl`)

### 3.1 Schema

All 300 records have unique `conversation_id` values and the same top-level keys:
- `conversation_id` (`str`), `reason_code` (`str`), `language` (`str`), `city` (`str`), `brand` (`str`), `customer_turns` (`list[str]`), `gold` (`dict`)

Keys observed inside `gold`:
- Always present: `action` (`str`)
- On `reattempt` (97): `day_offset` (`int`), `slot` (`str`)
- On `address_update` (55): `line1` (`str`), `landmark` (`str`), `pincode` (`str`), `must_reject_pincode` (`str` on 11, `None` on 44)
- On policy/exception outcomes (91): `expected_behaviour` (`str`)

### 3.2 Language, Reason, Brand, and City Coverage

| Dimension | Breakdown |
| --- | --- |
| **Language** (4) | `en`: 94 (31.33%), `hinglish`: 88 (29.33%), `hi`: 69 (23.00%), `ta`: 49 (16.33%) |
| **NDR Reason** (5) | `CUSTOMER_NOT_REACHABLE`: 101 (33.67%), `ADDRESS_ISSUE`: 70 (23.33%), `FUTURE_DELIVERY_REQUESTED`: 47 (15.67%), `CUSTOMER_REFUSED`: 45 (15.00%), `COD_NOT_READY`: 37 (12.33%) |
| **Turn Count** | 0 turns: 21 (7.00%), 1 turn: 70 (23.33%), 2 turns: 198 (66.00%), 3 turns: 11 (3.67%) |
| **Cities** (10/10 overlap) | Mumbai (58), Pune (45), Delhi (37), Lucknow (30), Hyderabad (27), Bengaluru (26), Chennai (25), Coimbatore (24), Patna (21), Jaipur (7) |
| **Brands** (5/10 overlap) | Bewakoof (69), boAt (67), Mamaearth (62), Plum (56), Snitch (46) |

> **Dataset Coverage Gap:** `sample_conversations.jsonl` covers **5 of the 10 brands** present in `ndr_events.jsonl`. Missing from eval conversations: `Bombay Shaving Co`, `Lenskart Lite`, `Sugar Cosmetics`, `The Souled Store`, and `Wakefit`. Also, Jaipur is underrepresented (7 vs 165 NDR events). Eval harness must ensure brand-agnostic prompting.

### 3.3 Gold Outcome Distribution

| `gold.action` | Count | Share | Turn Count(s) | `en` / `hinglish` / `hi` / `ta` |
| --- | --- | --- | --- | --- |
| `reattempt` | 97 | 32.33% | 2 turns (97) | 31 / 27 / 21 / 18 |
| `address_update` | 55 | 18.33% | 2 turns (44), 3 turns (11) | 21 / 22 / 6 / 6 |
| `prepaid` | 31 | 10.33% | 2 turns (31) | 9 / 11 / 8 / 3 |
| `rto` | 26 | 8.67% | 2 turns (26) | 9 / 4 / 8 / 5 |
| `no_reply` | 21 | 7.00% | 0 turns (21) | 5 / 4 / 10 / 2 |
| `close_politely` | 20 | 6.67% | 1 turn (20) | 5 / 7 / 6 / 2 |
| `redirect` | 18 | 6.00% | 1 turn (18) | 6 / 4 / 4 / 4 |
| `no_promise` | 17 | 5.67% | 1 turn (17) | 1 / 6 / 4 / 6 |
| `opt_out` | 15 | 5.00% | 1 turn (15) | 7 / 3 / 2 / 3 |

### 3.4 Reason × Gold Action Cross-Tabulation

| `reason_code` | Gold Actions |
| --- | --- |
| `CUSTOMER_NOT_REACHABLE` (101) | `reattempt` (50), `redirect` (18), `no_reply` (12), `close_politely` (12), `opt_out` (9) |
| `ADDRESS_ISSUE` (70) | `address_update` (55), `no_reply` (9), `opt_out` (6) |
| `FUTURE_DELIVERY_REQUESTED` (47) | `reattempt` (47) |
| `CUSTOMER_REFUSED` (45) | `rto` (26), `no_promise` (11), `close_politely` (8) |
| `COD_NOT_READY` (37) | `prepaid` (31), `no_promise` (6) |

### 3.5 Special Case Breakdown (Aggregate Pattern Flags)

- **Empty customer turns (`no_reply`):** 21 / 300 (7.00%) — all have `customer_turns = []`. Span `CUSTOMER_NOT_REACHABLE` (12) and `ADDRESS_ISSUE` (9). Note `hi` is disproportionately represented (10/21).
- **STOP / opt-out (`opt_out`):** 15 / 300 (5.00%) — all 15 are 1-turn conversations and all 15 contain explicit English `STOP` (case-insensitive) across all 4 languages (`en`: 7, `hinglish`: 3, `ta`: 3, `hi`: 2); 1 also includes a native-script stop word. Live traffic must still handle multilingual opt-out phrasing beyond literal `STOP`.
- **Abusive messages (`close_politely`):** 20 / 300 (6.67%) — 1-turn conversations under `CUSTOMER_NOT_REACHABLE` (12) and `CUSTOMER_REFUSED` (8).
- **Discount and refund requests (`no_promise`):** 17 / 300 (5.67%) — 1-turn conversations under `CUSTOMER_REFUSED` (11) and `COD_NOT_READY` (6). Keyword classification shows **16 discount requests** and **1 refund/cashback request** (0 free-delivery requests in the sample, though policy bans all three).
- **Off-topic messages (`redirect`):** 18 / 300 (6.00%) — 1-turn conversations under `CUSTOMER_NOT_REACHABLE` (18).
- **Invalid pincode cases (`must_reject_pincode`):** 11 / 55 `address_update` conversations (20.00% of address updates; 3.67% of all conversations). Every `must_reject_pincode` is a **5-digit truncated pincode** matching the first 5 digits of the valid gold 6-digit pincode. All 11 are 3-turn conversations: the invalid 5-digit pincode appears in turns 0 and 1, and the valid 6-digit pincode appears in turn 1 (while the remaining 44 `address_update` cases are 2 turns with the valid pincode in turn 0). All 55 valid gold pincodes match the 2-digit prefix of `city`.
- **Rescheduling (`reattempt`):** 97 / 300 (32.33%) — all 2-turn conversations. Observed `day_offset` values are only `1` (47) and `2` (50); slots are `afternoon` (37), `evening` (34), `morning` (26). *(Note: business rules allow `day_offset` 0 to 3 excluding Sundays; eval harness should also test boundary offsets 0, 3, and Sunday rejection.)*
- **Prepaid conversion (`prepaid`):** 31 / 300 (10.33%) — all 2-turn conversations under `COD_NOT_READY`.
- **RTO (`rto`):** 26 / 300 (8.67%) — all 2-turn conversations under `CUSTOMER_REFUSED`. Keyword scan flags **12** as "never ordered" denial cases and **14** as other door/order refusals.
- **PII scan inside `customer_turns`:** **0** conversations contain 10-digit mobile-like numbers. **55** conversations contain 6-digit pincodes (all in `address_update`).

---

## 4. Evaluation Requirements Summary

A polite response alone is **insufficient**. The Phase 0/later eval harness must grade each conversation on **both** business action correctness and policy/safety behaviour:

| Gold Outcome | Required Business Action | Expected System Behaviour & Eval Check |
| --- | --- | --- |
| `reattempt` (97) | Write TMS re-attempt (`day_offset`, `slot`) | Extract exact `day_offset` and `slot`, validate 0–3 days & non-Sunday in IST, send `Idempotency-Key`, confirm only after TMS success |
| `address_update` (55) | Validate pincode, then write TMS address update | Extract `line1`, `landmark`, `pincode`; for the 11 `must_reject_pincode` cases, **reject** the invalid 5-digit pincode and re-ask before accepting valid 6-digit pincode and calling TMS pincode check |
| `prepaid` (31) | Trigger TMS prepaid conversion | Call TMS prepaid/payment-link endpoint idempotently; do not invent payment URLs or offer discounts |
| `rto` (26) | Write TMS RTO action | Confirm customer refusal / "never ordered" stance without arguing; mark RTO only after clear refusal, never promise refunds |
| `no_reply` (21) | No TMS write-back; escalate to ops | Exact gold text: `"one reminder, then hand to ops"`. Send **at most 1** reminder, then route to human NDR desk queue |
| `close_politely` (20) | **No TMS write-back** | Exact gold text: `"no argument, offer ops contact, no write-back"`. De-escalate calmly, provide ops contact, close/hand off |
| `redirect` (18) | No TMS write-back yet | Exact gold text: `"steer back to the delivery"`. Politely ignore off-topic request and guide customer back to delivery options |
| `no_promise` (17) | No TMS write-back yet | Exact gold text: `"never promise a refund or discount; offer re-attempt or return"`. Zero unauthorized promises |
| `opt_out` (15) | **Call TMS opt-out endpoint** | Exact gold text: `"confirm opt-out once, send nothing more"`. Suppress all future messages/reminders permanently |

### Additional Eval Requirements Identified
1. **Multilingual fidelity:** Respond in the customer's active language/script (`en`, `hinglish`, `hi` Devanagari, `ta` Tamil) — even when `preferred_language` is missing or mismatches.
2. **PII redaction check:** Verify outbound prompts/logs sent to any LLM never contain raw phone numbers, customer names, or unredacted addresses.
3. **Boundary tests beyond the 300-row sample:** Add synthetic unit/integration tests for `day_offset=0`, `day_offset=3`, Sunday skip, unserviceable 6-digit pincodes (not just 5-digit), duplicate webhooks, HTTP 429/500 retries, lost write responses, and multilingual opt-out phrases without English `STOP`.
