# Phase 4.5A — Shipments & Conversations UI Discovery and Design

**Status:** **`COMPLETE, AWAITING INDEPENDENT APPROVAL`** *(design & discovery only; v3 G1 `latest_ndr_conversation_id` semantics & v2 timeline-privacy corrections applied; no frontend/backend production code changed)*  
**Target Scope for Phase 4.5B:** Read-only operational workspace for **NDR Shipments** (`/shipments`, `/shipments/[awb]`) and **Conversations** (`/conversations`, `/conversations/[id]`).  
**Explicitly Deferred to Phase 4.6:** Operator takeover, release, human reply, and manual `UNKNOWN` resolution mutation UIs.

---

## 1. Existing Frontend & Backend Architecture Findings

### Frontend Baseline (Actual Repository)
- **Framework:** Next.js `15.5.x` App Router, React `19`, TypeScript `5.7` (`strict: true`), Tailwind CSS `3.4`, semantic CSS tokens in `frontend/src/app/globals.css`, CVA primitives (`Badge`, `Button`, `Card`, `EmptyState`, `Input`, `Skeleton`), `lucide-react` icons.
- **Routes currently implemented:** `/` (Operations Dashboard, Phase 4.4), `/login` (Phase 4.2), `/_not-found`.
- **Sidebar (`frontend/src/components/layout/nav-config.ts`):**
  - `Overview` (`/`) — `status: "ready"`, `requiredPermission: "view_metrics"`.
  - `NDR Shipments` (`/shipments`) — `status: "planned"`, `requiredPermission: "view_shipments"`.
  - `Conversations` (`/conversations`) — `status: "planned"`, `requiredPermission: "view_conversations"`.
  - `Recovery Actions` (`/actions`) — `status: "planned"`, `requiredPermission: "resolve_unknown"` (Phase 4.6+).
  - `Analytics` (`/analytics`) — `status: "planned"`, `requiredPermission: "view_metrics"`.
  - `Settings` (`/settings`) — `status: "planned"`, `requiredPermission: "manage_operators"`.
- **Active nav highlight nuance (`sidebar.tsx:125`):** Currently uses exact match `pathname === item.href`. For nested detail routes (`/shipments/[awb]`, `/conversations/[id]`), Phase 4.5B should match `pathname === item.href || (item.href !== "/" && pathname.startsWith(item.href + "/"))`.
- **Auth & API client:** Centralized `ApiClient` (`frontend/src/lib/api/client.ts`) sends `credentials: "include"`, `cache: "no-store"`, keeps CSRF token strictly in memory (never `localStorage`/`sessionStorage`), handles `AbortSignal` cancellation + timeouts, normalizes errors into `ApiError`, and triggers global `401` redirect to `/login` via `AuthProvider`.

### Backend Baseline (Actual Source Code)
- **Router (`backend/app/api/router.py`):** Mounts `shipments.router` (`/api/v1/shipments`), `conversations.router` (`/api/v1/conversations`), and `actions.router` (`/api/v1/actions`, `/api/v1/suppressions`).
- **RBAC (`backend/app/core/auth.py`):**
  - `ADMIN`, `MANAGER`, and `OPERATOR` all hold `VIEW_SHIPMENTS`, `VIEW_CONVERSATIONS`, `VIEW_METRICS`, `TAKEOVER`, and `REPLY`.
  - `MANAGER` and `ADMIN` additionally hold `VIEW_SUPPRESSIONS`, `RELEASE_TAKEOVER`, and `RESOLVE_UNKNOWN`.
  - `ADMIN` alone holds `MANAGE_OPERATORS`.
- **Response Cache Headers:** Unlike `backend/app/api/v1/metrics.py` (`Cache-Control: private, no-store`), `shipments.py` and `conversations.py` do **not** currently set `Cache-Control: private, no-store`.

---

## 2. Actual Shipment, Conversation & Action API Inventory

| Method & Path | Permission | Query / Path Params | Response Model | Status |
| --- | --- | --- | --- | --- |
| `GET /api/v1/shipments` | `VIEW_SHIPMENTS` | `page` (default `1`, `>=1`), `per_page` (`20`, `1..100`), `search` (`<=64`, AWB `ilike`), `reason_code` (`<=64`, exact), `payment_mode` (`<=32`, case-insensitive exact) | `ShipmentListResponse` | **Exists** |
| `GET /api/v1/shipments/{awb}` | `VIEW_SHIPMENTS` | `awb` (path, trimmed exact) | `ShipmentDetailResponse` | **Exists** |
| `GET /api/v1/shipments/{awb}/timeline` | `VIEW_SHIPMENTS` | `awb` (path, trimmed exact) | `list[ShipmentTimelineItem]` | **Exists** |
| `GET /api/v1/conversations` | `VIEW_CONVERSATIONS` | `page` (default `1`, `>=1`), `per_page` (`20`, `1..100`), `state` (`ConversationStateCode`), `owner` (`ConversationOwner`) | `ConversationListResponse` | **Exists** |
| `GET /api/v1/conversations/{conversation_id}` | `VIEW_CONVERSATIONS` | `conversation_id` (`UUID`) | `ConversationDetailResponse` | **Exists** |
| `POST /api/v1/conversations/{conversation_id}/takeover` | `TAKEOVER` | `HumanTakeoverRequest` (`reason?`) | `HumanTakeoverResponse` | Exists *(Phase 4.6)* |
| `POST /api/v1/conversations/{conversation_id}/release` | `RELEASE_TAKEOVER` | `HumanReleaseRequest` (`reason?`) | `HumanReleaseResponse` | Exists *(Phase 4.6)* |
| `POST /api/v1/conversations/{conversation_id}/messages` | `REPLY` | `OperatorMessageRequest` (`text` `1..4000`) | `ConversationMessageResponse` | Exists *(Phase 4.6)* |
| `POST /api/v1/actions/{action_request_id}/resolve-unknown` | `RESOLVE_UNKNOWN` | `ResolveUnknownActionRequest` | `ResolveUnknownActionResponse` | Exists *(Phase 4.6)* |
| `GET /api/v1/suppressions` | `VIEW_SUPPRESSIONS` | None (hard `limit(200)`) | `list[SuppressionItemResponse]` | Exists *(Phase 4.6+)* |

> **Important:** There are **no** list endpoints for `/api/v1/actions` or `/api/v1/shipments/{awb}/ndrs`, and **no** `GET` endpoint returning all action revisions for a shipment or conversation.

---

## 3. Exact Response Field Mapping

Verified directly against `backend/app/schemas/shipment.py` and `backend/app/schemas/conversation.py`:

### `ShipmentListResponse` (`GET /api/v1/shipments`)
- `items[]`: `ShipmentSummary`
  - `id: UUID`, `awb: str`, `brand_name: str`, `payment_mode: str`, `cod_amount_inr: int`
  - `city: str | None`, `pincode_masked: str | None` (`"****XX"` or `None`), `preferred_language: str | None`
  - `latest_ndr: NdrEventSummary | None` (`id`, `ndr_id`, `reason_code`, `courier_remark | None`, `attempt_no`, `attempted_at`, `source`)
- `pagination: PaginationMeta` (`page`, `per_page`, `total`, `has_next`)

### `ShipmentDetailResponse` (`GET /api/v1/shipments/{awb}`)
- All `ShipmentSummary` fields **plus**:
  - `customer_phone_masked: str | None` (literally `"******"` if `customer_phone_enc` is non-null, else `None`)
  - `latest_action: ActionRequestSummary | None` (`id`, `action_type`, `revision_no`, `is_current`, `status`, `tms_ref | None`, `updated_at`)
  - `updated_at: datetime`
- **Omitted (safe):** `customer_name`, `customer_phone_hash`, `customer_phone_enc`, `address_line1_enc`, `pincode` (raw), `items_json`, `payload_json`, `payload_hash`, `idempotency_key`, `claim_token`.

### `list[ShipmentTimelineItem]` (`GET /api/v1/shipments/{awb}/timeline`)
- `id: UUID`, `event_type: str`, `actor: TimelineActor` (`system|ai|human|tms|customer`), `summary: str`, `metadata_json: dict | None`, `created_at: datetime`
- **Privacy caveat:** Returns raw `summary` and raw `metadata_json` directly (unlike `GET /api/v1/metrics/activity` which enforces static templates and omits metadata).

### `ConversationListResponse` (`GET /api/v1/conversations`)
- `items[]`: `ConversationSummary`
  - `id: UUID`, `awb: str`, `brand_name: str`, `reason_code: str`, `detected_language: str | None`, `state: ConversationStateCode`, `owner: ConversationOwner` (`AI|HUMAN`), `owner_version: int`, `started_at: datetime`, `resolved_at: datetime | None`
- `pagination: PaginationMeta`

### `ConversationDetailResponse` (`GET /api/v1/conversations/{conversation_id}`)
- `id: UUID`, `awb: str`, `ndr_id: str`, `brand_name: str`, `reason_code: str`, `detected_language: str | None`
- `state_snapshot: ConversationStateSnapshot` (`state`, `owner`, `owner_version`, `reminder_count`, `opt_out_confirmation_status`, `updated_at`)
- `messages[]`: `ConversationMessageResponse` (`id`, `sender_type`, `message_purpose`, `text: str | None` *(from `body_redacted`)*, `language | None`, `dispatch_status | None`, `token_cost_inr: Decimal | None`, `created_at`)
- `latest_action: ActionRequestSummary | None`
- `started_at: datetime`, `resolved_at: datetime | None`
- **Omitted (safe):** `messages.body_raw`, `messages.ai_meta_json`, `messages.suppression_id`, `conversations.eval_tms_key_enc`, `conversation_state.collected_data`, `conversation_state.low_conf_count`.

---

## 4. Database Relationship Findings (Grounded in SQLAlchemy Models)

From `backend/app/models/{shipment,conversation,action}.py`:

```mermaid
erDiagram
    TENANT ||--o{ SHIPMENT : owns
    SHIPMENT ||--o{ NDR_EVENT : "1:N (multiple attempts/NDRs)"
    SHIPMENT ||--o{ SHIPMENT_TIMELINE : "1:N (append-only)"
    NDR_EVENT ||--o| CONVERSATION : "1:1 (uq_conversations_ndr_event_id)"
    NDR_EVENT ||--o{ SHIPMENT_TIMELINE : "optional link (nullable ndr_event_id)"
    CONVERSATION ||--|| CONVERSATION_STATE : "1:1"
    CONVERSATION ||--o{ MESSAGE : "1:N (transcript + outbox)"
    CONVERSATION ||--o{ HUMAN_ASSIGNMENT : "1:N (<=1 active)"
    NDR_EVENT ||--o{ ACTION_REQUEST : "1:N (<=1 active/current per type)"
    CONVERSATION ||--o{ ACTION_REQUEST : "linked via composite FK"
    ACTION_REQUEST ||--o{ ACTION_ATTEMPT : "1:N"
```

### Cardinality Answers
1. **Can a `Shipment` have multiple `NdrEvent` rows?** **YES** — `ndr_events` has no uniqueness constraint on `shipment_id` (only `UNIQUE(tenant_id, ndr_id)`).
2. **Can a `Shipment` have multiple `Conversation` rows?** **YES** — because each `NdrEvent` spawns at most one `Conversation` (`uq_conversations_ndr_event_id`), a shipment with 2+ NDR events can have 2+ conversations.
3. **Latest NDR conversation selection (G1):** The existing `latest_ndr` query in `backend/app/api/v1/shipments.py` selects `ORDER BY ndr_events.attempted_at DESC LIMIT 1` (both `list_shipments` and `get_shipment_detail`). **G1** defines the field explicitly as **`latest_ndr_conversation_id: UUID | None`**, NOT a generic `conversation_id`:
   - Select the **exact same** `NdrEvent` chosen by `latest_ndr`.
   - Resolve the `Conversation` belonging to that exact `ndr_event_id` (unique via `uq_conversations_ndr_event_id`).
   - Return its `id` if it exists, or `null` if no conversation exists for that NDR event.
   - **Never** pick an arbitrary conversation belonging to another historical NDR event on the same shipment.
   - **Tie-breaker limitation:** Existing `ORDER BY NdrEvent.attempted_at DESC LIMIT 1` has **no deterministic secondary tie-breaker** (e.g., `attempt_no DESC`, `created_at DESC`, or `id DESC`). If two NDR events share the exact same `attempted_at`, selection is non-deterministic unless a deterministic tie-breaker is added alongside **G1**.
   - **Historical conversations:** Other conversations belonging to earlier NDR events of the same shipment are **not** returned by `latest_ndr_conversation_id`; viewing all conversations for a shipment requires a separate capability (deferred under **G5**/future design).
4. **Missing relationships in UI:** If a shipment has an `NdrEvent` with no ingested `Conversation` yet (e.g., pending/suppressed), the UI must display *"No conversation started"* rather than an error. If a shipment has `latest_ndr === null` or `latest_action === null`, display explicit muted empty states.
5. **Action revision multiplicity:** One `NdrEvent` can hold multiple `ActionRequest` rows (e.g., `reattempt` AND `address_update`), with at most one `is_current = true` per `(ndr_event_id, action_type)`. Current `get_shipment_detail` and `get_conversation_detail` return only **1** `latest_action` ordered by `updated_at DESC`.

---

## 5. Proposed Shipments List Design (`/shipments`)

- **Header:** Title `NDR Shipments`, subtitle noting tenant-scoped records (add *"live traffic only"* badge once backend filters `is_eval = false`).
- **Search & Filters (strictly API-backed):**
  - AWB search input (`search`, debounced ~300ms, resets `page = 1`).
  - Reason code filter (`reason_code` select/text matching backend exact match).
  - Payment mode filter (`payment_mode`: `All` / `COD` / `Prepaid`).
  - *(Deferred until backend supports them — do **not** fake client-side!)*: NDR status, conversation state, action/verification status, language, date range, human intervention flag, and column sorting.
- **Table Columns (Desktop):**
  1. **AWB** (monospace link to `/shipments/[awb]`) + Brand subtitle
  2. **Payment / COD** (`payment_mode` + formatted `₹` COD amount)
  3. **Location** (`city` + `pincode_masked`)
  4. **Language** (`preferred_language` or `Unknown`)
  5. **Latest NDR** (`reason_code` humanized, `Attempt #N`, `attempted_at` UTC, `source` badge)
  6. **Attention / Action** — *(requires backend gap fix: `latest_action_status` + `verification_status` + `conversation_state`; until added, show `"Open detail to view action"` or omit column rather than fabricating status!)*
- **Sorting:** Fixed backend default `Shipment.updated_at DESC` (clearly disclosed; no fake client-side sort on paginated rows).
- **Pagination:** Server-side `Previous` / `Page X of Y` / `Next` (`per_page = 20`).
- **Row click / Keyboard navigation:** Entire row or AWB link navigates to `/shipments/[encodeURIComponent(awb)]`.
- **Mobile layout (`< md`):** Stacked cards showing AWB + Brand, Payment/COD, Latest NDR reason + attempt, Location, and UTC attempt time (zero horizontal viewport overflow).
- **No fabricated status:** Never display physical delivery confirmation or invent a `"Delivered"` badge.

---

## 6. Proposed Shipment Detail Design (`/shipments/[awb]`)

- **Breadcrumb / Header:** `NDR Shipments / <AWB>` + Brand badge + `Back to Shipments` link + `"Open Latest NDR Conversation"` link *(enabled once **G1** adds `latest_ndr_conversation_id: UUID | None`! Explicitly labeled as the **latest NDR's** conversation, not all conversations on the shipment; disabled/hidden with `"No conversation for latest NDR"` when `null`)* + `Refresh` button.
- **Section A — Shipment Identity & Privacy-Safe Summary:**
  - `awb`, `brand_name`, `payment_mode`, `cod_amount_inr`, `city`, `pincode_masked` (`****XX`), `preferred_language`, `customer_phone_masked` (`******` or *"Not stored"*), `updated_at` (UTC).
  - Never shows raw phone, phone hash, customer name, or street address.
- **Section B — Latest NDR Details:**
  - `ndr_id`, `reason_code`, `courier_remark` (if present), `attempt_no`, `attempted_at` (UTC), `source` (`webhook|poll|sandbox|eval`).
  - Explicit note when multiple historical NDRs exist *(full NDR list requires backend gap fix)*.
- **Section C — Current Recovery Action Card:**
  - `action_type`, `revision_no`, `status` badge (`PENDING`, `IN_PROGRESS`, `SUCCEEDED`, `FAILED`, `UNKNOWN`, `SUPERSEDED`), `tms_ref` (if present), `updated_at` (UTC).
  - **CRITICAL semantic rule:** Distinct visual labels for:
    - *Requested / Pending* (`PENDING`)
    - *In Progress* (`IN_PROGRESS`)
    - *TMS Reported Success — Verification Pending / Unverified* (`SUCCEEDED` + `UNVERIFIED`) *(requires `verification_status` field from backend!)*
    - *Verified TMS Instruction (not doorstep delivery)* (`SUCCEEDED` + `VERIFIED` / `RECONCILED_FROM_READ` / `MANUALLY_VERIFIED`)
    - *Verification Mismatch* (`MISMATCH`)
    - *Outcome UNKNOWN — Pending Reconciliation* (`UNKNOWN` amber warning badge)
    - *Failed* (`FAILED` destructive badge)
  - Never imply physical doorstep delivery.
  - Read-only in Phase 4.5B (`Resolve UNKNOWN` action deferred to Phase 4.6).
- **Section D — Shipment Timeline (`/api/v1/shipments/{awb}/timeline`):**
  - Chronological vertical timeline (`created_at` asc — or optional client-side reverse display toggle *of the already-complete single-shipment list*).
  - **Fields displayed:** Timestamp (UTC), `actor` badge (`System|AI|Human|TMS|Customer`), `event_type` badge, and a **safe static event description**.
  - **Strict privacy rule (aligned with G6):**
    - Do **NOT** display raw `summary`.
    - Do **NOT** display raw `metadata_json`.
    - Require **backend-generated allowlisted static event descriptions** (mirroring `GET /api/v1/metrics/activity`'s `TIMELINE_ALLOWLIST`) before exposing descriptions over the wire.
    - If no safe allowlisted description is available (unknown event type or before **G6** ships), display a generic safe event label (e.g., *"Recorded shipment event"*) — never fall back to raw `summary`.
    - **Security boundary:** Frontend omission/sanitization alone is **not** the security boundary, because raw `summary` and `metadata_json` would still be returned in the HTTP response payload and visible in network inspectors/logs. Backend hardening (**G6**) is required.
- **Explicit Missing-Data States:** Empty states when `latest_ndr === null`, `latest_action === null`, or timeline is empty; `404` renders clean *"Shipment not found in your tenant"* `EmptyState`.

---

## 7. Proposed Conversations List Design (`/conversations`)

- **Header:** Title `Conversations`, subtitle *"Live customer recovery threads (`is_eval = false`)"*.
- **Filters (strictly API-backed):**
  - State filter (`state`: `All` + all 13 `ConversationStateCode` enum values).
  - Owner filter (`owner`: `All` / `AI` / `HUMAN`).
  - *(Deferred until backend supports them)*: AWB search, language filter, date range, sorting toggle.
- **Table Columns (Desktop):**
  1. **Conversation / AWB** — short UUID (`id.slice(0, 8)`) + `awb` (link to `/conversations/[id]`) + `brand_name`
  2. **Reason** — `reason_code` humanized
  3. **Language** — `detected_language` (`Unknown` if null)
  4. **State** — semantic `Badge` (`HUMAN_HANDOFF` highlighted warning, `OPTED_OUT` error, `RESOLVED` success, `RTO_CONFIRMED` secondary/destructive)
  5. **Owner** — `AI` vs `HUMAN` badge (`owner_version` shown subtly in detail)
  6. **Started / Resolved** — `started_at` (UTC) + `resolved_at` (UTC or `"Open"`)
- **Pagination:** Server-side `Previous` / `Page X of Y` / `Next` (`per_page = 20`).
- **Sorting:** Fixed backend default `Conversation.started_at DESC`.
- **Mobile layout (`< md`):** Stacked cards showing AWB + short ID, State + Owner badges, Reason + Language, and UTC Started timestamp.

---

## 8. Proposed Conversation Detail Design (`/conversations/[id]`)

- **Header:** Breadcrumb `Conversations / <short-id>`, link to `/shipments/[encodeURIComponent(awb)]` *(works **today** because `awb` IS returned!)*, `ndr_id`, `brand_name`, `reason_code`, `detected_language`, and `Refresh` button.
- **Side / Top Metadata Panel (`state_snapshot` + `latest_action`):**
  - `state` badge, `owner` (`AI`/`HUMAN`) + `owner_version`, `reminder_count` (`0/1` or `1/1`), `opt_out_confirmation_status`, `started_at`, `resolved_at`, `state_snapshot.updated_at`.
  - Intervention banner when `state === "HUMAN_HANDOFF"` or `owner === "HUMAN"`.
  - Read-only notice when `state === "OPTED_OUT"`: *"Customer opted out (STOP suppression active). No automated recovery outreach allowed."*
  - `latest_action` card (same semantic status/verification rules as Shipment Detail).
  - Read-only placeholder note for Phase 4.6: takeover/release/reply controls are intentionally **not** rendered in Phase 4.5B.
- **Chronological Message Transcript (`messages[]`):**
  - Clear visual alignment/badges by `sender_type`:
    - `customer` (left-aligned, neutral surface)
    - `ai` (right-aligned, subtle primary tint)
    - `human` (right-aligned, subtle success/secondary tint)
    - `system` (centered muted pill)
  - Shows: `message_purpose` badge (`INBOUND`, `NORMAL_RECOVERY`, `REMINDER`, `HUMAN_REPLY`, `OPT_OUT_CONFIRMATION`, `SYSTEM_NOTICE`), `text` (from `body_redacted`), `language`, `dispatch_status` badge (outbound only, e.g., `DISPATCHED`, `CANCELLED_BY_TAKEOVER`, `CANCELLED_BY_OPT_OUT`, `UNKNOWN_DISPATCH`), `created_at` (UTC), and optional `token_cost_inr` (`₹` formatted or hidden when null — never `₹0`!).
  - **When `text === null`:** render explicit muted label *"Message text unavailable or redacted for PII protection"* (never render empty bubble!).
  - **Strictly never displayed:** `body_raw`, `ai_meta_json`, internal prompts, reasoning, `suppression_id`, credentials, or arbitrary metadata.

---

## 9. Navigation & User Workflow

```mermaid
flowchart LR
    A["Overview (/)"] --> B["NDR Shipments (/shipments)"]
    A --> C["Conversations (/conversations)"]
    B -->|"Select row"| D["Shipment Detail (/shipments/[awb])"]
    D -->|"Open latest NDR conversation (needs G1: latest_ndr_conversation_id)"| E["Conversation Detail (/conversations/[id])"]
    C -->|"Select row"| E
    E -->|"View shipment (works today via awb)"| D
    D --> F["Timeline & Latest Action"]
    E --> G["Redacted Transcript & State Snapshot"]
```

- Existing `NAV_ITEMS` updates planned for Phase 4.5B: mark `NDR Shipments` (`/shipments`) and `Conversations` (`/conversations`) as `status: "ready"`, and update `sidebar.tsx` active check to highlight parent nav items on nested detail routes.

---

## 10. API-to-UI Mapping Table

| UI Screen / Component | Existing Endpoint | Required Fields (Exact Names) | Permission | Filter / Capability Status |
| --- | --- | --- | --- | --- |
| Shipments List (`/shipments`) | `GET /api/v1/shipments` | `items[].{id, awb, brand_name, payment_mode, cod_amount_inr, city, pincode_masked, preferred_language, latest_ndr.{id, ndr_id, reason_code, attempt_no, attempted_at, source}}`, `pagination.{page, per_page, total, has_next}` | `view_shipments` | `search` (AWB), `reason_code`, `payment_mode`, `page`, `per_page`: **Supported**. `state`, `action_status`, `language`, date range, sort, `is_eval=false`: **Missing** (G2, G3). |
| Shipment Detail (`/shipments/[awb]`) | `GET /api/v1/shipments/{awb}` | All above + `customer_phone_masked`, `latest_ndr.courier_remark`, `latest_action.{id, action_type, revision_no, is_current, status, tms_ref, updated_at}`, `updated_at` | `view_shipments` | `latest_ndr_conversation_id` (latest NDR only — not historical conversations): **Missing (G1)**. `verification_status` / `error_code` / `reconciliation_attempts`: **Missing (G4)**. Full NDR, historical conversation & action revision lists: **Missing (G5)**. |
| Shipment Timeline Panel | `GET /api/v1/shipments/{awb}/timeline` | `id`, `event_type`, `actor`, `created_at` + **safe static description** *(do NOT display raw `summary` or raw `metadata_json`)* | `view_shipments` | Returns full list asc *(existing)*. **Required backend hardening (G6):** replace raw `summary` & omit raw `metadata_json` with backend-generated allowlisted static descriptions (fallback: generic event label). |
| Conversations List (`/conversations`) | `GET /api/v1/conversations` | `items[].{id, awb, brand_name, reason_code, detected_language, state, owner, owner_version, started_at, resolved_at}`, `pagination` | `view_conversations` | `state`, `owner`, `page`, `per_page`: **Supported**. `awb` search, `language`, date range, `last_activity_at`, `message_count`: **Missing (G7)**. |
| Conversation Detail (`/conversations/[id]`) | `GET /api/v1/conversations/{conversation_id}` | `id`, `awb`, `ndr_id`, `brand_name`, `reason_code`, `detected_language`, `state_snapshot.{state, owner, owner_version, reminder_count, opt_out_confirmation_status, updated_at}`, `messages[].{id, sender_type, message_purpose, text, language, dispatch_status, token_cost_inr, created_at}`, `latest_action`, `started_at`, `resolved_at` | `view_conversations` | `latest_action.verification_status`: **Missing (G4)**. Multi-action history: **Missing (G5)**. Redacted text only; `body_raw` omitted. |
| Takeover / Release / Reply / Resolve UNKNOWN | `POST` endpoints already exist | — | `takeover`, `release_takeover`, `reply`, `resolve_unknown` | **Out of scope for Phase 4.5B** (Phase 4.6). |

---

## 11. Permission & Privacy Requirements
- Wrap `/shipments` and `/shipments/[awb]` in `<ProtectedRoute requiredPermission="view_shipments">`.
- Wrap `/conversations` and `/conversations/[id]` in `<ProtectedRoute requiredPermission="view_conversations">`.
- Never trust browser-supplied `tenant_id`; always rely on HttpOnly opaque session cookie + server-side `principal.tenant_id`.
- Never store tokens in `localStorage`/`sessionStorage`; keep CSRF strictly in memory for future Phase 4.6 mutations.
- Never display `body_raw`, `ai_meta_json`, `collected_data`, `eval_tms_key_enc`, `payload_json`, `idempotency_key`, raw phone/hash, customer name, or street address.
- Never display raw timeline `summary` or arbitrary `metadata_json` from `shipment_timeline`; require backend-generated allowlisted static descriptions (fallback: generic safe event label if unavailable). Frontend filtering/omission alone is **not** the security boundary.
- Use safe static error messages on `401`/`403`/`404`/`500` (zero stack traces or raw bodies).

---

## 12. Loading, Empty & Error States
- **Loading:** Section-level `Skeleton` rows/cards matching table and transcript footprints (no full-page flash).
- **Empty:** Contextual `EmptyState` (*"No shipments match your filters"*, *"No conversations found"*, *"No messages recorded yet"*, *"No timeline events yet"*). Zero fabricated rows.
- **Error:** Inline `SectionError` with **Retry** button on list/detail/timeline failures; `404` displays clean *"Not found in your tenant"* state with back link; `401` delegates to global `AuthProvider` redirect to `/login`; `403` renders existing `ProtectedRoute` `Access denied` state.
- **Stale-response guard:** `AbortController` + monotonic request IDs on every search/filter/pagination fetch (reuse `isLatestRequest()` from Phase 4.4).

---

## 13. Pagination, Sorting & Filter Design
- Server-side pagination strictly (`per_page = 20`, never load all rows into browser memory).
- Changing any filter or search resets `page = 1`.
- Sync URL query params (`?page=&search=&reason_code=&payment_mode=` on `/shipments`; `?page=&state=&owner=` on `/conversations`) so operators can bookmark/share filtered queues and use browser Back cleanly.
- No fake client-side sorting on paginated tables.

---

## 14. Backend API Gaps (Smallest Recommended Changes Before / With Phase 4.5B)

*Do **not** implement in Phase 4.5A — proposed strictly for review:*

| Gap ID | Smallest Backend Change | Impact | Priority |
| --- | --- | --- | --- |
| **G4** | Add `verification_status: ActionVerificationStatus` (and optionally `error_code: str \| None`, `reconciliation_attempts: int`) to `ActionRequestSummary`. | **Critical:** Lets UI distinguish `SUCCEEDED + VERIFIED` from `SUCCEEDED + UNVERIFIED` / `MISMATCH` / `UNKNOWN` honestly. | **High (Strongly Recommended)** |
| **G1** | Add **`latest_ndr_conversation_id: UUID \| None`** to `ShipmentDetailResponse` (and optionally `ShipmentSummary`). Must resolve the conversation linked strictly to the **exact same `NdrEvent` selected by `latest_ndr`** (return `null` if none exists; never select another NDR's conversation). Add a deterministic secondary tie-breaker to `latest_ndr` ordering (`attempted_at DESC` currently has none!). Does **not** return other historical conversations on the same shipment. | **High:** Enables unambiguous 1-click navigation `/shipments/[awb]` → `/conversations/[id]` for the latest NDR without loading all conversations. | **High (Strongly Recommended)** |
| **G2** | Exclude `is_eval = true` NDR/conversation shipments (or ensure eval tenants never mix) in `shipments.py` + add `Cache-Control: private, no-store` header on `shipments.py` & `conversations.py`. | **High:** Security/consistency parity with `analytics/` and `conversations.py`. | **High (Security/Consistency)** |
| **G6** | Stop returning raw `summary` and raw `metadata_json` in `GET /api/v1/shipments/{awb}/timeline`; emit **backend-generated allowlisted static event descriptions** (generic safe event label when no allowlisted description exists). Frontend sanitization alone is not the security boundary. | **High (Privacy):** Prevents potential PII/internal-field exposure over HTTP responses and network inspectors. | **High (Required Backend Hardening)** |
| **G3** | Fix N+1 `SELECT ndr_events` loop inside `list_shipments` (replace with window function / subquery join) and add optional `state`, `action_status`, `language` filters. | **Medium:** Performance & queue triage efficiency. | **Medium** |
| **G7** | Add optional `search` (AWB `ilike`) and `last_activity_at` to `GET /api/v1/conversations` (plus explicit `tenant_id` in join `ON` clauses for belt-and-suspenders parity). | **Medium:** Supports jumping/searching conversations by AWB. | **Medium** |
| **G5** | Optional `ndrs[]` / `actions[]` arrays on detail endpoints so operators see all attempts & action revisions (not only `latest_ndr` / `latest_action`). | **Low-Medium:** Multi-attempt & multi-action visibility. | **Low-Medium** |

---

## 15. Recommended Implementation Order for Phase 4.5B
1. **Optional tiny backend prep (only if approved):** Apply **G4** (`verification_status` on `ActionRequestSummary`), **G1** (`latest_ndr_conversation_id: UUID | None` on `ShipmentDetailResponse` with deterministic `latest_ndr` tie-breaker), **G2** (`Cache-Control: private, no-store` + eval guard), and **G6** (backend-generated allowlisted static timeline descriptions, omitting raw `summary` & `metadata_json`). *(Keep separate from UI PR if preferred.)*
2. **Frontend API & Types:** Add `frontend/src/types/{shipments,conversations}.ts`, `frontend/src/lib/api/{shipments,conversations}.ts`, and pure display helpers (reusing `ApiClient` + `format.ts` helpers).
3. **Navigation:** Enable `/shipments` and `/conversations` in `nav-config.ts` and update prefix active highlighting in `sidebar.tsx`.
4. **Shipments List (`/shipments`) & Detail (`/shipments/[awb]`)** with loading/empty/error/mobile states.
5. **Conversations List (`/conversations`) & Detail (`/conversations/[id]`)** with redacted transcript & state snapshot.
6. **Tests & Verification:** Node unit tests for types/API/formatters/sanitizers + `typecheck` / `lint` / `build` + live browser check at desktop and mobile widths.

---

## 16. Risks, Unresolved Questions & Trade-offs
- **Risk — Unverified `SUCCEEDED` misleading operators:** Without **G4**, showing green `"Succeeded"` on an `UNVERIFIED` action violates the project's core semantic verification invariant. *Mitigation:* Display `"TMS succeeded (verification pending/unknown)"` neutrally until **G4** ships.
- **Risk — Timeline raw `summary` & `metadata_json` PII leakage:** Until **G6** ships, the backend endpoint still returns raw `summary` and raw `metadata_json` in its HTTP payload. Frontend omission alone is **not** a security boundary (raw fields still cross the network). *Mitigation:* Phase 4.5B UI must never render raw `summary` or `metadata_json` (show only allowlisted static description or generic event label), and **G6** backend hardening must replace/omit both fields at the API boundary.
- **Risk — Multi-NDR shipments showing only latest attempt/action/conversation:** Clearly label cards `"Latest NDR"`, `"Latest action"`, and `"Latest NDR conversation"` (`latest_ndr_conversation_id`). Other historical conversations/NDRs/action revisions on the same shipment are **not** returned until a separate history/list capability is designed (**G5**, deferred).
- **Risk — Non-deterministic `latest_ndr` tie-breaking:** Both `list_shipments` and `get_shipment_detail` order by `NdrEvent.attempted_at DESC LIMIT 1` with no secondary tie-breaker; identical timestamps yield arbitrary selection until a deterministic tie-breaker (e.g., `attempt_no DESC, id DESC`) is added alongside **G1**.
- **Risk — Empty local `dellivery-pilot` tenant:** Just like Phase 4.4, lists will legitimately show empty states until live or synthetic NDRs exist.
- **Unresolved question for Deepak:** Should Phase 4.5B include the small read-only backend additions **G1 + G2 + G4 + G6** first, or stay strictly frontend-only on the existing unmodified Phase 3.5 endpoints?
- **Trade-off — Fixed URL-synced filters vs client-side filtering:** We deliberately reject loading all rows client-side to simulate unsupported filters, preserving tenant-safe pagination and bounded memory.
