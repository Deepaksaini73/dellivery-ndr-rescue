# Phase 4.3A — Operations Dashboard API Design

**Status:** Design only (no routes implemented yet)  
**Auth & RBAC:** Reuses existing `require_permission(Permission.VIEW_METRICS)` (`ADMIN`, `MANAGER`, `OPERATOR`) — **zero new permissions needed.**  
**Backward Compatibility Decision:** Preserve the existing `GET /api/v1/metrics` (`DashboardMetricsResponse`) response schema verbatim. In Phase 4.3B, refactor `metrics.py` to delegate internally to the shared canonical SQL aggregation helpers so **no two contradictory definitions** of the same metric exist. Document legacy field aliases honestly:
- `rescued_shipments` → **verified recovery actions** (NOT physical doorstep delivery confirmation).
- `avg_first_contact_minutes` → **`avg_time_to_dispatch_initiation_minutes`** (dispatch initiation on `dispatch_status='DISPATCHED'`, NOT WhatsApp receipt).
- `rto_confirmed` → verified `action_requests(action_type='rto', status='SUCCEEDED', verification_status IN VERIFIED_STATUSES)`.
- `recovery_rate` → terminal-cohort **Verified Recovery Action Rate (terminal cases)** (`null` when denominator is `0` — Note: legacy `OperationalRates` float fields may retain `0.0` only if schema non-nullability requires it, documented explicitly alongside the nullable canonical object on `/metrics/performance`).

---

## 1. Shared Query Parameters & Validation
Applied to all date-scoped endpoints (`overview`, `performance`, `trends`, `breakdown`):
- `from_at`: optional ISO-8601 UTC timestamp (default: `to_at - 30 days`).
- `to_at`: optional ISO-8601 UTC timestamp (default: `now(UTC)`).
- Validation rules:
  - Both must be timezone-aware (or normalized strictly to UTC).
  - `from_at < to_at` (else `422 validation_error`).
  - `(to_at - from_at) <= 90 days` (else `422 date_range_too_large`).
- Response headers: **`Cache-Control: private, no-store`** — dashboard analytics are authenticated and tenant-specific; browsers and intermediaries must never store or reuse them across sessions or users.

---

## 2. Proposed Read-Only Endpoints

### 2.1 `GET /api/v1/metrics/overview`
KPI summary cards for the selected period.
```json
{
  "generated_at": "2026-12-25T11:00:00Z",
  "window": { "from_at": "2026-11-25T11:00:00Z", "to_at": "2026-12-25T11:00:00Z" },
  "total_ndrs": 120,
  "open_cases": 28,
  "active_ai_cases": 21,
  "human_handoff_queue": 7,
  "closed_cases": 92,
  "verified_recovery_actions": 58,
  "confirmed_rtos": 14,
  "failed_reattempt_writes": 3,
  "unknown_actions": 2,
  "opted_out": 5,
  "physical_deliveries_confirmed": null,
  "unavailable_metrics": {
    "physical_deliveries_confirmed": "tms_delivery_status_not_persisted",
    "physical_failed_reattempts": "tms_delivery_attempt_outcomes_not_persisted"
  }
}
```

### 2.2 `GET /api/v1/metrics/performance`
Rates, latency percentiles, and AI cost efficiency (nullable rates — **never** fake `0.0` when denominator is `0`).
```json
{
  "generated_at": "2026-12-25T11:00:00Z",
  "window": { "from_at": "2026-11-25T11:00:00Z", "to_at": "2026-12-25T11:00:00Z" },
  "recovery_action_rate": {
    "value": 0.6304,
    "numerator": 58,
    "denominator": 92,
    "denominator_definition": "eligible_terminal_ndrs"
  },
  "reattempt_action_success_rate": {
    "value": 0.9167,
    "numerator": 33,
    "denominator": 36,
    "denominator_definition": "completed_reattempt_actions_excluding_unknown"
  },
  "contact_rate": { "value": 0.95, "numerator": 114, "denominator": 120, "scope": "all_dispatched_recovery_outreach" },
  "response_rate": {
    "value": 0.6842,
    "numerator": 78,
    "denominator": 114,
    "denominator_definition": "eligible_response_conversations",
    "scope": "inbound_after_first_dispatch"
  },
  "avg_chat_resolution_minutes": 42.3,
  "median_chat_resolution_minutes": 28.5,
  "avg_time_to_dispatch_initiation_minutes": 6.4,
  "avg_time_to_dispatch_initiation_unavailable_reason": null,
  "total_ai_token_cost_inr": "142.80",
  "cost_per_verified_recovery_inr": "2.46",
  "cost_target_inr": "10.00",
  "disclosures": [
    "recovery_action_rate reflects verified TMS recovery instructions inside the eligible terminal conversation cohort, not doorstep delivery confirmation.",
    "resolution_minutes reflects conversation-to-action duration, not physical delivery time.",
    "avg_time_to_dispatch_initiation_minutes measures ndr_events.attempted_at to first eligible messages.dispatch_started_at where dispatch_status='DISPATCHED' — not confirmed WhatsApp delivery or customer receipt.",
    "contact_rate includes NORMAL_RECOVERY, REMINDER, and HUMAN_REPLY with dispatch_status='DISPATCHED' (excludes OPT_OUT_CONFIRMATION and SYSTEM_NOTICE)."
  ]
}
```

### 2.3 `GET /api/v1/metrics/trends?granularity=day|week`
Time-series NDR volume and verified outcome buckets (zero-filled series using PostgreSQL `generate_series` so charts never omit quiet days).
- `granularity`: `"day"` (default; allowed for ranges `<= 90d`) or `"week"`.
```json
{
  "generated_at": "2026-12-25T11:00:00Z",
  "window": { "from_at": "2026-12-18T00:00:00Z", "to_at": "2026-12-25T00:00:00Z" },
  "granularity": "day",
  "points": [
    {
      "bucket_start": "2026-12-18T00:00:00Z",
      "total_ndrs": 12,
      "verified_recovery_actions": 6,
      "confirmed_rtos": 1,
      "opted_out": 0
    }
  ]
}
```

### 2.4 `GET /api/v1/metrics/breakdown`
Distributions computed with SQL `GROUP BY` (zero N+1 queries):
- `by_reason`: `[{"key": "ADDRESS_ISSUE", "count": 40}, ...]`
- `by_language`: `[{"key": "hinglish", "count": 35}, {"key": "unknown", "count": 20}, ...]` (from `conversations.detected_language`)
- `by_conversation_state`: `[{"key": "WAITING_FOR_CUSTOMER", "count": 15}, ...]`
- `by_action_outcome`: `[{"action_type": "reattempt", "status": "SUCCEEDED", "verified": true, "count": 33}, ...]`
- `by_shipment_status`: `{"available": false, "reason": "tms_delivery_status_not_persisted", "items": []}`

### 2.5 `GET /api/v1/metrics/activity?page=1&per_page=20&category=all|ndr|action|handoff|opt_out|operator`
Paginated recent operational events sourced **strictly** from allowlisted, live-conversation-linked records (`is_eval = false`).

**Tenant Isolation & `is_eval=false` Join Rules:**
1. **`shipment_timeline` source:**
   - `INNER JOIN conversations c ON c.tenant_id = st.tenant_id AND c.ndr_event_id = st.ndr_event_id AND c.is_eval = false`
   - `INNER JOIN shipments s ON s.tenant_id = st.tenant_id AND s.id = st.shipment_id` (supplies safe `awb` reference only)
   - `WHERE st.tenant_id = :principal_tenant_id`
   - Rows with `st.ndr_event_id IS NULL` are **excluded** (cannot be proven non-eval without an NDR/conversation link).
2. **`audit_logs` source:**
   - Allowed ONLY when linked to a live conversation within the same tenant:
     - `al.entity_type = 'conversation'`: `INNER JOIN conversations c ON c.tenant_id = al.tenant_id AND c.id::text = al.entity_id AND c.is_eval = false`
     - `al.entity_type = 'action_request'`: `INNER JOIN action_requests ar ON ar.tenant_id = al.tenant_id AND ar.id::text = al.entity_id INNER JOIN conversations c ON c.tenant_id = ar.tenant_id AND c.id = ar.conversation_id AND c.is_eval = false`
   - `WHERE al.tenant_id = :principal_tenant_id`
   - Operator/auth events with no live conversation (`operator_login_succeeded`, `operator_login_failed`, `operator_logout`, `operator_created`, `operator_updated`) and **`customer_suppression` audit events** (`tms_opt_out_status_updated` — created with `entity_type='customer_suppression'`, no direct live-conversation FK in the activity join) are **excluded** from the `view_metrics` dashboard activity feed. Tenant isolation and `is_eval=false` exclusion are never weakened to include unlinked rows. (Customer opt-outs linked to a live conversation still appear via `shipment_timeline.CUSTOMER_OPTED_OUT`.)

**Strict Fail-Closed Allowlist & Static Templates (Zero Generic Text Scrubbing Reliance):**
- Unknown `event_type` or `action` values are **dropped (fail closed)** — never emitted with raw summaries.
- **NEVER** return `audit_logs.diff_summary`, `shipment_timeline.metadata_json`, raw `shipment_timeline.summary`, `messages.body_raw`, `messages.body_redacted`, `action_requests.payload_json`, customer names, phone numbers, emails, addresses, or pincodes.
- Every returned `summary` comes strictly from a hardcoded server-side static template map:

| Source | Allowlisted Key (Verified in Code) | Category | Static Summary Template |
| --- | --- | --- | --- |
| `shipment_timeline` | `NDR_INGESTED` | `ndr` | `"NDR event ingested."` |
| `shipment_timeline` | `ACTION_REVISION_CREATED` | `action` | `"Recovery action revision created."` |
| `shipment_timeline` | `ACTION_PREFLIGHT_FAILED` | `action` | `"Recovery action failed preflight checks."` |
| `shipment_timeline` | `ACTION_SUCCEEDED` | `action` | `"TMS action succeeded."` |
| `shipment_timeline` | `ACTION_OUTCOME_UNKNOWN` | `action` | `"TMS action outcome requires reconciliation."` |
| `shipment_timeline` | `ACTION_FAILED` | `action` | `"TMS action failed."` |
| `shipment_timeline` | `ACTION_RECONCILED_SUCCEEDED` | `action` | `"Unknown action reconciled as succeeded."` |
| `shipment_timeline` | `ACTION_RECONCILIATION_EXHAUSTED` | `action` | `"Action reconciliation exhausted; human review required."` |
| `shipment_timeline` | `HUMAN_TAKEOVER` | `handoff` | `"Conversation taken over by operator."` |
| `shipment_timeline` | `HUMAN_RELEASED` | `handoff` | `"Conversation released back to AI."` |
| `shipment_timeline` | `CUSTOMER_OPTED_OUT` | `opt_out` | `"Customer opted out (STOP suppression active)."` |
| `shipment_timeline` | `NO_REPLY_ESCALATED` | `handoff` | `"No reply after reminder; escalated for human review."` |
| `audit_logs` | `resolve_unknown_action` (`entity_type='action_request'`) | `operator` | `"UNKNOWN action resolved manually by authorized reviewer."` |
| `audit_logs` | `single_reminder_queued` (`entity_type='conversation'`) | `ndr` | `"Single customer reminder queued."` |
| `audit_logs` | `reconciliation_exhausted_needs_human` (`entity_type='action_request'`) | `handoff` | `"Action reconciliation escalated for human review."` |
| `audit_logs` | `reconcile_hash_mismatch` (`entity_type='action_request'`) | `action` | `"Action reconciliation stopped due to payload hash mismatch."` |

- Query limits: `page >= 1`, `per_page` in `1..50` (default `20`).
- Safe reference fields only: `entity_type` (`"shipment"` / `"conversation"` / `"action_request"`) and `entity_ref` (`awb` for shipments, UUID string for conversation/action_request).
```json
{
  "items": [
    {
      "id": "b1a7...",
      "occurred_at": "2026-12-25T10:55:00Z",
      "category": "action",
      "event_type": "ACTION_SUCCEEDED",
      "actor_type": "system",
      "entity_type": "shipment",
      "entity_ref": "AWB1234567890",
      "summary": "TMS action succeeded."
    }
  ],
  "pagination": { "page": 1, "per_page": 20, "total": 84, "total_pages": 5 }
}
```

---

## 3. Security, Performance & Index Recommendations
- **Tenant isolation:** Every query filters explicitly by `principal.tenant_id` AND `conversations.is_eval = false` (cross-tenant access impossible).
- **Zero N+1 queries:** Each endpoint executes 1–4 pure SQL `COUNT`/`SUM`/`GROUP BY`/`percentile_cont` queries (no Python loops over all tenant rows).
- **PII exclusion:** Strictly typed `SafeResponseModel` DTOs (`extra="forbid"`); zero raw message text, customer names, phones, emails, addresses, pincodes, or action payloads.
- **Candidate additive indexes for Phase 4.3B (candidates only — NOT mandatory migrations; do NOT create `20261225_0006` in Phase 4.3A):**
  Phase 4.3B MUST inspect `EXPLAIN (ANALYZE, BUFFERS)` PostgreSQL query plans on representative seeded volume before deciding which (if any) of these candidates to add:
  1. `ix_shipment_timeline_tenant_created (tenant_id, created_at DESC)` — candidate for `GET /api/v1/metrics/activity`.
  2. `ix_audit_logs_tenant_created (tenant_id, created_at DESC)` — candidate for tenant-wide `audit_logs` activity scans.
  3. `ix_action_requests_tenant_current_type_status (tenant_id, is_current, action_type, status, verification_status)` — candidate for KPI/breakdown action aggregations.
  4. `ix_ndr_events_tenant_attempted_at (tenant_id, attempted_at DESC)` — candidate for date-bounded NDR joins.
- Note: Existing `ix_conversations_tenant_eval_started (tenant_id, is_eval, started_at)` already supports the cohort filter cleanly.

---

## 4. Independent Review Corrections Recorded (Phase 4.3A v2 + v2.1)
- Switched response caching from `private, max-age=15` to **`Cache-Control: private, no-store`** for authenticated tenant-specific dashboard data.
- Hardened activity feed with strict `INNER JOIN` eval-exclusion rules, real code-verified allowlist keys, fail-closed omission of unknown event types, exclusion of operator/auth and `customer_suppression` audit events, and static summary templates (never returning `diff_summary`, `metadata_json`, or raw `summary`).
- Removed `tms_opt_out_status_updated` (`entity_type='customer_suppression'`) from the activity-feed allowlist because it cannot be joined to a live conversation without weakening eval isolation; verified the remaining 4 `audit_logs` allowlist entries match `entity_type IN ('conversation','action_request')` in source code.
- Defined independent `eligible_response_conversations` denominator (requiring `dispatch_started_at IS NOT NULL`) and `responded_after_dispatch_conversations` numerator for Response Rate.
- Standardized metric display name to **Verified Recovery Action Rate (terminal cases)**.
- Downgraded the four indexes to **query-plan-evaluated candidates only** (no `20261225_0006` migration created).
- Explicitly locked `GET /api/v1/metrics` backward-compatibility decision (preserve schema, reuse canonical SQL helpers, document legacy field names).
