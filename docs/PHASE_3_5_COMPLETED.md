# Phase 3.5 — API, Dashboard Backend & Integration (Completed)

**Status:** **`COMPLETE`** · **Migrations Added:** **None** · **Frontend Pages Built:** **None** (Phase 4)

## 1. Files Created & Modified
- [auth.py](../backend/app/core/auth.py) — fail-closed HMAC-SHA256 bearer auth + `ADMIN`/`MANAGER`/`OPERATOR` RBAC.
- [deps.py](../backend/app/api/deps.py) — injectable runtime DB, crypto, AI extractor, model name, and eval TMS client builder.
- [eval.py](../backend/app/api/v1/eval.py) — exact evaluator endpoints with encrypted `eval_tms_key_enc` storage and synchronous real TMS writes.
- [shipments.py](../backend/app/api/v1/shipments.py) — paginated/filterable/searchable shipment list, detail, and timeline (masked pincode/phone).
- [conversations.py](../backend/app/api/v1/conversations.py) — queue list, detail (omitting `body_raw` & `eval_tms_key_enc`), takeover, release, and operator reply.
- [actions.py](../backend/app/api/v1/actions.py) — `MANAGER`/`ADMIN`-gated manual `UNKNOWN` resolution (`MANUALLY_VERIFIED` + `claim_token` fencing + audit log) & suppression list.
- [webhooks.py](../backend/app/api/v1/webhooks.py) — idempotent `ndr.created` webhook ingestion (`signature_verified=False` honestly documented).
- [metrics.py](../backend/app/api/v1/metrics.py) — live-only (`is_eval=False`) operational & client KPI metrics.
- [router.py](../backend/app/api/router.py) — wired all routers cleanly.
- [test_api_phase3_postgres.py](../backend/tests/test_api_phase3_postgres.py) — 2 comprehensive FastAPI + PG18 E2E tests.

## 2. Verification
- Exact evaluator schemas, synchronous TMS write execution, encrypted key storage, invalid key (`401`), and missing AWB (`404`) verified.
- Unauthenticated `401`, RBAC `403`, cross-tenant IDOR `404`, takeover/reply/release, manual `UNKNOWN` resolution (`claim_token` bumped + audit log), webhook dedup (`signature_verified=False`), and eval-excluded metrics all passing on real PG18.
- Included in full suite: **497 passed, 1 warning, 0 skipped**.
