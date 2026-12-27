# Phase 4.7A — Production Readiness Report

**Date:** 2026-12-26 · **Mode:** Strictly read-only discovery & gap assessment (zero code/migration/deployment changes).  
**Verdict:** **`NOT PRODUCTION-READY` — Controlled Real-World Pilot Is Currently Blocked.**  
The application has a strong, well-tested **domain core** (617/617 effective PG18 backend tests, 53/53 frontend `node:test`, 9/9 Chrome Playwright E2E scenarios, zero drift through migration `20261226_0006`), **but** critical runtime, security, deployment, and external-integration gates remain incomplete.

---

## 1. Repository Baseline & Source-vs-Doc Audit

### Verified Implemented Runtime Components
- **Backend (`backend/app/`):** FastAPI modular monolith (`main.py`, `api/router.py`), 16 ORM tables (`models/`), Alembic `20261222_0001`–`20261226_0006`, Pydantic v2 contracts (`schemas/`).
- **Domain Services (`backend/app/services/`):** `tms/` (client, rolling 26 rpm limiter, retry, reads, writes), `ingestion/`, `rules/` (STOP, pincode, address), `actions/` (revisions, executor, reconciler, semantic verifier), `suppression/`, `outbox/` (transactional outbox + `redaction.py`), `ai/` (contracts, language, extractor, PII gate, Gemini REST client, cost, factory), `conversation/` (planner, templates, safety guard, orchestrator), `analytics/` (5 read services).
- **Auth & RBAC (`core/auth.py`, `core/passwords.py`, `api/v1/{auth,operators}.py`):** `scrypt`, opaque `HttpOnly` cookie sessions (`operator_sessions`), CSRF (`Origin`/`Referer` + `X-CSRF-Token`), `ADMIN`/`MANAGER`/`OPERATOR`, legacy HMAC Bearer service tokens.
- **Worker (`workers/`):** `PostgresJobQueue` (incl. `enqueue_in_session()` + `find_orphaned_ready_operator_messages()`), `WorkerJobHandlers`, `BackgroundWorker`.
- **Frontend (`frontend/src/`):** Next.js 15 App Router, 6 active routes (`/`, `/login`, `/shipments`, `/shipments/[awb]`, `/conversations`, `/conversations/[id]`), RBAC navigation, `ConfirmDialog`, `ResolveUnknownPanel`, refresh-gated `ReplyComposer`.

### Mocked / Unwired / Missing Components
- **Messaging provider adapter:** `LocalNoOpDispatcher` (`workers/handlers.py`) & `FakeMessageDispatcher` (`services/outbox/service.py`) only. No real WhatsApp/SMS adapter, no delivery-receipt endpoint, no `DELIVERED` status.
- **Worker daemon entrypoint:** No `__main__.py`, CLI script, or `SIGTERM`/`SIGINT` wiring exists to run `BackgroundWorker.run_forever()` in production.
- **Live TMS polling scheduler:** `TMSReadService.discover_ndrs()` exists, but no scheduled poller invokes it against live tenants; `Tenant.tms_api_key_ref` is never resolved to a secret store.
- **Deployment / CI / Containerization:** **Zero** `Dockerfile`, `docker-compose*`, `render.yaml`, `railway*`, `vercel.json`, `Procfile`, `Makefile`, or `.github/workflows/` files exist. No `.git` directory is present in this workspace.
- **Admin UI pages:** `nav-config.ts` marks `/actions`, `/analytics`, and `/settings` as `status: "planned"` — no UI for `/api/v1/operators` or `/api/v1/suppressions`.
- **Automated 300-case eval runner (G1) & Brand config (G2):** Neither exists.

### Stale / Contradictory Documentation Found
- `backend/app/models/__init__.py` docstring says *"All 14 approved pilot tables"* (actually **16** tables after `20261225_0005`).
- `backend/app/core/config.py` docstring calls DB/Gemini/TMS settings *"Phase 0.3 ... placeholders"*.
- `backend/app/workers/queue.py` docstring states *"zero migrations"* (`20261226_0006` alters `messages` used by the queue).
- `backend/app/services/ai/factory.py` docstring still references *"Checkpoint D"*.
- `docs/TMS_LIVE_CONTRACT.md` §4 says *"Pincode 24h caching and cross-process DB-backed rate limiting are deferred to Phase 2"* — neither is implemented.
- References in prior prompts to `docs/PHASE_4_6A_COMPLETED.md` / `docs/PHASE_4_6C_1_COMPLETED.md` do not exist (actual deliverables are `PHASE_4_6A_OPERATIONAL_CONTROLS_DESIGN.md` and `PHASE_4_6C_DESIGN.md`).

---

## 2. Production Architecture Assessment

### A. API Service (`main.py`, `api/router.py`, `core/exceptions.py`, `core/config.py`)
- **Strong:** Explicit `CORS_ORIGINS` (wildcard `*` rejected), centralized safe JSON exception handling, `Cache-Control: private, no-store` on `/shipments`, `/conversations`, `/actions`, and unhandled `500`s.
- **Gaps:**
  - `/health` and `/api/v1/health` are **liveness-only** (return `200 ok` even when PostgreSQL is down; no `/ready` probe).
  - No FastAPI `lifespan` hook disposing SQLAlchemy engine cleanly on shutdown.
  - `docs_url="/docs"` and `redoc_url="/redoc"` remain exposed even when `app_env="production"`.
  - No HTTP security headers (`Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`).
  - `no_store_prefixes` omits `/api/v1/auth`, `/api/v1/operators`, `/api/v1/suppressions`, and `/api/eval/` (note `/api/v1/metrics*` sets headers per route).
  - No rate limiting on `/api/v1/auth/login` or `/api/eval/*`.
  - `config.py` allows booting in `app_env="production"` with `database_url=None`, `pii_encryption_key=None`, `phone_hmac_pepper=None`, and `gemini_api_key=None` (fails lazily per request with `503`).

### B. PostgreSQL (`db/session.py`, `models/`, `alembic/`)
- **Strong:** Tenant-scoped composite FKs, strict CHECK constraints, `BEFORE UPDATE` immutability trigger on `action_requests` (`20261222_0003`), downgrade guards on `0003`/`0004`, clean `0001`–`0006` chain.
- **Gaps:**
  - `create_engine()` uses default pool sizing (`pool_size=5, max_overflow=10`) with no `pool_timeout`, `connect_timeout`, or PostgreSQL `statement_timeout`.
  - No DB role grants / immutability triggers configured for `audit_logs` or `shipment_timeline` (app DB user currently has full DML).
  - No backup/restore runbook, PITR verification, or retention/deletion/DSAR purge job (esp. `messages.body_raw`, `eval_tms_key_enc`, `operator_sessions`).
  - Migrations have only been verified on ephemeral local PG18 — **not** live Supabase PostgreSQL.

### C. Background Workers (`workers/queue.py`, `workers/handlers.py`, `workers/runner.py`)
- **Strong:** `FOR UPDATE SKIP LOCKED`, `locked_at` fencing, bounded retry backoff, `recover_expired_jobs()`, atomic `enqueue_in_session()`, read-only orphan diagnostic, `reminder_count <= 1` DB constraint.
- **Gaps:**
  - **Confirmed reliability defect:** `BackgroundWorker.run_forever()` (`runner.py:82–97`) has **no `try/except`** around `run_recovery_sweeps()` or `run_once()` — a single transient DB/network error terminates the entire worker loop!
  - No worker CLI entrypoint or OS signal (`SIGTERM`/`SIGINT`) handler.
  - No dedicated dead-letter alert/inspection surface for `FAILED` jobs or `UNKNOWN_DISPATCH` messages.
  - `handlers.py:490` skips `unverified_or_fabricated_url` at dispatch time (relies on generation-time check).

### D. Messaging & Transactional Outbox (`services/outbox/`)
- **Strong:** Atomic one-shot `CLAIMED -> DISPATCH_STARTED` fencing under `advisory_lock -> conversation_state -> messages`, `dispatch_claim_token` mandatory, post-lock clock sampling, crash recovery never blindly resends, `body_raw` vs redacted `body_redacted` separation.
- **Gaps:**
  - No real WhatsApp/SMS adapter; no delivery receipts or `DELIVERED` state.
  - No WhatsApp template approval/registry management (24-hour customer care window compliance).
  - `messages.body_raw` stored in plaintext DB column (needs restricted DB privileges & retention TTL).

### E. TMS Integration (`services/tms/`, `api/v1/webhooks.py`)
- **Strong:** Single async client, 26 req/60s/key rolling limiter, bounded retries, zero blind write retry on ambiguous timeout, centralized path redaction, semantic verifier checking exact live response fields (`RTO_CONFIRMED` + `next_attempt: null`, `payment_link`, `valid`+`serviceable`).
- **Gaps:**
  - **Confirmed P0 defect:** `POST /api/v1/webhooks/tms` (`webhooks.py`) has **zero authentication and zero signature verification** (`signature_verified=False` always) and trusts caller-supplied `tenant_id`.
  - Rate limiter is **process-local** only (multiple API/worker replicas could exceed 30 req/min/key!).
  - No 24-hour pincode cache (extra quota burn).
  - `Tenant.tms_api_key_ref` is unused (no live tenant credential resolution).
  - Phase 1.5 `[UNVERIFIED]` items remain open (long-term `Idempotency-Key` TTL, concurrent duplicate TMS writes, live `429 Retry-After` format, `5xx` body shape, webhook registration/signing, post-RTO/opt-out write ordering).

### F. AI / Gemini (`services/ai/`)
- **Strong:** Strict `SafeAIInput` boundary (no raw PII, no caller-supplied `PIIGateResult`), 10s monotonic total deadline, max 1 repair retry, `temperature=0.0`, zero tools/function calling, fail-closed Tamil/unsupported scripts, `token_cost_inr` tracking.
- **Gaps:**
  - Live Gemini paid-tier zero-training terms, approved model ID, and measured INR cost vs ₹10 target remain **unverified**.
  - No live fallback metric/alerting when Gemini returns `5xx`/`429`/timeout.
  - No prompt version registry beyond literal `'1.0'` in `gemini_client.py`.
  - No Tamil opt-out phrase detection (fails closed safely as `AMBIGUOUS`).

### G. Frontend (`frontend/src/`)
- **Strong:** `HttpOnly` cookie session, in-memory CSRF token, strict DTOs, `node:test` (53/53) + real Chrome Playwright (9/9), honest dispatch & verification badges, refresh-gated ambiguous reply protection.
- **Gaps:**
  - Missing UI pages for `operators` (`/settings`), `suppressions`, and queue/`UNKNOWN` backlog (`/actions`).
  - No standalone `GET /api/v1/actions/{id}` or `next_reconcile_at` visibility on `ActionRequestSummary`.
  - No physical mobile touch QA or assistive screen-reader walkthrough.

---

## 3. Deployment & Operations Readiness Summary

| Area | Configured in Repo? | Status |
| --- | :---: | --- |
| Dockerfile / Compose / Hosting YAML (`render.yaml`, `vercel.json`) | **No** | Theoretical only (mentioned in README/ARCHITECTURE) |
| CI/CD (`.github/workflows/`) | **No** | Manual local commands only |
| Backend lockfile / hash pinning | **No** | Ranged `requirements.txt` only (`frontend/package-lock.json` exists) |
| API / Worker process separation | **Partial** | `BackgroundWorker` class exists; no CLI entrypoint |
| Supabase PG migrations & role grants | **No** | Local ephemeral PG18 only |
| Secret management & key rotation | **Broken at runtime** | `deps.py:get_runtime_crypto()` drops previous keys/peppers! |
| TLS / HSTS / Security Headers | **No** | Assumed at proxy; no app middleware |
| Readiness probe (`/ready`) | **No** | Liveness only (`/health`) |
| Monitoring, Prometheus/OTel metrics, tracing, alerting, Sentry | **No** | Structured JSON stdout logs only |
| Backups, restore drill, rollback runbook | **No** | Not documented or tested |
| Staging vs production isolation | **No** | `app_env` enum exists; no infra config |

---

## 4. Pilot Readiness & Economics Assessment

### Can a Controlled Pilot Run Today?
**NO.** Even for a small 1-brand controlled pilot, these P0/P1 blockers must close first:
1. Authenticate/disable unauthenticated `POST /api/v1/webhooks/tms` (or restrict to internal network + verify HMAC once provider contract exists).
2. Wire `pii_encryption_previous_keys` and `phone_hmac_previous_peppers` in `deps.py:get_runtime_crypto()`.
3. Harden `BackgroundWorker.run_forever()` error recovery + add CLI entrypoint with `SIGTERM` handling.
4. Select & integrate a real messaging provider (or explicitly restrict pilot to sandbox web-chat) and define 24h template/consent compliance.
5. Provision live Supabase PG18, apply `0001`–`0006`, set DB pool/timeouts + immutability grants, verify backups/restore.
6. Confirm Gemini paid-tier zero-training terms & model ID; verify live TMS `[UNVERIFIED]` items.
7. Build deployment artifacts (Docker/Render/Vercel/CI), `/ready` probe, startup config validation, security headers, login rate limiting, and monitoring/alerting.

### G1 Metrics & Evaluation Harness Readiness
| Metric | Measurable Today? | Caveat |
| --- | :---: | --- |
| NDR volume, open/closed/handoff/STOP counts | **Yes** | Live-only (`is_eval=false`), PG18 verified |
| Contact / response / dispatch initiation latency | **Yes** | Measures backend `DISPATCH_STARTED`, **not** customer WhatsApp receipt |
| Verified recovery action rate & reattempt action success | **Yes** | Measures TMS instruction verification only — **NOT** physical doorstep delivery |
| `UNKNOWN` actions & failed reattempt writes | **Yes** | Surfaced in overview & breakdowns |
| AI token cost / conversation & per verified recovery | **Partial** | `messages.token_cost_inr` only; excludes WhatsApp/SMS & infra costs; `unavailable` when unpriced |
| **Physical doorstep delivery / true RTO prevention (31%→<24%)** | **No** | No courier final-delivery outcome feed exists |
| **Actual customer delivery / duplicate outbound receipts** | **No** | No real messaging provider delivery receipts |
| **False recovery claims (automated audit)** | **Partial** | Guardrails prevent false UI claims; no continuous post-reattempt audit feed |
| **300-case automated evaluation harness** | **No** | Sync eval HTTP APIs exist; automated 300-conversation runner script missing |

### Pilot Kill Switch & Entry Criteria (Required Before Go-Live)
- Kill switch: per-tenant `automation_enabled` flag (not yet implemented — currently operators can only take over individual conversations or revoke credentials).
- Entry criteria: signed consent/DLP policy, approved official ops contact, confirmed holiday calendar & attempt cutoffs, named on-call owner, verified backup restore, and green staging smoke test.
