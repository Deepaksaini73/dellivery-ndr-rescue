# Phase 1.4 — TMS Write Operations (Completed)

**Status:** Implemented & unit-tested offline using `httpx.MockTransport` · **Phase 2 / Orchestration Not Started**  
**Scope:** Idempotent write-operation domain service for all five documented Dellivery TMS write endpoints, built exclusively on top of the Phase 1.1/1.2 `TMSClient`. Zero second HTTP client, zero orchestration, zero worker, zero Gemini, zero webhook, zero evaluator, and zero frontend changes.

---

## 1. Write Service Architecture

Implemented under `backend/app/services/tms/`:

- [write_models.py](../backend/app/services/tms/write_models.py) — Local input validators (`validate_idempotency_key`, `validate_reattempt_date`), request models (`TMSReattemptRequest`, `TMSAddressUpdateRequest`, `TMSPaymentModeRequest`, `TMSRtoRequest`, `TMSOptOutRequest`), and `TMSWriteResponse`.
- [writes.py](../backend/app/services/tms/writes.py) — `TMSWriteService(client: TMSClient, *, utc_clock=None)` delegating exclusively to `TMSClient.request("POST", ...)`.
- [\_\_init\_\_.py](../backend/app/services/tms/__init__.py) — Exports all 57 public symbols across Phases 1.1–1.4.

**Reuse guarantee:** Reuses `TMSClient` (Bearer auth, rate limiting 26 req/60s/key, bounded retries, `Retry-After`, timeout bounds, path sanitization) and `read_models.py` validators (`validate_awb`, `validate_pincode`) without duplicating any infrastructure logic.

---

## 2. Implemented Write Operations

| Operation | Method | Endpoint | Documented JSON Body | Local Validation |
| --- | --- | --- | --- | --- |
| Reattempt scheduling | `schedule_reattempt(awb, request, *, idempotency_key)` | `POST /v1/shipments/{awb}/reattempt` | `{"date": "YYYY-MM-DD", "slot", "note"?}` | IST today..+3 days, **no Sunday**, `slot ∈ {morning, afternoon, evening}`, non-blank optional `note` (`<= 256`), rejects `datetime` objects |
| Address update | `update_address(awb, request, *, idempotency_key)` | `POST /v1/shipments/{awb}/address` | `{"line1", "landmark", "city", "pincode"}` | Non-blank `line1` (`<= 256`), `landmark` (`<= 128`), `city` (`<= 100`), ASCII 6-digit `pincode` *(caller must verify TMS serviceability via `TMSReadService.check_pincode()` first)* |
| COD → Prepaid | `convert_to_prepaid(awb, request=None, *, idempotency_key)` | `POST /v1/shipments/{awb}/payment-mode` | `{"mode": "prepaid"}` | Strictly `mode == "prepaid"`; **never fabricates a payment URL** |
| Mark RTO | `mark_rto(awb, request, *, idempotency_key)` | `POST /v1/shipments/{awb}/rto` | `{"reason"}` | Non-blank `reason` (`<= 256`) |
| Opt-out | `opt_out(awb, *, idempotency_key)` | `POST /v1/shipments/{awb}/opt-out` | `{}` | Valid AWB + persistent `Idempotency-Key` |

All five methods validate `awb` via `validate_awb()` (URL-encoded via `quote(..., safe="")`) and require a caller-supplied, non-blank, control-char-free `idempotency_key` (`<= 128` chars).

---

## 3. Write-Safety, Idempotency & Ambiguous Timeout Policy

- **Caller-owned persistent `Idempotency-Key`:** `TMSWriteService` **never** auto-generates random idempotency keys. Callers must persist the key (e.g., on `action_requests.idempotency_key`) and reuse it across retries and reconciliation.
- **Explicit Phase 1.2 retry flags on every POST:**
  - `retry_safe=True`
  - `idempotency_key=clean_key`
  - **`retry_on_ambiguous_timeout=False`** (always!)
- **Outcome guarantees:**
  - Pre-send/transient `5xx`/`429` errors retry cleanly using the **exact same `Idempotency-Key` and deep-copied JSON body**.
  - Post-send ambiguous timeouts/drops (`ReadTimeout`, `WriteTimeout`, `PoolTimeout`, `asyncio.TimeoutError`, `RemoteProtocolError`) propagate immediately with `ambiguous=True` so the future Action Executor marks the action `UNKNOWN` and reconciles via `GET /v1/shipments/{awb}` or safe replay with the exact same key.
  - Permanent `4xx` (`400`, `401`, `403`, `404`) fail immediately on attempt 1.
- **Timezone safety (Windows-compatible):** Uses stdlib `timezone(timedelta(hours=5, minutes=30), name="IST")` (zero external `tzdata` dependency) and injectable `utc_clock` for deterministic testing across UTC/IST midnight crossovers.

---

## 4. Response Handling & Privacy Protections

- **No fabricated response fields:** `TMSWriteResponse(operation, requested_awb, payload, http_no_content)` accepts either a JSON `dict` (preserved verbatim) or HTTP `204 No Content` (`payload=None`, `http_no_content=True`). Non-`dict` non-`None` payloads (e.g., a bare JSON list) raise `TMSResponseError(upstream_status=200)`.
- **PII-safe `repr()` and errors:** Sensitive fields (`line1`, `landmark`, `city`, `pincode`, `note`, `reason`) use `Field(repr=False)` so accidental model reprs in tracebacks cannot expose customer data. Validation errors never echo raw field values or idempotency keys.
- **Zero-PII/zero-secret service logging:** `TMSWriteService` logs only `operation`, `outcome` (`"ok"` / `"ok_no_content"`), and `has_payload` (`bool`) — never AWBs, pincodes, addresses, notes, reasons, `Idempotency-Key`, API keys, or response bodies.

---

## 5. Test Coverage & Exact Results

Implemented in [test_tms_writes.py](../backend/tests/test_tms_writes.py) using `httpx.MockTransport`, fixed UTC clocks, fake monotonic clocks/sleepers, and strictly synthetic identifiers/data (zero live TMS calls).

- **Import check:** `import app.main, app.services.tms` → **`IMPORT OK 57`**
- **Full backend suite (`pytest -v`):** **`183 passed, 8 skipped, 1 warning in 7.16s`**
  - `tests/test_db_models.py`: 10 passed
  - `tests/test_db_postgres_constraints.py`: 8 skipped *(live PostgreSQL server not running during this offline run)*
  - `tests/test_health.py`: 5 passed
  - `tests/test_schemas.py`: 5 passed
  - `tests/test_security.py`: 10 passed
  - `tests/test_tms_client.py`: 55 passed
  - `tests/test_tms_reads.py`: 50 passed
  - `tests/test_tms_resilience.py`: 28 passed
  - `tests/test_tms_writes.py`: **20 passed** *(reattempt w/ and w/o note, IST midnight/Sunday crossover & +3 day window, `datetime` rejection, invalid slot, address validation & `repr()` masking, prepaid w/o fabricated URL & w/ upstream URL, RTO & opt-out incl. `204`, invalid AWB/idempotency key zero-HTTP rejection, `503` retry reusing identical key & payload, ambiguous `ReadTimeout` no auto-retry, unexpected `list` response error, `400/401/403/404/429/500` error preservation, and zero-PII/zero-secret logging)*
- **Pre-existing non-blocking warning:** `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`

---

## 6. Known Limitations & `[VERIFY]` Items

- Live authenticated write response JSON shapes (`200` vs `201` vs `204`, exact `payment-mode` URL field name, required/optional `note`/`reason` lengths) remain `[VERIFY]`.
- TMS sandbox `Idempotency-Key` TTL, replay status codes, and payload-mismatch semantics remain `[VERIFY]` (do **not** claim end-to-end TMS exactly-once guarantees yet).
- Whether TMS permits modifying a previously succeeded reattempt or address (`revision_no + 1`) remains `[VERIFY]`.
- Pincode serviceability check (`TMSReadService.check_pincode()`) is intentionally **not** auto-invoked inside `update_address()` — orchestration belongs in the future Business Rules / Executor layer.
- Transport-layer `TMSClient` logs still include sanitized AWB path segments (never customer name/phone/address/body/key), matching Phase 1.3's accepted hardening item.
- All tests ran offline with mocked transports; no live TMS sandbox writes were executed.

---

## 7. Next Phase Boundary

Phase 1 (TMS Integration Layer: 1.1 client, 1.2 resilience, 1.3 reads, 1.4 writes) is now implemented and tested offline. Awaiting explicit review/approval before proceeding to the next phase (live TMS verification / Phase 2 persistence & orchestration).
