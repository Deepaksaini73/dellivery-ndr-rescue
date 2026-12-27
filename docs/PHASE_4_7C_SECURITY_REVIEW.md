# Phase 4.7C — Security Review

**Date:** 2026-12-26  
**Scope:** `GAP-10`, `GAP-14` foundation, `GAP-08` heartbeat/readiness, `GAP-17` backend kill switch.  
**Verdict:** `PASS (scoped to Phase 4.7C; overall platform remains NOT PRODUCTION-READY until Phase 4.7D–4.7F close)`

---

## 1. Security Controls Verified

| Control | Implementation | Evidence | Residual Risk |
| --- | --- | --- | --- |
| **Shared PG login rate limit (`GAP-10`)** | Atomic `INSERT ... ON CONFLICT DO UPDATE` by SHA-256 hashed IP & normalized email; returns `429` + `Retry-After`. | `test_gap10_login_rate_limiting_*`, `test_gap10_concurrent_rate_limit_and_window_reset` | Behind a reverse proxy, ensure trusted proxy IP forwarding (`X-Forwarded-For` handling) is configured in staging. |
| **Eval rate limit without breaking contracts (`GAP-10`)** | Generous IP-only PG limiter (`60/60s` create, `120/60s` message); no operator auth added; exact JSON contracts preserved. | `test_gap10_eval_rate_limit_returns_429_without_breaking_contract` | None. |
| **No raw PII/IP/email in `rate_limit_buckets` (`GAP-10`)** | `hash_rate_limit_key()` hashes identifiers with SHA-256 before persistence. | Verified DB contains no raw email or `"testclient"`. | Periodic cleanup requires active worker or scheduled cron. |
| **Bounded cleanup safety (`GAP-10`)** | Batch-limited (`LIMIT :batch_size`); never deletes `audit_logs`, `shipment_timeline`, or `conversations` rows. | `test_gap10_bounded_cleanup_preserves_audit_and_timeline` | None. |
| **Authorized PII-free observability (`GAP-14`)** | `GET /api/v1/ops/observability` requires `Permission.VIEW_METRICS`, uses `principal.tenant_id`, sets `Cache-Control: private, no-store`, and exposes integer counts only. | `test_gap08_gap14_heartbeat_readiness_and_observability_auth_privacy` | External alert delivery/paging remains open (`Phase 4.7D`). |
| **Honest heartbeat readiness (`GAP-08`)** | Reads actual `worker_heartbeats` table; returns `None` when absent; never fabricates freshness. | Same test. | Multi-service prod must set `WORKER_REQUIRED_FOR_READINESS=true`. |
| **Fail-closed kill switch (`GAP-17`)** | Missing tenant returns `False`; blocks AI outbox, non-`OPT_OUT` TMS mutations, queued autonomous jobs, and orchestrator LLM/actions. `STOP` & `HUMAN_REPLY` preserved. | `test_gap17_kill_switch_blocks_autonomous_paths_preserves_stop_and_human` | No admin toggle UI yet (`Phase 4.7F`). |
| **Phase 4.7B/R2/R3 gates preserved** | Webhook `503` disabled, `FakeMessageDispatcher`/`LocalNoOpDispatcher`/`worker_factory` rejected, unconditional `GAP-05` fail-closed in `staging`/`production`. | All `653/653` PG 18.4 backend tests green. | Unchanged. |

## 2. Secrets & Hygiene

- Zero `.env` files read, printed, modified, or included in the review archive.
- Zero live customer messages, live TMS writes, invented provider contracts, or deployments performed.
