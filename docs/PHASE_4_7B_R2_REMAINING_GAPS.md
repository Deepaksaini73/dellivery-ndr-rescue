# Phase 4.7B-R2 — Remaining Gaps Summary

**Date:** 2026-12-26 · **Source of Truth:** [PHASE_4_7A_GAP_REGISTER.md](PHASE_4_7A_GAP_REGISTER.md) (all 22 original gaps preserved).

## 1. Status Counts (Unchanged from R1 — Correctness Hardened)

- **`RESOLVED_AND_VERIFIED` (2):** `GAP-02`, `GAP-09`
- **`IMPLEMENTED_NOT_FULLY_VERIFIED` (2):** `GAP-08`, `GAP-11`
- **`PARTIALLY_RESOLVED` (3):** `GAP-01`, `GAP-03`, `GAP-21`
- **`DEFERRED_EXTERNAL_DEPENDENCY` (4):** `GAP-04`, `GAP-12`, `GAP-13`, `GAP-22`
- **`OPEN` (11):** `GAP-05`, `GAP-06`, `GAP-07`, `GAP-10`, `GAP-14`, `GAP-15`, `GAP-16`, `GAP-17`, `GAP-18`, `GAP-19`, `GAP-20`
- **`NOT_APPLICABLE_WITH_EVIDENCE` (0):** —

## 2. Worker Boundary Status Distinction

- **Implemented & tested locally (DI tests):** Resilient `BackgroundWorker` loop, `build_background_worker()`, `SIGTERM`/`SIGINT` → `request_shutdown()` drain/timeout/cancel/disposal lifecycle, and fail-closed rejection of `FakeMessageDispatcher`, `LocalNoOpDispatcher`, `None`, and `worker_factory` in `staging`/`production`.
- **Blocked by missing external integrations:** `GAP-04` (real WhatsApp/messaging provider adapter & receipt webhook) and `GAP-05` (per-tenant TMS credential vault resolver & scheduled `GET /v1/ndr` poller). `python -m app.workers` intentionally exits `1` until both exist.
- **Not verified in staging/production:** Live POSIX container `SIGTERM` drain, live Supavisor (`port 6543`) role-level `statement_timeout`, and real TLS/reverse-proxy HSTS.
