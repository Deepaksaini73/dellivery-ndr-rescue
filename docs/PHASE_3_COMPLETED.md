# Phase 3 — Backend Intelligence, Worker & APIs (Completed)

**Status:** **`IMPLEMENTATION COMPLETE — PENDING INDEPENDENT APPROVAL`** (all 21 acceptance criteria + final targeted review Fixes A & B verified offline and on temporary local PostgreSQL 18; zero live Gemini/TMS/WhatsApp/Supabase calls)  
**Database Migrations Added:** **None** *(reuses approved 14-table schema, migrations `20261222_0001`–`20261222_0004`)*  
**Dependencies Added:** **None**  
**Review Archive:** `exports/Dellivery_NDR_Rescue_Phase3_Final_Review_v2.zip`  
**Next Phase:** Phase 4 — Frontend Dashboard & Live Integration (`NOT STARTED`)

---

## 1. Implemented Components
- **Phase 3.2A–D (AI Foundation):** [contracts.py](../backend/app/services/ai/contracts.py), [language.py](../backend/app/services/ai/language.py), [extractor.py](../backend/app/services/ai/extractor.py), [pii_gate.py](../backend/app/services/ai/pii_gate.py), [gemini_client.py](../backend/app/services/ai/gemini_client.py), [cost.py](../backend/app/services/ai/cost.py), [factory.py](../backend/app/services/ai/factory.py).
- **Phase 3.3 (Conversation Intelligence):** [recovery_planner.py](../backend/app/services/conversation/recovery_planner.py), [templates.py](../backend/app/services/conversation/templates.py), [safety_guard.py](../backend/app/services/conversation/safety_guard.py), [orchestrator.py](../backend/app/services/conversation/orchestrator.py).
- **Phase 3.4 (Background Worker):** [queue.py](../backend/app/workers/queue.py), [handlers.py](../backend/app/workers/handlers.py), [runner.py](../backend/app/workers/runner.py).
- **Phase 3.5 (APIs, Auth/RBAC & Metrics):** [auth.py](../backend/app/core/auth.py), [deps.py](../backend/app/api/deps.py), [eval.py](../backend/app/api/v1/eval.py), [shipments.py](../backend/app/api/v1/shipments.py), [conversations.py](../backend/app/api/v1/conversations.py), [actions.py](../backend/app/api/v1/actions.py), [webhooks.py](../backend/app/api/v1/webhooks.py), [metrics.py](../backend/app/api/v1/metrics.py).

## 2. API Endpoint Inventory
| Method & Path | Auth / Role | Purpose |
| --- | --- | --- |
| `GET /health`, `GET /api/v1/health` | Public | Liveness checks |
| `POST /api/eval/conversations` | Eval `tms_api_key` in body | Exact assessment create contract (encrypted key, real TMS lookup) |
| `POST /api/eval/conversations/{id}/messages` | Eval conversation | Exact assessment message contract (sync real TMS write + verification) |
| `GET /api/v1/shipments`, `/{awb}`, `/{awb}/timeline` | `OPERATOR\|MANAGER\|ADMIN` | Tenant-isolated shipment list/detail/timeline (masked PII) |
| `GET /api/v1/conversations`, `/{id}` | `OPERATOR\|MANAGER\|ADMIN` | Queue & detail (no `body_raw` or `eval_tms_key_enc`) |
| `POST /api/v1/conversations/{id}/takeover` | `OPERATOR\|MANAGER\|ADMIN` | Atomic `AI → HUMAN` takeover + `in_flight_ai_message_warning` |
| `POST /api/v1/conversations/{id}/release` | `MANAGER\|ADMIN` | Atomic `HUMAN → AI` release |
| `POST /api/v1/conversations/{id}/messages` | `OPERATOR\|MANAGER\|ADMIN` | Operator reply (requires `owner=HUMAN`, not suppressed) |
| `POST /api/v1/actions/{id}/resolve-unknown` | `MANAGER\|ADMIN` | Evidence-backed manual `UNKNOWN` resolution (`MANUALLY_VERIFIED` + `claim_token` bump) |
| `GET /api/v1/suppressions` | `MANAGER\|ADMIN` | Tenant-scoped opt-out status metadata (no raw phone/hash) |
| `POST /api/v1/webhooks/tms` | Contract-limited (`signature_verified=False`) | Idempotent `ndr.created` webhook ingestion |
| `GET /api/v1/metrics` | `OPERATOR\|MANAGER\|ADMIN` | Real persisted live-only (`is_eval=False`) KPIs |

## 3. Worker Job Inventory
`INITIATE_CONTACT`, `PROCESS_INBOUND`, `EXECUTE_ACTION`, `RECONCILE_ACTION`, `DISPATCH_OUTBOX`, `REMINDER` (strictly max 1), `NO_REPLY_CHECK` — all backed by PostgreSQL `background_jobs` (`FOR UPDATE SKIP LOCKED`, `locked_at` fencing, bounded retry backoff, graceful shutdown, periodic action/outbox/job lease recovery).

## 4. Conversation Scenario Coverage (15/15 Passing)
All 15 scenarios in [docs/PHASE_3_1_DESIGN.md](PHASE_3_1_DESIGN.md) §9 are implemented in `RecoveryPolicyPlanner` and verified in `backend/tests/test_conversation_unit.py`.

## 5. Final Targeted Review Corrections (Pre-Approval)
- **Fix A — Pincode metadata integrity:** `backend/app/services/rules/pincode.py` explicitly sets `valid` and `serviceable` flags (`True`/`False`/`None`) in `RuleDecision.metadata` for every outcome. `backend/app/services/conversation/orchestrator.py` tracks `pincode_verified_valid` and `pincode_verified_serviceable` independently (never inferring `valid=True` from `serviceable is not None`), resets both on new pincodes, and passes them into `OutboundVerificationContext`. `backend/app/workers/handlers.py` reads the stored flags instead of hardcoding `True`.
- **Fix B — Multilingual outbound safety & claim-level negation scoping (v2):** `backend/app/services/conversation/safety_guard.py` replaced whole-clause negation skipping with conjunction-aware subclause splitting (Indic-safe boundaries, `:(?!//)` to preserve URLs) plus per-match `_is_match_directly_negated()` using `pattern.finditer()`. A decline only exempts the specific claim token it directly negates—blocking coordinating (`and`, `aur`, `और`, `மற்றும்`, `&`), contrastive (`but`, `lekin`, `लेकिन`, `ஆனால்`, `फिर भी`), comma-splice, `or`, and adjacent bypasses while preserving legitimate declines and failing closed on unsupported scripts (`unsupported_outbound_script`) for automated replies. Zero LLM calls.
- **Focused regression suite:** `backend/tests/test_phase3_final_review_fixes.py` (91 tests).

## 6. Verification Results (Temporary Local PostgreSQL 18, `127.0.0.1:55432`)
- **`alembic upgrade head` (`0001 → 0002 → 0003 → 0004`):** Passed cleanly
- **`alembic check`:** **`No new upgrade operations detected.`**
- **Focused review tests (`tests/test_phase3_final_review_fixes.py`):** **`91 passed in 2.11s`** (`0 failed`, `0 skipped`)
- **All Phase 3 tests (10 modules incl. `test_phase3_final_review_fixes.py`):** **`208 passed, 1 warning in 5.82s`** (`0 failed`, `0 skipped`)
- **Full backend suite (all Phase 0–3 tests on PG18):** **`588 passed, 1 warning in 20.19s`** (`0 failed`, `0 skipped`; pre-existing non-blocking `StarletteDeprecationWarning`)
- **Not run / not installed:** `ruff` and `mypy` are not installed in `backend/.venv`. Live Gemini, TMS, WhatsApp, and Supabase calls were intentionally NOT executed.

## 7. How to Run Backend & Worker
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```
Set `DATABASE_URL`, `PII_ENCRYPTION_KEY`, `PHONE_HMAC_PEPPER`, `OPERATOR_AUTH_SECRET`, `GEMINI_API_KEY`, `GEMINI_MODEL`, and `TMS_BASE_URL` in `backend/.env` before running against live services. For unattended background processing, instantiate `BackgroundWorker` with production `PostgresJobQueue`, `WorkerJobHandlers`, `ActionReconciler`, `TransactionalOutboxService`, and a real `MessageDispatcher` adapter.

## 8. Remaining for Phase 4 (`NOT STARTED`)
- Next.js dashboard UI (metrics, shipment list/detail/timeline, conversation queue/viewer, operator takeover/reply/release, manual `UNKNOWN` resolution UI).
- Frontend authentication flow & API client integration.
- Live WhatsApp/SMS provider adapter, live Gemini model/pricing/privacy confirmation, webhook signing contract verification, and live Supabase migration/deployment.
