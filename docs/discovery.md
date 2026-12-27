# Dellivery NDR Rescue — Client Discovery Note

**For:** Ritu Malhotra (Ops Head), Karan (TMS Engineer), Fatima (NDR Desk Lead) · **Phase:** 0.1 Discovery · **Pilot:** 5 days · **Status:** Draft  
**Sources:** `[CB]` `client_brief.md` · `[KT]` `kickoff_transcript.md` · `[RM]` `README.md` · `[DATA]` pilot JSONLs (n=2,000 / 300) · `[CTX]` briefing

## 1. Executive Summary
Dellivery serves ~2,000 D2C brands `[CTX]`; **18% of COD shipments fail on attempt 1** `[CB]`. A 40-person Gurugram desk calls from spreadsheets, reaching **~35%**—often post-RTO cut-off `[CB]`. Each RTO costs brands **₹150–₹200** in two-way freight, driving churn `[CB]`. This 5-day pilot delivers a multilingual, policy-safe chat recovery platform with idempotent TMS write-back, live ops console, human takeover, and per-rescue cost tracking.

## 2. Business Problem
- **Low reach & timing:** Manual calling misses ~65% of NDRs and acts after courier return cut-offs `[CB]`.
- **RTO cost & churn:** Pilot brands sit at a **31% RTO rate** `[CB]` *(distinct from 18% first-attempt NDR rate)*.
- **TMS fragility:** 30 req/min/key limit, dropped webhooks, intermittent 500s, and duplicate re-attempt penalties `[KT]`.
- **Brand & legal risk:** Past 10% discount promises triggered brand chargebacks `[KT]`; PII is banned from third-party AI logs `[CB][KT]`.

## 3. Users and Stakeholders
| Actor | Role | Explicit Needs / Statements |
| --- | --- | --- |
| **Ritu Malhotra** | Head of Last-Mile Ops | RTO <24% `[CB]`; no discounts `[KT]`; "never ordered" → RTO `[KT]`; 1 reminder max `[KT]`; ≤₹10/rescue benchmark `[KT]`. |
| **Karan** | TMS Engineer | Poll paginated feed (50/page)—webhooks drop `[KT]`; 30 req/min `[KT]`; `Idempotency-Key` `[KT]`; pincode & opt-out APIs `[KT]`. |
| **Fatima** | NDR Desk Lead | Hinglish (north), Tamil (TN), Hindi script (UP/Bihar) `[KT]`; close abuse politely `[KT]`; house no.+landmark+pincode `[KT]`. |
| **Customer** | End recipient | Fast native-language chat to reschedule, fix address, pay online, or refuse; `STOP` stops all outreach `[CB][KT]`. |
| **NDR Desk Operator** | Exception handler | Live queue, timeline visibility, no-reply escalations, conflict-free takeover `[CB][KT]`. |
| **Ops Manager** | KPI owner | Friday demo: live threads, rescues count, SLA compliance, unit cost `[KT]`. |
| **TMS System** | System of record | NDR feed, pincode check, opt-out, payment link, writes; zero duplicate runs `[CB][KT]`. |
| **AI Agent** | Bounded chat engine | Intent/slot extraction on PII-redacted text; zero direct TMS writes or promises `[CB][KT]`. |

## 4. Current Workflow vs Proposed Workflow
**Current `[CB]`:** Failed attempt → courier NDR → spreadsheet export → sequential calls → ~35% reached (often late) → manual TMS updates.  
**Proposed:** (1) **Customer conversation** triggered ≤30 min post-NDR in detected language; max 1 reminder `[CB][KT]`. (2) **AI intent detection** classifies intent on PII-redacted text. (3) **Structured extraction** outputs typed fields (`day_offset`, `slot`, `line1`, `landmark`, `pincode`). (4) **Backend validation** enforces 0–3 day non-Sunday IST window, TMS pincode check, no-promise rules, and opt-out block. (5) **TMS action** runs idempotently (`Idempotency-Key`) under 30 req/min limit. (6) **Customer confirmation** sent *only after* TMS confirms write success. (7) **Human takeover** pauses AI via atomic ownership lock.

## 5. Key Findings from Pilot Data (Aggregate Only — see `docs/pilot_data_profile.md`)
- **NDR Events (`n=2,000`, 10 brands, 10 cities, 100% COD) `[DATA]`:** Unique AWBs/NDR IDs/10-digit phones; ₹1,852,500 COD (median ₹899). **50.75% (1,015)** are on **Attempt 2**. Reasons: `CUSTOMER_NOT_REACHABLE` (37.85%), `ADDRESS_ISSUE` (23.10%), `FUTURE_DELIVERY_REQUESTED` (13.50%), `CUSTOMER_REFUSED` (13.30%), `COD_NOT_READY` (12.25%).
- **Language gap `[DATA]`:** `preferred_language` is `null` in **30.65% (613)** and never `hinglish`—yet **29.33% (88/300)** of conversations are Hinglish (EN 31.33%, HI 23.00%, TA 16.33%). Dynamic detection is mandatory.
- **Address/date findings `[DATA]`:** All 2,000 pincodes are 6-digit, yet 176 (8.80%) show `Pincode mismatch` → TMS API check required. **0/2,000** `line1` strings contain landmarks; 32.70% are <15 chars. `attempted_at` includes Sundays (401 IST) → UTC→IST conversion and Sunday exclusion required.
- **Conversations (`n=300`, 5/10 brands) `[DATA]`:** Gold outcomes: `reattempt` 32.33%, `address_update` 18.33% (11 have 5-digit `must_reject_pincode`), `prepaid` 10.33%, `rto` 8.67%, `no_reply` 7.00% (0 turns), `close_politely` 6.67%, `redirect` 6.00%, `no_promise` 5.67% (16 discount, 1 refund), `opt_out` 5.00% (all contain `STOP`). Five NDR brands are absent from eval data.

## 6. Success Metrics
| Type | Metric | Target | Formula / Note |
| --- | --- | --- | --- |
| **Client** | First contact SLA | **≤30 min** `[CB]` | `first_outbound_at − attempted_at` |
| **Client** | Pilot-brand RTO *(4 wks)* | **31%→<24%** `[CB]` | `RTO / shipped COD` *(≠ 18% NDR rate)* |
| **Client** | Re-attempt success | **>70%** `[CB]` | `delivered / scheduled re-attempts` |
| **Client** | Median resolution | **<2 hrs** `[CB]` | Median(`resolved_at − attempted_at`) |
| **Client** | Cost / rescue | **≤₹10** `[KT]` | `(LLM+msg+infra)/rescued`; explain if >₹10 |
| **Proposed** | Contact / Response rate | Track | `reached/eligible` · `replied/contacted` |
| **Proposed** | Recovery / Handoff / Opt-out | Track | `rescued/eligible` · `ops/total` · `STOP/contacted` |
| **Proposed** | Failed TMS action rate | **<1%** | `failed writes post-retry / total writes` |

## 7. Scope and Non-Scope (5-Day Pilot)
- **Mandatory:** **M1** Discovery docs · **M2** Reliable TMS integration (poll+webhook, <30 req/min, retries, `Idempotency-Key`, pincode/opt-out) · **M3** Multilingual agent (EN/HI/Hinglish/TA, guardrails, 1 reminder) · **M4** Idempotent write-back + timeline · **M5** Ops console (live view, takeover, rescue/cost summary) · **M6** Safety/privacy (PII redaction, STOP block, gitignored raw data).
- **Good-to-have:** 300-case automated eval runner; brand filter dashboard; granular cost breakdown. **Bonus:** Multilingual opt-out phrases beyond `STOP`; remark-tailored openers; holiday calendar.
- **Non-scope:** Live WhatsApp/SMS onboarding (sandbox chat only), payment checkout (TMS link), voice/IVR, partial multi-item edits, refunds/discounts billing, 2,000-brand multi-tenancy, production HA/K8s.

## 8. Risks and Mitigations
| Risk | Impact | Initial Mitigation | Verify? |
| --- | --- | --- | --- |
| TMS downtime / slowness | Missed 30-min SLA | Async queue, poll catch-up, circuit breaker | Yes `[RM]` |
| HTTP 429 & 5xx | Dropped calls | Token bucket (<30 req/min) + backoff + jitter | Yes `[KT]` |
| Lost post-write response | Ghost state / dup | `Idempotency-Key` + state check before retry | Yes |
| Duplicate re-attempts | Courier penalties | DB unique `(ndr_id, action)` + idempotency key | Yes `[KT]` |
| Wrong AI intent | Bad RTO / missed save | Typed schema + backend rules + eval harness | Yes |
| Wrong language | Low reply rate | Per-turn script detection; ignore city guess | Yes |
| Invalid pincode | Rejected address/run | Format + mandatory TMS pincode API check | Yes `[KT]` |
| Customer abuse | Brand harm | Polite close, ops contact, no TMS write-back | No |
| Missed STOP | Legal breach `[CB][KT]` | Keyword+LLM check → TMS opt-out + DB block | Yes `[KT]` |
| PII leakage to LLM/logs | Legal breach `[CB][KT]` | Redact phone/name/address pre-LLM; scrub logs | Yes |
| Missed webhook | Dropped NDRs | Paginated poll (50/page) as source of truth | Yes `[KT]` |
| Duplicate NDR ingestion | Double outreach | Unique `ndr_id` constraint across sources | Yes |
| Human takeover conflict | Clashing replies | Atomic `owner=ai|human` lock pre-send | No |
| Reminder duplication | Customer spam | DB state cap: strictly 1 reminder `[KT]` | No |

## 9. Open Questions and Assumptions
**Open questions (verify against live TMS `/` docs or Dellivery—not guessed):** (1) Exact TMS endpoints, auth, webhook signature, and `Idempotency-Key` TTL `[KT][RM]`. (2) Attempt 2 vs 3 limits and city RTO cut-offs. (3) Official ops contact for `close_politely` and non-Sunday holidays. (4) Messaging cost/turn (WhatsApp vs SMS) for the ₹10 unit-cost model `[KT]`. (5) Brand-level >3-day hold exceptions and reminder delay timing.  
**Assumptions:** *Explicit:* 0–3 day non-Sunday window, 3 slots, max 1 reminder, no discounts/refunds/free delivery `[CB][KT]`. *Observed:* 10 pilot brands, 100% COD, 1 item/order, Attempt 1–2, 0 landmarks `[DATA]`. *Assumed:* Sandbox chat and single tenant via `POST /v1/sandbox/tenants` `[RM]`.
