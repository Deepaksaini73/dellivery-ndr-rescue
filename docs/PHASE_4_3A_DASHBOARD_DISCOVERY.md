# Phase 4.3A — Operations Dashboard Discovery

**Status:** Design & discovery only (zero code, models, migrations, or UI modified)  
**Scope:** Grounded in actual SQLAlchemy models (`backend/app/models/`), migrations `0001`–`0005`, existing `GET /api/v1/metrics` (`backend/app/api/v1/metrics.py`), and Phase 4.1–4.2 frontend foundation.

---

## 1. Existing Database Tables Inspected (16 Tables Total)
| Table | Relevant Dashboard Fields | Key Indexes Verified in Source |
| --- | --- | --- |
| `tenants` | `id`, `is_eval_tenant` | PK `id`, unique `name` |
| `shipments` | `id`, `tenant_id`, `awb`, `brand_name`, `payment_mode`, `cod_amount_inr`, `preferred_language`, `created_at`, `updated_at` *(**NO** `tms_status`/`current_status`/`delivered_at`!)* | `uq_shipments_tenant_awb`, `ix_shipments_tenant_brand` |
| `ndr_events` | `id`, `tenant_id`, `shipment_id`, `ndr_id`, `reason_code`, `attempt_no`, `attempted_at`, `source`, `created_at` | `uq_ndr_events_tenant_ndr_id`, `ix_ndr_events_tenant_reason`, `ix_ndr_events_attempted_at` |
| `shipment_timeline` | `id`, `tenant_id`, `shipment_id`, `ndr_event_id`, `event_type`, `actor`, `summary`, `created_at` | `ix_shipment_timeline_shipment_created` *(no `(tenant_id, created_at)`)* |
| `conversations` | `id`, `tenant_id`, `ndr_event_id`, `shipment_id`, `channel`, `detected_language`, `is_eval`, `started_at`, `resolved_at` | `ix_conversations_tenant_eval_started` |
| `conversation_state` | `conversation_id`, `state`, `owner`, `reminder_count`, `updated_at` | `ix_conversation_state_state_owner` |
| `messages` | `id`, `tenant_id`, `conversation_id`, `sender_type`, `message_purpose`, `language`, `token_cost_inr`, `dispatch_status`, `claimed_at`, `dispatch_started_at`, `created_at` *(**NO** `dispatched_at` or `first_dispatched_outbound_at`!)* | `ix_messages_conversation_created`, `ix_messages_conversation_dispatch`, `ix_messages_inflight_lease` |
| `action_requests` | `id`, `tenant_id`, `ndr_event_id`, `conversation_id`, `action_type`, `is_current`, `status`, `verification_status`, `error_code`, `created_at`, `updated_at` | `uq_action_requests_current_ndr_type`, `ix_action_requests_status_updated` |
| `action_attempts` | `id`, `tenant_id`, `action_request_id`, `attempt_no`, `http_status`, `error_code`, `outcome`, `latency_ms`, `started_at`, `finished_at` | `ix_action_attempts_action_request_id` |
| `customer_suppressions` | `id`, `tenant_id`, `source`, `tms_opt_out_status`, `created_at` | `uq_customer_suppressions_tenant_phone_hash` |
| `human_assignments` | `id`, `tenant_id`, `conversation_id`, `operator_id`, `taken_over_at`, `released_at` | `uq_human_assignments_active_conversation` |
| `audit_logs` | `id`, `tenant_id`, `actor_type`, `actor_id`, `action`, `entity_type`, `entity_id`, `diff_summary`, `created_at` | `ix_audit_logs_tenant_entity_created` *(no `(tenant_id, created_at)`)* |
| `background_jobs`, `webhook_events`, `operators`, `operator_sessions` | Operational health/auth tables (not primary KPI sources) | Verified in models |

> **All analytics queries MUST exclude evaluation traffic (`conversations.is_eval = false`) and filter strictly by `principal.tenant_id`.**

---

## 2. Existing `GET /api/v1/metrics` Inspection Findings
Inspecting `backend/app/api/v1/metrics.py` revealed **five real semantic/performance issues** to address in Phase 4.3B:
1. **No date-range bounds:** Loads every live `conversations` row for the tenant into Python memory (`conv_rows = list(...)`). Must move to SQL aggregations with bounded date ranges (`max 90 days`).
2. **Verification status omitted on `rescued_shipments` and `reattempt_succeeded`:** Current query checks `ActionRequest.status == 'SUCCEEDED'` without checking `ActionRequest.verification_status IN ('VERIFIED', 'RECONCILED_FROM_READ', 'MANUALLY_VERIFIED')`.
3. **`rto_confirmed` uses conversation state only:** Counts `conversation_state.state == 'RTO_CONFIRMED'` rather than verifying a persisted `action_requests(action_type='rto', status='SUCCEEDED', verification_status IN (...))` record.
4. **`contact_rate` counts non-dispatched outbound rows:** Counts any `Message` with `message_purpose IN ('NORMAL_RECOVERY', 'REMINDER')`, even if `dispatch_status` is `DRAFT`, `READY_TO_DISPATCH`, `DISPATCH_FAILED`, or `CANCELLED_BY_OPT_OUT`. Should filter `dispatch_status = 'DISPATCHED'` across eligible recovery outreach (`NORMAL_RECOVERY`, `REMINDER`, `HUMAN_REPLY`; excluding `OPT_OUT_CONFIRMATION` and `SYSTEM_NOTICE`) and disclose that `LocalNoOpDispatcher` does not prove carrier delivery receipt.
5. **`avg_first_contact_minutes` is hardcoded to `None`:** The `Message` model has `created_at` and `dispatch_started_at` (no `dispatched_at`). Phase 4.3B will compute `avg_time_to_dispatch_initiation_minutes` from `ndr_events.attempted_at` to the earliest eligible `dispatch_started_at` where `dispatch_status = 'DISPATCHED'`, disclosing that it measures dispatch initiation rather than customer receipt.

## 2A. Independent Review Corrections Recorded (Design Only)
- **Existing `GET /api/v1/metrics` compatibility decision:** Preserve the existing `DashboardMetricsResponse` schema while delegating internally to the shared canonical SQL helpers in Phase 4.3B (no contradictory definitions). Document legacy field names such as `rescued_shipments` explicitly as **verified recovery actions**, never physical delivery confirmation.
- **No speculative indexes required now:** Proposed indexes remain **candidates only**; Phase 4.3B must inspect PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)` plans on representative queries before deciding whether to add a migration.
- **Eval-safe activity feed:** `shipment_timeline` rows with `ndr_event_id IS NULL`, `customer_suppression` audit rows (`tms_opt_out_status_updated`), and `audit_logs` operator/auth rows without a live conversation association are excluded from `GET /api/v1/metrics/activity` so `is_eval=true` traffic can never leak.
- **Verified Recovery Action Rate (terminal cases):** Metric label standardized explicitly across definitions, API docs, and UI design to clarify it measures verified TMS recovery instructions among terminal conversation cases (`RESOLVED`, `RTO_CONFIRMED`, `OPTED_OUT`, `NO_REPLY`, `CLOSED`), not physical delivery recovery.

---

## 3. Data Availability & Gaps
### Fully Measurable Now (with existing columns)
- Live NDR counts & daily/weekly trends (`conversations` joined to `ndr_events`, `is_eval=false`).
- Conversation lifecycle counts: open/active, closed/terminal, `HUMAN_HANDOFF`, `OPTED_OUT`.
- Verified **recovery-action** counts (`reattempt`, `address_update`, `prepaid` with `status='SUCCEEDED'` AND verified `verification_status`).
- Confirmed **RTO-action** counts (`action_type='rto'`, `status='SUCCEEDED'`, verified `verification_status`).
- Action-level failed reattempt writes (`action_type='reattempt'`, `status='FAILED'`) and `UNKNOWN` backlog.
- Conversation handling duration (avg & median `resolved_at - started_at`).
- NDR reason distribution (`ndr_events.reason_code`).
- Language distribution (`conversations.detected_language` with explicit `unknown` bucket; separately `shipments.preferred_language` if desired).
- AI token cost per verified recovery action (`SUM(messages.token_cost_inr)`).
- Recent operational activity (`shipment_timeline` + non-secret `audit_logs`).

### NOT Measurable From Current Schema (Marked Unavailable)
| Metric | Why Unavailable | Required Future Change |
| --- | --- | --- |
| **True physical delivery recovery / delivered count** | `shipments` has no `current_status` / `tms_status` / `delivered_at` column; verified TMS `reattempt`/`address_update`/`prepaid` write confirms the *instruction*, not doorstep delivery completion. | Add periodic TMS shipment status sync + persist `tms_status`, `delivered_at`, `rto_delivered_at`. |
| **Physical courier failed reattempt count** | Only API write failures (`action_requests.status='FAILED'`) are persisted; post-reschedule courier doorstep failures are not synced back as a distinct outcome field. | Persist subsequent attempt outcomes from TMS sync/webhooks. |
| **True TMS shipment status distribution** | No persisted `shipments.tms_status` column exists. | Only **conversation state** and **action status** distributions can be shown honestly today. |
| **Customer-delivered WhatsApp receipt rate** | `LocalNoOpDispatcher` does not integrate a real messaging provider with delivery-receipt webhooks. | Live provider integration + receipt status persistence. |
| **End-to-end physical resolution time** | Only `conversations.resolved_at - conversations.started_at` (chat/action resolution time) exists, not `delivered_at - attempted_at`. | Persist `delivered_at` from TMS. |

---

## 4. Existing Frontend Foundation Inspected
- **App Shell:** [app-shell.tsx](../frontend/src/components/layout/app-shell.tsx), [sidebar.tsx](../frontend/src/components/layout/sidebar.tsx), [header.tsx](../frontend/src/components/layout/header.tsx) — ready for authenticated Overview dashboard.
- **Auth & RBAC:** `AuthProvider`, `ProtectedRoute`, `hasPermission()` — `Overview` already gates on existing `view_metrics` permission (all 3 roles: `ADMIN`, `MANAGER`, `OPERATOR`).
- **API Client:** [client.ts](../frontend/src/lib/api/client.ts) — `credentials: "include"`, `AbortSignal`, timeout, safe `ApiError`, in-memory CSRF.
- **UI Primitives:** `Card`, `Badge`, `Button`, `Input`, `Skeleton`, `EmptyState` — zero chart library installed yet (decide in Phase 4.3B between lightweight SVG/CSS bars vs adding Recharts).
