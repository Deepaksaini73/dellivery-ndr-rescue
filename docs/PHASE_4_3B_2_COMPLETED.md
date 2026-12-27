# Phase 4.3B.2 — Analytics API Implementation (Completed)

**Status:** **`COMPLETE — READY FOR INDEPENDENT REVIEW`** *(Phase 4.3B overall NOT complete — frontend dashboard UI remains `NOT STARTED`)*  
**Migrations Added:** **None** *(reuses `20261222_0001`–`20261225_0005`)*  
**Dependencies / Models / Frontend / Auth / Worker / Evaluator Changes:** **None**

---

## 1. Files Changed
- **API routes:** [metrics.py](../backend/app/api/v1/metrics.py) — implemented the 5 new read-only Operations Dashboard endpoints and refactored legacy `GET /api/v1/metrics` to delegate strictly to canonical analytics helpers.
- **Canonical helper & sender-type eligibility:** [metrics.py](../backend/app/services/analytics/metrics.py) — added read-only `get_current_action_failure_rate(session, *, tenant_id, window) -> float` so the legacy route does not duplicate SQL or formulas, and applied targeted v2 `MessageSenderType` filtering (`AI`/`HUMAN` for outbound Contact Rate, `first_dispatch_cte`, and dispatch latency; `CUSTOMER` for `has_post_dispatch_inbound` Response Rate). Zero changes to any approved metric formula, denominator, or response schema.
- **Package export:** [__init__.py](../backend/app/services/analytics/__init__.py) — exported `get_current_action_failure_rate`.
- **PostgreSQL 18 integration tests:** [test_api_analytics_postgres.py](../backend/tests/test_api_analytics_postgres.py) (end-to-end API coverage across auth, RBAC, `Cache-Control`, tenant isolation, date-window validation, response semantics, activity privacy/pagination, legacy compatibility, and expired sessions) and [test_analytics_postgres.py](../backend/tests/test_analytics_postgres.py) (added isolated `test_sender_type_eligibility_for_contact_dispatch_and_response_rate` regression test).
- **Review archive:** `exports/Dellivery_NDR_Rescue_Phase4_3B_2_Review_v2.zip` *(supersedes `Dellivery_NDR_Rescue_Phase4_3B_2_Review.zip`)*.

## 2. Endpoints Implemented
All 6 endpoints are **read-only**, require `require_permission(Permission.VIEW_METRICS)`, return `Cache-Control: private, no-store`, accept **no** `tenant_id` parameter, and derive tenant scope strictly from `principal.tenant_id`. All delegate calculations to `backend/app/services/analytics/` (zero formula duplication in route handlers).

| Method & Path | Response Schema | Canonical Service Helper | Query Params |
| --- | --- | --- | --- |
| `GET /api/v1/metrics` | `DashboardMetricsResponse` (legacy, unchanged) | `get_overview_metrics`, `get_performance_metrics`, `get_current_action_failure_rate` | None (default 30d UTC window) |
| `GET /api/v1/metrics/overview` | `OverviewMetricsResponse` | `get_overview_metrics` | `from_at`, `to_at` (optional ISO-8601 UTC) |
| `GET /api/v1/metrics/performance` | `PerformanceMetricsResponse` | `get_performance_metrics` | `from_at`, `to_at` |
| `GET /api/v1/metrics/trends` | `TrendsResponse` | `get_trends` | `from_at`, `to_at`, `granularity=day\|week` |
| `GET /api/v1/metrics/breakdown` | `BreakdownResponse` | `get_breakdowns` | `from_at`, `to_at` |
| `GET /api/v1/metrics/activity` | `ActivityFeedResponse` | `get_activity_feed` | `page>=1`, `1<=per_page<=50`, `category=all\|ndr\|action\|handoff\|opt_out\|operator` |

## 3. Authentication, RBAC, Tenant Isolation & Caching
- **Authentication & RBAC:** Every endpoint uses `Depends(require_permission(Permission.VIEW_METRICS))`. Unauthenticated and expired-session requests return `401`. Verified allowed for `ADMIN`, `MANAGER`, and `OPERATOR`.
- **Tenant isolation:** No endpoint accepts `tenant_id` in query parameters or request body. Spoofed `?tenant_id=<other_tenant_uuid>` is ignored; queries strictly filter by `principal.tenant_id` and `conversations.is_eval = false` via the canonical analytics services.
- **Caching:** `_set_no_store(response)` explicitly sets `Cache-Control: private, no-store` on all 6 endpoints (verified by test assertions across all roles and endpoints).
- **Safe error behavior:** `_parse_window()` wraps `resolve_time_window()` `ValueError` into safe `AppError` responses (`422`, `code="date_range_too_large"` or `"invalid_date_window"`). No raw SQL errors, stack traces, secrets, or PII are returned.

## 4. Date Window Validation
- Reuses `resolve_time_window(from_at=..., to_at=..., now=now)` unchanged:
  - Default window: 30 days ending at `now` (UTC).
  - Half-open interval: `[from_at, to_at)`.
  - Maximum span: 90 days.
  - Naive timestamps, inverted ranges (`from_at >= to_at`), ranges exceeding 90 days, and malformed date strings return `422`.

## 5. Legacy `GET /api/v1/metrics` Compatibility
`DashboardMetricsResponse` schema keys and types are preserved exactly:
- `active_conversations` → `overview.active_ai_cases` (7 non-handoff active states).
- `rescued_shipments` → `overview.verified_recovery_actions` (verified TMS recovery instructions, **NOT** physical doorstep delivery).
- `rto_confirmed` → `overview.confirmed_rtos` (current `SUCCEEDED` verified RTO action).
- `opted_out` → `overview.opted_out`.
- `human_handoff_queue` → `overview.human_handoff_queue`.
- `client_targets.avg_first_contact_minutes` → `performance.avg_time_to_dispatch_initiation_minutes` (dispatch initiation time, **NOT** WhatsApp receipt).
- `client_targets.reattempt_success_rate` → `performance.reattempt_action_success_rate.value`.
- `client_targets.median_resolution_minutes` → `performance.median_chat_resolution_minutes`.
- `client_targets.cost_per_rescued_shipment_inr` → `performance.ai_cost.cost_per_verified_recovery_inr`.
- `client_targets.cost_target_inr` → `performance.ai_cost.cost_target_inr`.
- `operational_rates.contact_rate` → `performance.contact_rate.value or 0.0` (legacy non-nullable float contract).
- `operational_rates.response_rate` → `performance.response_rate.value or 0.0`.
- `operational_rates.recovery_rate` → `performance.verified_recovery_action_rate_terminal.value or 0.0`.
- `operational_rates.failed_tms_action_rate` → `get_current_action_failure_rate()`.
- `operational_rates.human_handoff_rate` / `opt_out_rate` → rounded ratios over `total_ndrs` (`0.0` when `total_ndrs == 0`).

## 6. Verification Results (v2 — Post Sender-Type Correction)
Executed on a fresh disposable local PostgreSQL 18 cluster (free localhost port, stopped and deleted after the run; log `task-2314.log`):
- **Python compile (`py_compile`):** **`PY_COMPILE_OK`** across `backend/app/services/analytics/metrics.py`, `backend/tests/test_analytics_postgres.py`, `backend/app/api/v1/metrics.py`, and `backend/tests/test_api_analytics_postgres.py`.
- **Alembic migrations:** `upgrade head` (`20261222_0001 → 20261225_0005`) **PASS**; `alembic check` → **`No new upgrade operations detected.`**
- **Focused analytics PG18 tests (`tests/test_analytics_postgres.py`):** **`7 passed in 3.95s`** (`ANALYTICS_EXIT=0`).
- **Phase 4.3B.2 API integration tests (`tests/test_api_analytics_postgres.py tests/test_api_phase3_postgres.py`):** **`3 passed, 6 warnings in 10.50s`** (`API_EXIT=0`).
- **Full backend PG18 suite (`pytest -o addopts="" --tb=short`, 600 collected):** **`1 failed, 599 passed, 6 warnings in 33.24s`** (`FULL_SUITE_EXIT=1`, `0 skipped`).
  - Single failure: proven environment-dependent baseline test `tests/test_db_models.py::test_get_engine_fails_safely_without_database_url` (fails only when developer-local `backend/.env` / `../.env` supplies `DATABASE_URL`; previously verified `1 passed` in a clean working directory without `.env`).
- **Static analyzers:** `ruff` and `mypy` are **not installed** in `backend/.venv`.
- **Non-blocking warnings (6 total):**
  - 1 pre-existing `StarletteDeprecationWarning` from `fastapi/testclient.py` (`httpx` vs `httpx2`).
  - 5 `StarletteDeprecationWarning` entries (`'HTTP_422_UNPROCESSABLE_ENTITY' is deprecated. Use 'HTTP_422_UNPROCESSABLE_CONTENT' instead.`) originating from `status.HTTP_422_UNPROCESSABLE_ENTITY` in `backend/app/api/v1/metrics.py` (`_parse_window`) and Starlette's exception handler.

### 6A. Targeted Sender-Type Correction (v2)
Enforced strict `MessageSenderType` enum filtering in [metrics.py](../backend/app/services/analytics/metrics.py) without changing any approved formula, denominator, schema, route, RBAC, or activity-feed behavior:
1. **Contact Rate:** requires `message_purpose IN (NORMAL_RECOVERY, REMINDER, HUMAN_REPLY)`, `dispatch_status = 'DISPATCHED'`, AND `sender_type IN (AI, HUMAN)` (defined via `_RECOVERY_OUTREACH_SENDER_TYPES` using `MessageSenderType`).
2. **First Dispatch & Dispatch Latency (`first_dispatch_cte`):** applies the same `sender_type IN (AI, HUMAN)` filter so `SYSTEM` or `CUSTOMER` messages can never become the first eligible outbound dispatch or distort the response-rate denominator / `avg_time_to_dispatch_initiation_minutes`.
3. **Response Rate (`has_post_dispatch_inbound`):** requires `message_purpose = 'INBOUND'`, `sender_type = 'customer'` (`MessageSenderType.CUSTOMER.value`), `created_at > first_dispatch_started_at`, and matching tenant/conversation.
4. **Regression Test (`test_sender_type_eligibility_for_contact_dispatch_and_response_rate`):** isolated 5-case PG18 tenant verifying `contact_rate = 3/5 = 0.6`, `response_rate = 1/3 = 0.3333`, and `avg_time_to_dispatch_initiation_minutes = 20.0` (mean of genuine `10m`/`20m`/`30m` AI/HUMAN dispatches with decoy `1m`/`2m`/`3m` `SYSTEM`/`CUSTOMER` dispatches and post-dispatch `HUMAN`/`AI`/`SYSTEM` `INBOUND` messages excluded).

## 7. `EXPLAIN (ANALYZE, BUFFERS)` Findings
Sample activity-feed join check run on the temp PG18 test database:
- **Sample row counts:** `conversations=28`, `shipment_timeline=13`, `audit_logs=12`.
- **Verbatim plan (`EXPLAIN_ACTIVITY_PLAN`):**
  ```text
  Limit  (cost=32.16..32.17 rows=1 width=24) (actual time=0.083..0.085 rows=7.00 loops=1)
    Buffers: shared hit=5
    ->  Sort  (cost=32.16..32.17 rows=1 width=24) (actual time=0.082..0.084 rows=7.00 loops=1)
          Sort Key: st.created_at DESC
          Sort Method: quicksort  Memory: 25kB
          Buffers: shared hit=5
          ->  Hash Join  (cost=16.82..32.15 rows=1 width=24) (actual time=0.057..0.063 rows=7.00 loops=1)
                Hash Cond: ((st.tenant_id = c.tenant_id) AND (st.ndr_event_id = c.ndr_event_id))
                Buffers: shared hit=2
                ->  Seq Scan on shipment_timeline st  (cost=0.00..13.50 rows=348 width=56) (actual time=0.011..0.013 rows=12.00 loops=1)
                      Filter: (ndr_event_id IS NOT NULL)
                      Rows Removed by Filter: 1
                      Buffers: shared hit=1
                ->  Hash  (cost=13.90..13.90 rows=195 width=32) (actual time=0.029..0.030 rows=24.00 loops=1)
                      Buckets: 1024  Batches: 1  Memory Usage: 10kB
                      Buffers: shared hit=1
                      ->  Seq Scan on conversations c  (cost=0.00..13.90 rows=195 width=32) (actual time=0.009..0.013 rows=24.00 loops=1)
                            Filter: (NOT is_eval)
                            Rows Removed by Filter: 4
                            Buffers: shared hit=1
  Planning:
    Buffers: shared hit=132
  Planning Time: 0.496 ms
  Execution Time: 0.124 ms
  ```
- **Index decision:** **No migration/index created.** With only 28 conversations, 13 `shipment_timeline` rows, and 12 `audit_logs` rows, PostgreSQL rightly chooses sequential scans (`0.124 ms`). This sample is far too small to justify new indexes; re-evaluate with production-scale data before adding any migration.

## 8. Known Limitations
- Physical doorstep deliveries, courier failed reattempts, TMS shipment status distribution, and WhatsApp delivery receipts remain unavailable (explicitly disclosed by the canonical services).
- Legacy `GET /api/v1/metrics` retains non-nullable `float` fields (`contact_rate`, `response_rate`, `recovery_rate`) defaulting `None` → `0.0` solely for backward compatibility; new dashboard UI should consume `/overview`, `/performance`, `/trends`, `/breakdown`, and `/activity`.
- `StarletteDeprecationWarning` for `HTTP_422_UNPROCESSABLE_ENTITY` can be migrated to `HTTP_422_UNPROCESSABLE_CONTENT` in a future minor cleanup.
- Frontend Operations Dashboard pages/components have **not** been started.
