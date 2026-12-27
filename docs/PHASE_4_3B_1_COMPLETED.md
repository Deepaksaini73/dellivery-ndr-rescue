# Phase 4.3B.1 — Backend Analytics Foundation (Completed)

**Status:** **`COMPLETE — READY FOR INDEPENDENT REVIEW`** *(Phase 4.3B overall NOT complete — Phase 4.3B.2 API routes & frontend dashboard remain `NOT STARTED`)*  
**Migrations Added:** **None** *(reuses `20261222_0001`–`20261225_0005`)*  
**Routes / Frontend / Auth / Worker Changes:** **None**

---

## 1. Files Created
- **Schemas:** [analytics.py](../backend/app/schemas/analytics.py) — strict `SafeResponseModel` DTOs (`AnalyticsWindow`, `RatioMetric`, `AICostMetrics`, `OverviewMetricsResponse`, `PerformanceMetricsResponse`, `TrendPoint`, `TrendsResponse`, `BreakdownItem`, `ActionOutcomeBreakdownItem`, `UnavailableBreakdown`, `BreakdownResponse`, `ActivityItem`, `ActivityFeedResponse`).
- **Analytics service package (`backend/app/services/analytics/`):**
  - [window.py](../backend/app/services/analytics/window.py) — UTC half-open `[from_at, to_at)` validation (default 30d, max 90d, rejects naive/inverted ranges), canonical state/status/purpose tuples, and `build_live_cohort_cte()`.
  - [metrics.py](../backend/app/services/analytics/metrics.py) — `get_overview_metrics()` and `get_performance_metrics()` (pure SQL aggregates).
  - [trends.py](../backend/app/services/analytics/trends.py) — `get_trends()` (PostgreSQL `generate_series` zero-filled UTC day/week buckets via explicit `date_trunc(..., 'UTC')`).
  - [breakdowns.py](../backend/app/services/analytics/breakdowns.py) — `get_breakdowns()` (`reason_code`, `detected_language` incl. explicit `unknown` bucket, `conversation_state`, `action_outcome`, and unavailable `by_shipment_status`).
  - [activity.py](../backend/app/services/analytics/activity.py) — `get_activity_feed()` (strict `INNER JOIN conversations (is_eval=false)`, 12 `shipment_timeline` + 4 conversation/action `audit_logs` allowlist entries, static templates, fail-closed drop of unknown types; excludes `ndr_event_id IS NULL`, `customer_suppression`, and operator/auth audit rows).
  - [__init__.py](../backend/app/services/analytics/__init__.py) — public exports.
- **PostgreSQL 18 tests:** [test_analytics_postgres.py](../backend/tests/test_analytics_postgres.py) (6 test functions covering all 19 mandatory scenarios + separate trend cohorts, verified breakdown predicate, explicit AI-turn source filtering, all 4 pricing statuses, UTC-midnight bucketing, and fail-closed activity feed).
- **Review archive:** `exports/Dellivery_NDR_Rescue_Phase4_3B_1_Review_v2.zip`.

## 2. Key Real-Code Discoveries
1. **AI turn & cost attribution (`orchestrator.py:961–962`):** `ai_meta_json` (containing `"provider_outcome"` when `ai_extractor.extract()` ran) and `token_cost_inr` are persisted strictly on **INBOUND CUSTOMER** `Message` rows — NOT on outbound AI template rows or non-customer rows. `get_performance_metrics()` enforces `message_purpose='INBOUND' AND sender_type='customer' AND ((ai_meta_json ? 'provider_outcome') OR token_cost_inr IS NOT NULL)` for both priced and unpriced counts.
2. **PostgreSQL server-timezone trap caught on real PG18:** `func.date_trunc('day', timestamptz)` without `"UTC"` shifted buckets to `18:30 UTC` (`00:00 IST`) on this machine. Fixed explicitly with `func.date_trunc(granularity, ts, "UTC")` and locked with a UTC-midnight regression assertion.
3. **Existing `GET /api/v1/metrics` untouched:** Preserves existing response schema and route behavior; ready to delegate to shared SQL helpers in Phase 4.3B.2.

## 3. Exact Formulas & Pricing Coverage Implemented
- **Tenant & eval isolation:** Every query filters by `tenant_id` and `conversations.is_eval = false` using `build_live_cohort_cte()`.
- **Verified Recovery Action Rate (terminal cases):** distinct NDRs in terminal cohort (`RESOLVED`, `RTO_CONFIRMED`, `OPTED_OUT`, `NO_REPLY`, `CLOSED`) with current verified recovery action (`is_current=true`, `reattempt|address_update|prepaid`, `status='SUCCEEDED'`, `verification_status IN ('VERIFIED','RECONCILED_FROM_READ','MANUALLY_VERIFIED')`) divided by distinct `eligible_terminal_ndrs` (`None` if 0).
- **Contact Rate:** distinct NDRs with ≥ 1 `DISPATCHED` `NORMAL_RECOVERY|REMINDER|HUMAN_REPLY` message divided by `total_ndrs` (`None` if 0). Excludes `OPT_OUT_CONFIRMATION` and `SYSTEM_NOTICE`.
- **Response Rate:** independent `eligible_response_conversations` denominator (`DISPATCHED` eligible outreach **with non-null `dispatch_started_at`**) and `responded_after_dispatch_conversations` numerator (`INBOUND.created_at > first_dispatch_started_at`; `None` if 0).
- **`avg_time_to_dispatch_initiation_minutes`:** `AVG(first_dispatch_started_at - ndr_events.attempted_at)` in minutes (`None` + `unavailable_reason` when none). Measures dispatch initiation only, not WhatsApp receipt.
- **Confirmed RTO:** current `action_type='rto'` + `status='SUCCEEDED'` + verified `verification_status` only.
- **AI Cost (`ai_cost`):** tracks `priced_ai_turns`, `unpriced_ai_turns`, `total_ai_turns`, `pricing_coverage_pct`, `status` (`"complete"|"partial"|"unavailable"`), `total_ai_token_cost_inr`, and `cost_per_verified_recovery_inr`:
  - `priced_ai_turns == 0` → `status="unavailable"`, both `total_ai_token_cost_inr` and `cost_per_verified_recovery_inr` are `None`.
  - `verified_recovery_actions == 0` → `cost_per_verified_recovery_inr` is `None` (total cost still reported if priced turns > 0).
  - `priced_ai_turns > 0` and `unpriced_ai_turns > 0` → `status="partial"`; returns the **partial priced-turn estimate** (`SUM(priced token_cost_inr) / verified_recovery_actions`), which is explicitly **NOT** a complete unit-cost figure.
  - `priced_ai_turns > 0` and `unpriced_ai_turns == 0` → `status="complete"`.
  - Never treats `NULL` as `0`, and carries an explicit `scope_note` disclosing exclusion of WhatsApp and infrastructure costs.

## 3A. Independent Review Corrections (v2)
1. **Finding 1 — Separate trend cohorts (`trends.py`):** `total_ndrs` now uses `ndr_events.attempted_at` in `[from_at, to_at)` joined to a tenant-matched live conversation (`is_eval=false`), while `verified_recovery_actions`, `confirmed_rtos`, and `opted_out` retain the `conversations.started_at` cohort via `build_live_cohort_cte()`. Zero-filled UTC buckets (`date_trunc(..., 'UTC')`) preserved.
2. **Finding 2 — Verified breakdown predicate (`breakdowns.py`):** Reuses canonical `action_is_verified_expr(ActionRequest)` so `verified=true` strictly requires **both** `status='SUCCEEDED'` AND `verification_status IN ('VERIFIED','RECONCILED_FROM_READ','MANUALLY_VERIFIED')`.
3. **Finding 3 — Explicit AI-turn source filter (`metrics.py`):** Explicitly constrains eligible AI turns to `message_purpose='INBOUND'` AND `sender_type='customer'` AND `((ai_meta_json ? 'provider_outcome') OR token_cost_inr IS NOT NULL)`.
4. **Finding 4 — Pricing doc alignment:** Updated pricing bullets above to accurately describe `status="partial"` returning a partial priced-turn estimate (not a complete unit-cost figure) rather than `None`.
5. **Finding 5 — Isolated failure diagnosis:** Confirmed `tests/test_db_models.py::test_get_engine_fails_safely_without_database_url` fails only when run from a directory containing a developer-local `.env`/`../.env` with `DATABASE_URL` (`HAS_DB_URL_WITH_DOTENV=True`, `HAS_DB_URL_WITHOUT_DOTENV=False`). Running from a clean directory without `.env` passes cleanly (`1 passed in 2.17s`). Production config and existing test were left untouched.

## 4. Verification Results
- **Python compile (`py_compile` across modified files):** **PASS**
- **Alembic (`127.0.0.1:55432`, temp local PG18):** `upgrade head` (`0001 → 0005`) **PASS**, `alembic check` → **`No new upgrade operations detected.`**
- **Focused analytics PG18 tests (`tests/test_analytics_postgres.py`):** **`6 passed in 2.39s`** (`0 failed`, `0 skipped`)
- **Full backend PG18 suite:** **`597 passed, 1 failed, 1 warning in 26.99s`** (`0 skipped`)
  - Single failure: environment-dependent `tests/test_db_models.py::test_get_engine_fails_safely_without_database_url` caused by local `backend/.env` / `../.env` (`DOTENV_SOURCES=('.env', '../.env')`).
  - Clean-directory reproduction (`cwd` without `.env`, `DATABASE_URL` unset): **`1 passed, 9 deselected in 2.17s`** (`exit 0`).
- **Not installed:** `ruff` and `mypy` are not installed in `backend/.venv`.

## 5. Known Limitations & Remaining for Phase 4.3B.2
- No HTTP routes added yet (`/api/v1/metrics/{overview,performance,trends,breakdown,activity}` belong to Phase 4.3B.2, along with wiring `GET /api/v1/metrics` to shared helpers and adding `Cache-Control: private, no-store`).
- No frontend dashboard UI added yet.
- Physical delivered shipments, courier doorstep failed reattempts, TMS shipment status distribution, and WhatsApp delivery receipts remain unavailable.
- Candidate indexes remain deferred until `EXPLAIN (ANALYZE, BUFFERS)` evaluation in Phase 4.3B.2.
