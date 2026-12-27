# Phase 4.7B-R1 — Security Review

**Date:** 2026-12-26  
**Scope:** Worker daemon lifecycle & signal wiring (`GAP-03`), deterministic DB-URL env isolation (`GAP-21`), direct PG18 vs Supavisor timeout boundaries (`GAP-11`), documentation reconciliation (`ARCHITECTURE.md`, gap register, roadmap).  
**Verdict:** `PASS (scoped to Phase 4.7B-R1; overall system remains NOT PRODUCTION-READY until Phase 4.7C–4.7F close)`

---

## 1. Security & Safety Properties Verified

| Area | Control / Fix | Guarantee | Residual Risk / Follow-Up |
| --- | --- | --- | --- |
| **No fake prod dispatcher (`GAP-03` / `GAP-04`)** | `resolve_worker_dispatcher()` rejects both `None` and `LocalNoOpDispatcher` when `app_env in ("staging", "production")`. | Production cannot silently drop customer notifications via a no-op adapter. | Real WhatsApp/SMS adapter remains deferred (`GAP-04`). |
| **No unresolved TMS key bypass (`GAP-03` / `GAP-05`)** | `run_worker_daemon()` fails closed (`exit 1`) when `tms_client` is `None` (no live per-tenant vault resolver yet). | Worker never starts with hardcoded/dummy TMS credentials or silent no-op writes. | Implement tenant `tms_api_key_ref` resolver in Phase 4.7E (`GAP-05`). |
| **Signal & cancellation safety (`GAP-03`)** | `SIGTERM`/`SIGINT` call `worker.request_shutdown()` directly (idempotent `asyncio.Event.set()`). Bounded `shutdown_timeout_seconds` cancels stuck work; external `asyncio.CancelledError` is always re-raised; `dispose_fn()` runs in `finally`. | Clean, deterministic shutdown without orphaned DB connections or swallowed cancellations. | Live POSIX container `SIGTERM` drain requires staging (`Phase 4.7D`). |
| **Safe failure logging (`GAP-03`)** | Worker daemon error logs include only `exception_type`, `environment`, and `shutdown_timeout_seconds` — zero DSNs, tokens, or PII. | No credential or customer data leakage on startup/runtime crashes. | None. |
| **Env-file isolation in test (`GAP-21`)** | `test_get_engine_fails_safely_without_database_url` patches `app.db.session.get_settings` to `Settings(_env_file=None)` without reading or modifying developer `.env` files. | Reproducible test behavior without exposing or mutating local secrets. | None. |
| **SQL statement timeout & Supavisor safety (`GAP-11`)** | `build_engine_kwargs()` sets `echo=False`, `connect_timeout`, `pool_timeout`, `pool_recycle`, and direct-PG `options=-c statement_timeout=...`. Omits startup `options` when `db_use_transaction_pooler=True` (Supabase Supavisor `port 6543`). | Runaway queries are cancelled on direct PG18; no unsupported startup params crash Supavisor. | Role-level `ALTER ROLE ... SET statement_timeout` or `SET LOCAL` must be verified against live Supavisor (`GAP-07`/`GAP-11`). |
| **Regression preservation** | Zero changes to tenant isolation, operator auth/RBAC, CSRF, `STOP` suppression, AES-256-GCM/HMAC rotation, mandatory reply `Idempotency-Key`, `UNKNOWN` reconciliation, `Cache-Control: private, no-store`, or webhook fail-closed gate. | Existing safety invariants remain untouched and verified by full regression suites. | See [PHASE_4_7B_R1_REMAINING_GAPS.md](PHASE_4_7B_R1_REMAINING_GAPS.md). |

---

## 2. Secrets & Hygiene

- Zero `.env` files were read, printed, modified, or included in the review ZIP.
- Zero live TMS writes, live customer messages, fictional webhook signatures, or production deployments were performed.
