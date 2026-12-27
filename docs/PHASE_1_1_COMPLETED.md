# Phase 1.1 — TMS Client Foundation (Completed)

**Status:** Implemented & unit-tested offline using `httpx.MockTransport` · **Phase 1.2 Not Started**  
**Scope:** Foundational async HTTP client boundary to the Dellivery TMS API (`https://d2fx6o52qv8n2b.cloudfront.net`). Zero retries, zero rate limiting, and zero domain read/write methods yet.

---

## 1. What Was Implemented

A cohesive, isolated client package under `backend/app/services/tms/` that reuses the backend's existing `Settings`, `AppError`, and `JsonLogFormatter` infrastructure without duplicating code:

- Validated immutable client configuration (`TMSClientConfig`) with Pydantic v2 `SecretStr` bearer token protection and connect/read/total timeouts.
- Safe, typed exception hierarchy (`TMSError` subclassing `AppError`) classifying auth, permission, not-found, rate-limit (`Retry-After` parsing only), client, server, connection, timeout, and malformed-response errors.
- Async context-managed `TMSClient` wrapping `httpx.AsyncClient` with strict Bearer authentication, path/header safety checks, `asyncio.wait_for` total wall-clock timeout enforcement, safe operational logging, and idempotent cleanup.
- Comprehensive isolated unit tests (`backend/tests/test_tms_client.py`) using `httpx.MockTransport` — zero live TMS API calls or real keys required.

## 2. File-by-File Explanation

| File | Purpose |
| --- | --- |
| [backend/app/services/tms/\_\_init\_\_.py](../backend/app/services/tms/__init__.py) | Public package exports (`TMSClient`, `TMSClientConfig`, `DEFAULT_TMS_BASE_URL`, all `TMSError` subclasses). |
| [backend/app/services/tms/config.py](../backend/app/services/tms/config.py) | `TMSClientConfig` (`base_url`, `api_key: SecretStr`, `connect=3s`, `read=12s`, `total=15s`), URL/blank-key validators, and `from_settings()` helper. |
| [backend/app/services/tms/exceptions.py](../backend/app/services/tms/exceptions.py) | `TMSError(AppError)` plus 10 typed subclasses (`TMSConfigurationError`, `TMSAuthenticationError`, `TMSPermissionError`, `TMSNotFoundError`, `TMSRateLimitError`, `TMSClientError`, `TMSServerError`, `TMSConnectionError`, `TMSTimeoutError`, `TMSResponseError`). |
| [backend/app/services/tms/client.py](../backend/app/services/tms/client.py) | `TMSClient` managing lazy `httpx.AsyncClient`, Bearer header, redirect blocking, path/header guards, `request()`, error classification, safe logging, and `aclose()`. |
| [backend/tests/test\_tms\_client.py](../backend/tests/test_tms_client.py) | 18 isolated unit tests covering config validation, auth header, 204/JSON handling, safety guards, HTTP status classification, timeouts, connection errors, malformed responses, logging redaction, and lifecycle cleanup. |

## 3. HTTP Client Lifecycle

1. **Construction:** `TMSClient(config, transport=...)` stores immutable `TMSClientConfig` without opening sockets immediately (lazy initialization).
2. **Activation:** `async with TMSClient(config) as client:` (or first call to `request()`) builds `httpx.AsyncClient` with `httpx.Timeout(timeout=total, connect=connect, read=read, write=read, pool=connect)` and `follow_redirects=False`.
3. **Cleanup:** `aclose()` marks `_closed = True` and closes the underlying `httpx.AsyncClient` idempotently. Any subsequent `request()` raises `TMSConfigurationError` instead of attempting network I/O on a closed client.

## 4. Authentication Flow

- Caller passes an explicit `api_key` (tenant key **or** evaluator-supplied `tms_api_key`) via `TMSClientConfig` or `TMSClientConfig.from_settings(settings, api_key)`.
- `api_key` is validated as non-blank and held as `pydantic.SecretStr`.
- Default client header sets `Authorization: Bearer <secret>` and `Accept: application/json`.
- **Safety guards block:**
  - per-request `Authorization` header overrides (`TMSConfigurationError`, case-insensitive),
  - non-relative absolute/protocol-relative URLs, query strings/fragments (`params` required), backslashes, control characters, and `..` traversal segments (raw or percent-encoded) in `path` (`TMSConfigurationError`),
  - non-finite or negative `Retry-After` values (`NaN`, `+inf`, `-inf`, `-5`, `1e999` → `None`),
  - non-finite or non-positive timeout values in `TMSClientConfig`,
  - HTTP redirects (`follow_redirects=False`), preventing token exfiltration to another origin.

## 5. Exception Classification

| Condition | Raised Exception | Safe Downstream Status | Extra Metadata |
| --- | --- | --- | --- |
| Missing/blank API key or invalid config/path/closed client | `TMSConfigurationError` | `500` | — |
| HTTP `401` | `TMSAuthenticationError` | `502` | `upstream_status=401` |
| HTTP `403` | `TMSPermissionError` | `502` | `upstream_status=403` |
| HTTP `404` | `TMSNotFoundError` | `404` | `upstream_status=404` |
| HTTP `429` | `TMSRateLimitError` | `429` | `upstream_status=429`, numeric `retry_after_seconds` |
| Other HTTP `4xx` | `TMSClientError` | `502` | `upstream_status=4xx` |
| HTTP `5xx` | `TMSServerError` | `503` | `upstream_status=5xx` |
| HTTP `3xx` (redirects disabled) | `TMSResponseError` | `502` | `upstream_status=3xx` |
| `httpx.RequestError` (connect/DNS/TLS) | `TMSConnectionError` | `503` | — |
| `httpx.TimeoutException` / `asyncio.TimeoutError` | `TMSTimeoutError` | `504` | — |
| Invalid JSON or non-`dict`/`list` payload | `TMSResponseError` | `502` | `upstream_status=2xx` |

## 6. Security Considerations

- Zero API keys, `Authorization` headers, query string values, request payloads, or raw upstream response bodies are ever logged or attached to exception messages.
- `_sanitize_path()` strips query strings before logging and rejects external schemes/hosts.
- `JsonLogFormatter` continues to provide recursive key scrubbing and inline text redaction as defense-in-depth.
- Reuses `AppError` so any uncaught `TMSError` in FastAPI routes maps to the standard safe JSON error envelope.

## 7. Tests & Exact Results

- **`import app.main, app.services.tms`:** `PASS` (all 14 symbols exported cleanly).
- **`pytest -v` (offline, no `TEST_DATABASE_URL`):** **`85 passed, 8 skipped, 1 warning in 2.20s`**
  - `tests/test_tms_client.py`: **55 passed** (strictly via `httpx.MockTransport` — zero live TMS calls).
  - `tests/test_db_models.py`: **10 passed**
  - `tests/test_db_postgres_constraints.py`: **8 skipped** (requires `TEST_DATABASE_URL`)
  - `tests/test_health.py`: **5 passed**
  - `tests/test_schemas.py`: **5 passed**
  - `tests/test_security.py`: **10 passed**
  - *(1 upstream `StarletteDeprecationWarning` on `httpx` vs `httpx2` in `starlette.testclient`.)*
- **Security catch discovered by testing:** `test_logging_never_exposes_api_key_headers_query_pii_or_bodies` caught `httpx`'s default `INFO` logger printing full URLs including query parameters (`?search=sensitive-query-value`). Hardened `configure_logging()` in `backend/app/core/logging.py` by setting `httpx` and `httpcore` loggers to `WARNING`.

## 8. Known Limitations

- **No retry/backoff or rate limiting yet** (intentionally deferred to Phase 1.2).
- **No HTTP-date `Retry-After` parsing yet** — numeric seconds are parsed safely; HTTP-date format returns `None` (can be added in Phase 1.2 if TMS emits date headers).
- **No domain endpoint methods yet** (`GET /v1/ndr`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`, or write endpoints).
- **No live sandbox smoke test executed in Phase 1.1** (isolated mocked transport only).

## 9. What Phase 1.2 Will Implement

- Per-key rate limiter (<30 req/min/key, 24–26 rpm safety ceiling).
- Retry policy with exponential backoff + jitter for `5xx`/pre-send connect failures.
- `429 Retry-After` scheduling/handling.
- Safe separation between pre-send retries and post-send ambiguous timeouts (`UNKNOWN` — never blindly retrying writes with a new `Idempotency-Key`).
