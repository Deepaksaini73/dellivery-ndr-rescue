# Phase 4.3B.3 — Analytics API Integration, Regression & Security Verification (Completed)

**Status:** **`COMPLETE — READY FOR INDEPENDENT REVIEW`** *(Phase 4.3B backend analytics verification complete; **no** production code defects found; frontend Operations Dashboard UI and Phase 4.4 remain `NOT STARTED`)*  
**Production Code Changes:** **None** *(test-only hardening in `backend/tests/test_api_analytics_postgres.py`)*  
**Migrations / Indexes / Dependencies / Routes / Schemas Changed:** **None**

---

## 1. Endpoints Verified
All 6 analytics routes were inspected against actual source code (`backend/app/api/v1/metrics.py`, `backend/app/services/analytics/`, `backend/app/schemas/{analytics,dashboard}.py`, `backend/app/core/{auth,exceptions}.py`, `backend/app/models/`) and verified end-to-end against disposable local PostgreSQL 18 clusters:

1. `GET /api/v1/metrics/overview` (`OverviewMetricsResponse`)
2. `GET /api/v1/metrics/performance` (`PerformanceMetricsResponse`)
3. `GET /api/v1/metrics/trends` (`TrendsResponse`, `granularity=day|week`)
4. `GET /api/v1/metrics/breakdown` (`BreakdownResponse`)
5. `GET /api/v1/metrics/activity` (`ActivityFeedResponse`)
6. `GET /api/v1/metrics` (legacy `DashboardMetricsResponse` compatibility)

> **Source-note:** `backend/app/schemas/metrics.py` does not exist; actual contracts live in [analytics.py](../backend/app/schemas/analytics.py) and [dashboard.py](../backend/app/schemas/dashboard.py).

## 2. Security, Auth, RBAC & Tenant Isolation Findings
- **Unauthenticated / expired session:** returns `401` with safe JSON body `{"error": {"code", "message"}}` across all 6 endpoints.
- **Missing `Permission.VIEW_METRICS`:** verified via `monkeypatch.setitem(ROLE_PERMISSIONS, OperatorRole.OPERATOR, frozenset())` that an authenticated principal without `VIEW_METRICS` receives `403` with safe JSON body on all 6 endpoints.
- **Authorized roles:** `ADMIN`, `MANAGER`, and `OPERATOR` all hold `VIEW_METRICS` and receive `200`.
- **Tenant isolation:** zero endpoints accept `tenant_id` in query/body; spoofed `?tenant_id=<other_tenant_uuid>` is ignored; all SQL queries strictly scope to `principal.tenant_id`. Cross-tenant `NdrEvent`/`Conversation`/`ShipmentTimeline` data never appeared.
- **Eval-traffic exclusion:** `conversations.is_eval = false` is enforced across all cohorts and activity-feed joins.
- **`Cache-Control`:** `private, no-store` set on all 6 `200 OK` responses (note: Starlette exception-handler error responses `401`/`403`/`422` return new `JSONResponse` instances without that header; see Section 6).
- **Safe error responses:** invalid date input `SECRET_PII_BAD_INPUT` returned `422` with `{"error": {"code", "message"}}` and did not echo raw input.
- **Activity-feed privacy:** verified `shipment_timeline` rows with `ndr_event_id IS NULL`, non-allowlisted `event_type`, `customer_suppression` audit rows (`tms_opt_out_status_updated`), `operator_login_failed` audit rows, cross-tenant events, and raw summary strings (`RAW_ADDRESS_PINCODE_560001_LEAK`, `9999999999`, `leak@example.test`) never appear. Returned summaries come solely from static templates, and `ActivityItem` keys match the exact 8 declared fields.
- **Join cardinality check:** `conversations` enforces `UniqueConstraint("ndr_event_id", name="uq_conversations_ndr_event_id")`, confirming 1:1 `ndr_event` → `conversation` so `activity.py` cannot duplicate timeline rows via the join.

## 3. Metric Correctness & Contract Findings
- **Date window validation:** default 30d UTC, exact 90d span accepted, `90d + 1s` rejected with `422` (`date_range_too_large`), naive/inverted/malformed dates rejected with `422`, unsupported `granularity=month` rejected with `422`.
- **UTC midnight bucket boundary:** `2026-12-17T23:59:59Z` and `2026-12-18T00:00:00Z` land on distinct UTC buckets (`2026-12-17T00:00:00Z` and `2026-12-18T00:00:00Z`) via explicit `date_trunc(..., 'UTC')` with zero off-by-one error.
- **Verified vs unverified vs `UNKNOWN`:** `SUCCEEDED` with `UNVERIFIED` did not count as verified recovery or confirmed RTO; `UNKNOWN` RTO remained in `unknown_actions` (`1`) and out of `confirmed_rtos` (`0`) and `verified_recovery_actions` (`0`).
- **Sender-type eligibility over HTTP:** dispatched `SYSTEM`/`CUSTOMER` outbound messages excluded from Contact Rate & dispatch latency; post-dispatch `INBOUND` `HUMAN`/`AI`/`SYSTEM` excluded from Response Rate; genuine `AI` outbound (`+15m`) counted cleanly (`contact_rate = 1/2 = 0.5`, `response_rate = 0/1 = 0.0`, `avg_time_to_dispatch_initiation_minutes = 15.0`).
- **AI cost & empty-dataset null semantics:** empty tenant returned `None` rates/latencies, `ai_cost.status = "unavailable"`, `total_ai_token_cost_inr = None`, `cost_per_verified_recovery_inr = None`, `pricing_coverage_pct = None`. One priced + one unpriced `INBOUND` `CUSTOMER` AI turn returned `status = "partial"`, `pricing_coverage_pct = 50.0`, and `cost_per_verified_recovery_inr = None` (zero verified recoveries).
- **Legacy `GET /api/v1/metrics`:** exact `DashboardMetricsResponse` keys preserved; empty tenant returns `total_ndrs = 0`, non-nullable rates `0.0`, and nullable `client_targets` fields `None`.

## 4. Tests Added
Modified [test_api_analytics_postgres.py](../backend/tests/test_api_analytics_postgres.py) (two isolated-tenant PG18 integration tests; no existing assertions weakened or removed):
1. `test_analytics_apis_403_empty_dataset_error_shape_and_bounded_queries` — `401`/`422` safe error JSON without raw input echo, exact `90d` allowed vs `90d+1s` rejected, empty-tenant contracts & null semantics on all 6 endpoints, exact per-endpoint O(1) SQL query count guard, and `403` without `Permission.VIEW_METRICS` across all 6 endpoints.
2. `test_analytics_apis_http_semantics_decoys_partial_cost_utc_and_activity_privacy` — HTTP-level verification of `UNVERIFIED` `SUCCEEDED` & `UNKNOWN` RTO handling, `SYSTEM`/`CUSTOMER` outbound & `HUMAN`/`AI`/`SYSTEM` inbound sender-type decoys, `partial` AI cost status, UTC midnight `trends` bucketing, strict `ActivityItem` field set, and exclusion of null-NDR/non-allowlisted/suppression/operator/cross-tenant/raw-summary activity rows.

## 5. Query Count & `EXPLAIN (ANALYZE, BUFFERS)` Review
### Exact Per-Endpoint SQL Statement Counts (`task-2369`)
Every cookie-authenticated request executes 4 auth statements (`SELECT operator_sessions JOIN operators`, `UPDATE last_seen_at`, `REFRESH operator_sessions`, `REFRESH operators`), plus bounded aggregate queries (strict `O(1)`, zero N+1):
- `GET /api/v1/metrics`: **`12`** (4 auth + 2 overview + 5 performance + 1 action failure rate)
- `GET /api/v1/metrics/overview`: **`6`** (4 auth + 2 aggregates)
- `GET /api/v1/metrics/performance`: **`9`** (4 auth + 5 aggregates)
- `GET /api/v1/metrics/trends`: **`5`** (4 auth + 1 CTE `generate_series` query)
- `GET /api/v1/metrics/breakdown`: **`8`** (4 auth + 4 `GROUP BY` queries)
- `GET /api/v1/metrics/activity`: **`6`** (4 auth + 1 `COUNT` + 1 paginated `SELECT`)

### Representative Synthetic `EXPLAIN (ANALYZE, BUFFERS)` (`task-2354`)
Row counts: `conversations=284`, `ndr_events=284`, `action_requests=265`, `messages=508`, `shipment_timeline=254`, `audit_logs=272` (`ANALYZE` executed before planning).
- **Contact Rate query:** `Execution Time: 0.453 ms`, `Planning Time: 2.276 ms`, `Buffers: shared hit=382` (`Hash Semi Join` + `Hash Join` + `Index Only Scan` on `pk_conversation_state`, 180 heap fetches / 360 buffer hits).
- **Activity Timeline branch (`LIMIT 20`):** `Execution Time: 0.154 ms`, `Planning Time: 0.208 ms`, `Buffers: shared hit=11` (`top-N heapsort` `26kB`, `Hash Join` on `ndr_event_id`).
- **Index decision:** **No indexes or migrations added.** Sub-300-row fixtures are too small to support index design claims; re-evaluate with production-scale data (10k–100k+ rows) before adding any migration.

## 6. Exact Verification Commands & Results
- **Python compile (`task-2375`):** `python -m py_compile tests/test_api_analytics_postgres.py` → **`PY_COMPILE_OK`**
- **Alembic (`task-2375`, disposable PG18):** `alembic upgrade head` (`20261222_0001 → 20261225_0005`) **PASS**; `alembic check` → **`No new upgrade operations detected.`**
- **Focused analytics PG18 tests (`task-2354`):** `pytest tests/test_analytics_postgres.py -o addopts="" --tb=short` → **`7 passed in 3.67s`** (`ANALYTICS_EXIT=0`)
- **Auth / RBAC / CSRF PG18 tests (`task-2354`):** `pytest tests/test_auth_rbac_csrf_postgres.py -o addopts="" --tb=short` → **`4 passed, 1 warning in 6.61s`** (`AUTH_EXIT=0`)
- **Analytics API integration tests (`task-2375`):** `pytest tests/test_api_analytics_postgres.py tests/test_api_phase3_postgres.py -o addopts="" --tb=short` → **`5 passed, 8 warnings in 9.82s`** (`API_EXIT=0`)
- **Full backend PG18 suite (`task-2375`, from `backend/`):** `pytest -o addopts="" --tb=short` (602 collected) → **`1 failed, 601 passed, 8 warnings in 41.49s`** (`FULL_SUITE_EXIT=1`, `0 skipped`).
  - Single failure: environment-dependent baseline `tests/test_db_models.py::test_get_engine_fails_safely_without_database_url` caused by developer-local `backend/.env` / `../.env` supplying `DATABASE_URL`.
- **Clean-cwd baseline check (`task-2354`, no `.env`/`../.env`, `DATABASE_URL` unset):** `pytest backend/tests/test_db_models.py -k test_get_engine_fails_safely_without_database_url` → **`1 passed, 9 deselected in 0.89s`** (`CLEAN_CWD_EXIT=0`).
- **Frontend (`task-2355`):**
  - `npm run typecheck` → **`TYPECHECK_EXIT=0`**
  - `npm run lint` → **`✔ No ESLint warnings or errors`** (`LINT_EXIT=0`; includes Next.js 15 notice that `next lint` is deprecated in Next.js 16)
  - `npm run build` → **`BUILD_EXIT=0`** (3 static routes: `/`, `/_not-found`, `/login`)
- **Static analyzers:** `ruff` and `mypy` are not installed in `backend/.venv`.

## 7. Known Limitations & Approval Status
- **Non-blocking warnings (8 total in API/full suite):** 1 pre-existing `TestClient` `StarletteDeprecationWarning` (`httpx` vs `httpx2`) + 7 `StarletteDeprecationWarning` entries for `HTTP_422_UNPROCESSABLE_ENTITY` (deprecated in favor of `HTTP_422_UNPROCESSABLE_CONTENT`).
- **Error-response `Cache-Control`:** `private, no-store` is explicitly set on `200 OK` responses; `401`/`403`/`422` exception-handler responses contain no metrics/PII data and do not carry that header unless added globally in `exceptions.py`.
- **Legacy `GET /api/v1/metrics`:** maps nullable rates to `0.0` solely to preserve its non-nullable float compatibility contract; new UI should consume the 5 new `/api/v1/metrics/*` endpoints.
- **Scale caveat:** `EXPLAIN` timings reflect synthetic fixtures (`<= 508` rows/table) and must not be interpreted as production-scale throughput benchmarks.
- **Approval status:** **No blocking defects found.** Ready for independent review and approval before starting frontend Operations Dashboard UI implementation.
