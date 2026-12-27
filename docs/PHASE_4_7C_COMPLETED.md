# Phase 4.7C — Completed Report: Runtime Controls, Observability & Assessment Deployment Compatibility

**Status:** `COMPLETE, READY FOR INDEPENDENT REVIEW`  
**Date:** 2026-12-26  
**Database Migration Added:** `backend/alembic/versions/20261226_0007_runtime_controls.py` (`tenants.automation_enabled`, `rate_limit_buckets`, `worker_heartbeats`)  
**Dependencies Added:** **None** *(zero Redis, zero Twilio/Meta/WhatsApp SDKs)*

---

## 1. Summary of Implemented Scope

### GAP-10 — PostgreSQL-Backed Rate Limiting & Bounded Cleanup (`RESOLVED_AND_VERIFIED`)
- **Migration & models:** Added `rate_limit_buckets` (SHA-256 hashed bucket keys only — zero raw IPs or emails stored).
- **Rate limiter (`backend/app/services/ops/rate_limit.py`):** Atomic single-statement PostgreSQL `INSERT ... ON CONFLICT (bucket_key) DO UPDATE` fixed-window counter with automatic window reset. Safe across multiple API replicas.
- **`POST /api/v1/auth/login` (`backend/app/api/v1/auth.py`):** Enforces both IP (`LOGIN_RATE_LIMIT_IP_MAX=20/60s`) and normalized-email (`LOGIN_RATE_LIMIT_EMAIL_MAX=10/60s`) limits, returning HTTP `429` with `Retry-After` header (via new optional `AppError.headers`), generic error message, zero account enumeration, and zero password/email/IP logging.
- **`/api/eval/*` (`backend/app/api/v1/eval.py`):** Enforces generous IP limits (`EVAL_CREATE_RATE_LIMIT_IP_MAX=60/60s`, `EVAL_MESSAGE_RATE_LIMIT_IP_MAX=120/60s`) with `429` + `Retry-After` — preserving exact request/response schemas, zero operator auth, and real synchronous TMS execution.
- **Bounded idempotent cleanup (`backend/app/services/ops/cleanup.py`):** Deletes expired/long-revoked `operator_sessions`, nulls eligible expired `conversations.eval_tms_key_enc` (preserving conversation & metrics rows), and deletes expired `rate_limit_buckets` in bounded `LIMIT :batch_size` batches. **Never** deletes `audit_logs` or `shipment_timeline`. Integrated into `BackgroundWorker._maybe_run_maintenance()` (exception-isolated so cleanup blips never crash the worker).

### GAP-14 Foundation & GAP-08 — Observability & Persistent Worker Heartbeat
- **Telemetry (`backend/app/services/ops/telemetry.py`):** Thread-safe, low-cardinality, zero-PII integer counters (`tms_errors`, `tms_429_responses`, `tms_5xx_responses`, `gemini_errors`, `gemini_fallbacks`, `stop_processing_failures`, cleanup runs/failures/counts). Wired into `tms/client.py`, `orchestrator.py`, and `workers/__main__.py`.
- **Heartbeat (`backend/app/services/ops/heartbeat.py`):** Persistent multi-worker `worker_heartbeats` table (`upsert_worker_heartbeat()`, `get_worker_heartbeat_status()`). Never fabricates heartbeats; reports `None` when no worker row exists.
- **Readiness (`backend/app/main.py`, `backend/app/schemas/health.py`):** `/ready` & `/api/v1/ready` now report `database_reachable`, `worker_heartbeat_fresh`, `worker_heartbeat_age_seconds`, and `worker_required`. With `WORKER_REQUIRED_FOR_READINESS=false` (default), the synchronous assessment website-chat API stays `200 ready` without a separate worker. Setting `true` returns `503` if heartbeat is missing or stale.
- **Authorized endpoint (`backend/app/api/v1/ops.py`):** `GET /api/v1/ops/observability` requires `Permission.VIEW_METRICS`, scopes strictly to `principal.tenant_id`, emits `Cache-Control: private, no-store` (also added `/api/v1/ops` to `no_store_prefixes` in `main.py`), and exposes aggregate DB counts + process telemetry only.

### GAP-17 — Tenant Automation Kill Switch (`PARTIALLY_RESOLVED` — Backend Complete)
- Added `tenants.automation_enabled BOOLEAN NOT NULL DEFAULT true` (migration `0007`) and fail-closed helper `is_tenant_automation_enabled(session, tenant_id=...)` (`backend/app/services/ops/automation.py`). Missing tenants fail closed (`False`).
- Enforced immediately before autonomous execution in:
  - `TransactionalOutboxService._check_standard_eligibility_under_lock()` — blocks AI-owned purposes (`NORMAL_RECOVERY`, `REMINDER`, `SYSTEM_NOTICE`); **preserves** `HUMAN_REPLY` and `OPT_OUT_CONFIRMATION`.
  - `ActionExecutor._phase_a_claim()` — blocks non-`OPT_OUT` automated TMS mutations (`PREFLIGHT_FAILED` / `automation_disabled`, zero TMS calls).
  - `ConversationOrchestrator.handle_inbound_turn()` — returns `SKIPPED_AUTOMATION_DISABLED` with zero LLM call / outbound message / TMS mutation. **`STOP` suppression executes first and always wins.**
  - `WorkerJobHandlers` (`_handle_initiate_contact`, `_handle_reminder`, `_handle_no_reply_check`) — safely cancels queued autonomous jobs when toggled off.

### GAP-03 — Staging `SIGTERM` Verification Requirements Documented
Existing worker lifecycle and R2/R3 `staging`/`production` fail-closed blocks were **not** rebuilt or weakened. In staging Linux containers (Phase 4.7D), verify: (1) container orchestrator sends `SIGTERM` with grace period `> shutdown_timeout_seconds` (`30s`), (2) in-flight job completes before exit with zero new claims, (3) `worker_heartbeats` stops updating cleanly, and (4) `dispose_engine_if_initialized()` closes DB pool connections.

### Assessment Deployment Compatibility
See [PHASE_4_7C_ASSESSMENT_DEPLOYMENT_COMPATIBILITY.md](PHASE_4_7C_ASSESSMENT_DEPLOYMENT_COMPATIBILITY.md). The assessment website-chat `/api/eval/*` API flow runs **synchronously** inside FastAPI with the evaluator's own `tms_api_key` — no separate worker, no WhatsApp Cloud API (`GAP-04`), and no tenant credential vault (`GAP-05`) are required for it.

---

## 2. Verification Summary

- **PG 18.4 Alembic (`0001`–`0007`):** `upgrade head` → `downgrade -1` → `upgrade head` → `alembic check` (`No new upgrade operations detected.`), all exit `0`.
- **Focused Phase 4.7C tests:** **`7 passed, 0 failed, 1 warning`** (`4.78s`, exit `0`).
- **Single full backend suite (`backend/`):** **`653 passed, 0 failed, 0 skipped`** (`EXIT=0`).
- **Frontend:** **`53 / 53`** `node:test`, `typecheck`/`lint`/`build` exit `0` (7 routes).
- **Chrome Playwright E2E:** **`ALL_R1_BROWSER_SCENARIOS_PASSED=9`** (`35s`, exit `0`).

See [PHASE_4_7C_TEST_REPORT.md](PHASE_4_7C_TEST_REPORT.md), [PHASE_4_7C_SECURITY_REVIEW.md](PHASE_4_7C_SECURITY_REVIEW.md), and [PHASE_4_7C_REMAINING_GAPS.md](PHASE_4_7C_REMAINING_GAPS.md).
