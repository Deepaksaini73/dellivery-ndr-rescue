# Phase 4.6C.1 — Manual `UNKNOWN` Action Resolution: Discovery & Design

**Status:** **`DESIGN COMPLETE — AWAITING REVIEW`** *(design-only; NOT approved; Phase 4.6C.2 & Phase 4.6D `NOT STARTED`)*  
**Application Code / API / Model / Migration / Dependency Changes:** **None**

---

## 1. Existing Backend Contract & Source References

Verified directly against actual repository source code:
- **Route:** `POST /api/v1/actions/{action_request_id}/resolve-unknown` — [actions.py](../backend/app/api/v1/actions.py)
- **Service:** `ActionReconciler.resolve_unknown_manually()` — [reconciler.py](../backend/app/services/actions/reconciler.py) (lines 580–762)
- **Exceptions:** `ActionNotFoundError` (`404`), `ActionValidationError` (`422`), `ActionConflictError` (`409`) — [exceptions.py](../backend/app/services/actions/exceptions.py)
- **Auth & RBAC:** `require_permission(Permission.RESOLVE_UNKNOWN)` — [auth.py](../backend/app/core/auth.py)
- **Read surfaces returning `ActionRequestSummary`:** `GET /api/v1/shipments/{awb}` and `GET /api/v1/conversations/{conversation_id}` — [shipment.py](../backend/app/schemas/shipment.py) *(note: there is **no** standalone `GET /api/v1/actions/{id}` endpoint)*
- **Existing tests:** [test_action_reconciler.py](../backend/tests/test_action_reconciler.py) (scenarios incl. negative `GET` staying `UNKNOWN`, exhaustion, and `claim_token` fencing)

### Exact Request Schema (`ResolveUnknownActionRequest`, `StrictRequestModel`)
- `category: ManualResolutionCategory` — `"VERIFIED_APPLIED" | "STILL_INCONCLUSIVE" | "CONFIRMED_NOT_APPLIED"`
- `evidence_type: str` — required, non-blank, `min_length=1`, `max_length=64`
- `evidence_ref: str | None` — optional on schema, `max_length=128` *(**required** non-blank in service for `VERIFIED_APPLIED` and `CONFIRMED_NOT_APPLIED`)*
- `reason_code: str` — default `"human_review"`, `min_length=1`, `max_length=64`
- `resolution_reason: str` — required, non-blank, `min_length=1`, `max_length=500`
- `confirmed_not_applied: bool` — default `False` *(**required `True`** in service for `CONFIRMED_NOT_APPLIED`)*
- `reschedule_reconcile_at: datetime | None` — default `None` *(used only by `STILL_INCONCLUSIVE`)*

### Exact Response Schema (`ResolveUnknownActionResponse`, `SafeResponseModel`)
- `action_request_id: UUID`
- `category: ManualResolutionCategory`
- `action_status: ActionStatus`
- `verification_status: ActionVerificationStatus`
- `error_code: str | None`
- `superseded_action_id: UUID | None`

---

## 2. Exact Resolution State Transitions & Concurrency Semantics

Every invocation operates inside one DB transaction using ascending-UUID row locks (`ActionRequest.id.asc()`, `SELECT ... FOR UPDATE`), filtered by `tenant_id == principal.tenant_id`.

| Category | Required Preconditions | `status` Transition | `verification_status` | `error_code` | `next_reconcile_at` | `claim_token` | Side Effects |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `VERIFIED_APPLIED` | `status == UNKNOWN`, non-blank `evidence_type`, `evidence_ref`, `resolution_reason` | `UNKNOWN → SUCCEEDED` | **`MANUALLY_VERIFIED`** *(never `RECONCILED_FROM_READ`)* | `None` | `None` (cleared) | `+1` | Clears lease (`claimed_by`, `claim_expires_at`). If `supersedes_action_id` points to a `SUCCEEDED` row, marks it `SUPERSEDED` and returns `superseded_action_id`. Does **not** confirm physical doorstep delivery. |
| `CONFIRMED_NOT_APPLIED` | `status == UNKNOWN`, non-blank `evidence_type`, `evidence_ref`, `resolution_reason`, **`confirmed_not_applied == True`** | `UNKNOWN → FAILED` | Unchanged | `"manually_confirmed_not_applied"` | `None` (cleared) | `+1` | Clears lease. Does **not** auto-retry or create a replacement action. |
| `STILL_INCONCLUSIVE` | `status == UNKNOWN`, non-blank `evidence_type`, `resolution_reason` | `UNKNOWN → UNKNOWN` | Unchanged | Unchanged | Set to `reschedule_reconcile_at` *(clears to `None` if omitted!)* | `+1` | Clears lease. Does **not** enqueue a `BackgroundJob`; `claim_due_unknown()` only polls rows where `next_reconcile_at IS NOT NULL AND <= now`. |

### Concurrency & Fencing Verification
- **Stale worker fencing:** ALL three categories atomically increment `claim_token` under row lock so any in-flight reconciler `GET` returning later fails its token check (`STALE_WORKER_FENCED`) and cannot overwrite the operator's decision.
- **Repeated / conflicting resolution:** A second terminal resolution (`VERIFIED_APPLIED` or `CONFIRMED_NOT_APPLIED`) finds `status != UNKNOWN` and fails with `409 Conflict` (`ActionConflictError("action_not_unknown")`).
- **Two concurrent `STILL_INCONCLUSIVE` requests:** Serialized by row lock; both increment `claim_token` and last writer sets `next_reconcile_at`.
- **Audit & timeline written:**
  - `AuditLog`: `action = "resolve_unknown_action"`, `entity_type = "action_request"`, `actor_type = "human"`, `actor_id = clean_op` (stores `old_status`, `new_status`, `verification_status`, claim tokens, `evidence_type`, `evidence_ref`, `reason_code`, `resolution_reason`, `superseded_action_id`).
  - `ShipmentTimeline`: `event_type` = `ACTION_MANUALLY_RESOLVED_SUCCEEDED` | `ACTION_MANUALLY_RESOLVED_FAILED` | `ACTION_HUMAN_REVIEW_STILL_UNKNOWN` *(currently unmapped in `TIMELINE_ALLOWLIST` — see **G-4.6-5**)*.
- **No TMS calls:** `actions.py` passes `read_service=None` because `resolve_unknown_manually()` is strictly DB-only.

---

## 3. Permission Requirements
- Enforced server-side by `require_permission(Permission.RESOLVE_UNKNOWN)`.
- **`ROLE_PERMISSIONS` (`backend/app/core/auth.py`):**
  - `ADMIN`: **Allowed** (`resolve_unknown`).
  - `MANAGER`: **Allowed** (`resolve_unknown`).
  - `OPERATOR`: **Denied (`403 Forbidden`)** — continues seeing read-only `ActionSummaryCard`.
- Frontend gates the resolution panel with `useAuth().can("resolve_unknown")` solely for UX. Backend enforcement + session-bound `X-CSRF-Token` + Origin/Referer validation remain the security boundary.

---

## 4. Evidence & Input Validation Requirements
- **No invented evidence formats:** `evidence_type` is an open non-blank string (`1..64`); UI may offer convenient neutral suggestions (e.g., `tms_portal_check`, `carrier_ops_confirmation`, `manual_audit_log`) while allowing custom non-blank input.
- **`evidence_ref` (`<= 128` chars):**
  - Required non-blank for `VERIFIED_APPLIED` and `CONFIRMED_NOT_APPLIED`.
  - Optional (omitted / `null`) for `STILL_INCONCLUSIVE`.
  - Prominent privacy hint: *"Enter a safe reference ID (e.g. TMS ticket/log ID). Do NOT enter customer names, phone numbers, addresses, OTPs, or secrets."*
- **`resolution_reason` (`1..500` chars):** Required non-blank for all three categories, with live character counter and PII warning.
- **`reason_code` (`1..64` chars, default `"human_review"`):** Optional advanced input or fixed default `"human_review"` (keeps form uncluttered; backend defaults `"human_review"` when blank).
- **`confirmed_not_applied` checkbox:** Displayed and **required checked** (default unchecked) strictly for `CONFIRMED_NOT_APPLIED`.
- **`reschedule_reconcile_at`:** Displayed strictly for `STILL_INCONCLUSIVE`. Must be valid ISO-8601 UTC timestamp (or empty to leave unscheduled — explicitly warn that leaving it empty clears `next_reconcile_at` so automated polling will NOT claim the row!).

---

## 5. UI Component & Page Placement (Planned for Phase 4.6C.2)
- **Pages:**
  - `/shipments/[awb]` (`shipment-detail.tsx`) — directly below `ActionSummaryCard`.
  - `/conversations/[id]` (`conversation-detail.tsx`) — directly below `ActionSummaryCard`.
- **Visibility condition:** Render `ResolveUnknownPanel` **only** when `action !== null && action.status === "UNKNOWN" && can("resolve_unknown")`.
  - If `action.status === "UNKNOWN"` and `!can("resolve_unknown")`: show concise read-only notice (*"Manual resolution requires Manager or Admin permission."*).
  - If `action.status !== "UNKNOWN"`: do **not** render the resolution form.
- **Planned files (Phase 4.6C.2):**
  - Extend `frontend/src/types/operations-mutations.ts` (`ManualResolutionCategory`, `ResolveUnknownActionRequest`, `ResolveUnknownActionResponse`).
  - Extend `frontend/src/lib/api/operations-mutations.ts` (`resolveUnknownAction()` reusing `apiClient.post()`).
  - Extend `frontend/src/lib/operations/mutations.ts` (pure validator `validateManualResolutionInput()`, category metadata copy, `formatManualResolutionOutcome()`).
  - Add `frontend/src/components/operations/resolve-unknown-panel.tsx` (reuses existing `ConfirmDialog`, `Button`, `Badge`, `Card`, `executeMutationWithRefresh()`).
  - Update `shipment-detail.tsx` and `conversation-detail.tsx` to mount `ResolveUnknownPanel` with `{ preserveOnError: true }` on follow-up `GET` refreshes.

---

## 6. Interaction Flows for All Three Categories

1. **Common precondition:** Action shows **Execution Status: `Outcome Unknown`** and **Verification Status: `Unverified`** (kept strictly separate!), action ID, `action_type`, `revision_no`, `reconciliation_attempts`, sanitized `error_code`, and `tms_ref` (if present). **No Retry button anywhere.**
2. **Select category** (radio cards with explicit pre-submission explanations):
   - **`VERIFIED_APPLIED`:** *"Authoritative evidence confirms the TMS instruction WAS applied. Marks `SUCCEEDED` + `MANUALLY_VERIFIED` (NOT physical doorstep delivery). Any prior `SUCCEEDED` revision superseded by this action becomes `SUPERSEDED`."*
   - **`CONFIRMED_NOT_APPLIED`:** *"Authoritative evidence proves the TMS instruction did NOT happen. A missing or stale TMS GET is NOT sufficient proof. Marks `FAILED` — does NOT retry automatically or create a new action."*
   - **`STILL_INCONCLUSIVE`:** *"Outcome remains uncertain. Keeps `UNKNOWN` and optionally updates `next_reconcile_at` (leaving blank stops automatic polling). Does NOT mark succeeded/failed or guarantee completion."*
3. **Fill required fields** → click `Review Resolution` → opens `ConfirmDialog` showing:
   - Target action ID, type, revision, selected category, resulting `status` & `verification_status`.
   - For `CONFIRMED_NOT_APPLIED`: extra warning reminding reviewer that the attestation is audited and irreversible without a new revision.
4. **Confirm submit:** Synchronous `useRef` lock + `busy` state prevent double clicks. Calls `executeMutationWithRefresh()`:
   - **On `POST` success:** close dialog, show confirmed outcome banner showing returned `action_status`, `verification_status` (separate!), `error_code`, and `superseded_action_id` (if non-null). Even if follow-up `GET` fails, keep confirmed banner mounted and display separate `REFRESH_FAILED_WARNING` (reuses Phase 4.6B-R1 pattern!).
   - **On `POST` failure:** keep dialog open, display safe error, **never** auto-retry.

---

## 7. Error & Concurrency Handling

| Error | Behavior |
| --- | --- |
| `401` | Existing `ApiClient` → `AuthProvider` redirect to `/login`. |
| `403` | Safe permission/CSRF error (no internal codes echoed). |
| `404` | Action not found in tenant; refresh parent detail. |
| `409` | Action is no longer `UNKNOWN` (already reconciled or resolved by another operator); explain state changed and trigger safe `preserveOnError` refresh. *(Note **G-4.6-3**: backend currently strips `action_not_unknown` to generic `http_409`.)* |
| `422` | Validation error (missing `evidence_ref` / `confirmed_not_applied` / blank fields). Client pre-validation prevents normal submissions; server error shows safe generic feedback *(see **G-4.6-3**)*. |
| Timeout / Network | **Never auto-retry.** Show *"Resolution status is uncertain. Refresh the record before trying again."* |

---

## 8. Security & Privacy Considerations
- Never display `payload_json`, `payload_hash`, `idempotency_key`, `claim_token`, `claimed_by`, or raw provider responses.
- Warn reviewers not to paste raw customer PII, phone numbers, addresses, or credentials into `evidence_ref` or `resolution_reason` (both are persisted into `audit_logs.diff_summary`!).
- Never place `evidence_ref` or `resolution_reason` into URLs, query parameters, logs, or error banners.
- Reuses `apiClient` (`credentials: "include"`, `cache: "no-store"`, in-memory `X-CSRF-Token`, zero client `tenant_id`).
- No frontend-side audit writes.

---

## 9. Test Plan (Planned for Phase 4.6C.2 & 4.6D)
- **Unit / API client tests (`node:test`):**
  - Exact `POST /api/v1/actions/{id}/resolve-unknown` path, CSRF, `credentials: "include"`, `cache: "no-store"`, zero client `tenant_id`, zero auto-retry on timeout.
  - Validation matrix: `VERIFIED_APPLIED` rejects blank `evidence_ref`; `CONFIRMED_NOT_APPLIED` rejects blank `evidence_ref` **and** rejects `confirmed_not_applied=false`; `STILL_INCONCLUSIVE` accepts omitted `evidence_ref` & optional UTC `reschedule_reconcile_at` (rejects invalid/non-UTC timestamps).
  - Rejects blank `evidence_type` / `resolution_reason` / `>500` chars.
  - Permission gating: `OPERATOR` denied; `MANAGER`/`ADMIN` allowed; non-`UNKNOWN` action hides controls.
  - `executeMutationWithRefresh()` preserves confirmed `ManualResolutionResult` (including `superseded_action_id` and `MANUALLY_VERIFIED`) when follow-up `GET` fails — never shows uncertain-send error.
  - Copy assertions: no `"Retry"` action, no physical-delivery claim, `VERIFIED_APPLIED` distinguishes `SUCCEEDED` from `MANUALLY_VERIFIED`.
- **Backend / race tests (existing + optional 4.6D):**
  - Concurrent `resolve_unknown_manually()` vs in-flight `reconcile_claimed_action()` (`STALE_WORKER_FENCED`).
  - Double terminal resolution (`409`), cross-tenant `404`, `OPERATOR` `403`, CSRF rejection.
- **Browser tests (Phase 4.6D):** Desktop + mobile flows for all 3 categories, `ConfirmDialog` focus trap, and `REFRESH_FAILED_WARNING` display.

---

## 10. Revisit of All Six Outstanding Phase 4.6A Backend Gaps

| Gap | Description | Affects Phase 4.6C? | Can 4.6C.2 Proceed Safely? | Separate Backend Fix Required? | Track for 4.6D? |
| --- | --- | :---: | :---: | :---: | :---: |
| **G-4.6-1** | `release_conversation` ignores `body.reason` | No | Yes | Optional (4.6B follow-up) | Yes |
| **G-4.6-2** | `POST /conversations/{id}/messages` lacks client `Idempotency-Key` | No | Yes | Optional (post-pilot/4.6D) | Yes |
| **G-4.6-3** | `resolve_unknown_action` (`actions.py:81`) wraps `ActionServiceError` in bare `HTTPException`, stripping `exc.code` (`missing_evidence_ref`, `missing_non_application_attestation`, `action_not_unknown`) | **Yes (moderate UX)** | **Yes** *(client pre-validation + safe `409`/`422` handling work safely)* | Recommended small fix (preserve safe `AppError` codes) | Yes |
| **G-4.6-4** | `send_operator_message` writes no `AuditLog`/`ShipmentTimeline` and sets `body_redacted = body.text` | No | Yes | Optional (audit/redaction hardening) | Yes |
| **G-4.6-5** | `ACTION_MANUALLY_RESOLVED_SUCCEEDED`, `ACTION_MANUALLY_RESOLVED_FAILED`, `ACTION_HUMAN_REVIEW_STILL_UNKNOWN` missing from `TIMELINE_ALLOWLIST` | **Yes (minor timeline label)** | **Yes** *(timeline safely falls back to `"OTHER"` / `"Recorded shipment event."`)* | Recommended tiny allowlist addition | Yes |
| **G-4.6-6** | `main.py` `no_store_prefixes` omits `/api/v1/actions` | **Yes (cache hygiene)** | **Yes** *(UI never caches responses; `apiClient` sets `cache: "no-store"`)* | Recommended 1-line middleware addition | Yes |

**Additional limitation noted (no blocker):** No standalone `GET /api/v1/actions/{id}` exists, and `ActionRequestSummary` omits `next_reconcile_at`. After `STILL_INCONCLUSIVE`, the UI relies on the mutation response banner and refreshes `status`/`reconciliation_attempts` via the parent shipment/conversation `GET`.

---

## 11. Proposed Implementation Scope for Phase 4.6C.2
Strictly frontend-only (unless Deepak explicitly approves bundling tiny backend polish **G-4.6-3 / G-4.6-5 / G-4.6-6**):
1. Add `ManualResolutionCategory`, `ResolveUnknownActionRequest`, `ResolveUnknownActionResponse` to `frontend/src/types/operations-mutations.ts`.
2. Add `resolveUnknownAction()` to `frontend/src/lib/api/operations-mutations.ts`.
3. Add pure validation, category explanations, and outcome formatters to `frontend/src/lib/operations/mutations.ts`.
4. Build `frontend/src/components/operations/resolve-unknown-panel.tsx`.
5. Mount `ResolveUnknownPanel` on `/shipments/[awb]` and `/conversations/[id]` using `{ preserveOnError: true }` on follow-up `GET` refreshes.
6. Add unit tests covering all 3 categories, validation, RBAC, `executeMutationWithRefresh()`, and negative/no-retry assertions.
7. Run `tsc -p tsconfig.test.json`, `node --test`, `typecheck`, `lint`, and `build`.
