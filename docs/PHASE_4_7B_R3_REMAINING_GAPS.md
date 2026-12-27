# Phase 4.7B-R3 — Remaining Gaps Summary

**Date:** 2026-12-26 · **Source of Truth:** [PHASE_4_7A_GAP_REGISTER.md](PHASE_4_7A_GAP_REGISTER.md) (all 22 original gaps preserved).

## 1. Status Counts

- **`RESOLVED_AND_VERIFIED` (2):** `GAP-02`, `GAP-09`
- **`IMPLEMENTED_NOT_FULLY_VERIFIED` (2):** `GAP-08`, `GAP-11`
- **`PARTIALLY_RESOLVED` (3):** `GAP-01`, `GAP-03`, `GAP-21`
- **`DEFERRED_EXTERNAL_DEPENDENCY` (4):** `GAP-04`, `GAP-12`, `GAP-13`, `GAP-22`
- **`OPEN` (11):** `GAP-05`, `GAP-06`, `GAP-07`, `GAP-10`, `GAP-14`, `GAP-15`, `GAP-16`, `GAP-17`, `GAP-18`, `GAP-19`, `GAP-20`
- **`NOT_APPLICABLE_WITH_EVIDENCE` (0):** —

## 2. `GAP-05` Remaining Scope (Still `OPEN`)

- `Tenant.tms_api_key_ref` is defined in `backend/app/models/tenant.py` but unused.
- `TMSClientConfig` holds a single `api_key: SecretStr`.
- Both `run_worker_daemon()` and `build_background_worker()` now fail closed unconditionally in `staging`/`production` until a real per-tenant credential vault resolver and scheduled `GET /v1/ndr` poller are implemented and independently verified.
