# Phase 4.6C.2 — Manual `UNKNOWN` Action Resolution Implementation

**Status:** **`COMPLETE, READY FOR INDEPENDENT REVIEW`** *(NOT yet independently approved; Phase 4.6D remains `NOT STARTED`)*  
**Scope:** **Frontend-only.** Zero backend, database, migration, TMS integration, evaluator, or dependency changes.  
**Design Baseline:** [PHASE_4_6C_DESIGN.md](PHASE_4_6C_DESIGN.md)

---

## 1. Implementation Summary

Implemented the reusable, RBAC-gated frontend interface for manually resolving `UNKNOWN` TMS action requests on both `/shipments/[awb]` and `/conversations/[id]`, strictly backed by the existing `POST /api/v1/actions/{action_request_id}/resolve-unknown` endpoint.

### Key Behaviors Implemented
- **Strict RBAC & State Visibility (`getResolveUnknownVisibility`):**
  - `action.status !== "UNKNOWN"` or `action === null`: resolution panel is **hidden** (confirmed outcome banner persists separately in parent view if a resolution just succeeded).
  - `action.status === "UNKNOWN"` and `!can("resolve_unknown")`: displays concise **read-only notice** (*"Manual resolution requires Manager or Admin permission."*), with zero mutation controls.
  - `action.status === "UNKNOWN"` and `can("resolve_unknown")`: displays the editable `ResolveUnknownPanel` beneath `ActionSummaryCard`.
- **All Three Resolution Categories:**
  - `VERIFIED_APPLIED`: requires non-blank `evidence_type` and `evidence_ref`; records `SUCCEEDED` + `MANUALLY_VERIFIED` (never `RECONCILED_FROM_READ`, never claims physical doorstep delivery); surfaces `superseded_action_id` when returned.
  - `CONFIRMED_NOT_APPLIED`: requires non-blank `evidence_type`, `evidence_ref`, and explicit unchecked-by-default `confirmed_not_applied` attestation checkbox; reminds reviewer that missing/stale TMS reads are insufficient proof; records `FAILED` + `error_code: "manually_confirmed_not_applied"`; does **not** retry or create a replacement action.
  - `STILL_INCONCLUSIVE`: requires non-blank `evidence_type` and `resolution_reason`; `evidence_ref` optional; optional `reschedule_reconcile_at` requiring explicit timezone (`Z` or `±HH:MM`) normalized to UTC ISO-8601 (warns that leaving blank clears `next_reconcile_at` and stops automatic polling); does **not** enqueue a background job.
- **Validation & Trust-Boundary Hygiene:**
  - `evidence_type` (`1..64`) with open input + neutral `<datalist>` suggestions (`tms_portal_check`, `carrier_ops_confirmation`, `manual_audit_log`).
  - `evidence_ref` (`<= 128`), required non-blank for terminal categories.
  - `resolution_reason` (`1..500`) with live character counter.
  - `reason_code` (`<= 64`, default `"human_review"`): blank input is omitted from the JSON payload so empty string `""` is never sent.
  - `reschedule_reconcile_at`: strict regex + calendar-date validation requiring explicit timezone (`Z` or `±HH:MM`), normalizing valid offsets (e.g. `+05:30`) to UTC ISO-8601; naive/local strings are rejected.
  - Verbatim required privacy warning displayed prominently above the form.
- **Confirmation, Concurrency & Failure Separation:**
  - Reuses existing `ConfirmDialog` (with focus trap, Escape dismissal when not busy, and focus restore).
  - Synchronous `useRef` submit lock + `busy` state prevent duplicate submissions.
  - Reuses `executeMutationWithRefresh()` so a confirmed `POST` success stays confirmed even when follow-up `GET` refresh fails (rendering separate `ACTION_REFRESH_FAILED_WARNING`).
  - `ManualResolutionOutcomeBanner` is stored in parent detail views with `scopeKey` (`awb` or `conversationId`) so confirmed outcomes remain visible after the refreshed action leaves `UNKNOWN` and never leak across client-side record navigation.
  - `shipment-detail.tsx`'s `loadDetail()` was updated to return `Promise<boolean>` and support `{ preserveOnError?: boolean }`, matching `conversation-detail.tsx`.
  - Timeout / network failure preserves all entered form values, shows `"Resolution status is uncertain. Refresh the record before trying again."`, and **never** auto-retries.
  - `409` / `404` responses trigger a safe `preserveOnError` refresh without leaking backend details.
- **No Forbidden Features:**
  - Zero generic Retry button.
  - Never claims TMS success means physical doorstep delivery.
  - Never displays `payload_json`, `payload_hash`, `idempotency_key`, `claim_token`, `claimed_by`, or raw provider responses.
  - Never sends client `tenant_id`.
  - Never logs `evidence_ref`, `resolution_reason`, or credentials.

---

## 2. Files Created & Modified

### Created
- `frontend/src/components/operations/resolve-unknown-panel.tsx` — `ResolveUnknownPanel` & `ManualResolutionOutcomeBanner`
- `frontend/tests/resolve-unknown.test.cjs` — 9 focused Phase 4.6C.2 unit/API-client/validation/safety tests
- `docs/PHASE_4_6C_2_COMPLETED.md` — this report

### Modified
- `frontend/src/types/operations-mutations.ts` — added `ManualResolutionCategory`, `ResolveUnknownActionRequest`, `ResolveUnknownActionResponse`
- `frontend/src/types/index.ts` — re-exported new Phase 4.6C.2 types
- `frontend/src/lib/api/operations-mutations.ts` — added `resolveUnknownAction()` reusing centralized `ApiClient`
- `frontend/src/lib/api/index.ts` — re-exported `resolveUnknownAction`
- `frontend/src/lib/operations/mutations.ts` — added category metadata, verbatim warning constant, `getResolveUnknownVisibility()`, `validateRescheduleTimestampUtc()`, `validateManualResolutionInput()`, `classifyResolutionError()`, and `formatManualResolutionOutcome()`
- `frontend/src/components/operations/shipment-detail.tsx` — upgraded `loadDetail()` to `Promise<boolean>` with `{ preserveOnError?: boolean }`, mounted `ManualResolutionOutcomeBanner` + `ResolveUnknownPanel` (`key={detail.latest_action?.id ?? "no-action"}`), added `useAuth().can("resolve_unknown")`, updated header badge for actionable `UNKNOWN` actions
- `frontend/src/components/operations/conversation-detail.tsx` — mounted `ManualResolutionOutcomeBanner` + `ResolveUnknownPanel` (`key={detail.latest_action?.id ?? "no-action"}`), updated stale Phase 4.6C deferral notices
- `frontend/tests/operations-mutations.test.cjs` — updated module export assertion to include `resolveUnknownAction`
- `PROJECT_STATUS.md` — updated Phase 4.6C.2 status to `COMPLETE, READY FOR INDEPENDENT REVIEW` (kept Phase 4.6D `NOT STARTED`)

*(Zero files modified under `backend/`.)*

---

## 3. API Contract Compliance

Verified against `backend/app/api/v1/actions.py`:
- **Endpoint:** `POST /api/v1/actions/{encodeURIComponent(actionRequestId.trim())}/resolve-unknown`
- **Transport:** `credentials: "include"`, `cache: "no-store"`, in-memory `X-CSRF-Token`, zero client `tenant_id`, zero automatic retries.
- **Request fields sent:** `category`, `evidence_type`, `evidence_ref` (omitted when blank), `reason_code` (omitted when blank — never `""`), `resolution_reason`, `confirmed_not_applied` (`true` strictly for `CONFIRMED_NOT_APPLIED`, `false` otherwise), `reschedule_reconcile_at` (included strictly for `STILL_INCONCLUSIVE` when valid explicit-timezone ISO-8601 normalized to UTC).
- **Response fields consumed:** `action_request_id`, `category`, `action_status`, `verification_status`, `error_code`, `superseded_action_id`.

---

## 4. Verification Results

Executed in `frontend/` via PowerShell (`exit 0` across all checks):
- `npx tsc -p tsconfig.test.json` — **pass** (exit `0`)
- `node --require ./tests/register-alias.cjs --test tests/auth-foundation.test.cjs tests/dashboard-analytics.test.cjs tests/shipments-conversations.test.cjs tests/operations-mutations.test.cjs tests/resolve-unknown.test.cjs` — **47 passed, 0 failed, 0 cancelled, 0 skipped** across 19 suites (`598.5408 ms`)
  - Includes 9 new tests in `tests/resolve-unknown.test.cjs` covering API contract/encoding/CSRF/no-store/no-tenant_id/no-retry, timezone validation (`Z`, `+05:30`, naive, invalid date), category-specific validation/limits/blank `reason_code`, RBAC visibility, exact warning copy & no-Retry/no-physical-delivery assertions, `executeMutationWithRefresh()` refresh-failure separation, and safe `403`/`404`/`409`/`422`/timeout error classification.
- `npm run typecheck` (`tsc --noEmit`) — **pass** (exit `0`)
- `npm run lint` (`next lint`) — **pass** (`No ESLint warnings or errors`; harmless Next.js 16 deprecation notice for `next lint`)
- `npm run build` (`next build`) — **pass** (exit `0`, 7 routes compiled cleanly: `/`, `/_not-found`, `/conversations`, `/conversations/[id]`, `/login`, `/shipments`, `/shipments/[awb]`)

---

## 5. Known Limitations & Deferred Items

- **Live browser / React DOM tests not executed in this phase** — deferred to Phase 4.6D (desktop + mobile interaction check, `ConfirmDialog` focus trap verification, live `REFRESH_FAILED_WARNING` display, and real end-to-end backend calls).
- **No standalone `GET /api/v1/actions/{id}` endpoint** and `ActionRequestSummary` omits `next_reconcile_at` — after `STILL_INCONCLUSIVE`, the UI displays the mutation confirmation banner and refreshes `status`/`reconciliation_attempts` via the parent shipment/conversation `GET`.
- **All six Phase 4.6A backend gaps remain intentionally untouched for Phase 4.6D:**
  - `G-4.6-1`: `release_conversation` ignores `body.reason`
  - `G-4.6-2`: `POST /conversations/{id}/messages` lacks client `Idempotency-Key`
  - `G-4.6-3`: `actions.py:81` wraps `ActionServiceError` in bare `HTTPException`, stripping `exc.code`
  - `G-4.6-4`: `send_operator_message` writes no `AuditLog`/`ShipmentTimeline` and sets `body_redacted = body.text`
  - `G-4.6-5`: 3 manual-resolution timeline event types missing from `TIMELINE_ALLOWLIST` (safely fall back to generic label)
  - `G-4.6-6`: `main.py` `no_store_prefixes` omits `/api/v1/actions` (`apiClient` already sends `cache: "no-store"`)
- **Backend changes / Phase 4.6D:** None performed; Phase 4.6D has **NOT** started.

---

## 6. Review Archive

- `exports/Dellivery_NDR_Rescue_Phase4_6C_2_Review.zip`
