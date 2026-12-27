# Phase 4.6D-R1 — Transactional Dispatch Reliability & Final Hardening

**Status:** **`COMPLETE, READY FOR INDEPENDENT REVIEW`** *(NOT production-ready; awaiting independent source review and production deployment gates)*  
**Test Report:** [PHASE_4_6D_R1_TEST_REPORT.md](PHASE_4_6D_R1_TEST_REPORT.md)  
**Security Review:** [PHASE_4_6D_R1_SECURITY_REVIEW.md](PHASE_4_6D_R1_SECURITY_REVIEW.md)

---

## 1. Exact Problems Corrected

### Task 1 (Critical) — Atomic Operator Reply + `BackgroundJob`
- **Before:** `POST /api/v1/conversations/{id}/messages` committed `Message`, `AuditLog`, and `ShipmentTimeline`, closed the transaction, and then called `PostgresJobQueue.enqueue()` in a **separate** transaction. A failure during job insertion left a persisted `READY_TO_DISPATCH` message with no dispatch job; retrying with the same `Idempotency-Key` hit the replay branch and exited without ever scheduling dispatch.
- **After:**
  - Added `PostgresJobQueue.enqueue_in_session(session, ...)` reusing the caller's active SQLAlchemy `Session` (no nested/separate transaction) and preserving the PostgreSQL partial unique constraint `(tenant_id, dedup_key) WHERE status IN ('PENDING', 'RUNNING')`, dedup key `dispatch_outbox:{message_id}`, payload contract, and `BackgroundJob` defaults (`PENDING`, `attempts=0`, `max_attempts=5`).
  - Existing `PostgresJobQueue.enqueue()` delegates to `enqueue_in_session()` internally.
  - `send_operator_message` inserts **`Message` + `AuditLog` + `ShipmentTimeline` + `BackgroundJob`** inside one atomic `with session.begin():` transaction. Any error rolls back all four records together.
  - Replay checks remain unchanged (including replay after release or `OPTED_OUT`) and never create duplicate rows or silently fabricate dispatch success.
  - Added read-only diagnostic `PostgresJobQueue.find_orphaned_ready_operator_messages()` to detect any legacy `READY_TO_DISPATCH` `HUMAN_REPLY` rows missing a dispatch job without auto-enqueuing or risking duplicate sends.

### Task 2 (High Priority) — Uncertain Frontend Reply Safety
- **Before:** `Start New Reply` in `ReplyComposer` could discard an unresolved ambiguous reply's draft and `Idempotency-Key` before a successful refresh reconciled whether the server had accepted the request.
- **After:**
  - Added pure state machine helpers in `frontend/src/lib/operations/mutations.ts`: `ReplyAmbiguityState`, `INITIAL_REPLY_AMBIGUITY_STATE`, `markReplyAmbiguous()`, `applyReplyRefreshResult()`, `canStartNewReplyAfterAmbiguity()`.
  - On timeout/network error: draft and exact `Idempotency-Key` are locked, `Start New Reply` is **disabled**, and no auto-retry occurs.
  - Failed manual `Refresh Transcript` preserves ambiguity, draft, key, and disabled `Start New Reply`.
  - Successful manual `Refresh Transcript` unlocks `Start New Reply` **without** auto-submitting or rotating the key, while keeping manual `Retry Same Request` bound to the exact original key.
  - Confirmed `POST` success (including same-key replay) clears draft, key, and ambiguity even when follow-up `GET` fails.
  - Sharpened dispatch copy in `getDispatchOutcomeExplanation()` to cleanly distinguish unknown outcome, confirmed queued (`READY_TO_DISPATCH` — not started), dispatch started (`CLAIMED`/`DISPATCH_STARTED`), provider accepted (`DISPATCHED` — customer delivery NOT confirmed, delivery receipts unavailable), and never claims device delivery.

### Task 3 — Transcript Redaction Hardening
- Extended `backend/app/services/outbox/redaction.py` while keeping `messages.body_raw` completely untouched for outbound customer delivery:
  - Contiguous 12–19 digit identifiers (`_CONTIGUOUS_LONG_ID_RE`).
  - Grouped 12/16-digit identifiers (`_GROUPED_ID_RE`).
  - Labelled, reversed (`"918273 is your OTP"`), and conservative unlabelled 6-digit auth-context OTP codes (`"enter/share/use/confirm/verify with <6 digits>"`).
  - Indian & international/separated phone numbers (`+1 (415) 555-2671`, `+44 20 7946 0958`).
  - JWTs, expanded prefixed API tokens (`sk_`/`pk_`, `AIza`, `AKIA`, `gh[pousr]_`, `glpat-`, `xox*`), inline secret assignments, and unlabelled mixed-alphanumeric tokens `>= 32` chars.
  - Fail-closed (`[REDACTED_SENSITIVE_CONTENT]`) on control characters and private-key/high-risk credential markers.
  - Ordinary harmless numbers/text (order IDs, COD amounts, dates) remain readable.

### Task 4 — Documentation Synchronization
- Rewrote [README.md](file:///d:/projects/FDE/dellivery-ndr-rescue/README.md) to reflect the actual implemented architecture, modules, auth/RBAC, analytics, operational controls, redaction guarantees/limitations, local setup/test commands, and deployment blockers (zero invented URLs or claims).
- Updated [PROJECT_STATUS.md](file:///d:/projects/FDE/dellivery-ndr-rescue/PROJECT_STATUS.md) with Phase 4.6D-R1 results.

---

## 2. Exact Files Changed

### Created
- `backend/tests/test_phase4_6d_r1_atomic_dispatch_postgres.py`
- `frontend/tests/reply-ambiguity-safety.test.cjs`
- `docs/PHASE_4_6D_R1_COMPLETED.md`
- `docs/PHASE_4_6D_R1_TEST_REPORT.md`
- `docs/PHASE_4_6D_R1_SECURITY_REVIEW.md`

### Modified
- `backend/app/workers/queue.py` (`enqueue_in_session()`, `enqueue()` delegation, read-only `find_orphaned_ready_operator_messages()`)
- `backend/app/api/v1/conversations.py` (moved `queue.enqueue_in_session()` inside the single `with session.begin():` transaction; removed post-commit `queue.enqueue()`)
- `backend/app/services/outbox/redaction.py` (contiguous 12–19 digit IDs, reversed & conservative unlabelled OTP codes, expanded API/unlabelled high-entropy tokens)
- `frontend/src/lib/operations/mutations.ts` (pure `ReplyAmbiguityState` transitions + sharpened 5-stage `getDispatchOutcomeExplanation()`)
- `frontend/src/components/operations/reply-composer.tsx` (refresh-gated `Start New Reply`, explicit lock messaging, zero auto-submit/auto-retry)
- `frontend/tests/operations-mutations.test.cjs` (aligned `DISPATCHED` wording assertion to `"not confirmed"`)
- `README.md`
- `PROJECT_STATUS.md`

### Database Schema Changes
- **None in Phase 4.6D-R1** (latest migration remains `20261226_0006_operator_reply_idempotency.py`, re-verified clean on PG18).

---

## 3. Production Blockers & Next Steps
- **Stopped after Phase 4.6D-R1.** Phase 4.7 has **NOT** started; no deployment or live messaging occurred.
- Production blockers remain: live Supabase PostgreSQL deployment & immutability grants, real WhatsApp/messaging provider adapter & delivery receipts, live TMS `[UNVERIFIED]` items from Phase 1.5, live Gemini paid-tier terms/cost validation, unattended hosting/monitoring, `body_raw` retention policy, and manual physical-mobile / screen-reader QA.
