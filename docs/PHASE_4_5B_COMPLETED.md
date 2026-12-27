# Phase 4.5B — Shipments & Conversations Backend Read API Hardening (Completed)

**Status:** **`COMPLETE, AWAITING INDEPENDENT REVIEW`** *(backend hardening G1–G4 & G6 only; Phase 4.5B frontend UI and Phase 4.6+ remain `NOT STARTED`)*  
**Migrations / Indexes / Dependencies Added:** **None** *(reuses `20261222_0001`–`20261225_0005`)*  
**Frontend / Auth Architecture / Evaluator / Worker / TMS Changes:** **None**

---

## 1. Files Modified & Added
- **Modified:** [main.py](../backend/app/main.py) — centralized HTTP middleware enforcing `Cache-Control: private, no-store` on `/api/v1/shipments` and `/api/v1/conversations` (and all subpaths) across `200`, `401`, `403`, `404`, `422`, and handled error responses without altering CORS, cookies, or CSRF.
- **Modified:** [shipment.py](../backend/app/schemas/shipment.py) — updated `ActionRequestSummary`, `ShipmentDetailResponse`, and `ShipmentTimelineItem` (see Section 3).
- **Modified:** [shipments.py](../backend/app/api/v1/shipments.py) — implemented G1, G2, G3, G4, G6 and shared `build_action_request_summary()`.
- **Modified:** [conversations.py](../backend/app/api/v1/conversations.py) — tightened G2 eval-tenant/eval-NDR filtering & tenant-scoped joins, deterministic `started_at DESC, id DESC` / `created_at ASC, id ASC` ordering, and reused `build_action_request_summary()` (G4).
- **Added:** [test_phase4_5b_read_api_hardening_postgres.py](../backend/tests/test_phase4_5b_read_api_hardening_postgres.py) — 6 tests covering G1, G2, G3, G4, G6, and defensive actor mapping.
- **Updated:** [PROJECT_STATUS.md](../PROJECT_STATUS.md)
- **Archive:** `exports/Dellivery_NDR_Rescue_Phase4_5B_Review.zip`

## 2. Hardening Implemented (G1, G2, G3, G4, G6)
- **G1 — Latest NDR Conversation Relationship & Deterministic Ordering:**
  - Added `latest_ndr_conversation_id: UUID | None = None` to `ShipmentDetailResponse` **only** (omitted from `ShipmentSummary`).
  - Both `list_shipments` and `get_shipment_detail` use identical deterministic ordering: `attempted_at DESC, attempt_no DESC, id DESC`.
  - Resolves strictly the live `Conversation` (`is_eval = false`, same `tenant_id`) attached to that exact `latest_ndr.id`; returns `null` if none exists and never substitutes an older NDR's conversation.
- **G2 — Evaluation Isolation & Private Cache Headers:**
  - Excludes evaluation-only tenants (`tenants.is_eval_tenant = true`), eval NDRs (`ndr_events.source = 'eval'`), and eval conversations (`conversations.is_eval = true`) across all 5 read endpoints and nested `latest_ndr`, `latest_ndr_conversation_id`, `latest_action`, `timeline`, and `reason_code` queries.
  - Preserves legitimate live records (including shipments without NDRs and live/null-NDR timeline rows on mixed shipments).
  - Centralized middleware sets `Cache-Control: private, no-store` on all responses from `/api/v1/shipments*` and `/api/v1/conversations*` (verified on `200`, `401`, `403`, `404`, `422`).
  - Evaluator endpoints (`POST /api/eval/...`) untouched and verified passing.
- **G3 — Shipment-List N+1 Query Removal:**
  - Replaced the per-shipment `SELECT ndr_events` loop with a `paged_shipments` CTE + `LEFT OUTER JOIN` against a `ROW_NUMBER() OVER (PARTITION BY shipment_id ORDER BY attempted_at DESC, attempt_no DESC, id DESC)` CTE (`rn == 1`).
  - Stable pagination order: `Shipment.updated_at DESC, Shipment.id DESC`.
  - Measured SQL statement counts on PostgreSQL 18 (Bearer auth = 0 DB auth queries):
    - `per_page=2`: **`2`** SQL statements (`COUNT(*)` + paginated `LEFT JOIN`)
    - `per_page=20` (page 1): **`2`** SQL statements
    - `per_page=20` (page 2): **`2`** SQL statements
    - *(With cookie-session auth, add the existing 4 auth statements → `6` bounded statements total regardless of page size.)*
  - Zero duplicate shipment rows across 25 shipments (mix of 0, 1, and 3 NDRs). No new index added.
- **G4 — Safe Action Verification Information:**
  - Added to `ActionRequestSummary` (returned by both shipment detail and conversation detail):
    - `verification_status: ActionVerificationStatus | None = None` *(never fabricated as `VERIFIED` for missing/legacy records)*
    - `error_code: str | None = None` *(strictly sanitized via `^[a-z0-9_:-]{1,64}$`; free-text/PII-bearing strings dropped to `None`)*
    - `reconciliation_attempts: int | None = Field(default=None, ge=0)`
  - Strictly omits `payload_json`, `payload_hash`, `idempotency_key`, `claim_token`, `claimed_by`, and raw provider responses.
- **G6 — Privacy-Safe Shipment Timeline API:**
  - Removed raw `summary` and raw `metadata_json` from `ShipmentTimelineItem` (stored DB rows remain completely untouched!).
  - Public schema returns strictly: `id`, `event_type`, `description`, `actor`, `created_at`.
  - Reuses `TIMELINE_ALLOWLIST` from `app.services.analytics.activity` as single source of truth; unknown `event_type` maps to `event_type="OTHER"` and `description="Recorded shipment event."`.
  - Actor maps strictly to `TimelineActor` enum values or `"unknown"` fallback.

## 3. Exact Verification Results
Executed on disposable local PostgreSQL 18 clusters (stopped and deleted after each run):
- **Python compile (`py_compile`):** **`PY_COMPILE_OK`** (`app/main.py`, `app/schemas/shipment.py`, `app/api/v1/shipments.py`, `app/api/v1/conversations.py`, `tests/test_phase4_5b_read_api_hardening_postgres.py`).
- **Alembic (`task-2535`):** `alembic upgrade head` (`20261222_0001 → 20261225_0005`) **PASS**; `alembic check` → **`No new upgrade operations detected.`**
- **Focused G1–G6 tests (`task-2535`):** `pytest tests/test_phase4_5b_read_api_hardening_postgres.py -o addopts="" --tb=short` → **`6 passed, 2 warnings in 5.84s`** (`G1_G6_EXIT=0`).
- **Targeted regression suite (`task-2529`):** `test_api_phase3_postgres.py`, `test_api_analytics_postgres.py`, `test_auth_rbac_csrf_postgres.py`, `test_action_reconciler.py`, `test_action_executor.py`, `test_schemas.py` → **`27 passed`** (`REGRESSION_EXIT=0`).
- **Full backend PG18 suite (`task-2535`, from `backend/`, 608 collected):** **`1 failed, 607 passed, 9 warnings in 50.82s`** (`FULL_SUITE_EXIT=1`, `0 skipped`).
  - **Environment-dependent baseline failure (1):** `tests/test_db_models.py::test_get_engine_fails_safely_without_database_url` (fails only when local `backend/.env`/`../.env` provides `DATABASE_URL`).
  - **Clean-cwd reproduction (`task-2523`, no `.env`/`../.env`, `DATABASE_URL` unset):** **`1 passed, 9 deselected in 1.08s`** (`CLEAN_CWD_EXIT=0`).
- **Warnings (9 total):** 1 pre-existing `TestClient` `StarletteDeprecationWarning` + 8 `HTTP_422_UNPROCESSABLE_ENTITY` deprecation warnings (no functional impact).
- **Tools unavailable:** `ruff` and `mypy` are **`NOT_INSTALLED`** in `backend/.venv`.

## 4. Deferred Items & Known Limitations
- **G5 (deferred):** Full historical `ndrs[]`, `conversations[]`, and `actions[]` lists on detail endpoints remain deferred; `latest_ndr`, `latest_ndr_conversation_id`, and `latest_action` represent the latest live NDR only.
- **G7 (deferred):** `awb` search, `language`, date-range filters, and `last_activity_at` on `GET /api/v1/conversations` remain deferred.
- **Timeline `event_type` breaking-change note:** `ShipmentTimelineItem` intentionally removed `summary` and `metadata_json` in favor of `description` (G6 privacy requirement). Frontend Phase 4.5B UI has not started yet, so zero active frontend consumers are broken.
- **Scale note:** No speculative indexes added; re-evaluate query plans at production data volume (10k–100k+ rows).
- **Remaining readiness items:** Live Supabase migration & env-key provisioning, live TMS `Idempotency-Key` TTL & webhook signing verification, and Phase 4.5B frontend UI implementation (not started).
