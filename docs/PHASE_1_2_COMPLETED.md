# Phase 1.2 — TMS Resilience Layer (Completed)

**Status:** Implemented & unit-tested offline using deterministic clocks, sleepers, RNG, and `httpx.MockTransport` · **Phase 1.3 Not Started**  
**Scope:** Adds process-local rolling-window rate limiting (**26 req / 60s / API key**) and bounded write-safe retry handling to the existing `TMSClient` — without Redis, DB schema changes, or domain business methods.

---

## 1. Rate-Limiter Architecture

Implemented in [backend/app/services/tms/rate_limiter.py](../backend/app/services/tms/rate_limiter.py):

- **Rolling window:** `collections.deque[float]` tracking monotonic request timestamps over `window_seconds=60.0` with default `max_requests=26` (safety margin under the TMS API's 30 req/min/key limit).
- **Per-key sharing & isolation:** `KeyedRateLimiterRegistry` (module-level default shared across all `TMSClient` instances inside one process) ensures:
  - multiple `TMSClient` instances with the **same** API key share one rolling window,
  - **different** API keys have independent limits.
- **Safe internal identifier:** Dictionary keys use a salted, process-local HMAC-SHA256 digest (`_PROCESS_HMAC_KEY = os.urandom(32)`). Neither the raw API key nor its digest is ever logged or attached to exceptions.
- **Async concurrency & cancellation:** Uses one `asyncio.Lock` per running event loop (`WeakKeyDictionary[AbstractEventLoop, asyncio.Lock]`). Sleeps **outside** the lock so concurrent tasks, other keys, and `asyncio.CancelledError` stay fully responsive. When capacity is available, requests proceed with zero delay.

### Process-Local vs Distributed Coordination *(Honest Limitation)*
- **Current scope:** **Process-local only** (coordinates across all `TMSClient` instances inside a single Python process and event loop).
- **NOT distributed:** Separate processes/replicas (e.g., separate `api` and `worker` containers) maintain independent 26 rpm windows and could combined exceed 30 rpm if sharing the same TMS API key.
- **Future path:** Cross-process limiting without Redis requires a PostgreSQL rate-limit bucket/lease table (a schema change + small DB round-trip per request) — deferred rather than silently adding Redis or altering the Phase 0.4 schema.

## 2. Retry Algorithm, Backoff & Jitter

Implemented in [backend/app/services/tms/retry.py](../backend/app/services/tms/retry.py) and orchestrated in [backend/app/services/tms/client.py](../backend/app/services/tms/client.py):

- **Defaults (`RetryPolicy`):** `max_attempts=4` (total tries), `base_backoff_seconds=0.5`, `max_backoff_seconds=15.0`, `max_total_deadline_seconds=45.0`, `jitter_ratio=0.5`, `retryable_status_codes={429, 500, 502, 503, 504}`.
- **Exponential backoff with bounded jitter:**
  - `capped_exp = min(max_backoff_seconds, base_backoff_seconds * 2^(attempt - 1))`
  - `delay = capped_exp * ((1 - jitter_ratio) + rng() * jitter_ratio)` (with default `jitter_ratio=0.5`, guaranteed in `[0.5 × capped_exp, 1.0 × capped_exp]`).
- **Overall deadline enforcement:** Before every attempt and every backoff sleep, verifies remaining time against `deadline = clock() + max_total_deadline_seconds`, capping `asyncio.wait_for` timeout to `min(total_timeout_seconds, remaining)`.
- **Permanent errors never retried:** `400`, `401`, `403`, `404`, and non-429 `4xx` raise immediately on attempt 1.

## 3. `Retry-After` Handling

- Supports **both** numeric delay-seconds (`"4"`, `"0"`, rejecting `NaN`, `+inf`, `-inf`, `1e999`, negative values) **and** RFC 9110 **HTTP-date** format (`email.utils.parsedate_to_datetime`, clamping past dates to `0.0`).
- On `429` with valid `Retry-After <= max_backoff_seconds`, waits the exact `Retry-After` duration (bounded by deadline).
- On `429` with `Retry-After > max_backoff_seconds`, **fails fast** without hammering the upstream early, raising `TMSRateLimitError` with `retry_after_seconds` preserved so callers/workers can reschedule properly.

## 4. Idempotency & Ambiguous Write Safety

- **Naturally safe read methods (`GET`, `HEAD`, `OPTIONS`):** Automatically retried on `429`, retryable `5xx`, connection errors, and timeouts.
- **Non-idempotent writes (`POST`, `PUT`, `PATCH`, `DELETE`):**
  - **Blocked from automatic retry by default.**
  - Eligible for retry **only** when the caller explicitly passes `retry_safe=True` **and** a non-blank `idempotency_key` (or `Idempotency-Key` header — blank or conflicting values raise `TMSConfigurationError`).
  - Freezes `params` and `json` (`copy.deepcopy`) once before the loop and sends the **exact same `Idempotency-Key`** on every retry (never generates a new key).
- **Ambiguous post-send failures (`ambiguous=True`):**
  - `httpx.ConnectError` and `httpx.ConnectTimeout` are classified `ambiguous=False` (pre-send).
  - `httpx.ReadTimeout`, `httpx.WriteTimeout`, `httpx.PoolTimeout`, `asyncio.TimeoutError`, and `httpx.RemoteProtocolError` are classified `ambiguous=True`.
  - Ambiguous write failures are **never** retried automatically — even with `retry_safe=True` — unless the caller also sets `retry_on_ambiguous_timeout=True`.
- **HTTP idempotency vs TMS sandbox guarantees:** HTTP retry-safety rules describe what *our client* guarantees (reusing keys, freezing payloads). We **do not** claim strict end-to-end exactly-once execution from the Dellivery TMS sandbox until its actual `Idempotency-Key` TTL, replay status codes, and payload-mismatch behavior are verified live.

## 5. Failure Handling & Cancellation

- Exhausted retries re-raise the **final typed `TMSError`** (`TMSServerError`, `TMSRateLimitError`, `TMSConnectionError`, `TMSTimeoutError`) with `attempts`, `upstream_status`, and `retry_after_seconds` preserved.
- `asyncio.CancelledError` is never caught — propagates cleanly during rate-limit waiting, HTTP requests, and retry backoff sleeps.
- Logs emit safe structured metadata only (`method`, stripped `path`, `attempt`, `max_attempts`, `status_code`, `outcome`, `latency_ms`, `delay_seconds`, `retry_after_seconds`) — never API keys, key digests, `Idempotency-Key` values, query params, request payloads, or upstream bodies.

## 6. Tests & Exact Results

All tests run deterministically with fake monotonic clock, fake sleeper, deterministic RNG, and `httpx.MockTransport` — zero real sleeps and zero live TMS calls.

- **Import check:** `import app.main, app.services.tms` → `IMPORT OK 26` (all 26 public symbols exported in `app.services.tms.__all__`).
- **Full backend suite (`pytest -v`):** **`113 passed, 8 skipped, 1 warning in 2.43s`**
  - `tests/test_db_models.py`: 10 passed
  - `tests/test_db_postgres_constraints.py`: 8 skipped *(live PostgreSQL server not started during this unit-test run)*
  - `tests/test_health.py`: 5 passed
  - `tests/test_schemas.py`: 5 passed
  - `tests/test_security.py`: 10 passed
  - `tests/test_tms_client.py`: 55 passed *(Phase 1.1 client & hardening regression suite)*
  - `tests/test_tms_resilience.py`: 28 passed *(20 test functions expanding to 28 parametrized cases covering all 19 required scenarios + 429 `Retry-After > max_backoff_seconds` fail-fast)*
- **Standalone resilience run (`pytest tests/test_tms_resilience.py -q`):** `28 passed`
- **Known warning (pre-existing, non-blocking):** `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.` (upstream FastAPI/Starlette `TestClient`).

## 7. Remaining Limitations

- Rate limiting is **process-local** (does not coordinate across separate `api` and `worker` containers).
- `retry_on_ambiguous_timeout` defaults to `False` until TMS `Idempotency-Key` retention/replay semantics are verified live.
- No domain read/write methods exist yet.

## 8. What Phase 1.3 Will Implement

- TMS read & write domain operations (`GET /v1/ndr` paginated feed, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`, `POST` reattempt / address / payment-mode / rto / opt-out) built directly on top of `TMSClient` + safe schemas + integration tests.
