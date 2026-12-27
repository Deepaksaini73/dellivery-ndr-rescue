# Phase 5.2B — Controlled Live TMS Write Verification Report

**Date:** 2026-12-26  
**Tenant:** `dellivery-ndr-rescue-phase52a` (prefix `t8c2b358`, dedicated synthetic sandbox)  
**Approval Gate:** `APPROVE PHASE 5.2B LIVE WRITES` received prior to execution  
**Total Live `POST` Writes Executed:** **`6`** (strictly capped at the 6 approved operations; **0** extra/duplicate writes)  
**Database Used for Action Lifecycle:** Disposable local PostgreSQL 18.4 (`alembic upgrade head` clean `0001 → 0007`; stopped & deleted after run)

---

## 1. Executive Outcome Table (Live Sandbox Evidence)

| Test ID | Operation | Masked AWB | Live TMS Before | Live TMS After (Fresh `GET`) | Local `ActionRequest` State | Verification | Overall Result |
| --- | --- | --- | --- | --- | --- | --- | :---: |
| `T1_REATTEMPT` | `reattempt` | `DLV8***007` | `status=NDR`, `next_attempt=null`, `tl=1` | `status=REATTEMPT_SCHEDULED`, `next_attempt={"date":"2026-12-28","slot":"morning"}`, `tl=2` (`["DELIVERY_FAILED","REATTEMPT_SCHEDULED"]`) | `SUCCEEDED` (`VERIFIED`), `attempt_count=1`, `hash=0e72139c4205` | Before/after `GET` + DB timeline `["ACTION_REVISION_CREATED","ACTION_SUCCEEDED","NDR_INGESTED"]` | **PASS** |
| `T2_ADDRESS` | `address_update` | `DLV8***013` | `status=NDR`, `has_landmark=false`, `city=Hyderabad`, `tl=1` | `status=NDR`, `has_landmark=true`, `city=Hyderabad`, `tl=2` (`["DELIVERY_FAILED","ADDRESS_UPDATED"]`) | `SUCCEEDED` (`VERIFIED`), `attempt_count=1`, `hash=ffac81f0e3fc` | Pre-write `PincodePolicy` + before/after `GET` + DB timeline | **PASS** |
| `T3_PREPAID` | `prepaid` | `DLV8***005` | `status=NDR`, `payment_mode=COD`, `has_payment_link=false`, `tl=1` | `status=NDR`, **`payment_mode=PREPAID_PENDING`**, **`has_payment_link=true`**, `tl=2` (`["DELIVERY_FAILED","PAYMENT_LINK_SENT"]`) | **`UNKNOWN` (`MISMATCH`, `payment_mode_mismatch`)**, `attempt_count=1`, `hash=cf7a8c38de7a` | Fail-closed verifier caught real contract mismatch *(see Section 2)* | **CONTRACT GAP FOUND** *(safe fail-closed)* |
| `T4_RTO` | `rto` | `DLV8***006` | `status=NDR`, `next_attempt=null`, `tl=1` | `status=RTO_CONFIRMED`, `next_attempt=null`, `tl=2` (`["DELIVERY_FAILED","RTO_CONFIRMED"]`) | `SUCCEEDED` (`VERIFIED`), `attempt_count=1`, `hash=1443a7280154` | Before/after `GET` + DB timeline | **PASS** |
| `T5_OPT_OUT` | `opt_out` | `DLV8***000` | `status=NDR`, `opted_out=false`, `tl=1` | `status=NDR`, `opted_out=true`, `tl=2` (`["DELIVERY_FAILED","CUSTOMER_OPTED_OUT"]`) | `SUCCEEDED` (`VERIFIED`), `attempt_count=1`, `hash=44136fa355b3`, `suppression_rows=1` | Before/after `GET` + DB `CustomerSuppression` + DB timeline | **PASS** |
| `T6_LOST_RESPONSE` | `reattempt` *(lost response)* | `DLV8***001` | `status=NDR`, `next_attempt=null`, `tl=1` | `status=REATTEMPT_SCHEDULED`, `next_attempt={"date":"2026-12-28","slot":"afternoon"}`, `tl=2` (`["DELIVERY_FAILED","REATTEMPT_SCHEDULED"]`) | `UNKNOWN` after drop; script aborted before `reconcile_claimed_action()` due to `assert len(claims)==1` *(2 due `UNKNOWN` rows existed: `T3` + `T6`)* | See [PHASE_5_2B_LOST_RESPONSE_REPORT.md](PHASE_5_2B_LOST_RESPONSE_REPORT.md) | **PARTIAL (live write + `UNKNOWN` + snapshot verifier passed; script `reconcile_claimed_action()` step interrupted by `T3`)** |

*(Raw API keys, full AWBs, payment URLs, customer names, phone numbers, and street addresses are intentionally omitted.)*

---

## 2. Critical Live Contract Discovery (`T3_PREPAID`)

- **Real TMS sandbox behavior:** After `POST /v1/shipments/{awb}/payment-mode {"mode": "prepaid"}`, the hosted TMS sets:
  - `payment_mode`: **`"PREPAID_PENDING"`** *(NOT `"prepaid"`!)*
  - `payment_link`: present (`has_payment_link=True`)
  - `timeline` event: **`"PAYMENT_LINK_SENT"`**
- **Current `semantic_verifier.py` behavior:** Expects `payment_mode == "prepaid"`.
- **What happened:** Instead of blindly trusting `HTTP 200` and claiming `SUCCEEDED`, our fail-closed semantic verifier rejected the unexpected value and transitioned `T3_PREPAID` safely to **`UNKNOWN` (`MISMATCH`, `payment_mode_mismatch`)** — **no retry occurred**.
- **Recommended follow-up (Phase 5.2B-R1, awaiting approval):** Update `semantic_verifier.py` to accept verified `"PREPAID_PENDING"` (when accompanied by a valid `payment_link` URL) — or confirm with Dellivery whether `"PREPAID_PENDING"` is the canonical pre-payment state prior to `"PREPAID"` settlement — and add regression tests. **No production code was changed in Phase 5.2B.**

---

## 3. Resilience & Rate-Limit Observations

- Requests paced at `2.5s` between live write sequences (well under the `26 rpm` internal limit).
- `0` `429` rate-limit responses observed.
- Transient upstream errors logged during read calls (`TMS request returned error status`) recovered transparently via `TMSClient` bounded retry.
- `T6`'s single dropped write logged `TMS request transport error` and was **not** retried (`RetryPolicy(max_attempts=1)` enforced).

---

## 4. Clearly Distinguished Verification Scope

- **Live TMS operations actually executed:** Exactly **6** `POST` writes (`T1`–`T6`) + read-only `GET` before/after snapshots and pincode checks on the Phase 5.2A synthetic tenant.
- **Local/mocked tests executed:** `244 passed, 1 warning in 7.32s` (`FOCUSED_52B_PYTEST_EXIT=0`, disposable PG 18.4).
- **Not run in Phase 5.2B:** Full 683-test PG18 suite (not re-run after Phase 5.1B-R1 since zero production code changed), live Gemini API calls, real WhatsApp sends, cloud deployment.
- **First inline script attempt:** Aborted with a local Python `SyntaxError` (`nonlocal` at module scope) **before** making any HTTP request (`0` writes sent in attempt 1).
