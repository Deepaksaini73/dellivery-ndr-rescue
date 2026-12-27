# Phase 4.7B — Failure Test Matrix

**Date:** 2026-12-26  
**Test Module:** `backend/tests/test_phase4_7b_hardening.py` (executed against ephemeral PostgreSQL 18: **6 passed, 0 failed**)

| Gap | Failure / Abuse Scenario | Expected Behavior | Test Function | Outcome |
| --- | --- | --- | --- | --- |
| **GAP-01** | Default configuration leaves webhook setting unspecified | `allow_unverified_webhooks` defaults to `False` | `test_gap01_webhook_disabled_by_default_and_forbidden_in_prod_staging` | `PASS` |
| **GAP-01** | `staging` or `production` attempts `allow_unverified_webhooks=True` | Pydantic `ValidationError` raised at settings construction | `test_gap01_webhook_disabled_by_default_and_forbidden_in_prod_staging` | `PASS` |
| **GAP-01** | Spoofed `POST /api/v1/webhooks/tms` while disabled | HTTP `503` (`webhook_disabled_unverified_contract`), zero DB calls (`call_count == 0`) | `test_gap01_webhook_disabled_by_default_and_forbidden_in_prod_staging` | `PASS` |
| **GAP-02** | Rotate active AES-256-GCM key & HMAC pepper from `v1` → `v2` with previous `v1` configured | `get_runtime_crypto()` decrypts `v1`, encrypts as `v2`, returns both `v2` (first) & `v1` HMAC candidates | `test_gap02_get_runtime_crypto_supports_key_and_pepper_rotation` | `PASS` |
| **GAP-02** | Malformed entry in `PII_ENCRYPTION_PREVIOUS_KEYS` | Raises safe `AppError(503, "crypto_not_configured")` without echoing secret string | `test_gap02_get_runtime_crypto_supports_key_and_pepper_rotation` | `PASS` |
| **GAP-02** | Historical `v1`-hashed `CustomerSuppression` row checked after rotation to `v2` (PG18) | `TransactionalOutboxService.claim_outbound_message()` returns `claimed=False`, `CANCELLED_BY_OPT_OUT` | `test_gap02_get_runtime_crypto_supports_key_and_pepper_rotation` | `PASS` |
| **GAP-03** | Transient DB exception in `run_recovery_sweeps()` followed by transient error in `run_once()` | Loop survives, applies deterministic exponential backoff (`[1.0, 2.0]`), resets `consecutive_errors=0` on recovery | `test_gap03_worker_resilience_backoff_reset_isolation_and_shutdown` | `PASS` |
| **GAP-03** | Uncaught exception in 1 job of a 3-job concurrent batch | Both healthy sibling jobs (`k1`, `k3`) still complete cleanly | `test_gap03_worker_resilience_backoff_reset_isolation_and_shutdown` | `PASS` |
| **GAP-03** | `run_once()` invoked after `request_shutdown()` | Returns `0` immediately; `claim_due_jobs` called `0` times | `test_gap03_worker_resilience_backoff_reset_isolation_and_shutdown` | `PASS` |
| **GAP-03** | `asyncio.CancelledError` raised inside worker iteration | Always re-raised; never swallowed | `test_gap03_worker_resilience_backoff_reset_isolation_and_shutdown` | `PASS` |
| **GAP-03** | Starting `python -m app.workers` in `production` or `staging` without real dispatcher | Raises `WorkerConfigurationError`; `run_worker_daemon()` returns exit code `1` | `test_gap03_worker_entrypoint_fails_closed_in_prod_and_handles_signals` | `PASS` |
| **GAP-03** | Registering `SIGTERM`/`SIGINT` handlers on Windows/POSIX loop | Registers cleanly via `add_signal_handler` or `signal.signal` fallback without raising | `test_gap03_worker_entrypoint_fails_closed_in_prod_and_handles_signals` | `PASS` |
| **GAP-08** | Missing `DATABASE_URL`, short `OPERATOR_AUTH_SECRET`, `session_cookie_secure=False`, or `ai_enabled=True` without Gemini config in `production` | Rejected with `ValueError` / `ValidationError` before accepting traffic | `test_gap08_and_gap09_readiness_prod_validation_docs_security_and_cache_headers` | `PASS` |
| **GAP-08** | PostgreSQL outage during `/ready` probe | `/ready` returns `503` (`database_reachable=False`) with zero credential leak; `/health` stays `200` | `test_gap08_and_gap09_readiness_prod_validation_docs_security_and_cache_headers` | `PASS` |
| **GAP-08** | `/docs`, `/redoc`, `/openapi.json` & HSTS in `production` vs `development` | Docs `404` & HSTS present in prod; docs `200` & HSTS absent on dev HTTP; `nosniff`/`DENY`/`Referrer-Policy` present | `test_gap08_and_gap09_readiness_prod_validation_docs_security_and_cache_headers` | `PASS` |
| **GAP-09** | Requests (incl. errors) to all 7 sensitive API prefixes | All return `Cache-Control: private, no-store`; `/health` unaffected | `test_gap08_and_gap09_readiness_prod_validation_docs_security_and_cache_headers` | `PASS` |
| **GAP-11** | Direct PG vs Supabase Supavisor transaction-pooler (`port 6543`) engine kwargs | Direct PG sets `options=-c statement_timeout=...`; pooler mode omits incompatible `options` | `test_gap11_db_pool_and_timeout_settings` | `PASS` |
| **GAP-11** | Invalid pool bounds (`db_pool_size=0`, `db_pool_timeout_seconds=0`) | Pydantic `ValidationError` raised | `test_gap11_db_pool_and_timeout_settings` | `PASS` |
