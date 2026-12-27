# Phase 4.7B — Security Review

**Date:** 2026-12-26  
**Scope:** `GAP-01`, `GAP-02`, `GAP-03`, `GAP-08`, `GAP-09`, `GAP-11`  
**Verdict:** `PASS (scoped to Phase 4.7B hardening; overall system remains NOT PRODUCTION-READY until Phase 4.7C–4.7F open gates close)`

---

## 1. Security Controls Verified

| Control | Implementation | Verification Evidence | Residual Risk / Follow-Up |
| --- | --- | --- | --- |
| **Unauthenticated webhook blocked (`GAP-01`)** | `allow_unverified_webhooks` defaults `False`; Pydantic validator forbids `True` in `staging`/`production`; `POST /api/v1/webhooks/tms` returns `503 webhook_disabled_unverified_contract` before opening any DB session. | `test_gap01_webhook_disabled_by_default_and_forbidden_in_prod_staging` proves `mock_sf.call_count == 0` and `ValidationError` on prod/staging opt-in. | Real TMS webhook HMAC/signing remains `[UNVERIFIED]`; endpoint must stay disabled in prod until verified. |
| **No invented crypto/signing protocol (`GAP-01`)** | Zero fake HMAC header checks added. Explicit docstring & error code state signing contract is unverified. | Source inspection of `backend/app/api/v1/webhooks.py`. | Use scheduled TMS polling (`GAP-05`) until Dellivery provides official webhook docs. |
| **PII key & HMAC pepper rotation (`GAP-02`)** | `get_runtime_crypto()` delegates directly to `PIIEnvelopeCipher.from_settings()` and `PhoneHasher.from_settings()`. `CryptoError` maps to safe `503 crypto_not_configured` without echoing secrets. | `test_gap02_get_runtime_crypto_supports_key_and_pepper_rotation` (incl. PG18 `TransactionalOutboxService` blocking contact on `v1`-hashed `CustomerSuppression` after rotating to `v2`, and verifying invalid secret is absent from error message). | Periodic key rotation runbook and secret-manager backing remain operational tasks (`Phase 4.7E`). |
| **Worker fail-closed dispatcher (`GAP-03`)** | `python -m app.workers` raises `WorkerConfigurationError` and exits `1` in `production`/`staging` rather than substituting `LocalNoOpDispatcher`. | `test_gap03_worker_entrypoint_fails_closed_in_prod_and_handles_signals`. | Real messaging adapter (`GAP-04`) and tenant TMS credential vault resolver (`GAP-05`) remain open. |
| **Production startup guard & cookie safety (`GAP-08`)** | `Settings` forbids `session_cookie_secure=False` in `production`. `validate_production_requirements()` runs in FastAPI `lifespan`, requiring `DATABASE_URL`, `OPERATOR_AUTH_SECRET` (`>= 16` chars), valid PII key & HMAC pepper, and Gemini settings iff `ai_enabled=True`. | `test_gap08_and_gap09_readiness_prod_validation_docs_security_and_cache_headers`. | Confirm reverse-proxy TLS termination & `OPERATOR_AUTH_SECRET` rotation policy in staging. |
| **API schema exposure disabled in prod (`GAP-08`)** | `/docs`, `/redoc`, and `/openapi.json` set to `None` when `app_env == "production"`. | Verified `404` in production `TestClient` and `200` in development `TestClient`. | None. |
| **Readiness probe secret safety (`GAP-08`)** | `/ready` & `/api/v1/ready` catch DB errors, log only `exception_type`, and return safe `{"status": "not_ready", "database_reachable": false, "worker_heartbeat_fresh": null}`. | Verified `"secret_pass" not in r_down.text` on simulated DB failure. | Add authenticated/internal check or worker heartbeat table in `Phase 4.7C` if needed. |
| **HTTP security headers (`GAP-08`)** | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`; `Strict-Transport-Security` sent only in `production` or `https`. | Verified absent on dev HTTP, present (`max-age=31536000; includeSubDomains`) on prod. | **CSP intentionally deferred** pending Next.js nonce/hash compatibility testing. |
| **Private no-store caching (`GAP-09`)** | Centralized `no_store_prefixes` covers `/api/v1/{shipments,conversations,actions,auth,operators,suppressions}` and `/api/eval`. | Verified `Cache-Control: private, no-store` on all 7 prefixes; `/health` unaffected. | Unhandled `500` responses already emit `private, no-store` via `exceptions.py` (Phase 4.6D). |
| **DB query/timeout bounding (`GAP-11`)** | Explicit `pool_size`, `max_overflow`, `pool_timeout`, `pool_recycle`, `connect_timeout`, `statement_timeout`, and `echo=False` (prevents PII SQL parameter logging). | `test_gap11_db_pool_and_timeout_settings`. | Verify exact Supabase pooler settings in staging (`DB_USE_TRANSACTION_POOLER=true` on port `6543`). |

---

## 2. Secrets & Hygiene Check

- No `.env` files were read, printed, modified, or included in the review archive.
- All new config fields containing secrets (`operator_auth_secret`) use `SecretStr`.
- New log statements log only `exception_type`, `environment`, `job_type`, `consecutive_errors`, and `backoff_seconds` — zero PII, tokens, DSNs, or request payloads.
