# Phase 4.6D-R2 — Security Review

**Status:** **`READY FOR INDEPENDENT REVIEW`** *(NOT a production readiness certification)*

---

## 1. Enforcement Change

- Operator reply idempotency is now **hard-enforced at the backend boundary**: `POST /api/v1/conversations/{conversation_id}/messages` rejects any request missing a valid `Idempotency-Key` header (`422 missing_idempotency_key` / `422 invalid_idempotency_key`) before touching the database.
- The backend **never** synthesizes a fallback key server-side; the caller owns and retains the logical request key.
- Frontend wrapper `sendOperatorReply()` mirrors this requirement at both the TypeScript type level (`SendOperatorReplyOptions.idempotencyKey: string`) and runtime (rejects invalid keys before calling `fetch()`).

## 2. Preserved Security Properties

- **Single-transaction atomicity:** `Message` + `AuditLog` + `ShipmentTimeline` + `BackgroundJob` commit or roll back together.
- **Tenant, conversation & operator scoping:** Uniqueness remains `(tenant_id, conversation_id, idempotency_operator_id, idempotency_key)`.
- **Canonical payload binding:** Reusing a key with modified payload returns `409 idempotency_key_payload_mismatch`.
- **No-store responses:** `422 missing_idempotency_key` and `422 invalid_idempotency_key` carry `Cache-Control: private, no-store`.
- **No secret leakage:** Error envelopes emit static safe messages only (never echoing invalid header values).
- **Zero `.env` exposure:** No `.env` files read, modified, or packaged in the review archive.

## 3. Remaining Residual Risks

- Same non-R2 limitations documented in [PHASE_4_6D_R1_SECURITY_REVIEW.md](PHASE_4_6D_R1_SECURITY_REVIEW.md): regex redaction is defense-in-depth (not exhaustive NLP DLP), `messages.body_raw` access control/retention TTL remains an ops prerequisite, and legacy HMAC Bearer tokens remain non-browser service credentials.
