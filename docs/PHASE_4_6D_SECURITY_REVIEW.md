# Phase 4.6D — Security Review Summary

**Status:** **`READY FOR INDEPENDENT REVIEW`** *(NOT a production readiness certification)*

---

## 1. Security Controls Verified in Phase 4.6D

| Control | Mechanism | Verified By |
| --- | --- | --- |
| **Tenant isolation** | All conversation, release, reply, timeline, and manual-resolution queries strictly filter by `principal.tenant_id`. Cross-tenant attempts return `404` (`action_not_found` / generic HTTP 404). | PG18 API tests (`test_phase4_6d_hardening_postgres.py`, `test_api_phase3_postgres.py`) |
| **RBAC enforcement** | `OPERATOR` denied (`403`) on `release_takeover` and `resolve_unknown`. `MANAGER`/`ADMIN` permitted. Frontend gating is UX-only. | PG18 API tests + Chromium Playwright E2E (A, C, D.1) |
| **CSRF & Session Security** | Cookie-authenticated mutations continue requiring `Origin`/`Referer` allowlist + constant-time `X-CSRF-Token`. Browser test confirmed real cookie session + CSRF header forwarding end-to-end. | Existing `test_auth_rbac_csrf_postgres.py` + Chromium E2E |
| **Operator Reply Idempotency** | DB-backed partial UNIQUE index `(tenant_id, conversation_id, idempotency_operator_id, idempotency_key)` + canonical SHA-256 payload hash (`compute_payload_hash`) + `conversation_state` row lock. Concurrent 4-thread race produced strictly 1 message, 1 audit, 1 timeline, 1 job. | PG18 concurrency test + Chromium E2E B |
| **Idempotency Replay Safety After State Change** | Replay lookup runs under lock before `OPTED_OUT` / `owner != HUMAN` checks, preventing false `409` responses from tricking operators into creating duplicates — without creating any new dispatch. | PG18 test (`replay succeeds even after release`) |
| **Outbound vs Transcript Separation (G-4.6-4)** | `body_raw` preserves intended operator message for outbound dispatch; `body_redacted` passes through `scrub_text()` + phone/OTP/ID/JWT/API-key masking and fails closed (`[REDACTED_SENSITIVE_CONTENT]`) on control chars or private-key markers. | Unit + PG18 dispatcher verification |
| **Zero Sensitive Text in Audit & Timeline** | Release reasons store only `reason_provided`, `reason_length`, allowlisted `reason_category`, and `reason_sha256`. Operator reply audits/timelines store only IDs/booleans/categories. Manual resolution timelines use static `TIMELINE_ALLOWLIST` strings only. | PG18 assertions checking raw phones/emails/OTPs/refs absent |
| **Structured Safe Error Handling (G-4.6-3)** | `ActionServiceError` propagates static PII-free `code` + `message` + `request_id` via `handle_app_error`. Uncaught exceptions return generic `500 internal_server_error` with zero stack trace/DB detail leakage. | PG18 tests (incl. injected `RuntimeError("SECRET_DB_PASSWORD_LEAK")`) |
| **Cache Security (G-4.6-6)** | `Cache-Control: private, no-store` enforced across `/api/v1/shipments`, `/api/v1/conversations`, AND `/api/v1/actions` for `200`, `401`, `403`, `404`, `409`, `422`, **and** unhandled `500` responses (fixed real Starlette `ServerErrorMiddleware` bypass discovered during Phase 4.6D!). | PG18 tests across all status codes; `/health` unaffected |

---

## 2. Subtle Defects Caught & Fixed During Phase 4.6D Verification

1. **Starlette unhandled 500 bypassed inner HTTP middleware (`exceptions.py`):** During testing, injected `RuntimeError` on `/api/v1/actions/{id}/resolve-unknown` returned `500` without `Cache-Control: private, no-store` because `ServerErrorMiddleware` sits outside `@app.middleware("http")`. Fixed by explicitly setting `headers={"Cache-Control": "private, no-store"}` in `handle_unexpected_error()`.
2. **International phone regex gap (`redaction.py`):** `+1 (415) 555-2671` failed to match on first pass because the area-code group wasn't paired with a shorter tail quantifier. Fixed and verified with automated test.
3. **Invalid release reason HTTP status (`conversations.py`):** Control characters in `body.reason` were previously caught as `409 release_not_allowed` instead of `422 invalid_release_reason`. Fixed by validating with `normalize_release_reason()` prior to calling `outbox.release_conversation()`.

---

## 3. Residual Security Risks & Open Items

- **Regex redaction is defense-in-depth, not exhaustive NLP DLP:** `redact_operator_message_for_transcript()` masks known sensitive formats conservatively, so operator training and the prominent UI privacy warning remain required.
- **`body_raw` storage protection:** Outbound `messages.body_raw` retains intended customer-facing text (required for delivery). Access restriction and retention TTL enforcement on `messages.body_raw` remain production DB/ops tasks.
- **Idempotency key retention:** Keys persist indefinitely in `messages`; future archival/retention jobs should account for replay window requirements.
- **Legacy HMAC Bearer tokens:** Remain non-browser service credentials (not revoked instantly on DB role change/deactivation until expiry or secret rotation), unchanged from Phase 4.2.
- **Environment-file leakage in `backend/` cwd:** Local `.env`/`../.env` causes `test_get_engine_fails_safely_without_database_url` to fail when executed from `backend/` cwd; passes `1/1` in clean cwd. Never commit or distribute `.env` files.
