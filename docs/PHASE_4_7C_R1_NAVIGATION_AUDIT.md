# Investigation Audit: Recovery Actions, Analytics & Settings

**Baseline:** Phase 4.7C-R1  
**Date:** 2026-12-26  
**Scope:** Investigation only — **no** application code, frontend, backend, migrations, database, dependencies, configuration, or tests were modified. **No** tests were executed during this audit.

---

## 1. Executive Summary

The three `"planned"` (`Coming Soon`) items in `frontend/src/components/layout/nav-config.ts` are **not** missing backend systems — they are at very different stages of completion:

| Navbar Item | Route | Actual Status Category | Backend Support | Frontend Support | Recommendation Before Submission | Effort | Risk |
| --- | --- | --- | --- | --- | --- | :---: | :---: |
| **Recovery Actions** | `/actions` | **Partially implemented (both BE & FE)** | Full engine (`ActionRevisionCreator`, `ActionExecutor`, `ActionReconciler`, `semantic_verifier`), `POST /api/v1/actions/{id}/resolve-unknown`, `latest_action` on shipment/conversation detail, timeline API. **Missing:** `GET /api/v1/actions` list, `GET /api/v1/actions/{id}`, revision/attempt history endpoints, `next_reconcile_at` on `ActionRequestSummary`. | **`ActionSummaryCard`** & **`ResolveUnknownPanel`** already live on **both** `/shipments/[awb]` and `/conversations/[id]`. **Missing:** standalone `/actions` queue page. | **`KEEP HIDDEN` / `DEFER`** *(do not add `/actions` page right before submission)* | Medium | Medium |
| **Analytics** | `/analytics` | **Frontend placeholder link — FULL backend & frontend already live on `/`** | **6** live read-only endpoints under `/api/v1/metrics*` + `GET /api/v1/ops/observability`. | **Full `OperationsDashboard`** already live on `/` (`Overview`): KPIs, rates, UTC Daily/Weekly trends, breakdowns, allowlisted activity feed, AI token cost disclosures. **Missing:** standalone `/analytics` route, CSV export, physical delivery feed (`GAP-22`). | **`KEEP HIDDEN` / `DEFER`** *(avoid duplicating `/`)* | Small (duplicate) / Large (new metrics) | Low |
| **Settings** | `/settings` | **Partially implemented in backend; missing tenant-toggle API & all UI** | `ADMIN`-only `/api/v1/operators` (`GET`/`POST`/`PATCH`), `GET /api/v1/suppressions`, `tenants.automation_enabled` column + fail-closed backend enforcement (migration `20261226_0007`), CLI `provision_operator.py`. **Missing:** HTTP endpoint to read/toggle `automation_enabled`, `brands` table/API (`G2`), any `/settings` UI. | **None** (zero settings/operator/suppression/kill-switch UI components). | **`KEEP HIDDEN` / `DEFER`** *(keep operator management via API/CLI; avoid risking `ADMIN` mutations pre-deadline)* | Medium–Large | Medium |

**Bottom line:** None of the three standalone routes are required for tomorrow's assessment submission. The real highest-value work remains **live TMS verification through `/chat`** and **deploying the existing API + frontend cleanly**.

---

## 2. Recovery Actions Findings (`/actions`)

### What Actually Exists
- **Database models & migrations:**
  - `backend/app/models/action.py`: `ActionRequest` (revisioned, `supersedes_action_id`, canonical `payload_hash`, unique `idempotency_key`, `claim_token`, `verification_status`, `reconciliation_attempts`, `next_reconcile_at`, `tms_ref`, `error_code`) and `ActionAttempt` (composite FK on `(tenant_id, action_request_id, payload_hash)`).
  - Migrations: `20261222_0001` (base tables), `20261222_0002` (payload hash & reconciliation metadata), `20261222_0003` (leases, fencing token, `MANUALLY_VERIFIED`, immutability trigger).
- **Backend services:**
  - `backend/app/services/actions/{revisions,executor,reconciler,semantic_verifier,exceptions}.py` — full idempotent revision creation, single-attempt execution, read-only reconciliation, semantic verification, and manual `UNKNOWN` resolution.
- **Actual API endpoints supporting recovery actions:**
  - `POST /api/v1/actions/{action_request_id}/resolve-unknown` (`backend/app/api/v1/actions.py:52`, `Permission.RESOLVE_UNKNOWN` — `MANAGER`/`ADMIN`).
  - `GET /api/v1/shipments/{awb}` (`backend/app/api/v1/shipments.py:309`) returns `latest_action` (`ActionRequestSummary`).
  - `GET /api/v1/conversations/{conversation_id}` (`backend/app/api/v1/conversations.py:170`) returns `latest_action` (`ActionRequestSummary`).
  - `GET /api/v1/shipments/{awb}/timeline` (`backend/app/api/v1/shipments.py:410`) returns allowlisted static event descriptions (omits raw `summary`/`metadata_json`).
  - `GET /api/v1/ops/observability` (`backend/app/api/v1/ops.py:23`) returns aggregate `unknown_actions` count.
- **Existing frontend visibility:**
  - `frontend/src/components/operations/action-summary-card.tsx` rendered on **both** `/shipments/[awb]` (`shipment-detail.tsx:383`) and `/conversations/[id]` (`conversation-detail.tsx:477`).
  - Displays separate **Execution Status** and **Verification Status** badges, `action_type`, `revision_no`, `is_current`, `reconciliation_attempts`, `updated_at`, `tms_ref`, and sanitized `error_code`.
  - `frontend/src/components/operations/resolve-unknown-panel.tsx` rendered on **both** pages for `MANAGER`/`ADMIN` when `status == UNKNOWN`.
  - Explicit disclosure that physical doorstep delivery is **Unavailable**.

### What Is Genuinely Missing
- **No** `GET /api/v1/actions` paginated list/filter endpoint (cannot browse `UNKNOWN` / `FAILED` / `PENDING` backlog across shipments).
- **No** standalone `GET /api/v1/actions/{action_request_id}` endpoint.
- **No** endpoint or UI displaying superseded historical revisions or individual `action_attempts` rows (`ActionSummaryCard` explicitly states *"latest current action record only — not complete revision history"*).
- `ActionRequestSummary` omits `next_reconcile_at` (`idempotency_key` is intentionally withheld).
- **No** `/actions` Next.js page.

### Is a Separate Recovery Actions Page Needed?
**No** for the assessment submission. Operators can already inspect `latest_action`, view allowlisted timelines, and manually resolve `UNKNOWN` actions directly on `/shipments/[awb]` and `/conversations/[id]`. A global `/actions` queue is a helpful post-submission operations improvement.

---

## 3. Analytics Findings (`/analytics`)

### What Actually Exists
- **Backend analytics engine:** `backend/app/services/analytics/` (`window.py`, `metrics.py`, `trends.py`, `breakdowns.py`, `activity.py`) backing **6** live read-only routes in `backend/app/api/v1/metrics.py`:
  - `GET /api/v1/metrics` (legacy summary)
  - `GET /api/v1/metrics/overview`
  - `GET /api/v1/metrics/performance`
  - `GET /api/v1/metrics/trends` (`granularity=day|week`)
  - `GET /api/v1/metrics/breakdown`
  - `GET /api/v1/metrics/activity`
  - Plus `GET /api/v1/ops/observability` (`backend/app/api/v1/ops.py`) for queue/heartbeat/error counts.
- **Frontend UI ALREADY live on `/` (`Overview`):**
  - `frontend/src/components/dashboard/operations-dashboard.tsx` consumes all 5 `/api/v1/metrics/*` endpoints with a shared UTC `7d`/`30d`/`90d` date picker, `KpiCards`, `PerformanceSection` (incl. AI cost `complete`/`partial`/`unavailable` disclosure), `TrendsSection`, `BreakdownSection`, and paginated allowlisted `ActivityFeedSection`.

### Reliable vs Unavailable Metrics
- **Already calculated reliably from existing DB records:** Total NDRs, active AI / handoff / closed / opted-out / `UNKNOWN` / failed reattempt counts, terminal Verified Recovery Action Rate, Reattempt Action Success Rate, Contact Rate, Response Rate, Avg Dispatch Initiation Time, Median Chat Resolution Time, Daily/Weekly UTC trends, breakdowns by reason/brand/language/action type, allowlisted activity feed, AI token cost (`messages.token_cost_inr`).
- **Require new external data or schema:**
  - **Physical doorstep delivery / true RTO prevention (`31% → <24%`)** — requires final courier delivery outcome feed (`GAP-22`).
  - **Full unit economics vs ₹10 target** — requires WhatsApp/SMS & hosting infra cost inputs (currently tracks AI token cost only; `GAP-15`).
  - **CSV export** — not implemented (not required for assessment).

### Is Analytics Necessary as a Separate Page?
**No.** Everything reliably computable is already live on `/`. Creating `/analytics` right now would duplicate `OperationsDashboard` with zero new backend value.

---

## 4. Settings Findings (`/settings`)

### What Actually Exists
- **Operator CRUD API (`backend/app/api/v1/operators.py`, `ADMIN`-only, `Permission.MANAGE_OPERATORS`):**
  - `GET /api/v1/operators`
  - `POST /api/v1/operators`
  - `PATCH /api/v1/operators/{operator_id}` (revokes active sessions on role/active change; self-demote/self-deactivate blocked; writes `AuditLog`).
- **Suppression list API (`backend/app/api/v1/actions.py:91`, `Permission.VIEW_SUPPRESSIONS`):**
  - `GET /api/v1/suppressions` (returns `id`, `source`, `tms_opt_out_status`, `created_at` — zero phones or phone hashes).
- **Tenant kill switch (`backend/app/models/tenant.py`, migration `20261226_0007`):**
  - `tenants.automation_enabled BOOLEAN NOT NULL DEFAULT true`.
  - Enforced fail-closed across `TransactionalOutboxService`, `ActionExecutor`, `ConversationOrchestrator`, and `WorkerJobHandlers` (`STOP` & `HUMAN_REPLY` preserved).
- **CLI provisioning:** `backend/scripts/provision_operator.py`.

### What Is Genuinely Missing
- **No** HTTP endpoint to read or update `tenants.automation_enabled` (currently toggleable via DB/SQL only).
- **No** `brands` configuration table or API (`G2` — `brand_name` is a plain text column on `shipments`).
- **No** `/settings` Next.js page or UI for operators, suppressions, or automation toggle.

### Is a Settings Page Necessary?
**No** for the assessment submission. Operators can be provisioned via CLI (`provision_operator.py`) and managed via `/api/v1/operators`. Adding an `ADMIN` UI and a new tenant-mutation API right before deadline adds unnecessary risk.

---

## 5. Assessment Requirement Mapping (`M1`–`M6`, `G1`–`G2`)

Source: `docs/PHASE_4_7A_REQUIREMENT_TRACEABILITY.md`

| Feature | Related Module(s) | Classification | Rationale |
| --- | --- | --- | --- |
| **Recovery Actions (`/actions` page)** | `M4` (TMS writeback & action safety), `M5` (ops console) | **Important supporting functionality** *(standalone page optional)* | Core writeback safety, `UNKNOWN` resolution, and per-shipment/per-conversation inspection (`ActionSummaryCard` + `ResolveUnknownPanel`) are already live. A separate cross-shipment `/actions` queue page is useful post-pilot but not mandatory. |
| **Analytics (`/analytics` page)** | `M5` (ops console), `G1` (economics) | **Optional bonus** *(already satisfied on `/`)* | All reliably computable KPIs, trends, breakdowns, and honest AI token-cost disclosures already live on `/`. A duplicate `/analytics` page adds no new requirement coverage. |
| **Settings (`/settings` page)** | `M5` (RBAC), `G2` (brand config) | **Optional bonus** *(for `/settings` UI)* | `M5` auth/RBAC works via API + CLI. Full brand config (`G2`) is genuinely missing (`NOT_IMPLEMENTED`), and adding a UI before deadline does not unblock the mandatory end-to-end demo. |

---

## 6. Exact Files & API Routes Inspected

- **Frontend:**
  - `frontend/src/components/layout/nav-config.ts`
  - `frontend/src/components/operations/action-summary-card.tsx`
  - `frontend/src/components/operations/shipment-detail.tsx` *(usage scan)*
  - `frontend/src/components/operations/conversation-detail.tsx` *(usage scan)*
  - `frontend/src/components/operations/resolve-unknown-panel.tsx` *(usage scan)*
  - `frontend/src/components/dashboard/operations-dashboard.tsx`
- **Backend:**
  - `backend/app/api/v1/actions.py` (`POST /actions/{id}/resolve-unknown`, `GET /suppressions`)
  - `backend/app/api/v1/operators.py` (`GET`/`POST`/`PATCH /operators`)
  - `backend/app/api/v1/metrics.py` (`GET /metrics`, `/overview`, `/performance`, `/trends`, `/breakdown`, `/activity`)
  - `backend/app/api/v1/shipments.py` (`GET /shipments`, `/{awb}`, `/{awb}/timeline`)
  - `backend/app/api/v1/conversations.py` *(route scan: `GET`/`POST` list, detail, takeover, release, messages)*
  - `backend/app/api/v1/ops.py` (`GET /ops/observability`)
  - `backend/app/api/v1/auth.py`, `eval.py`, `webhooks.py` *(route scan)*
  - `backend/app/models/action.py`, `backend/app/models/tenant.py` *(from prior inspection + confirmed migration `0007`)*
- **Docs:** `docs/PHASE_4_7A_REQUIREMENT_TRACEABILITY.md`

---

## 7. Relevant Test Files & Execution Status

**Important:** This task is **INVESTIGATION ONLY** — **zero tests were executed during this audit.** Runtime status of every test listed below in this audit session is **`NOT EXECUTED (investigation-only)`**.

- **Recovery Actions:** `backend/tests/test_action_revisions.py`, `test_action_executor.py`, `test_action_reconciler.py`, `test_semantic_verifier.py`, `test_phase4_5b_read_api_hardening_postgres.py`, `test_phase4_6d_hardening_postgres.py`, `frontend/tests/resolve-unknown.test.cjs`, `frontend/tests/shipments-conversations.test.cjs`
- **Analytics:** `backend/tests/test_analytics_postgres.py`, `test_api_analytics_postgres.py`, `test_ai_cost.py`, `frontend/tests/dashboard-analytics.test.cjs`
- **Settings / Auth / Kill Switch:** `backend/tests/test_auth_rbac_csrf_postgres.py`, `test_phase4_7c_runtime_controls.py`, `frontend/tests/auth-foundation.test.cjs`

---

## 8. Gaps & Risks

- **Navigation perception risk (minor UX):** Showing `"Coming Soon"` badges on **Analytics** can mislead reviewers into thinking analytics aren't built — even though full analytics are already live on `/`. *(Safe tiny copy option later: leave as-is or clarify tooltip, without adding new routes.)*
- **Operational backlog visibility (`GAP-17` / `GAP-19`):** Without `GET /api/v1/actions`, operators must open individual shipments/conversations to resolve `UNKNOWN` items.
- **No HTTP kill-switch endpoint (`GAP-17`):** `tenants.automation_enabled` requires SQL access to toggle today.
- **No physical delivery outcome feed (`GAP-22`):** Dashboard accurately labels doorstep delivery as `Unavailable`.

---

## 9. Prioritized Implementation Recommendation (Pre-Submission)

1. **Priority 1 — Do NOT build `/actions`, `/analytics`, or `/settings` pages before tomorrow's deadline.** Keep all three as `planned` (`KEEP HIDDEN` / `DEFER`).
2. **Priority 2 — Focus strictly on submission-critical proof:**
   - Live TMS sandbox verification via `/chat` using an authorized evaluator key.
   - Deploying Supabase (`0001`–`0007`), Render API (`backend/Dockerfile` / `render.yaml`), and Vercel frontend (`frontend/vercel.json`) — verifying `/chat` and `/login` in Incognito.
   - Preparing a clear 2-minute walkthrough showing `/` (Analytics), `/chat` (Customer chat), `/shipments/[awb]` (Action Summary + Timeline), and `/conversations/[id]` (Takeover + Reply + `UNKNOWN` resolution).
3. **Post-submission roadmap (Phase 4.7F):**
   - `GET /api/v1/actions` + `GET /api/v1/actions/{id}` + `next_reconcile_at` + `/actions` queue page.
   - `GET`/`PATCH /api/v1/tenant/automation` + `/settings` UI (operators, suppressions, kill switch).
   - `brands` config table/API/filters (`G2`).

---

## 10. Explicit List — Do NOT Build Before Submission

- Standalone `/actions` queue page or `action_attempts` history UI.
- Duplicate `/analytics` page or CSV export.
- `/settings` page, operator-management UI, or suppression-management UI.
- New `GET`/`PATCH` endpoints for `tenants.automation_enabled`.
- `brands` database table, migration, or per-brand config UI (`G2`).
- Physical doorstep delivery feed mocking or fabricated ₹10 unit-cost numbers.
- Real WhatsApp/Twilio/Telegram integrations (`GAP-04`).
- Autonomous production worker bypasses (`GAP-04`/`GAP-05`).
