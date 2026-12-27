# Phase 4.6D-R2 — Mandatory Operator Reply Idempotency Contract

**Status:** **`COMPLETE, READY FOR INDEPENDENT REVIEW`** *(NOT production-ready; Phase 4.7 has NOT started)*  
**Test Report:** [PHASE_4_6D_R2_TEST_REPORT.md](PHASE_4_6D_R2_TEST_REPORT.md)  
**Security Review:** [PHASE_4_6D_R2_SECURITY_REVIEW.md](PHASE_4_6D_R2_SECURITY_REVIEW.md)

---

## 1. Objective & Change Summary

Closed the remaining operator-reply idempotency gap by making **`Idempotency-Key` mandatory at the backend boundary** (`POST /api/v1/conversations/{conversation_id}/messages`) and in the frontend API client wrapper (`sendOperatorReply()`).

Operator reply idempotency is now **enforced by the backend**, not merely recommended by the frontend. The server never silently generates a fallback key.

### Backend (`backend/app/api/v1/conversations.py`)
- Missing `Idempotency-Key` header → HTTP `422` (`code: "missing_idempotency_key"`, `Cache-Control: private, no-store`), zero DB writes.
- Empty, whitespace-only, malformed, too-short (`<16`), or too-long (`>128`) key → HTTP `422` (`code: "invalid_idempotency_key"`), zero DB writes.
- Accepted format unchanged: `^[A-Za-z0-9._:-]{16,128}$`.
- Removed dead optional/nullable `idem_key is None` branches in `send_operator_message`.
- Preserved: atomic single-transaction insert of **`Message` + `AuditLog` + `ShipmentTimeline` + `BackgroundJob`** (`enqueue_in_session`), tenant/conversation/operator scoping, same-key/same-payload replay (`Idempotency-Replayed: true`), same-key/different-payload `409 idempotency_key_payload_mismatch`, replay after release or `OPTED_OUT`, and zero schema/migration changes.

### Frontend (`frontend/src/lib/api/operations-mutations.ts`, `frontend/src/lib/api/index.ts`, `frontend/src/lib/operations/mutations.ts`)
- Introduced `SendOperatorReplyOptions` requiring `idempotencyKey: string`.
- `sendOperatorReply()` validates `idempotencyKey` against `^[A-Za-z0-9._:-]{16,128}$` and rejects immediately with `ApiError(kind: "configuration", code: "invalid_idempotency_key")` **before** issuing any HTTP request.
- Exported `SendOperatorReplyOptions` from `frontend/src/lib/api/index.ts`.
- Added `missing_idempotency_key` handling alongside `invalid_idempotency_key` in `classifyMutationError()`.
- Preserved `ReplyComposer`'s exact stable key generation, timeout draft/key lock, disabled `Start New Reply` until manual refresh succeeds, zero auto-submit/auto-retry, and mutation-success vs refresh-failure separation.

---

## 2. Exact Files Changed

### Created
- `backend/tests/test_phase4_6d_r2_mandatory_idempotency_postgres.py`
- `docs/PHASE_4_6D_R2_COMPLETED.md`
- `docs/PHASE_4_6D_R2_TEST_REPORT.md`
- `docs/PHASE_4_6D_R2_SECURITY_REVIEW.md`

### Modified
- `backend/app/api/v1/conversations.py`
- `backend/tests/test_api_phase3_postgres.py` (added `Idempotency-Key` to existing operator reply test)
- `frontend/src/lib/api/operations-mutations.ts`
- `frontend/src/lib/api/index.ts`
- `frontend/src/lib/operations/mutations.ts`
- `frontend/tests/operations-mutations.test.cjs` (supplied `idempotencyKey` in timeout test)
- `frontend/tests/reply-ambiguity-safety.test.cjs` (added test proving missing/empty/whitespace/malformed keys reject before `fetch`)
- `README.md`
- `PROJECT_STATUS.md`

### Database Schema Changes
- **None.** Migration `20261226_0006_operator_reply_idempotency.py` remains HEAD and clean.

---

## 3. Known Limitations & Production Blockers
- **Stopped after Phase 4.6D-R2.** Phase 4.7 has **NOT** started; no deployment or live messaging occurred.
- Production blockers unchanged: live Supabase PostgreSQL provisioning & DB immutability grants, real WhatsApp/messaging provider adapter & delivery receipts, live TMS `[UNVERIFIED]` items from Phase 1.5, live Gemini paid-tier terms/cost validation, unattended hosting/monitoring, `messages.body_raw` retention/access policy, and manual physical-mobile / screen-reader QA.
