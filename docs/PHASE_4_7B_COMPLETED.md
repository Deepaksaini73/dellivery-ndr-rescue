# Phase 4.7B — Completed Report: Critical Security & Runtime Hardening

**Status:** `COMPLETE, READY FOR INDEPENDENT REVIEW`  
**Date:** 2026-12-26  
**Database Migration Required:** **None** *(schema remains at `20261226_0006_operator_reply_idempotency`)*  
**Dependencies Added:** **None**

---

## 1. Objective & Scope

Phase 4.7B resolves the three P0 runtime/security blockers (`GAP-01`, `GAP-02`, `GAP-03`) and three closely related P1 production-hardening gaps (`GAP-08`, `GAP-09`, `GAP-11`) identified in [docs/PHASE_4_7A_GAP_REGISTER.md](PHASE_4_7A_GAP_REGISTER.md), without altering database schema, evaluator contracts, or frontend UX.

No live customer messaging, live TMS writes, fictional webhook signing protocols, or production deployments were performed.

---

## 2. Implemented Changes

### GAP-01 — TMS Webhook Fail-Closed Gate
- **Files:** `backend/app/core/config.py`, `backend/app/api/v1/webhooks.py`, `backend/tests/test_api_phase3_postgres.py`
- Added `Settings.allow_unverified_webhooks: bool = False`.
- Model validator **forbids** `allow_unverified_webhooks=True` when `app_env` is `"staging"` or `"production"`.
- Added injectable `get_webhook_settings()` dependency on `POST /api/v1/webhooks/tms`.
- When `app_env in ("production", "staging")` or `allow_unverified_webhooks` is `False`, the endpoint fails closed with HTTP `503` (`webhook_disabled_unverified_contract`) **before** any DB session is opened or any NDR/webhook row is written.
- **No signature scheme was invented.** Live TMS webhook payload schema and HMAC/signing headers remain `[UNVERIFIED]` (`docs/TMS_LIVE_CONTRACT.md` §3). Scheduled TMS polling remains the required ingestion path until a real signing contract is verified.
- Request-body `tenant_id` is never trusted as authentication.

### GAP-02 — Cryptographic Key & Pepper Rotation Wiring
- **File:** `backend/app/api/deps.py`
- Updated `get_runtime_crypto()` to reuse `PIIEnvelopeCipher.from_settings(settings)` and `PhoneHasher.from_settings(settings)`, which load `pii_encryption_previous_keys` and `phone_hmac_previous_peppers` alongside active credentials.
- Any `CryptoError` (missing key, malformed previous key, short pepper) fails closed with a safe HTTP `503` `AppError(code="crypto_not_configured")` without echoing secret material.
- Verified end-to-end against PostgreSQL 18 via `TransactionalOutboxService.claim_outbound_message()`: historical `v1`-encrypted phones decrypt cleanly, new encryptions use active `v2`, and historical `v1` `CustomerSuppression` rows continue blocking outbound contact after rotation.

### GAP-03 — Worker Crash Resilience, Backoff & Standalone CLI Entrypoint
- **Files:** `backend/app/workers/runner.py`, `backend/app/workers/__main__.py` *(new)*
- Hardened `BackgroundWorker.run_forever()`:
  - Wraps `run_recovery_sweeps()` and `run_once()` in `try/except Exception` so transient DB/network errors never kill the loop.
  - Bounded exponential backoff (`error_backoff_base_seconds=1.0`, `error_backoff_max_seconds=30.0`, injectable `jitter_fn`), interruptible by shutdown, reset immediately (`consecutive_errors = 0`) on the next successful iteration.
  - `asyncio.CancelledError` is **always** re-raised and never swallowed.
- Hardened `BackgroundWorker.run_once()`:
  - Immediately returns `0` (zero new claims) when `request_shutdown()` has been set.
  - Uses `asyncio.gather(..., return_exceptions=True)` so an unexpected exception in one claimed job logs safely and never cancels sibling jobs.
- Added standalone daemon entrypoint `python -m app.workers`:
  - Loads and validates `Settings` (including `validate_production_requirements()`).
  - Portable `SIGTERM` / `SIGINT` handlers (`loop.add_signal_handler` on POSIX with `signal.signal` fallback on Windows `ProactorEventLoop`).
  - **Fail-closed safety:** `resolve_worker_dispatcher()` refuses to substitute `LocalNoOpDispatcher` or any fake dispatcher in `production` or `staging`, raising `WorkerConfigurationError` and exiting with status `1`.
  - **Honest deferred boundary:** Because live tenant TMS credential vault resolution (`GAP-05`) and real WhatsApp/SMS provider integration (`GAP-04`) are out of scope for Phase 4.7B, `run_worker_daemon()` exits cleanly with code `1` and disposes any initialized engine until those adapters are implemented.

### GAP-08 — Readiness Probe, Production Validation, Lifespan & Security Headers
- **Files:** `backend/app/main.py`, `backend/app/core/config.py`, `backend/app/schemas/health.py`
- Added `GET /ready` and `GET /api/v1/ready` returning `ReadinessResponse` (`status`, `database_reachable`, `worker_heartbeat_fresh`).
  - Executes lightweight `SELECT 1`; returns `200` (`ready`) or `503` (`not_ready`) without leaking DB URLs, hostnames, or exception strings.
  - `worker_heartbeat_fresh` is reported honestly as `None` (no heartbeat table exists yet).
  - `GET /health` remains DB-free for process liveness.
- Added `Settings.validate_production_requirements()`, invoked inside FastAPI `lifespan` when `app_env == "production"`:
  - Requires `DATABASE_URL`, forbids `allow_unverified_webhooks=True`, forbids `session_cookie_secure=False`, requires `OPERATOR_AUTH_SECRET` (`>= 16` chars), validates `PIIEnvelopeCipher.from_settings()` and `PhoneHasher.from_settings()`, and validates `GeminiConfig.from_settings()` iff `ai_enabled=True`.
- FastAPI `lifespan` shutdown calls `dispose_engine_if_initialized()` cleanly without creating an unused engine.
- Disables `/docs`, `/redoc`, and `/openapi.json` when `app_env == "production"`.
- Adds HTTP security headers centrally:
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Referrer-Policy: strict-origin-when-cross-origin`
  - `Strict-Transport-Security: max-age=31536000; includeSubDomains` *(only when `app_env == "production"` or request scheme is `https`)*
  - `Content-Security-Policy` is intentionally deferred for Next.js frontend compatibility until nonce/hash CSP configuration is validated.

### GAP-09 — Extended `Cache-Control: private, no-store` Coverage
- **File:** `backend/app/main.py`
- Extended `no_store_prefixes` centrally to cover all seven sensitive prefixes:
  - `/api/v1/shipments`
  - `/api/v1/conversations`
  - `/api/v1/actions`
  - `/api/v1/auth`
  - `/api/v1/operators`
  - `/api/v1/suppressions`
  - `/api/eval`
- `/health` and `/ready` remain unaffected.

### GAP-11 — Explicit Database Pool & Timeout Configuration
- **Files:** `backend/app/core/config.py`, `backend/app/db/session.py`
- Added validated pool & timeout settings and `build_engine_kwargs()`:
  - `DB_POOL_SIZE` (default `5`, bounds `1..50`)
  - `DB_MAX_OVERFLOW` (default `10`, bounds `0..100`)
  - `DB_POOL_TIMEOUT_SECONDS` (default `10.0`, bounds `(0, 120]`)
  - `DB_POOL_RECYCLE_SECONDS` (default `1800`, bounds `>= 60`)
  - `DB_CONNECT_TIMEOUT_SECONDS` (default `10`, bounds `1..60`)
  - `DB_STATEMENT_TIMEOUT_MS` (default `15000`, bounds `0..300000`)
  - `DB_USE_TRANSACTION_POOLER` (default `False`)
- **Supavisor / Transaction-Pooler Compatibility:** When `DB_USE_TRANSACTION_POOLER=True` (e.g., Supabase port `6543`), startup `options=-c statement_timeout=...` is omitted so the pooler does not reject connections.
- **Connection Budget Formula:**
  `total_max_connections = (api_replicas + worker_replicas) * (db_pool_size + db_max_overflow)`
  - Example default (1 API + 1 Worker): `(1 + 1) * (5 + 10) = 30` max connections.

---

## 3. New / Notable Production Environment Variables

| Variable | Default | Notes |
| --- | --- | --- |
| `AI_ENABLED` | `false` | When `true` in production, `GEMINI_API_KEY` and `GEMINI_MODEL` are required at startup. |
| `ALLOW_UNVERIFIED_WEBHOOKS` | `false` | Forbidden (`ValidationError`) in `staging` and `production`. |
| `OPERATOR_AUTH_SECRET` | unset | Required (`>= 16` chars) in `production` (legacy Bearer signing boundary). |
| `PII_ENCRYPTION_PREVIOUS_KEYS` | unset | Comma-separated `version:base64key` entries for decryption during rotation. |
| `PHONE_HMAC_PREVIOUS_PEPPERS` | unset | Comma-separated `version:pepper` entries for suppression matching during rotation. |
| `DB_POOL_SIZE` | `5` | SQLAlchemy persistent pool size per process. |
| `DB_MAX_OVERFLOW` | `10` | SQLAlchemy burst overflow connections per process. |
| `DB_POOL_TIMEOUT_SECONDS` | `10.0` | Max seconds waiting for a pooled connection. |
| `DB_POOL_RECYCLE_SECONDS` | `1800` | Connection recycle age in seconds. |
| `DB_CONNECT_TIMEOUT_SECONDS` | `10` | PostgreSQL TCP connect timeout in seconds. |
| `DB_STATEMENT_TIMEOUT_MS` | `15000` | Per-statement server timeout (`0` disables; ignored if transaction pooler is enabled). |
| `DB_USE_TRANSACTION_POOLER` | `false` | Set `true` for Supabase Supavisor port `6543`. |

*(Never commit real values or `.env` files.)*

---

## 4. Verification Summary

- **Alembic (ephemeral PostgreSQL 18):** `upgrade head` → `downgrade -1` → `upgrade head` → `alembic check` (`No new upgrade operations detected.`), all exit `0`.
- **Phase 4.7B focused tests (`test_phase4_7b_hardening.py`):** **6 passed, 0 failed, 1 warning**.
- **Full PG18 backend suite:** **622 passed, 1 failed** inside `backend/` cwd (`test_get_engine_fails_safely_without_database_url` due to local `.env` supplying `DATABASE_URL`) + **1 passed, 0 failed** in clean temporary cwd with `DATABASE_URL`/`TEST_DATABASE_URL` unset = **623 / 623 effective PG18 tests passed, 0 skipped**.
- **Frontend:** `53/53` `node:test` passed (20 suites), `typecheck` exit `0`, `lint` exit `0` (0 warnings, 0 errors), `build` exit `0` (7 routes).
- **Chrome Playwright E2E:** `9/9` scenarios passed (`ALL_R1_BROWSER_SCENARIOS_PASSED=9`).

See [PHASE_4_7B_TEST_REPORT.md](PHASE_4_7B_TEST_REPORT.md), [PHASE_4_7B_SECURITY_REVIEW.md](PHASE_4_7B_SECURITY_REVIEW.md), and [PHASE_4_7B_FAILURE_TEST_MATRIX.md](PHASE_4_7B_FAILURE_TEST_MATRIX.md) for full details.

---

## 5. Deferred Items (Not in Phase 4.7B)

- **GAP-04 (P0):** Live WhatsApp / outbound messaging provider adapter.
- **GAP-05:** Live tenant TMS credential vault resolver & scheduler/poller.
- **GAP-01 (follow-up):** Verified live TMS webhook signing contract (once documented/observed).
- **CSP header:** Full nonce/hash `Content-Security-Policy` tuned for Next.js.
- **Worker heartbeat persistence:** Dedicated heartbeat table/metric so `worker_heartbeat_fresh` can report a boolean instead of `None`.
- Remaining Phase 4.7C–4.7F roadmap items (observability, CI/CD, disaster recovery drills, staging pilot).
