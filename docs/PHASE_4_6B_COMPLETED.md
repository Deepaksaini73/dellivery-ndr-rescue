# Phase 4.6B — Human Takeover, Release & Operator Reply Controls (Completed)

**Status:** **`COMPLETE (R1 APPLIED), READY FOR INDEPENDENT REVIEW`** *(not yet approved; Phase 4.6C & Phase 4.6D `NOT STARTED`)*  
**Backend / Database / Migration / TMS / Dependency Changes:** **None** *(strictly frontend-only; consumes existing Phase 3.5 conversation mutation endpoints unchanged)*

---

## 1. Implementation Scope
Implemented strictly the three conversation operational controls designed in Phase 4.6A on `/conversations/[id]`:
1. **Human Takeover** (`POST /api/v1/conversations/{conversation_id}/takeover`)
2. **Release to AI** (`POST /api/v1/conversations/{conversation_id}/release`)
3. **Operator Reply Composer** (`POST /api/v1/conversations/{conversation_id}/messages`)

Manual `UNKNOWN` action resolution (`POST /api/v1/actions/{id}/resolve-unknown`) is **not** implemented (deferred to Phase 4.6C).

## 2. Files Inspected
- `docs/PHASE_4_6A_OPERATIONAL_CONTROLS_DESIGN.md`, `PROJECT_STATUS.md`
- `backend/app/api/v1/conversations.py`, `backend/app/schemas/conversation.py`, `backend/app/core/auth.py`
- `frontend/src/lib/api/client.ts`, `frontend/src/components/auth/auth-provider.tsx`, `frontend/src/components/operations/conversation-detail.tsx`, `frontend/src/lib/operations/format.ts`

## 3. Files Created & Modified
- **Added:**
  - [operations-mutations.ts](../frontend/src/types/operations-mutations.ts) — exact request/response DTOs matching `backend/app/schemas/conversation.py`
  - [operations-mutations.ts](../frontend/src/lib/api/operations-mutations.ts) — `takeoverConversation`, `releaseConversation` (sends `{}` without `reason`), `sendOperatorReply` (zero auto-retry)
  - [mutations.ts](../frontend/src/lib/operations/mutations.ts) — pure validators, RBAC/state gating helper, dispatch-status explanations, safe error classification, outcome formatters
  - [confirm-dialog.tsx](../frontend/src/components/ui/confirm-dialog.tsx) — minimal accessible modal confirmation dialog (zero external deps, `Escape` support, busy locks)
  - [conversation-controls.tsx](../frontend/src/components/operations/conversation-controls.tsx) — takeover & release buttons, dialogs, result & `in_flight_ai_message_warning` banners
  - [reply-composer.tsx](../frontend/src/components/operations/reply-composer.tsx) — guarded `1..4000` char reply composer with single-submit lock, privacy warning, draft preservation on uncertain outcomes
  - [operations-mutations.test.cjs](../frontend/tests/operations-mutations.test.cjs) — 10 unit/API tests covering Phase 4.6B
- **Modified:**
  - [conversation-detail.tsx](../frontend/src/components/operations/conversation-detail.tsx) — mounted `ConversationControls` & `ReplyComposer`, updated transcript privacy disclosure (operator replies are not guaranteed redacted), wired authoritative `loadDetail()` refresh, rendered honest dispatch-status explanations per outbound message
  - [index.ts](../frontend/src/types/index.ts), [index.ts](../frontend/src/lib/api/index.ts), [tsconfig.test.json](../frontend/tsconfig.test.json), [PROJECT_STATUS.md](../PROJECT_STATUS.md)
- **Archive:** `exports/Dellivery_NDR_Rescue_Phase4_6B_R1_Review.zip` *(supersedes `Dellivery_NDR_Rescue_Phase4_6B_Review.zip`)*

## 4. Exact Behavior & Safety Guarantees
- **Takeover:** Visible only when `can("takeover")`, `owner === "AI"`, and `state !== "OPTED_OUT"`. Confirmation dialog displays current `owner`, `state`, and `owner_version` plus optional `reason` (`<= 500` chars). Synchronous `useRef` + React busy lock blocks double submission. On success, displays `cancelled_job_count`, `cancelled_outbox_message_count`, new `owner_version`, prominent amber warning whenever `in_flight_ai_message_warning === true` (*"may still reach the customer"*), and re-fetches authoritative `GET /api/v1/conversations/{id}`.
- **Release to AI:** Visible only when `can("release_takeover")` (`MANAGER`/`ADMIN`), `owner === "HUMAN"`, and `state !== "OPTED_OUT"`. Explicit confirmation dialog with **no** reason input (backend currently ignores `reason`). Sends `{}`. Clearly states release returns ownership to AI and increments `owner_version`, does **not** change `HUMAN_HANDOFF`, does **not** revive cancelled jobs/messages, and does **not** guarantee an immediate AI reply. Re-fetches authoritative detail.
- **Operator Reply Composer:** Enabled only when `can("reply")`, `owner === "HUMAN"`, and `state !== "OPTED_OUT"`. Validates trimmed text `1..4000` chars with live counter. Synchronous `useRef` + disabled state prevent double clicks. Never auto-retries. Displays honest queued status (`READY_TO_DISPATCH`) and distinguishes `DISPATCHED` (provider accepted — device delivery not guaranteed), `DISPATCH_FAILED`, and `UNKNOWN_DISPATCH`. On timeout/network failure, preserves the draft and displays: *"Send status is uncertain. Refresh the conversation before sending again to avoid a duplicate message."*
- **Privacy:** Prominent warning beside the composer instructs operators not to include passwords, OTPs, payment credentials, or unnecessary PII and notes operator replies are stored verbatim (not automatically redacted). Zero frontend logging of message text.
- **Error Handling & Security:** Reuses centralized `apiClient` (`credentials: "include"`, `cache: "no-store"`, in-memory `X-CSRF-Token`, zero client `tenant_id`, no auto-retry). `401` redirects via global `AuthProvider`; `403`/`404`/`422` show safe non-leaking messages; `409` explains state changed and triggers authoritative refresh.

## 5. Verification Commands & Exact Results (R1 — `task-2674`)
Executed in `frontend/` (`Node v22.20.0`, `npm 11.6.4`):
- `npx tsc -p tsconfig.test.json` → **exit `0`** (`td=0`)
- `node --require ./tests/register-alias.cjs --test tests/auth-foundation.test.cjs tests/dashboard-analytics.test.cjs tests/shipments-conversations.test.cjs tests/operations-mutations.test.cjs` → **`38 passed, 0 failed, 0 skipped`** (`16 suites`, `341.2 ms`, `nt=0`) — includes **13 total** Phase 4.6B/R1 tests.
- `npm run typecheck` (`tsc --noEmit`) → **exit `0`** (`tc=0`)
- `npm run lint` (`next lint`) → **exit `0`** (`✔ No ESLint warnings or errors`, `lt=0`; Next.js 15 deprecation notice for `next lint`)
- `npm run build` (`next build`) → **exit `0`** (`bd=0`; all 7 routes built cleanly; `/conversations/[id]` `7.89 kB` / `132 kB` First Load JS)
- **Live browser verification:** **NOT performed** in this phase (scheduled for Phase 4.6D alongside integration verification).

### 5A. Phase 4.6B-R1 Targeted Corrections Applied
1. **Strict mutation vs refresh error separation (`executeMutationWithRefresh()` in [mutations.ts](../frontend/src/lib/operations/mutations.ts)):**
   - `sendOperatorReply()`, `takeoverConversation()`, and `releaseConversation()` now run in an isolated `try/catch` separate from the follow-up `GET` refresh.
   - Confirmed reply `POST` clears the draft immediately and preserves its confirmed dispatch-status note (`READY_TO_DISPATCH`) even if refresh throws or resolves to `false`. Refresh failures render a separate `REFRESH_FAILED_WARNING` banner — **never** `UNCERTAIN_SEND_MESSAGE` — and never repeat the `POST`.
   - Takeover and release likewise preserve confirmed mutation summaries (including `in_flight_ai_message_warning`) with a separate `REFRESH_FAILED_WARNING` if refresh fails.
   - `conversation-detail.tsx` `loadDetail()` returns `Promise<boolean>` and supports `{ preserveOnError: true }` on post-mutation refreshes so banners stay mounted when a refresh `GET` fails.
2. **`ConfirmDialog` zero-dependency focus management ([confirm-dialog.tsx](../frontend/src/components/ui/confirm-dialog.tsx)):**
   - Moves initial focus inside the dialog when opened.
   - Traps `Tab` / `Shift+Tab` inside the dialog panel while open.
   - Restores focus to the triggering element on close/unmount.
   - Preserves `Escape` dismissal when `!busy` and prevents dismissal while `busy`.
   - *(Note: automated focus-trap testing in a real browser DOM remains for Phase 4.6D.)*
3. **3 new regression tests in [operations-mutations.test.cjs](../frontend/tests/operations-mutations.test.cjs):** covering reply POST success + throwing/false refresh (draft cleared, no uncertain-send warning), reply POST timeout (draft preserved, exact uncertain-send wording, single POST), and takeover/release success + failed refresh.

## 6. Known Limitations & Open Backend Gaps (Carried Forward)
All 6 Phase 4.6A backend gaps remain documented and untouched:
1. **G-4.6-1:** `release_conversation` ignores `HumanReleaseRequest.reason`.
2. **G-4.6-2:** `POST /conversations/{id}/messages` lacks client `Idempotency-Key` (no auto-retry).
3. **G-4.6-3:** `resolve_unknown_action` discards specific `ActionServiceError.code` (Phase 4.6C).
4. **G-4.6-4:** `send_operator_message` writes no `AuditLog`/`ShipmentTimeline` row and sets `body_redacted = body.text` verbatim.
5. **G-4.6-5:** Manual-resolution timeline event types missing from `TIMELINE_ALLOWLIST`.
6. **G-4.6-6:** `/api/v1/actions` not yet in `main.py` `no_store_prefixes`.

- **Phase 4.6C (Manual `UNKNOWN` Resolution):** `NOT STARTED`.
- **Phase 4.6D (Integration, Security & Regression Verification):** `NOT STARTED`.
