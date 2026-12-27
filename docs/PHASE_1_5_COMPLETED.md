# Phase 1.5 — Transport Log Hardening & Live TMS Contract Verification (Completed)

**Status:** Implemented, offline suite green, live synthetic sandbox verification completed · **Phase 2 Not Started**  
**Scope:** Centralized path redaction in `TMSClient`, opt-in synthetic sandbox verifier script, live contract documentation, and minimal evidence-backed model refinements. Zero orchestration, Action Executor, Gemini, worker, webhook, evaluator, frontend, or DB schema changes.

---

## 1. Workstream 1 — Transport Log Hardening

- Added `_redact_path_for_log(path: str) -> str` in [client.py](../backend/app/services/tms/client.py) and applied it centrally in `TMSClient._log_event()`:
  - `/v1/shipments/<awb>` → `/v1/shipments/{awb}`
  - `/v1/shipments/<awb>/<known-action>` → `/v1/shipments/{awb}/{action}` (allowlisted: `reattempt`, `address`, `payment-mode`, `rto`, `opt-out`; unknown actions → `{action}`)
  - `/v1/pincodes/<pincode>` → `/v1/pincodes/{pincode}`
  - Static routes (`/v1/ndr`, `/v1/webhooks`, `/v1/sandbox/tenants`, `/v1/sandbox/ndr`) preserved verbatim
  - Unknown routes → `/[redacted]`
- Updated regression tests across [test_tms_client.py](../backend/tests/test_tms_client.py), [test_tms_reads.py](../backend/tests/test_tms_reads.py), and [test_tms_writes.py](../backend/tests/test_tms_writes.py) proving raw AWBs, pincodes, dynamic action names, and unknown path segments **never** appear in any `app.services.tms.*` log record.
- Also fixed `test_transport_logging_redacts_awb_pincode_and_unknown_paths` to use an isolated `KeyedRateLimiterRegistry()` after cumulative requests across `test_tms_client.py` legitimately tripped the shared 26 req/60s default rate limiter.
- Added `repr=False` to `TMSWriteResponse.requested_awb` and `TMSWriteResponse.payload` in [write_models.py](../backend/app/services/tms/write_models.py) after a new regression assertion caught `payload` appearing in `repr(r2)`.

---

## 2. Workstream 2 — Live Synthetic Sandbox Verification

- Created opt-in script [scripts/verify_tms_sandbox.py](../scripts/verify_tms_sandbox.py):
  - Requires `--confirm-live`; never imported by app or pytest.
  - Bootstrapped fresh disposable synthetic tenants (`POST /v1/sandbox/tenants`) and operated exclusively on synthetic NDRs (`POST /v1/sandbox/ndr`).
  - Reused the Phase 1.2 `RollingWindowRateLimiter` (`26 req / 60s / key`) and `parse_retry_after()`.
  - Printed **schema shapes only** (keys, types, status codes, safe booleans/counts) — zero API keys, AWBs, NDR IDs, `Idempotency-Key` values, URLs, customer values, or raw bodies.
- Executed **29 live requests total** (23 main contract probe + 6 address/pincode follow-up probe), **0 `429` events**.
- Full findings documented in [docs/TMS_LIVE_CONTRACT.md](TMS_LIVE_CONTRACT.md).

### Key Live Discoveries
1. `GET /v1/ndr` confirmed envelope `{"data": [...], "next_page": int | null, "page": int, "per_page": int, "total": int}` (`customer.preferred_language` nullable; `?awb=` filter returns exact match + `status`).
2. `GET /v1/pincodes/{pincode}` always returns `HTTP 200` with `{"pincode": str, "serviceable": bool, "valid": bool}` — even for unserviceable 6-digit (`400001`, `999999`) and invalid 5-digit (`40002`) pincodes!
3. `POST /v1/shipments/{awb}/address` returns `HTTP 422` (`{"error": {"code", "message"}}`) for unserviceable pincode and `HTTP 200` for serviceable pincode.
4. `POST /v1/shipments/{awb}/payment-mode` returns `HTTP 200` with exact URL field **`payment_link`**.
5. **Idempotency mismatch is silent (`HTTP 200`):** Replaying the same `Idempotency-Key` with a **different `slot`** returned the original cached `HTTP 200` response rather than `409`/`422`. Callers must strictly separate revisioned keys (`business_intent_id` / `revision_no`).
6. Rescheduling with a **new `Idempotency-Key`** succeeded (`HTTP 200`, `timeline_len: 1 → 3`, zero duplicate entries from replay/mismatch).
7. `POST /v1/shipments/{awb}/opt-out` returned `HTTP 200` and set `opted_out: true` on the shipment.

---

## 3. Evidence-Backed Model Refinements

Kept minimal and strictly backwards-compatible (preserving all upstream fields):

- [read_models.py](../backend/app/services/tms/read_models.py): Placed `"data"` first in `NDR_LIST_ENVELOPE_KEYS = ("data", "items", "results", "ndrs")`; added optional `valid: bool | None = None` to `TMSPincodeResponse`.
- [reads.py](../backend/app/services/tms/reads.py): Validated `valid` as `bool` only when present on pincode responses.
- [write_models.py](../backend/app/services/tms/write_models.py) & [writes.py](../backend/app/services/tms/writes.py): Added optional `payment_link: str | None = Field(default=None, repr=False)` on `TMSWriteResponse`, populated **only** when `operation == "payment_mode"` and upstream returns a real `http://`/`https://` value under `"payment_link"`.

---

## 4. Exact Offline Verification Results

- **Import check:** `import app.main, app.services.tms` → **`IMPORT OK 57`**
- **Full backend suite (`pytest -v`):** **`185 passed, 8 skipped, 1 warning in 2.05s`**
  - `tests/test_db_models.py`: 10 passed
  - `tests/test_db_postgres_constraints.py`: 8 skipped *(live PostgreSQL not running)*
  - `tests/test_health.py`: 5 passed
  - `tests/test_schemas.py`: 5 passed
  - `tests/test_security.py`: 10 passed
  - `tests/test_tms_client.py`: 56 passed
  - `tests/test_tms_reads.py`: 51 passed
  - `tests/test_tms_resilience.py`: 28 passed
  - `tests/test_tms_writes.py`: 20 passed
- **Pre-existing non-blocking warning:** `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`

---

## 5. Phase 2 Handoff Requirements (Carried Forward)

1. **Action Executor `UNKNOWN` reconciliation:** Preserve `ambiguous=True` handling (`TMSTimeoutError` / `TMSConnectionError`), transition actions to `UNKNOWN`, and reconcile via `GET /v1/shipments/{awb}` or safe replay with the **exact same `Idempotency-Key`**. Never mint a new key on ambiguity.
2. **Never reuse `Idempotency-Key` across different payloads:** Because live TMS silently returns the first cached `HTTP 200` on mismatch, enforce strict 1:1 binding between `idempotency_key` and canonical payload revision.
3. **Check BOTH `valid` and `serviceable` on `GET /v1/pincodes/{pincode}`** (and keep local 6-digit validation to save 30 rpm quota).
4. **Live `429 Retry-After` header format & long-term idempotency TTL** remain `[UNVERIFIED]`; keep Phase 1.2's numeric + HTTP-date parser and bounded backoff active.
5. **Phase 2 items still deferred:** Live Supabase migration, DB-backed cross-process rate limiting (if `api` and `worker` share a key), 24h pincode cache, ingestion, orchestration, Gemini, worker, webhooks, evaluator endpoints, and frontend.
