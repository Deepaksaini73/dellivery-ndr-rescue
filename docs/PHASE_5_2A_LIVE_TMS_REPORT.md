# Phase 5.2A — Live TMS Sandbox Connectivity & Read-Only Verification Report

**Date:** 2026-12-26  
**Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net`  
**Tenant Name:** `dellivery-ndr-rescue-phase52a` *(single provisioning request; `api_key` stored strictly in gitignored `data/private/phase52a_sandbox_credentials.json` — never printed, logged, committed, or archived)*  
**Shipment Writes Executed:** **`0` (ZERO)**

---

## 1. Tenant Creation Result

- **Request:** Single `POST /v1/sandbox/tenants` with `{"name": "dellivery-ndr-rescue-phase52a"}` (no blind retries).
- **HTTP Status:** **`201 Created`**
- **Seeded NDR Events:** **`2,000`**
- **Credential Storage:** Saved exclusively to `data/private/phase52a_sandbox_credentials.json` (verified excluded by `.gitignore` rule `data/private/` and excluded from review ZIP). `api_key` length `40` chars; **zero** characters printed or persisted in reports/code/logs.

## 2. Authentication Result

- **Header verified against live docs (`GET /`):** `Authorization: Bearer <key>`.
- **Outcome:** Succeeded across all authenticated read-only requests and `POST /api/eval/conversations`.

## 3. Read-Only NDR Retrieval Result

- **Open NDR Page 1 (`GET /v1/ndr?status=open&page=1&per_page=50`):** `HTTP 200`, `count=50`, `next_page=2`, `total=2000`.
  - Envelope keys: `['data', 'next_page', 'page', 'per_page', 'total']`.
  - Item keys: `['address', 'attempt_no', 'attempted_at', 'awb', 'brand', 'cod_amount', 'courier_remark', 'customer', 'items', 'ndr_id', 'payment_mode', 'reason_code']`.
- **Closed NDR List (`GET /v1/ndr?status=closed&page=1&per_page=50`):** `HTTP 200`, `count=0`, `next_page=null`, `total=0`.
- **Reason codes observed across 100 sampled open NDRs (pages 1–2):** `CUSTOMER_NOT_REACHABLE` (42), `ADDRESS_ISSUE` (19), `FUTURE_DELIVERY_REQUESTED` (18), `CUSTOMER_REFUSED` (13), `COD_NOT_READY` (8) — **all 5** match existing application logic.
- **Languages observed across 100 sampled open NDRs:** `MISSING` (34), `hi` (28), `en` (26), `ta` (12).

## 4. Pagination Result

- **Open NDR Page 2 (`GET /v1/ndr?status=open&page=2&per_page=50`):** `HTTP 200`, `count=50`, `next_page=3`.
- **AWB overlap between Page 1 and Page 2:** **`0`** (clean pagination; does not silently stop early).

## 5. Shipment Detail Result (5 Distinct Live Shipments)

All 5 inspected via `TMSReadService.get_shipment()` returned `HTTP 200`, `awb_exact_match=True`, `status='NDR'`, `payment_mode='COD'`, `opted_out=False`, `next_attempt=null`, `timeline_len=1`, `has_line1=True`, `has_landmark=False`.

- Payload keys: `['address', 'awb', 'brand', 'cod_amount', 'next_attempt', 'opted_out', 'payment_mode', 'status', 'timeline']`.
- No fields invented by the application.

## 6. Pincode Validation Result (via `PincodePolicy`)

| Input Category | HTTP Called? | `allowed` | `status` | `reason_code` | `valid` | `serviceable` |
| --- | :---: | :---: | --- | --- | :---: | :---: |
| 3 real sandbox shipment pincodes | Yes (3 GETs) | `True` | `ALLOWED` | `pincode_serviceable` | `True` | `True` |
| `400001` *(known sandbox quirk)* | Yes (1 GET) | `False` | `POLICY_REJECTED` | `unserviceable_pincode` | `True` | `False` |
| `40002` *(invalid 5-digit)* | **No (blocked locally)** | `False` | `VALIDATION_ERROR` | `invalid_pincode_format` | `False` | `None` |

Confirms both `valid=True` **and** `serviceable=True` are required before an address update can proceed.

## 7. Evaluator Endpoint Result (Disposable Local PG 18.4 + Real Sandbox Tenant)

Tested via `TestClient(create_app())` with a `ReadOnlyGuardClient` (blocks any non-GET/HEAD/OPTIONS TMS request) and a read-only `FakeAIExtractor` returning `AIIntent.SHIPMENT_QUESTION` (zero Gemini calls):

- **`POST /api/eval/conversations`** (`awb` = real `ADDRESS_ISSUE` candidate, real `tms_api_key`):
  - **`HTTP 200`**, exact keys `['conversation_id', 'messages']`, `MSG_COUNT=1`.
  - Real TMS call executed: `GET /v1/ndr?status=open&awb=...` → **`HTTP 200` (`268ms`)** (zero mock TMS!).
  - DB check: `EVAL_KEY_ENCRYPTED=True` (`v1:...`), `RAW_KEY_IN_DB=False`.
- **`POST /api/eval/conversations/{id}/messages`** (`"What options do I have for this delivery?"`):
  - **`HTTP 200`**, exact keys `['messages']`, `MSG_COUNT=1`.
  - DB check: `ACTION_REQUESTS=0`, `MESSAGES_STORED=3`, `RAW_KEY_IN_MSGS=False`, `WRITE_ATTEMPTS=0`.
- **Diagnostic catch:** Our first inline test wrapper omitted `RetryPolicy(max_attempts=1)`, and `ActionExecutor`'s guard correctly refused it with `tms_configuration_error`. Verified that production `backend/app/api/deps.py:get_tms_client_builder()` **already** enforces `RetryPolicy(max_attempts=1)`.

## 8. TMS Client Compatibility Findings

- Actual TMS implementation path in repo: **`backend/app/services/tms/`** *(not `backend/app/integrations/tms/`)*.
- Base URL matches hosted docs: `https://d2fx6o52qv8n2b.cloudfront.net`.
- Auth header matches hosted docs: `Authorization: Bearer <key>`.
- Timeouts bounded: connect `3s`, read `12s`, total `15s`.
- Rate limiter configured: rolling-window `26 req / 60s / key` (below `30 rpm` hosted limit).
- Path redaction active in logs (`GET /v1/pincodes/{pincode}` — zero raw AWBs/pincodes printed).

## 9. Rate-Limit & Resilience Observations

- Total logical live requests: **15** (`1` docs `GET /`, `1` tenant `POST`, `12` read-only Step B calls, `1` Step D `GET /v1/ndr?awb=...`).
- **0** `429` responses triggered.
- **2** transient upstream error logs (`TMS request returned error status`) occurred during Step B and were transparently recovered by `TMSClient` bounded retries with zero failed logical operations.
- `scripts/verify_tms_sandbox.py` was **NOT** run in `--confirm-live` mode because inspecting it confirmed it performs sandbox writes (`POST /v1/sandbox/ndr`, `reattempt`, etc.).

## 10. Lost-Response / `UNKNOWN` Test Feasibility (Phase 5.2B Design)

- The hosted sandbox exposes **no** fault-injection endpoint to commit a write server-side while dropping the response.
- **Feasible in Phase 5.2B:** Wrap `TMSClient`'s `httpx` transport in a test-only **client-side response-dropper** for **one** dedicated sandbox shipment: forward the real `POST /v1/shipments/{awb}/reattempt` once, discard the returned `HTTP 200` locally to raise `TMSTimeoutError(ambiguous=True)`, confirm `ActionExecutor` transitions the DB row to **`UNKNOWN`** (without retrying the write!), then run `ActionReconciler` to fetch the **real** `GET /v1/shipments/{awb}` snapshot and transition to **`SUCCEEDED` (`RECONCILED_FROM_READ`)**.
- **Cannot be verified on hosted sandbox:** Long-term `Idempotency-Key` TTL/retention (hours/days) and origin-side network partition behavior.

## 11. Phase 5.2B Candidate Shipment Matrix *(Sanitized Refs — NO Writes Executed)*

| Intended Action | Masked AWB | NDR Reason | City | Attempt | Pref Lang | Status / Mode | COD (₹) | Preconditions & Notes |
| --- | --- | --- | --- | :---: | :---: | :---: | :---: | --- |
| **1. Reattempt** | `DLV8***007` | `FUTURE_DELIVERY_REQUESTED` | Coimbatore | 2 | `ta` | `NDR` / `COD` | 1,649 | `opted_out=False`, `next_attempt=null`. *Note: `preferred_language=ta`; send English turn OR select an `en`/`hi` NDR if testing auto-language greeting.* |
| **2. Address update** | `DLV8***013` | `ADDRESS_ISSUE` | Hyderabad | 1 | `en` | `NDR` / `COD` | 349 | `opted_out=False`, `has_landmark=False`; shipment pincode already verified **`valid=True, serviceable=True`**. Use a safe synthetic landmark + verified serviceable pincode. |
| **3. Prepaid conversion** | `DLV8***005` | `COD_NOT_READY` | Jaipur | 2 | `hi` | `NDR` / `COD` | 549 | `opted_out=False`, `payment_mode='COD'`. Expect `payment_mode='prepaid'` + real `payment_link` URL (do NOT print raw URL). |
| **4. RTO** | `DLV8***006` | `CUSTOMER_REFUSED` | Pune | 2 | `MISSING` | `NDR` / `COD` | 649 | `opted_out=False`, `next_attempt=null`. Expect `status='RTO_CONFIRMED'` + `next_attempt=null`. |
| **5. STOP / Opt-out** | `DLV8***000` | `CUSTOMER_NOT_REACHABLE` | Mumbai | 2 | `MISSING` | `NDR` / `COD` | 399 | `opted_out=False`, `next_attempt=null`. Expect `opted_out=True` + DB suppression + blocked subsequent send. |

*(Full AWBs are held strictly in gitignored `data/private/phase52a_readonly_probe.json`.)*

## 12. Security & Privacy Verification

- Zero API keys, Bearer tokens, raw AWBs, phone numbers, customer names, or street addresses appear in this report, stdout logs, or review ZIP.
- `data/private/` verified in `.gitignore`.
- No `.env` or `.env.*` files read or archived.

## 13. Known Failures & Limitations

- Real Gemini extraction was **not** invoked in Step D (used read-only `FakeAIExtractor` returning `SHIPMENT_QUESTION`).
- Live `429 Retry-After` header shape, `5xx` body shape, webhook registration/signing, and long-term idempotency TTL remain `[UNVERIFIED]`.
- `backend/app/services/tms/` hosts the TMS client (no `backend/app/integrations/tms/` directory exists).

## 14. Explicit Write-Safety Statement

**No shipment write operations (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`, or webhook registration) were executed during Phase 5.2A.**
