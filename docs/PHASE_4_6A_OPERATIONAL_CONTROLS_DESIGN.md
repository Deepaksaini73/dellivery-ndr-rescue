# Phase 4.6A — Operational Controls Discovery & Design

**Status:** **`DESIGN COMPLETE — READY FOR INDEPENDENT REVIEW`** *(design-only phase; NOT approved; Phase 4.6B–4.6D `NOT STARTED`)*  
**Application Code / API / Schema / Migration / Dependency Changes:** **None**

---

## 1. Existing Backend API Contract Inventory

Verified directly against `backend/app/api/v1/{conversations,actions}.py`, `backend/app/schemas/conversation.py`, `backend/app/services/outbox/service.py`, and `backend/app/services/actions/reconciler.py`:

| Endpoint | Permission | Auth & CSRF | Request Schema | Response Schema |
| --- | --- | --- | --- | --- |
| `POST /api/v1/conversations/{conversation_id}/takeover` | `takeover` | Cookie session + `X-CSRF-Token` + Origin/Referer (or service Bearer) | `HumanTakeoverRequest`: `{ reason?: string \| null (max 500) }` | `HumanTakeoverResponse`: `{ conversation_id, owner, owner_version, state, cancelled_job_count, cancelled_outbox_message_count, in_flight_ai_message_warning, taken_over_at }` |
| `POST /api/v1/conversations/{conversation_id}/release` | `release_takeover` | Same | `HumanReleaseRequest`: `{ reason?: string \| null (max 500) }` *(see gap **G-4.6-1**: currently ignored!)* | `HumanReleaseResponse`: `{ conversation_id, owner, owner_version, state, released_at }` |
| `POST /api/v1/conversations/{conversation_id}/messages` | `reply` | Same | `OperatorMessageRequest`: `{ text: string (min 1, max 4000) }` | `ConversationMessageResponse`: `{ id, sender_type, message_purpose, text, language, dispatch_status, token_cost_inr, created_at }` |
| `POST /api/v1/actions/{action_request_id}/resolve-unknown` | `resolve_unknown` | Same | `ResolveUnknownActionRequest`: `{ category: ManualResolutionCategory, evidence_type: 1..64, evidence_ref?: <=128, reason_code: 1..64 (default "human_review"), resolution_reason: 1..500, confirmed_not_applied: bool (default false), reschedule_reconcile_at?: datetime \| null }` | `ResolveUnknownActionResponse`: `{ action_request_id, category, action_status, verification_status, error_code, superseded_action_id }` |

**Note:** All four request models inherit `StrictRequestModel` (`extra="forbid"`, `str_strip_whitespace=True`). All four response models inherit `SafeResponseModel` (never leak undeclared internal fields).

---

## 2. Exact Role-Permission Matrix

Grounded in `ROLE_PERMISSIONS` (`backend/app/core/auth.py:62–83`). Unknown permissions are **default-denied** (`has_permission()` returns `False`).

| Capability | Permission | `OPERATOR` | `MANAGER` | `ADMIN` |
| --- | --- | :---: | :---: | :---: |
| View shipments / timeline | `view_shipments` | Yes | Yes | Yes |
| View conversations | `view_conversations` | Yes | Yes | Yes |
| View metrics | `view_metrics` | Yes | Yes | Yes |
| View suppressions | `view_suppressions` | No | Yes | Yes |
| Take over conversation | `takeover` | Yes | Yes | Yes |
| Send operator reply | `reply` | Yes | Yes | Yes |
| Release takeover to AI | `release_takeover` | **No** | Yes | Yes |
| Manually resolve `UNKNOWN` action | `resolve_unknown` | **No** | Yes | Yes |
| Manage operators | `manage_operators` | **No** | **No** | Yes |

Backend authorization (`require_permission(...)`) remains the sole security boundary. Frontend UI gates buttons with `useAuth().can(permission)` solely for UX clarity.

---

## 3. Conversation State & Owner Transition Analysis

```mermaid
stateDiagram-v2
    [*] --> AI_Owned: NDR ingested (owner=AI, v1)
    AI_Owned --> HUMAN_Owned: "POST /takeover (owner=HUMAN, state=HUMAN_HANDOFF, v+1)"
    HUMAN_Owned --> AI_Owned: "POST /release (owner=AI, state UNCHANGED, v+1)"
    AI_Owned --> OPTED_OUT: STOP suppression
    HUMAN_Owned --> OPTED_OUT: STOP suppression
    OPTED_OUT --> OPTED_OUT: "takeover/release/reply rejected (409)"
```

Key verified behaviors:
- **`takeover_conversation()` (`outbox/service.py:926–1095`):**
  - Blocks `OPTED_OUT` (`ValueError` → `409 takeover_not_allowed`).
  - Sets `owner = HUMAN`, increments `owner_version`, sets `state = HUMAN_HANDOFF`.
  - Creates a `HumanAssignment` row only if no active assignment (`released_at IS NULL`) already exists (safe if called again).
  - Cancels `PENDING` `BackgroundJob` rows in `CANCELLABLE_CONTACT_JOB_TYPES` (`last_error = "cancelled_by_takeover"`).
  - Cancels `DRAFT`, `READY_TO_DISPATCH`, and pre-start `CLAIMED` AI-owned messages (`NORMAL_RECOVERY`, `REMINDER`, `SYSTEM_NOTICE`) → `CANCELLED_BY_TAKEOVER`.
  - Counts `DISPATCH_STARTED` AI messages; sets `in_flight_ai_message_warning = (in_flight_count > 0)`.
- **`release_conversation()` (`outbox/service.py:1097–1189`):**
  - Blocks `OPTED_OUT` (`ValueError` → `409 release_not_allowed`).
  - Sets `owner = AI`, increments `owner_version`, sets `released_at = now` on any active `HumanAssignment`.
  - **Crucial:** Does **NOT** change `state` away from `HUMAN_HANDOFF`, does **NOT** revive cancelled jobs or messages, and does **NOT** enqueue any new AI job!
- **`send_operator_message()` (`conversations.py:274–337`):**
  - Blocks `OPTED_OUT` (`409 customer_opted_out`) and `owner != HUMAN` (`409 owner_not_human`).
  - Persists `Message` with `sender_type=HUMAN`, `message_purpose=HUMAN_REPLY`, `dispatch_status=READY_TO_DISPATCH`, `owner_version_at_claim=state.owner_version`.
  - Enqueues `JOB_DISPATCH_OUTBOX` **after** DB commit (`dedup_key = f"dispatch_outbox:{msg_id}"`).

---

## 4. Human Takeover Workflow & In-Flight Dispatch Warning

- **Eligibility:** Show `Take Over Conversation` button on `/conversations/[id]` when `can("takeover")`, `state !== "OPTED_OUT"`, and `owner === "AI"`. (If `owner === "HUMAN"`, hide takeover and show ownership status.)
- **Confirmation dialog:**
  - Displays current `state`, `owner`, and `owner_version`.
  - Optional `reason` textarea (`maxLength={500}`, character counter).
  - Explicitly states: *"Taking over cancels queued AI jobs and unsent messages, but cannot cancel an AI message already dispatched to the messaging provider."*
- **Pending & double-submit protection:** Disable submit and cancel buttons while request is in flight (`isSubmitting`).
- **After success:**
  - Show summary banner with `cancelled_job_count`, `cancelled_outbox_message_count`, and new `owner_version`.
  - **MANDATORY warning banner when `in_flight_ai_message_warning === true`:** *"Warning: An AI message was already in flight when you took over and may still be delivered to the customer."* (Never promise all AI activity has stopped.)
  - **Immediately re-fetch `GET /api/v1/conversations/{id}`** to display authoritative backend state.
- **Conflicts/errors:** On `409` (`takeover_not_allowed`), `404`, `403`, or network error, show safe message and refresh authoritative conversation state on `409`.

---

## 5. Operator Reply & Dispatch Lifecycle

### Backend Dispatch Pipeline (`handlers.py:470–515`, `outbox/service.py`)
1. `POST /api/v1/conversations/{id}/messages` → creates row as `READY_TO_DISPATCH` (accepted into queue — **not** sent to provider yet!).
2. Worker picks up `JOB_DISPATCH_OUTBOX`:
   - Runs `validate_outbound_safety()` with `allow_pii_echo=(purpose == HUMAN_REPLY)`. Banned refund/discount/delivery promises **cancel** the job (`mark_cancelled`) without sending!
   - Calls `claim_outbound_message()` (`READY_TO_DISPATCH → CLAIMED`).
   - Calls `dispatch_claimed_message()` atomic gate (`CLAIMED → DISPATCH_STARTED`, rechecking `OPTED_OUT`, suppression, `owner == HUMAN`, `owner_version`).
   - Calls external provider outside DB locks, then records:
     - `DISPATCHED` (**provider accepted request — NOT confirmed device delivery!**)
     - `DISPATCH_FAILED` (provider rejected)
     - `UNKNOWN_DISPATCH` (ambiguous timeout / crash after start — **never** auto-resent!)

### Safe Reply Composer Design (`/conversations/[id]`)
- **Visible/enabled only when:** `can("reply")`, `state !== "OPTED_OUT"`, and `owner === "HUMAN"`.
- **Disabled explanation:**
  - If `OPTED_OUT`: read-only STOP suppression notice.
  - If `owner === "AI"`: *"Take over this conversation before sending a reply."*
  - If lacking `reply`: hidden/disabled safely.
- **Validation:** Trim text; enforce `1..4000` characters matching `OperatorMessageRequest`. Show subtle live counter.
- **Anti-duplication & timeout safety:**
  - Disable Send while request is pending (single submission lock via `useRef` + state).
  - **NEVER auto-retry** `POST /messages` on timeout or network failure (endpoint lacks a client `Idempotency-Key` — gap **G-4.6-2**!).
  - On ambiguous timeout: keep draft cleared or show explicit warning *"Send status uncertain — refresh the transcript before re-sending to avoid duplicate customer messages."*
- **Honest status wording:** After `200`, show *"Reply queued for dispatch (`READY_TO_DISPATCH`). Delivery to the customer is not yet confirmed."* and re-fetch `GET /api/v1/conversations/{id}`. Never claim `"Delivered"`.

---

## 6. Release-to-AI Workflow

- **Eligibility:** Show `Release to AI` button only when `can("release_takeover")` (`MANAGER` / `ADMIN`), `owner === "HUMAN"`, and `state !== "OPTED_OUT"`.
- **Confirmation dialog:**
  - Shows current `owner`, `state`, and `owner_version`.
  - Optional `reason` input (`maxLength={500}`) *(see gap **G-4.6-1**: omit reason input in 4.6B until backend persists it, OR clearly label it non-persisted — **recommendation: omit reason input until backend persists it** so we never mislead operators!)*.
  - Explains honestly: *"Releasing returns ownership to AI and increments the version counter. It does not revive cancelled messages, change the conversation state automatically, or guarantee an immediate AI reply."*
- **After success:** Show confirmation noting `owner = AI` and `owner_version`, and re-fetch `GET /api/v1/conversations/{id}`.

---

## 7. `UNKNOWN` Action Resolution Workflow

Grounded strictly in `ActionReconciler.resolve_unknown_manually()` (`reconciler.py:580–762`) and `backend/app/api/v1/actions.py`.

### Eligibility
- User holds `resolve_unknown` (`MANAGER` / `ADMIN` only).
- Target action has **`status === "UNKNOWN"`** (only `UNKNOWN` actions are eligible; backend rejects any other status with `409`).
- **Never** provide a generic "Retry Action" button.

### Exact Resolution Categories (`ManualResolutionCategory`)

| Category | Required Fields | Resulting `action_status` | Resulting `verification_status` | Side Effects |
| --- | --- | --- | --- | --- |
| `VERIFIED_APPLIED` | `evidence_type`, non-blank **`evidence_ref`**, `resolution_reason` | `SUCCEEDED` | **`MANUALLY_VERIFIED`** *(never `RECONCILED_FROM_READ`)* | Clears `error_code`, lease, `next_reconcile_at`; increments `claim_token`; marks prior `SUCCEEDED` `supersedes_action_id` as `SUPERSEDED`. |
| `CONFIRMED_NOT_APPLIED` | `evidence_type`, non-blank **`evidence_ref`**, `resolution_reason`, **`confirmed_not_applied = true`** | `FAILED` | Unchanged (stays `UNVERIFIED` or prior value) | Sets `error_code = "manually_confirmed_not_applied"`; clears lease & `next_reconcile_at`; increments `claim_token`. |
| `STILL_INCONCLUSIVE` | `evidence_type`, `resolution_reason`, optional `reschedule_reconcile_at` (ISO-8601 UTC) | `UNKNOWN` | Unchanged | Sets `next_reconcile_at = reschedule_reconcile_at`; clears lease; increments `claim_token`. |

*(All 3 categories increment `claim_token` atomically under row lock so any in-flight reconciler `GET` returning later is fenced out as `STALE_WORKER_FENCED`.)*

### UI Safety Rules
1. Display a clear category explanation card **before** submission (explicitly warning that a missing or stale TMS read does **not** prove non-application!).
2. Keep **Execution Status** and **Verification Status** displayed separately before and after resolution (never imply physical doorstep delivery).
3. Require explicit unchecked checkbox attestation for `CONFIRMED_NOT_APPLIED` (`confirmed_not_applied = true`).
4. Disable submit while pending; refresh authoritative shipment/conversation detail after completion.
5. Available inside `ActionSummaryCard` (or sibling `ResolveUnknownPanel`) on both `/shipments/[awb]` and `/conversations/[id]` when `action.status === "UNKNOWN"` and `can("resolve_unknown")`.

---

## 8. Audit & Privacy Analysis

| Operation | `audit_logs` Written Today? | `shipment_timeline` Written Today? | `TIMELINE_ALLOWLIST` Mapped? |
| --- | --- | --- | --- |
| Takeover | Yes (`human_takeover`, `entity_type=conversation`) | Yes (`HUMAN_TAKEOVER`) | Yes |
| Release | Yes (`human_released`, `entity_type=conversation`) | Yes (`HUMAN_RELEASED`) | Yes |
| Operator Reply | **No** *(gap G-4.6-4)* | **No** *(gap G-4.6-4)* | N/A |
| Resolve `UNKNOWN` | Yes (`resolve_unknown_action`, `entity_type=action_request`) | Yes (`ACTION_MANUALLY_RESOLVED_SUCCEEDED`, `ACTION_MANUALLY_RESOLVED_FAILED`, `ACTION_HUMAN_REVIEW_STILL_UNKNOWN`) | **No** *(gap G-4.6-5 — maps to generic `"OTHER"`!)* |

**Privacy Rules:**
- Never put customer message text, `evidence_ref`, or `resolution_reason` into URLs, query parameters, logs, or error banners.
- Never display `payload_json`, `payload_hash`, `idempotency_key`, `claim_token`, or raw provider responses.
- Never perform duplicate frontend-side audit writes.
- Do **not** expose `body_raw` (`send_operator_message` currently stores `body_redacted = body.text`; operators must be cautioned not to paste sensitive credentials/OTPs into replies).

---

## 9. Frontend Component & API Design (Planned for 4.6B / 4.6C)

- **Types (`frontend/src/types/operations-mutations.ts`):** `HumanTakeoverRequest/Response`, `HumanReleaseRequest/Response`, `OperatorMessageRequest`, `ManualResolutionCategory`, `ResolveUnknownActionRequest/Response`.
- **API Client (`frontend/src/lib/api/operations-mutations.ts`):** `takeoverConversation`, `releaseConversation`, `sendOperatorReply`, `resolveUnknownAction` — all strictly reusing centralized `apiClient` (in-memory `X-CSRF-Token` auto-attached on `POST`, `credentials: "include"`, `cache: "no-store"`, global `401` handling).
- **Reusable UI Components (`frontend/src/components/operations/`):**
  - `confirm-dialog.tsx` — minimal accessible modal/inline confirmation dialog (zero new deps; keyboard `Escape` + focus management).
  - `conversation-controls.tsx` — permission-gated Takeover & Release buttons, confirmation dialogs, result/in-flight warning banners.
  - `reply-composer.tsx` — guarded `1..4000` char reply form with single-submit lock, no auto-retry, honest queued state.
  - `resolve-unknown-panel.tsx` — `MANAGER`/`ADMIN`-only manual resolution form with category selector, dynamic required fields, `confirmed_not_applied` attestation checkbox, optional UTC `reschedule_reconcile_at` input.
- **Integrations:**
  - `/conversations/[id]` (`conversation-detail.tsx`): mount `ConversationControls`, `ReplyComposer`, and `ResolveUnknownPanel` (when `latest_action.status === "UNKNOWN"`).
  - `/shipments/[awb]` (`shipment-detail.tsx`): mount `ResolveUnknownPanel` below `ActionSummaryCard` (when `latest_action.status === "UNKNOWN"`).
- **Zero new dependencies** required.

---

## 10. Error & Conflict Handling Matrix

| HTTP Status | Source | User-Safe UI Behavior |
| --- | --- | --- |
| `401` | Expired/invalid session | Existing global `ApiClient` → `AuthProvider` redirect to `/login`. |
| `403` | Missing RBAC permission or CSRF failure | Show safe `"Access denied or security token expired — refresh and try again."` Never echo internal codes/headers. |
| `404` | Missing or eval-only / cross-tenant resource | Show `"Resource not found in your tenant."` with back link. |
| `409` | `takeover_not_allowed`, `release_not_allowed`, `customer_opted_out`, `owner_not_human`, `action_not_unknown` | Show safe conflict banner explaining current state changed, and **re-fetch authoritative detail**. |
| `422` | Invalid length, missing `evidence_ref`, missing `confirmed_not_applied` attestation, malformed timestamp | Inline validation message (note gap **G-4.6-3**: `resolve-unknown` currently strips specific `exc.code`!). |
| Timeout / Network | Ambiguous response | **Do NOT auto-retry mutations.** Instruct operator to refresh authoritative record before retrying. |

---

## 11. Test Plan (Planned for 4.6B–4.6D)
- **Unit tests (`node:test`):**
  - Exact mutation API paths, HTTP `POST`, `X-CSRF-Token` attached, `credentials: "include"`, `cache: "no-store"`, zero client `tenant_id`.
  - Reply length validation (`0`, `1`, `4000`, `4001`), double-submit lock, no auto-retry on timeout.
  - UNKNOWN resolution client validation mirroring backend rules (`evidence_ref` required for terminal categories, `confirmed_not_applied` checkbox required for `CONFIRMED_NOT_APPLIED`).
  - RBAC gating (`OPERATOR` sees `takeover` & `reply` only; `MANAGER`/`ADMIN` also see `release_takeover` & `resolve_unknown`).
- **Backend PG18 regression tests (if G-4.6-* fixes are approved in 4.6B/4.6C):**
  - CSRF rejection, cross-tenant `404`, `OPTED_OUT` `409`, `in_flight_ai_message_warning` `true`/`false`, `claim_token` fencing after manual resolution.
- **Live browser verification (4.6D):** Desktop + mobile flows for takeover, in-flight warning, reply queued state, release, and all 3 `UNKNOWN` resolution categories.

---

## 12. Known Backend Gaps Discovered (Not Modified in 4.6A)

| Gap ID | Finding | Impact & Recommendation |
| --- | --- | --- |
| **G-4.6-1** | `release_conversation` accepts `HumanReleaseRequest.reason` but ignores it (`conversations.py:249`). | Either persist `reason` in `AuditLog.diff_summary` or omit the reason field in the 4.6B Release UI. |
| **G-4.6-2** | `POST /conversations/{id}/messages` has no client `Idempotency-Key`. | Duplicate reply risk on client timeout; UI must never auto-retry. Consider optional `client_message_id` in future hardening. |
| **G-4.6-3** | `resolve_unknown_action` (`actions.py:81`) wraps `ActionServiceError` in bare `HTTPException(status_code=...)`, discarding specific `exc.code`. | UI receives generic `http_422`/`http_409` instead of `missing_evidence_ref` / `missing_non_application_attestation` / `action_not_unknown`. Safe client-side pre-validation helps; optionally preserve safe `AppError` codes. |
| **G-4.6-4** | Operator reply (`send_operator_message`) does not write `AuditLog` or `ShipmentTimeline` rows, and sets `body_redacted = body.text` verbatim. | Document honestly; consider audit log entry + redaction warning if required. |
| **G-4.6-5** | `ACTION_MANUALLY_RESOLVED_SUCCEEDED`, `ACTION_MANUALLY_RESOLVED_FAILED`, `ACTION_HUMAN_REVIEW_STILL_UNKNOWN` are missing from `TIMELINE_ALLOWLIST`. | Hardened timeline API maps them to `"OTHER"` / `"Recorded shipment event."`. Adding static entries gives clearer timeline feedback. |
| **G-4.6-6** | `main.py` `no_store_prefixes` covers `/api/v1/shipments` and `/api/v1/conversations` but not `/api/v1/actions`. | Add `f"{resolved.api_prefix}/v1/actions"` in a small future backend hardening pass. |

---

## 13. Recommended Phase 4.6B–4.6D Decomposition

1. **Phase 4.6B — Takeover, Release & Reply Controls:** Add shared confirmation dialog, `operations-mutations` types/API client, `ConversationControls`, and `ReplyComposer` on `/conversations/[id]`. Safe first slice with lower risk because `OPERATOR`+ roles already exercise these endpoints end-to-end.
2. **Phase 4.6C — Manual `UNKNOWN` Resolution Panel:** Build `ResolveUnknownPanel` (`MANAGER`/`ADMIN` only) on `/shipments/[awb]` and `/conversations/[id]`, optionally pairing with tiny backend polish **G-4.6-3 / G-4.6-5 / G-4.6-6** if approved. Isolates highest-impact financial/action mutation review cleanly.
3. **Phase 4.6D — Integration, Security & Regression Verification:** Full frontend unit + build verification, backend PG18 security/CSRF/RBAC/fencing verification, and live browser smoke testing across desktop & mobile viewports.

---

## 14. Exact Source Files Inspected
- **Docs:** `PROJECT_STATUS.md`, `docs/PHASE_4_5A_COMPLETED.md`, `docs/PHASE_4_5B_COMPLETED.md`, `docs/PHASE_4_5C_COMPLETED.md`
- **Backend:**
  - `backend/app/api/v1/conversations.py`
  - `backend/app/api/v1/actions.py`
  - `backend/app/core/auth.py`
  - `backend/app/services/outbox/service.py`
  - `backend/app/services/actions/reconciler.py`
  - `backend/app/services/actions/exceptions.py`
  - `backend/app/workers/handlers.py`
  - `backend/app/schemas/conversation.py`
  - `backend/app/schemas/shipment.py`
  - `backend/app/models/{conversation,action,enums}.py`
  - `backend/app/main.py`
- **Frontend:**
  - `frontend/src/components/auth/auth-provider.tsx`
  - `frontend/src/lib/api/client.ts`
  - `frontend/src/components/operations/{conversation-detail,shipment-detail,action-summary-card}.tsx`
  - `frontend/src/app/{conversations/[id]/page,shipments/[awb]/page}.tsx`
  - `frontend/src/components/layout/{nav-config,sidebar}.tsx`
