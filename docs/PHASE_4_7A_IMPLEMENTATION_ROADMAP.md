# Phase 4.7A — Recommended Phase 4.7 Implementation Roadmap *(Reconciled at Phase 4.7B-R1)*

Dependency-aware subphases reconciled with completed Phase 4.7B & 4.7B-R1 work so resolved items are not scheduled twice.

---

### Subphase 4.7B & 4.7B-R1 — Critical Security, Runtime & Worker Lifecycle Hardening *(IMPLEMENTED — READY FOR INDEPENDENT REVIEW)*
- **Completed / Verified Scope:**
  - **GAP-02** (`RESOLVED_AND_VERIFIED`): Key/pepper rotation wired in `deps.py:get_runtime_crypto()`, verified end-to-end on PG18.
  - **GAP-09** (`RESOLVED_AND_VERIFIED`): `Cache-Control: private, no-store` extended across all 7 sensitive prefixes.
  - **GAP-01** (`PARTIALLY_RESOLVED`): Unsigned webhook fail-closed (`503`) by default and forbidden in `staging`/`production`. *(Live signing contract remains `[UNVERIFIED]`.)*
  - **GAP-03** (`PARTIALLY_RESOLVED`): Crash-resilient `BackgroundWorker` loop, bounded backoff + reset, job isolation, `build_background_worker()`, `SIGTERM`/`SIGINT` → `request_shutdown()` wiring, bounded drain timeout, cancellation propagation, `finally` DB disposal. *(Prod launch stays blocked on `GAP-04`/`GAP-05`; POSIX container drain test pending staging.)*
  - **GAP-08** (`IMPLEMENTED_NOT_FULLY_VERIFIED`): `/ready` + `/api/v1/ready` DB probe, prod startup validation, lifespan DB disposal, prod docs disabled, security headers. *(Live TLS/HSTS, `CSP`, and heartbeat table pending staging/4.7C.)*
  - **GAP-11** (`IMPLEMENTED_NOT_FULLY_VERIFIED`): Explicit SQLAlchemy pool/timeout settings & direct PG18 `statement_timeout` enforcement verified. *(Live Supavisor `port 6543` role-level `statement_timeout` verification pending staging.)*
  - **GAP-21 (partial):** Isolated `test_get_engine_fails_safely_without_database_url` from local `.env` for single-run full-suite reproducibility.
- **Zero Migrations · Zero New Dependencies.**

### Subphase 4.7C — Runtime Controls, Observability & Assessment Deployment Compatibility *(IMPLEMENTED — READY FOR INDEPENDENT REVIEW)*
- **Completed / Verified Scope:**
  - **GAP-10** (`RESOLVED_AND_VERIFIED`): PG-backed IP + normalized-email login rate limit (`429 + Retry-After`), generous eval IP rate limit preserving exact schemas, bounded idempotent cleanup for expired `operator_sessions`, `eval_tms_key_enc`, and `rate_limit_buckets`.
  - **GAP-14 (foundation) & GAP-08 heartbeat** (`PARTIALLY_RESOLVED` / `IMPLEMENTED_NOT_FULLY_VERIFIED`): Low-cardinality PII-free counters, authorized `GET /api/v1/ops/observability`, persistent multi-worker `worker_heartbeats`, honest `/ready` freshness + `worker_required_for_readiness`.
  - **GAP-17 (backend kill switch)** (`PARTIALLY_RESOLVED`): Migration `20261226_0007` (`tenants.automation_enabled`) enforced across outbox, `ActionExecutor`, `ConversationOrchestrator`, and `WorkerJobHandlers` (`STOP` & `HUMAN_REPLY` preserved).
  - **Assessment deployment compatibility documented:** [PHASE_4_7C_ASSESSMENT_DEPLOYMENT_COMPATIBILITY.md](PHASE_4_7C_ASSESSMENT_DEPLOYMENT_COMPATIBILITY.md).
- **Dependencies:** Independent review & approval of Phase 4.7C.

### Subphase 4.7D — Deployment Artifacts, CI/CD, Supabase Staging & DB Hardening *(NOT STARTED)*
- **Objective:** Establish reproducible builds, automated CI gates, and staging Supabase verification.
- **Scope:**
  - **GAP-06:** `Dockerfile` (API + worker targets), `render.yaml`/`railway.toml` + `vercel.json` drafts, pinned Python lockfile, GitHub Actions CI (`pytest` PG18, `alembic check`, `typecheck`/`lint`/`build`, `pip-audit`/`npm audit`).
  - **GAP-07 + GAP-11 (staging):** Provision staging Supabase, apply migrations, enforce append-only grants/triggers on `audit_logs` & `shipment_timeline`, configure role-level `ALTER ROLE ... SET statement_timeout = '15s'`, verify `DB_USE_TRANSACTION_POOLER=true` on port `6543`, verify real TLS/HSTS & POSIX `SIGTERM` drain, run timed backup/restore drill.
  - **GAP-21 (remaining cleanup):** Stale docstrings, Starlette `HTTP_422_UNPROCESSABLE_ENTITY` & `httpx` TestClient deprecation warnings, `ilike` wildcard escaping.
- **Dependencies:** 4.7C, hosting/Supabase access.

### Subphase 4.7E — Live External Integrations & Pilot Validation *(EXTERNAL DEPENDENCIES GATED — NOT STARTED)*
- **Objective:** Connect real external dependencies only after specs, credentials, and approvals exist.
- **Scope:**
  - **GAP-05:** Tenant TMS secret resolver (`tms_api_key_ref`) + scheduled `GET /v1/ndr` poller (unblocks `GAP-03` TMS half).
  - **GAP-16:** PG-backed cross-process TMS rate limiter + 24h pincode cache.
  - **GAP-01 (signing follow-up) & GAP-12:** Verify live TMS webhook signing & remaining `[UNVERIFIED]` behaviors.
  - **GAP-04:** Real WhatsApp/messaging `MessageDispatcher` adapter, signed idempotent delivery-receipt webhook, `DELIVERED` status (unblocks `GAP-03` messaging half).
  - **GAP-13 & GAP-15:** Confirm Gemini paid-tier DPA/model ID; run automated 300-case eval harness & INR unit-cost model vs ₹10 target.
  - **GAP-22 (if feed available):** Ingest physical doorstep final delivery/RTO status.
- **Dependencies:** 4.7D + Dellivery TMS / WhatsApp / Gemini approvals.

### Subphase 4.7F — Operator Admin UI, DSAR & Controlled Pilot Launch Gate *(NOT STARTED)*
- **Scope:**
  - **GAP-17 (UI & brands):** `/actions` (`UNKNOWN` / `FAILED` / `UNKNOWN_DISPATCH` queue), `/settings` (`operators`, `suppressions`, kill switch), `brands` table/API/filters.
  - **GAP-18:** DSAR anonymization + `messages.body_raw` retention TTL job.
  - **GAP-19:** `GET /api/v1/actions/{id}`, `next_reconcile_at` on `ActionRequestSummary`, dispatch-time payment URL check.
  - **GAP-20:** Physical mobile touch & screen-reader QA + 2-tab conflict browser test.
- **Dependencies:** 4.7C–4.7E.
