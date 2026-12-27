# Dellivery TMS Live Sandbox Contract (Phase 1.5)

**Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net`  
**Verified At:** `2026-12-22T09:26:40Z` (disposable synthetic tenants only via [scripts/verify_tms_sandbox.py](../scripts/verify_tms_sandbox.py))  
**Total Live Requests:** 23 (main contract probe) + 6 (address/pincode follow-up probe) = **29 requests** across 2 fresh disposable synthetic tenants · **0 rate-limit (`429`) events** · **0 secrets, keys, AWBs, URLs, or PII printed/stored**.

---

## 1. Verified Facts (Direct Live Sandbox Evidence)

### 1.1 Sandbox Bootstrap
- **`POST /v1/sandbox/tenants`** → `HTTP 201`, `application/json`:
  - `{"api_key": str, "ndr_events": int, "tenant_id": str}`
- **`POST /v1/sandbox/ndr`** → `HTTP 201`, `application/json`:
  - `{"address": {"city": str, "line1": str, "pincode": str}, "attempt_no": int, "attempted_at": str, "awb": str, "brand": str, "cod_amount": int, "courier_remark": str, "customer": {"name": str, "phone": str, "preferred_language": str}, "items": [{"name": str, "qty": int, "sku": str}], "ndr_id": str, "payment_mode": str, "reason_code": str}`

### 1.2 Read Endpoints
- **`GET /v1/ndr?status=open|closed&page=1&per_page=50`** → `HTTP 200`, `application/json`:
  - Envelope: `{"data": list[dict], "next_page": int | null, "page": int, "per_page": int, "total": int}`
  - Confirmed list key: **`"data"`**.
  - `per_page=1` with multiple open NDRs returned `next_page = 2` (`int`).
  - `status=closed` (empty) returned `data: []`, `next_page: null`.
  - `customer.preferred_language` observed as `null` on real sandbox records (consistent with Phase 0.1).
  - `?awb=<awb>` filter returned `data` length `1` matching the requested AWB, with `next_page: null` and an additional `status: str` field on the item.
- **`GET /v1/shipments/{awb}`** → `HTTP 200`, `application/json`:
  - Baseline: `{"address": {"city": str, "line1": str, "pincode": str}, "awb": str, "brand": str, "cod_amount": int, "next_attempt": {"date": str, "slot": str} | null, "opted_out": bool, "payment_mode": str, "status": str, "timeline": [{"at": str, "detail": str, "event": str}]}`
  - After `payment-mode` conversion: also includes `"payment_link": str(url)` (and timeline `detail` may hold a URL).
  - After `address` update (`HTTP 200`): `address` includes `"landmark": str`.
  - Unknown AWB: **`HTTP 404`**, `{"error": {"code": str, "message": str}}`.
- **`GET /v1/pincodes/{pincode}`** → **`HTTP 200`**, `application/json` (for valid, unserviceable, AND invalid 5-digit pincodes!):
  - Shape: `{"pincode": str, "serviceable": bool, "valid": bool}`
  - Serviceable valid pincode: `valid: true, serviceable: true`.
  - Unserviceable 6-digit pincode (`400001`, `999999`): `HTTP 200`, `serviceable: false` (`valid` is `bool`).
  - Invalid 5-digit pincode (`40002`): `HTTP 200`, `valid: false, serviceable: false`.

### 1.3 Write Endpoints
All successful writes returned **`HTTP 200`** (none returned `204`) with a shipment snapshot object:

- **`POST /v1/shipments/{awb}/reattempt`** → `HTTP 200`:
  - `{"address": {"city", "line1", "pincode"}, "awb", "next_attempt": {"date", "slot"}, "opted_out": bool, "payment_link": null, "payment_mode": str, "status": str}`
- **`POST /v1/shipments/{awb}/address`**:
  - Unserviceable pincode (`400001`): **`HTTP 422`**, `{"error": {"code": str, "message": str}}`.
  - Serviceable pincode (`serviceable: true, valid: true`): **`HTTP 200`**, `{"address": {"city", "landmark", "line1", "pincode"}, "awb", "next_attempt": null, "opted_out": bool, "payment_link": null, "payment_mode": str, "status": str}`.
- **`POST /v1/shipments/{awb}/payment-mode`** (`{"mode": "prepaid"}`) → `HTTP 200`:
  - Exact payment URL field name: **`payment_link`** (`str(url)`).
  - **Phase 5.2B live verification update (2026-12-26):** Live sandbox returned **`payment_mode: "PREPAID_PENDING"`** (NOT `"prepaid"`), valid HTTPS `payment_link` present, and timeline events `["DELIVERY_FAILED", "PAYMENT_LINK_SENT"]`.
  - **Semantics:** `"PREPAID_PENDING"` means the **payment link has been issued and payment is pending** — it does **NOT** prove that the customer has completed payment.
  - `semantic_verifier.py` (Phase 5.2B-R1) accepts exact `"prepaid"` OR exact `"PREPAID_PENDING"` with a safely parsed **HTTPS** `payment_link` (and `"PAYMENT_LINK_SENT"` / zero contradictions when timeline is present); missing, malformed (including invalid/non-positive ports as of Phase 5.2B-R2), or HTTP links return `UNVERIFIED`.
  - **Customer-flow mapping (Phase 5.2B-R2):** `ActionType.PREPAID` execution success keeps `ActionRequest.status = SUCCEEDED` (preventing duplicate link requests), while moving the conversation to **`WAITING_FOR_CUSTOMER`** with `resolved_at = NULL`, `payment_completed_verified = False`, pending-payment templates (`en`/`hi`/`hinglish`/`ta`), and redacted `[PAYMENT_LINK]` in `body_redacted`.
  - Shape: `{"address": ..., "awb", "next_attempt": null, "opted_out": bool, "payment_link": str(url), "payment_mode": "PREPAID_PENDING" | "prepaid", "status": str}`.
- **`POST /v1/shipments/{awb}/rto`** → `HTTP 200`:
  - Same shipment snapshot shape (`next_attempt: null`, `payment_link: null`).
  - Verified exact status transition via isolated 5-request synthetic probe (Phase 2.1): baseline `"NDR"` → write & follow-up `GET` **`"RTO_CONFIRMED"`**, `next_attempt: null`, timeline events `["DELIVERY_FAILED", "RTO_CONFIRMED"]`.
- **`POST /v1/shipments/{awb}/opt-out`** (`{}`) → `HTTP 200`:
  - Same shipment snapshot shape. Follow-up `GET /v1/shipments/{awb}` confirmed **`opted_out: true`**.

### 1.4 Standard Error Envelope
Observed identically on `404` and `422`:
```json
{ "error": { "code": "str", "message": "str" } }
```

---

## 2. Observed Behavior *(NOT Full Long-Term Guarantees)*

- **Short-window idempotency replay:** Repeating `POST /v1/shipments/{awb}/reattempt` immediately with the **same `Idempotency-Key` and identical body** returned `HTTP 200` with identical JSON (`same_status_as_initial: true`, `same_json_as_initial: true`).
- **Silent idempotency payload mismatch:** Repeating the same endpoint immediately with the **same `Idempotency-Key` and a DIFFERENT `slot`** returned **`HTTP 200` with the original cached response (`same_json_as_initial: true`)** — it did **NOT** reject with `409` or `422`.
  - **Architectural impact:** Callers MUST **never** reuse an `Idempotency-Key` for a different payload/revision, because the TMS will silently return the first action's cached response instead of failing loudly.
- **Reattempt rescheduling (new key):** Posting a second `reattempt` with a **new `Idempotency-Key`** and a different valid IST date/slot returned `HTTP 200`, updated `next_attempt`/`status`, and resulted in `timeline` length **`1 → 3`** (1 baseline + 1 initial reattempt + 1 reschedule — zero duplicate entry from replay or mismatch).
- **Opt-out after RTO:** Calling `opt-out` on a disposable shipment already marked `RTO` succeeded with `HTTP 200` and set `opted_out: true`.

---

## 3. Unverified Assumptions (`[UNVERIFIED]`)

- **Long-term `Idempotency-Key` TTL / retention** (short-window check cannot prove hours/days retention; **do NOT claim end-to-end exactly-once guarantees**).
- **Concurrent duplicate in-flight requests** with the same `Idempotency-Key` (sequential replay only was tested).
- **Live `429` response body & `Retry-After` format** (numeric seconds vs HTTP-date — no `429` occurred during the 29 bounded requests).
- **Intermittent `5xx` error body shape.**
- **Webhook registration (`POST /v1/webhooks`), delivery payload schema, and signing/HMAC headers.**
- **Write ordering restrictions** (e.g., whether `reattempt` or `address` is rejected after `rto` or `opt-out`, or whether `note`/`reason` are required or length-bounded).
- **Whether `POST /v1/shipments/{awb}/address` allows modifying an address after a prior `reattempt`.** *(Note: Probe 1 hit `422` using unserviceable `400001`; Probe 2 succeeded with `200` on a fresh NDR using a serviceable pincode.)*
- **Non-Sunday holiday rules** and exact `cod_amount` / `attempt_no` cutoff behavior.

---

## 4. Known Limitations

- Sandbox data behaves as a mock TMS (for instance, `400001` returned `serviceable: false` even though it is a real Mumbai pincode). Always check `GET /v1/pincodes/{pincode}` (`valid` **and** `serviceable`) rather than hardcoding pincode lists.
- `GET /v1/pincodes/{pincode}` returns `HTTP 200` even for invalid/unserviceable pincodes, so callers must inspect the `valid` and `serviceable` booleans (in addition to local 6-digit validation, which saves 30 rpm quota).
- Pincode 24h caching and cross-process DB-backed rate limiting are deferred to Phase 2.
