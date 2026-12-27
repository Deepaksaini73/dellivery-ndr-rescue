# Phase 1.3 — TMS Read Operations (Completed)

**Status:** Implemented & unit-tested offline using `httpx.MockTransport` · **Phase 1.4 Not Started**  
**Scope:** Read-only domain service (`GET /v1/ndr`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`) built exclusively on top of the Phase 1.1/1.2 `TMSClient`. Zero write operations, zero second HTTP client, zero DB schema changes.

---

## 1. Read Service Architecture

Implemented under `backend/app/services/tms/`:

- [read_models.py](../backend/app/services/tms/read_models.py) — Local input validators (`validate_awb`, `validate_pincode`, `validate_max_pages`, `TMSNdrQuery`) and domain response models (`TMSNdrItem`, `TMSNdrPage`, `TMSNdrDiscoveryResult`, `TMSShipmentResponse`, `TMSPincodeResponse`).
- [reads.py](../backend/app/services/tms/reads.py) — `TMSReadService(client: TMSClient)` implementing all read operations using `self._client.request("GET", ...)`.
- [\_\_init\_\_.py](../backend/app/services/tms/__init__.py) — Exports all 42 public symbols across Phases 1.1–1.3.

**Reuse guarantee:** `TMSReadService` contains **no** `httpx.AsyncClient`, **no** Bearer-token header logic, **no** rate limiter, and **no** retry loop. Every network call flows directly through `TMSClient.request("GET", ...)`, preserving Phase 1.2 rolling-window rate limiting (26 req/60s/key), bounded retries with exponential backoff + jitter, `Retry-After` handling, timeout bounds, and safe logging.

---

## 2. Implemented Operations

| Operation | Method | Upstream Endpoint | Input Validation | Return Type |
| --- | --- | --- | --- | --- |
| Single-page NDR fetch | `fetch_ndr_page(query)` | `GET /v1/ndr` | `TMSNdrQuery` (`status`, `page >= 1`, `1 <= per_page <= 100`, optional `awb`) | `TMSNdrPage` |
| Bounded NDR discovery | `discover_ndrs(status, start_page, per_page, awb, max_pages=2)` | `GET /v1/ndr` | Same as above + `1 <= max_pages <= 2` | `TMSNdrDiscoveryResult` |
| Shipment details | `get_shipment(awb)` | `GET /v1/shipments/{awb}` | `validate_awb()` (`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`, URL-encoded via `quote(..., safe="")`) | `TMSShipmentResponse` |
| Pincode serviceability | `check_pincode(pincode)` | `GET /v1/pincodes/{pincode}` | `validate_pincode()` (exact 6 ASCII digits `^[0-9]{6}$`) | `TMSPincodeResponse` |

---

## 3. Request & Response Flow

1. **Local input validation** rejects invalid `status`, booleans/out-of-range pagination, `max_pages > 2`, malformed AWBs, and invalid pincodes (e.g., 5-digit `must_reject_pincode` inputs, Devanagari digits, path separators) with `ValueError` / Pydantic `ValidationError` **before** issuing any HTTP request or echoing raw customer input.
2. **Transport execution** runs through `TMSClient.request("GET", ...)` (path sanitization, Bearer auth, rate limiter, retries for `429`/`5xx`/connect/timeout, HTTP status classification, JSON parsing, non-`dict`/`list` rejection).
3. **Domain validation** in `reads.py` parses the decoded JSON payload without discarding upstream fields:
   - `GET /v1/ndr`: accepts a `dict` containing a recognized list envelope key (`items`, `data`, `results`, or `ndrs`) plus optional `next_page` (`int >= 1` or `null`), **or** a bare JSON `list` of `dict`s (`next_page=None`). Every element must be a `dict`.
   - `GET /v1/shipments/{awb}`: must be a non-empty `dict`; if top-level `awb` is present (and non-`null`), validates non-blank `str`.
   - `GET /v1/pincodes/{pincode}`: must be a non-empty `dict`; if top-level `pincode` is present, validates non-blank `str`; if top-level `serviceable` is present, validates `bool`.
4. **Full upstream preservation:** All NDR record keys (`TMSNdrItem` with `extra="allow"`), envelope fields (`raw_envelope`), shipment payloads (`payload`), and pincode payloads (`payload`) are preserved verbatim for later orchestration.
5. **Safe service-layer logging:** Logs emit operational summaries only (`operation`, `status_filter`, `has_awb_filter`, `page`, `pages_fetched`, `item_count`, `has_more`, `truncated`, `serviceable`, `has_awb_field`) — never raw AWBs, pincodes, customer names, phone numbers, addresses, API keys, or response bodies.

---

## 4. Pagination Behavior

- **Hard two-page discovery cap:** `MAX_DISCOVERY_PAGES = 2` (default `max_pages = 2`). Passing `max_pages < 1`, `max_pages > 2`, or a `bool` raises `ValueError`.
- **Null / omitted `next_page`:** Stops immediately after the current page (`has_more=False`, `truncated=False`).
- **Empty results:** Returns `items=()`, `pages_fetched=1`, `has_more=False`, `truncated=False`.
- **Active `next_page` beyond page 2:** Stops after 2 HTTP requests and returns `pages_fetched=2`, `next_page=3`, `has_more=True`, `truncated=True` so callers know more pages remain.
- **Invalid `next_page` or pagination loop:** Non-integer / `bool` / `< 1` `next_page` values, or `next_page <= current_page`, raise `TMSResponseError(upstream_status=200)`.

---

## 5. Validation Strategy & Documented `[VERIFY]` Assumptions

Transport-level validation (`TMSClient`) and domain-level validation (`reads.py` / `read_models.py`) are cleanly separated:

- **Confirmed from TMS docs (`ARCHITECTURE.md` §9.1):** endpoint paths, query params (`status=open|closed`, `page`, `per_page`, `awb`), and `next_page: null` end-of-pagination sentinel.
- **Unverified live shapes (`[VERIFY]` — NOT invented as mandatory fields):**
  - Exact list-envelope key on `GET /v1/ndr` (checks `items`, `data`, `results`, `ndrs`, plus bare `list`; records matched key in `items_key`).
  - Exact `next_page` token type if upstream ever uses a non-integer cursor string.
  - Exact nested structure of `GET /v1/shipments/{awb}` (e.g., `timeline`, `status`, customer fields).
  - Exact serviceability key name on `GET /v1/pincodes/{pincode}` (`serviceable` is validated as `bool` only when present; left `None` otherwise without fabricating a default).
  - Aggregate check on `data/private/pilot-pack/ndr_events.jsonl` confirmed all 2,000 AWBs match `^[A-Za-z0-9][A-Za-z0-9_-]*$` (length 15), without treating seed JSONL keys as guaranteed live HTTP response contracts.

---

## 6. Error Handling

- Reuses existing `TMSError` subclasses verbatim with zero second retry loop:
  - `401` → `TMSAuthenticationError`
  - `403` → `TMSPermissionError`
  - `404` → `TMSNotFoundError` (unknown shipment or pincode)
  - `429` → `TMSRateLimitError` (preserving `retry_after_seconds`)
  - `5xx` → `TMSServerError` (after Phase 1.2 retry policy exhausts budget)
  - Connect/timeout → `TMSConnectionError` / `TMSTimeoutError`
  - Invalid JSON or unexpected domain shape → `TMSResponseError` (no raw upstream bodies in messages)
- Invalid caller inputs (`awb`, `pincode`, pagination, `max_pages`) raise `ValueError` / Pydantic `ValidationError` before any network call.

---

## 7. Test Coverage & Exact Results

Implemented in [test_tms_reads.py](../backend/tests/test_tms_reads.py) using `httpx.MockTransport`, fake monotonic clock, fake sleeper, and strictly synthetic identifiers/data (zero live TMS calls).

- **Import check:** `import app.main, app.services.tms` → **`IMPORT OK 42`**
- **Full backend suite (`pytest -v`):** **`163 passed, 8 skipped, 1 warning in 4.37s`**
  - `tests/test_db_models.py`: 10 passed
  - `tests/test_db_postgres_constraints.py`: 8 skipped *(live PostgreSQL server not running during this offline unit-test run)*
  - `tests/test_health.py`: 5 passed
  - `tests/test_schemas.py`: 5 passed
  - `tests/test_security.py`: 10 passed
  - `tests/test_tms_client.py`: 55 passed
  - `tests/test_tms_reads.py`: **50 passed** *(all 16 required scenarios: discovery, open/closed filters, invalid inputs, `next_page` pagination, `null`/omitted `next_page` & bare list, empty results, 2-page cap & `max_pages > 2` rejection, AWB lookup, shipment details, 404 shipment, pincode lookup & unverified key preservation, 404 pincode, invalid pincodes w/ zero HTTP calls, malformed JSON, 13 unexpected response shapes, pagination loop guard, Phase 1.2 retry reuse, 401/403/429/500/timeout passthrough, and zero-sensitive-data logging)*
  - `tests/test_tms_resilience.py`: 28 passed
- **Pre-existing non-blocking warning:** `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`

---

## 8. Known Limitations

- Live authenticated response JSON shapes for all three endpoints remain `[VERIFY]` until tested against a live sandbox key.
- Pincode response caching (planned 24h TTL to preserve the 30 req/min budget) is not implemented yet.
- `TMSClient` logs the request `path` (which includes AWB/pincode path segments, though never customer name/phone/address/body); `TMSReadService` itself omits even raw AWBs and pincodes from its logs.
- No database persistence or ingestion orchestration exists yet.

---

## 9. What Phase 1.4 Will Implement

- TMS **write operations** (`POST /v1/shipments/{awb}/reattempt`, `POST /v1/shipments/{awb}/address`, `POST /v1/shipments/{awb}/payment-mode`, `POST /v1/shipments/{awb}/rto`, `POST /v1/shipments/{awb}/opt-out`) built on top of `TMSClient`'s explicit `retry_safe=True` + `Idempotency-Key` safety contract, deterministic request validation (IST non-Sunday 0–3 day window, 6-digit pincode, etc.), and ambiguous-timeout (`UNKNOWN`) handling.
