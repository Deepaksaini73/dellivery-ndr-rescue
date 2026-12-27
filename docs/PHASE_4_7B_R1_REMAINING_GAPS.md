# Phase 4.7B-R1 — Remaining Gaps Summary

**Date:** 2026-12-26 · **Source of Truth:** [PHASE_4_7A_GAP_REGISTER.md](PHASE_4_7A_GAP_REGISTER.md) (all 22 original gaps preserved).

## 1. Status Counts

- **`RESOLVED_AND_VERIFIED` (2):** `GAP-02`, `GAP-09`
- **`IMPLEMENTED_NOT_FULLY_VERIFIED` (2):** `GAP-08`, `GAP-11`
- **`PARTIALLY_RESOLVED` (3):** `GAP-01`, `GAP-03`, `GAP-21`
- **`DEFERRED_EXTERNAL_DEPENDENCY` (4):** `GAP-04`, `GAP-12`, `GAP-13`, `GAP-22`
- **`OPEN` (11):** `GAP-05`, `GAP-06`, `GAP-07`, `GAP-10`, `GAP-14`, `GAP-15`, `GAP-16`, `GAP-17`, `GAP-18`, `GAP-19`, `GAP-20`
- **`NOT_APPLICABLE_WITH_EVIDENCE` (0):** —

## 2. Production-Blocking / Staging-Verification Items Remaining

1. **External / Live Integrations:**
   - `GAP-04` (P0 for live WA): Real WhatsApp/messaging provider adapter & signed delivery-receipt webhook.
   - `GAP-05` (P1 / P0 for live TMS): Tenant TMS credential vault resolver (`Tenant.tms_api_key_ref`) & scheduled `GET /v1/ndr` poller.
   - `GAP-01` (follow-up) & `GAP-12`: Verified live TMS webhook signing contract, long-term `Idempotency-Key` TTL, live `429 Retry-After`, `5xx` error shape, concurrent writes.
   - `GAP-13` (P1): Gemini paid-tier zero-training DPA, approved model ID, and measured INR cost vs ₹10 target.
   - `GAP-22` (P2, external): Physical doorstep delivery outcome feed.
2. **Staging & Infrastructure Verification:**
   - `GAP-03` (remaining): Live Linux/POSIX container `SIGTERM` drain test + unblocking `GAP-04`/`GAP-05`.
   - `GAP-06` (P1): Dockerfile, hosting manifests, pinned Python lockfile, GitHub Actions CI.
   - `GAP-07` (P1): Live Supabase provisioning, migrations `0001`–`0006`, append-only audit/timeline DB grants, restore drill.
   - `GAP-08` (remaining): Real HTTPS reverse-proxy TLS/HSTS check, Next.js-compatible `CSP` header, worker heartbeat table (`worker_heartbeat_fresh` currently `None`).
   - `GAP-11` (remaining): Live Supabase Supavisor (`port 6543`) verification with DB-role `ALTER ROLE ... SET statement_timeout = '15s'`.
3. **Security / Compliance / Ops / UI Remaining:**
   - `GAP-10` (P1): Login/eval rate limiting + expired `operator_sessions` & `eval_tms_key_enc` purge job.
   - `GAP-14` (P1): Metrics/alerting (`UNKNOWN`, `FAILED`, `UNKNOWN_DISPATCH`, `429`, STOP failures, Gemini fallback spikes).
   - `GAP-15` (P2): Automated 300-conversation eval harness runner & full unit-cost inputs.
   - `GAP-16` (P2): Cross-process PG-backed TMS rate limiter & 24h pincode cache.
   - `GAP-17` (P2): `tenants.automation_enabled` kill switch, `/actions` queue, `/settings` operators/suppressions UI, `brands` table/API/filters.
   - `GAP-18` (P2): DSAR anonymization & `messages.body_raw` retention TTL job.
   - `GAP-19` (P2): `GET /api/v1/actions/{id}`, `next_reconcile_at` in `ActionRequestSummary`, dispatch-time payment URL check.
   - `GAP-20` (P3): Physical mobile touch QA, screen-reader audit, 2-tab conflict browser test.
   - `GAP-21` (remaining P3): Starlette `HTTP_422_UNPROCESSABLE_ENTITY` & `httpx` TestClient deprecation warnings, stale docstrings, `ilike` wildcard escaping.
