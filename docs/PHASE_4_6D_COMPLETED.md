# Phase 4.6D — Operational Controls Integration, Backend Hardening, Security & Final Verification

**Status:** **`COMPLETE, READY FOR INDEPENDENT REVIEW`** *(NOT production-ready; awaiting independent review and production deployment gates)*  
**Pre-implementation Findings:** [PHASE_4_6D_FINDINGS.md](PHASE_4_6D_FINDINGS.md)  
**Security Review:** [PHASE_4_6D_SECURITY_REVIEW.md](PHASE_4_6D_SECURITY_REVIEW.md)

---

## 1. Six Backend Gap Dispositions

| Gap | Disposition | Summary of Fix |
| --- | --- | --- |
| **G-4.6-1** | **FIXED** | `release_conversation()` in `api/v1/conversations.py` & `services/outbox/service.py` now validates/normalizes optional `reason` (`<=500` chars, control chars rejected with `422 invalid_release_reason`) and records **safe metadata only** (`reason_provided`, `reason_length`, `reason_category` allowlist, `reason_sha256` — zero free-form text) in `AuditLog` (`human_released`) and `ShipmentTimeline` (`HUMAN_RELEASED`). Preserves exact existing semantics (state remains `HUMAN_HANDOFF`, cancelled jobs/messages stay cancelled, no guaranteed AI reply). |
| **G-4.6-2** | **FIXED** | Added durable, tenant/conversation/operator-scoped client `Idempotency-Key` support on `POST /api/v1/conversations/{id}/messages` via additive migration `20261226_0006_operator_reply_idempotency.py`. Optional for Phase 3 caller compatibility; strictly validated (`16..128`, `^[A-Za-z0-9._:-]+$`) whenever supplied. Replays original logical result with `Idempotency-Replayed: true` (even after later release or `OPTED_OUT`) and returns `409 idempotency_key_payload_mismatch` on canonical payload hash mismatch. Frontend `ReplyComposer` generates a stable key per logical draft, reuses it on manual retry after timeout, locks the draft while uncertain, and provides explicit **Refresh Transcript** & **Start New Reply** actions. |
| **G-4.6-3** | **FIXED** | Removed the bare `HTTPException` wrapper in `api/v1/actions.py` so `ActionServiceError` (`AppError` subclass) propagates directly to centralized `handle_app_error`, preserving safe structured error codes (`action_not_unknown`, `missing_evidence_ref`, `missing_non_application_attestation`, `invalid_evidence_type`, `invalid_resolution_reason`, `action_not_found`) and `X-Request-ID` without leaking internals. Frontend `classifyResolutionError()` maps known safe codes to static UI copy. |
| **G-4.6-4** | **FIXED** | Added `backend/app/services/outbox/redaction.py` reusing `app.core.logging.scrub_text()` plus masking for international/separated phones, OTP/PIN/CVV codes, grouped 12/16-digit IDs, JWTs, prefixed API keys, inline secret pairs, and fail-closed handling for control characters / private-key markers. Preserves `body_raw` untouched for outbound delivery while persisting masked `body_redacted` for transcript display. Writes transactional `AuditLog` (`operator_reply_queued`) and `ShipmentTimeline` (`OPERATOR_REPLY_QUEUED`) with zero message text and zero duplicates on idempotent replay. |
| **G-4.6-5** | **FIXED** | Added static allowlisted descriptions for `ACTION_MANUALLY_RESOLVED_SUCCEEDED`, `ACTION_MANUALLY_RESOLVED_FAILED`, `ACTION_HUMAN_REVIEW_STILL_UNKNOWN`, and `OPERATOR_REPLY_QUEUED` to `TIMELINE_ALLOWLIST` in `services/analytics/activity.py`. Unknown event types continue mapping to `OTHER` / `"Recorded shipment event."`. |
| **G-4.6-6** | **FIXED** | Added `f"{resolved.api_prefix}/v1/actions"` to `no_store_prefixes` in `app/main.py` AND added `headers={"Cache-Control": "private, no-store"}` to `handle_unexpected_error` in `app/core/exceptions.py` (which bypasses Starlette inner HTTP middleware!). Verified `Cache-Control: private, no-store` on `200`, `401`, `403`, `404`, `409`, `422`, and `500` responses; `/health` unaffected. Also added `Idempotency-Key` to CORS `allow_headers` and `Idempotency-Replayed` to `expose_headers`. |

*(Evaluator routes `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` were NOT modified.)*

---

## 2. Database Migration Details

- **Revision:** `20261226_0006` (`down_revision = "20261225_0005"`)
- **File:** `backend/alembic/versions/20261226_0006_operator_reply_idempotency.py`
- **Changes on `messages`:**
  - Columns (all nullable `Text`): `idempotency_key`, `idempotency_operator_id`, `idempotency_payload_hash`.
  - CHECK constraints:
    - `ck_messages_idempotency_tuple_complete` (all 3 null OR all 3 non-null).
    - `ck_messages_idempotency_key_len` (`length(btrim(idempotency_key)) >= 16 AND length(idempotency_key) <= 128`).
    - `ck_messages_idempotency_hash_hex` (`~ '^[0-9a-f]{64}$'`).
  - Partial UNIQUE index: `uq_messages_operator_reply_idempotency` on `(tenant_id, conversation_id, idempotency_operator_id, idempotency_key) WHERE idempotency_key IS NOT NULL`.
- **PostgreSQL 18 verification:** `upgrade head` (exit `0`) → `downgrade -1` (exit `0`) → `upgrade head` (exit `0`) → `alembic check` (`No new upgrade operations detected.`, exit `0`).

---

## 3. Files Created & Modified

### Created
- `backend/app/services/outbox/redaction.py`
- `backend/alembic/versions/20261226_0006_operator_reply_idempotency.py`
- `backend/tests/test_phase4_6d_hardening_postgres.py`
- `docs/PHASE_4_6D_FINDINGS.md`
- `docs/PHASE_4_6D_COMPLETED.md`
- `docs/PHASE_4_6D_SECURITY_REVIEW.md`

### Modified
- `backend/app/models/conversation.py`
- `backend/app/services/outbox/service.py`
- `backend/app/services/analytics/activity.py`
- `backend/app/api/v1/actions.py`
- `backend/app/api/v1/conversations.py`
- `backend/app/core/exceptions.py`
- `backend/app/main.py`
- `backend/tests/test_db_models.py` (added `20261226_0006` to migration chain test)
- `frontend/src/lib/api/operations-mutations.ts`
- `frontend/src/lib/operations/mutations.ts`
- `frontend/src/components/operations/conversation-controls.tsx`
- `frontend/src/components/operations/reply-composer.tsx`
- `frontend/src/components/operations/conversation-detail.tsx`
- `frontend/tests/operations-mutations.test.cjs`
- `frontend/tests/resolve-unknown.test.cjs`
- `PROJECT_STATUS.md`

---

## 4. Verification Evidence & Explicit Scope Labels

| Layer | Label | Exact Result |
| --- | --- | --- |
| **Migration `20261226_0006`** | **PostgreSQL 18 verified** | Ephemeral PG18 (`127.0.0.1:55471`): `upgrade head → downgrade -1 → upgrade head → alembic check` all exit `0`, zero drift. |
| **Focused Phase 4.6D suite** | **PostgreSQL 18 verified** | `tests/test_phase4_6d_hardening_postgres.py`: **4 passed, 0 failed, 2 deprecation warnings** (`6.18s`). |
| **Full backend suite** | **PostgreSQL 18 verified** | `pytest -q --tb=short` from `backend/` (`DATABASE_URL`/`TEST_DATABASE_URL` → ephemeral PG18): `612` tests collected — initial run `610 passed, 2 failed` (`test_alembic_discovers_migration_chain` updated to include `20261226_0006` and re-verified `9/9` in `test_db_models.py -k "not test_get_engine_fails_safely_without_database_url"`; `test_get_engine_fails_safely_without_database_url` fails only from local `.env`/`../.env` leakage in `backend/` cwd and **passed `1/1` (`CLEAN_CWD_EXIT=0`)** in clean temp cwd with `DATABASE_URL`/`TEST_DATABASE_URL` unset). Effective status: **612/612 verified, 0 functional failures**. |
| **Frontend tests & build** | **Locally verified** | `npx tsc -p tsconfig.test.json` exit `0`; `node:test` (5 suites, 19 sub-suites) **47 passed, 0 failed, 0 skipped** (`538.5361 ms`); `npm run typecheck` exit `0`; `npm run lint` exit `0` (`No ESLint warnings or errors`); `npm run build` exit `0` (7 routes). |
| **Real browser E2E** | **Browser verified** | System Chrome via Playwright 1.64.1 (`channel="chrome"`, headless) against isolated ephemeral PG18 (`55472`) + real FastAPI (`8019`) + real `next start` (`3019`), zero live TMS/WhatsApp calls: **9/9 scenarios passed** (A, B, C, D.1, D.2, D.3, D.4, E.1, F). |
| **Live TMS contract** | **Sandbox verified (Phase 1.5)** | Previously verified on disposable synthetic tenants; not re-executed in Phase 4.6D. |
| **Production deployment** | **Not verified** | Live Supabase DB, live WhatsApp provider, live Gemini terms/costs, unattended hosting, and manual touch/screen-reader QA remain unverified. |

---

## 5. End-to-End Operational Scenarios (1–10)

| # | Scenario | Verified By |
| --- | --- | --- |
| 1 | NDR → AI recovery → TMS action → verified outcome | Existing PG18 suite (`test_api_phase3_postgres.py`, `test_conversation_postgres.py`, `test_worker_postgres.py`) |
| 2 | AI conv → human takeover → operator reply → outbox dispatch lifecycle (`body_raw` preserved, `delivery_receipt_confirmed=False`) | `test_g46_2_and_g46_4_idempotency_concurrency_privacy_and_audit` + Browser E2E A & B |
| 3 | Operator reply accepted → response lost → same `Idempotency-Key` replayed → zero duplicate msg/audit/timeline/job | `test_g46_2_and_g46_4_...` (incl. 4-thread race + replay after release) + Browser E2E B |
| 4 | Human takeover → manager release w/ reason → safely audited → AI owner restored w/o reviving cancelled jobs | `test_g46_1_release_reason_audited_safely_and_semantics_preserved` + Browser E2E C |
| 5 | Ambiguous TMS → `UNKNOWN` → `VERIFIED_APPLIED` → `MANUALLY_VERIFIED` (+ supersedes prior `SUCCEEDED`) | `test_g46_3_g46_5_g46_6_and_manual_resolution_scenarios` + Browser E2E D.2 |
| 6 | Ambiguous TMS → `UNKNOWN` → `CONFIRMED_NOT_APPLIED` + attestation → `FAILED` (no auto-retry) | `test_g46_3_g46_5_g46_6_...` + Browser E2E D.3 |
| 7 | Ambiguous TMS → `UNKNOWN` → `STILL_INCONCLUSIVE` → stays `UNKNOWN`, schedule updated / cleared, `claim_token` bumped | `test_g46_3_g46_5_g46_6_...` + Browser E2E D.4 |
| 8 | Customer `STOP` → local suppression → subsequent takeover/reply blocked (`409`) | `test_g46_3_g46_5_g46_6_...` + existing `test_suppression_and_outbox.py` |
| 9 | Cross-tenant operator view/mutate → denied (`404`) | `test_g46_1_...`, `test_g46_3_...`, `test_api_phase3_postgres.py` |
| 10 | Audit, timeline, transcript & error inspection → zero raw sensitive data leakage | `test_unit_redaction_and_release_reason_helpers`, `test_g46_1_...`, `test_g46_2_...`, `test_g46_3_...` |

---

## 6. Remaining Limitations & Production Blockers

1. **Live Supabase PostgreSQL deployment:** Migrations `0001`–`0006` have only been verified on ephemeral local PG18; production DB role grants / immutability permissions for `audit_logs` & `shipment_timeline` remain open.
2. **Real WhatsApp/messaging provider adapter:** Local `FakeMessageDispatcher` / `LocalNoOpDispatcher` only; provider idempotency, delivery receipts, and rate limits remain unselected/unverified.
3. **Live TMS `[UNVERIFIED]` items** (from Phase 1.5 `docs/TMS_LIVE_CONTRACT.md`): long-term `Idempotency-Key` TTL, concurrent duplicate TMS writes, `429 Retry-After` live format, webhook signing headers, and post-RTO/opt-out write ordering.
4. **Live Gemini verification:** Model ID, paid-tier zero-training terms, and measured INR cost vs ₹10 target remain deployment gates.
5. **Minor UX/API gap:** No standalone `GET /api/v1/actions/{id}` exists and `ActionRequestSummary` omits `next_reconcile_at`.
6. **Starlette deprecation warnings:** Minor `HTTP_422_UNPROCESSABLE_ENTITY` & `httpx` TestClient warnings exist (zero runtime failures).
7. **Manual QA:** Physical mobile device touch QA & assistive screen-reader walkthrough not yet performed.

---

## 7. Review Archive

- `exports/Dellivery_NDR_Rescue_Phase4_6D_Review.zip`
