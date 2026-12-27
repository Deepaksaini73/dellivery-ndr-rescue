# Phase 4.6D — Initial Inspection Findings & Hardening Plan

**Date:** 2026-12-26  
**Status:** Pre-implementation findings grounded directly in repository source code (zero `.env` files read).

---

## 1. Confirmed Source Findings for All Six Phase 4.6A Backend Gaps

| Gap | Exact File & Lines Inspected | Confirmed Root Cause | Planned Minimal Fix |
| --- | --- | --- | --- |
| **G-4.6-1** | `backend/app/api/v1/conversations.py:258-292`, `backend/app/services/outbox/service.py:1097-1189` | `release_conversation()` in the API router never passes `body.reason`, and `TransactionalOutboxService.release_conversation()` has no `reason` parameter. `AuditLog.diff_summary` and `ShipmentTimeline.metadata_json` contain no release-reason metadata. | Accept/normalize `reason` (`<=500`, blank→`None`, invalid→422/400), persist safe metadata (`reason_provided`, `reason_length`, `reason_sha256`, allowlisted `reason_category` — **never** arbitrary raw text) in `AuditLog` (`action="human_released"`) and `ShipmentTimeline` (`HUMAN_RELEASED`). Preserve exact existing state/job/message semantics. |
| **G-4.6-2** | `backend/app/api/v1/conversations.py:295-358`, `backend/app/models/conversation.py`, `backend/app/main.py:28-48` | `POST /api/v1/conversations/{id}/messages` accepts no `Idempotency-Key`, creates a fresh UUID message on every POST, and `CORSMiddleware.allow_headers` omits `Idempotency-Key`. | Additive Alembic migration `20261226_0006_operator_reply_idempotency.py` adding nullable `idempotency_key`, `idempotency_operator_id`, `idempotency_payload_hash`, tuple/format/hex CHECK constraints, and partial UNIQUE index `(tenant_id, conversation_id, idempotency_operator_id, idempotency_key) WHERE idempotency_key IS NOT NULL`. Validate optional header (for Phase 3 backward compatibility) strictly when supplied (`16..128`, `^[A-Za-z0-9._:-]+$`). Replay original response + `Idempotency-Replayed: true` on matching canonical payload hash (`compute_payload_hash`); return `409 idempotency_key_payload_mismatch` on mismatch. Update frontend `ReplyComposer` to generate a stable key per logical draft and reuse it across uncertain timeouts without auto-retry. |
| **G-4.6-3** | `backend/app/api/v1/actions.py:81-82`, `backend/app/services/actions/exceptions.py`, `backend/app/services/actions/reconciler.py:575-665` | `resolve_unknown_action` catches `ActionServiceError` and replaces it with bare `HTTPException(status_code=exc.status_code)`, discarding `exc.code` even though `ActionServiceError` already subclasses `AppError` and every message in `resolve_unknown_manually()` is static and PII-free. | Remove the stripping `except ActionServiceError` wrapper so centralized `handle_app_error` returns `{"error": {"code": ..., "message": ..., "request_id": ...}}` with intact HTTP status and safe codes. Map known safe codes cleanly in frontend `classifyResolutionError()`. |
| **G-4.6-4** | `backend/app/api/v1/conversations.py:338-348`, `backend/app/core/logging.py:66-73` | `send_operator_message` assigns `body_redacted=body.text` verbatim and writes zero `AuditLog` or `ShipmentTimeline` entries. | Add focused `backend/app/services/outbox/redaction.py` reusing `app.core.logging.scrub_text()` plus conservative masking for international/obfuscated phones, emails, OTP/PIN/CVV codes, card/ID-like digit runs, and fail-closed secret/private-key handling. Keep `body_raw` untouched for outbound delivery while persisting redacted `body_redacted` for transcript display. Record `AuditLog` (`operator_reply_queued`) and `ShipmentTimeline` (`OPERATOR_REPLY_QUEUED`) with zero message text inside the same transaction (never duplicated on idempotent replay). |
| **G-4.6-5** | `backend/app/services/analytics/activity.py:30-49`, `backend/app/api/v1/shipments.py:130-150` | `TIMELINE_ALLOWLIST` omits `ACTION_MANUALLY_RESOLVED_SUCCEEDED`, `ACTION_MANUALLY_RESOLVED_FAILED`, and `ACTION_HUMAN_REVIEW_STILL_UNKNOWN`, causing timeline API responses to fall back to `OTHER`. | Add static, PII-free descriptions for all three manual-resolution events (plus `OPERATOR_REPLY_QUEUED`). Preserve `OTHER` / `"Recorded shipment event."` fallback for unknown event types and fail-closed omission in activity feed. |
| **G-4.6-6** | `backend/app/main.py:44-55` | `no_store_prefixes` lists `/api/v1/shipments` and `/api/v1/conversations` but omits `/api/v1/actions`. | Add `f"{resolved.api_prefix}/v1/actions"` to `no_store_prefixes` so `Cache-Control: private, no-store` applies across all action responses (success & errors) without affecting unrelated public routes. |

---

## 2. Frontend Inspection Findings (Phase 4.6B & 4.6C.2)

- `frontend/src/components/operations/resolve-unknown-panel.tsx`: Cleanly implements RBAC gating (`UNKNOWN` + `can("resolve_unknown")`), all 3 categories, explicit-timezone UTC validation, verbatim warning, `ConfirmDialog` focus management, `useRef` submit lock, `executeMutationWithRefresh()`, and `ManualResolutionOutcomeBanner` with `scopeKey` isolation. Needs:
  - Mapping of structured safe error codes from **G-4.6-3** (`action_not_unknown`, `missing_evidence_ref`, `missing_non_application_attestation`, `invalid_evidence_type`, `invalid_resolution_reason`, `action_not_found`, `manual_resolution_unauthorized`).
- `frontend/src/components/operations/conversation-controls.tsx`: Release dialog currently omits optional reason input because of **G-4.6-1**; add optional safe reason input (`<=500` chars) with privacy hint.
- `frontend/src/components/operations/reply-composer.tsx`: Currently sends no `Idempotency-Key` because of **G-4.6-2**; add stable per-logical-draft `Idempotency-Key` generation, key reuse on uncertain timeout (no auto-retry), explicit **Refresh Conversation** button, and explicit **Start New Reply (New Key)** reset control. Also verify `ApiClient` exposes `Idempotency-Key` and handles `409 idempotency_key_payload_mismatch`.

---

## 3. Environment & Tooling Inventory

- **PostgreSQL 18:** Installed locally; migrations `0001`–`0005` exist (`20261225_0005_operators_and_sessions.py` is current HEAD).
- **Browser tooling:** `playwright.exe`, Google Chrome, and Microsoft Edge are present in the environment.
- **Documentation note:** `docs/PHASE_4_6C_1_COMPLETED.md` does not exist; `docs/PHASE_4_6C_DESIGN.md` is the Phase 4.6C.1 design deliverable. `docs/PHASE_4_6A_COMPLETED.md` does not exist; `docs/PHASE_4_6A_OPERATIONAL_CONTROLS_DESIGN.md` is the Phase 4.6A deliverable.
- **Scope guard:** Evaluator routes (`POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages`) will not be modified. Zero live TMS writes or live customer messages will be executed.
