# Phase 5.3D-R2 — Eval Viewer Security Patch Report

**Date:** 2026-12-27  
**Repository:** `D:/projects/FDE/dellivery-ndr-rescue`  
**Status:** **`PATCHED & VERIFIED (READY FOR DEPLOYMENT)`**  
**Scope:** Targeted security remediation for the global `Sandbox / Eval Chats` viewer (`GET /api/v1/ops/eval-conversations` and `GET /api/v1/ops/eval-conversations/{conversation_id}`). Zero new product features, zero DB migrations, zero cloud deployments, zero live TMS writes.

---

## 1. Confirmed Findings Fixed

| Finding | Previous Behavior | Patched Behavior |
| --- | --- | --- |
| **Authorization gap on global eval viewer** | Both `GET /api/v1/ops/eval-conversations` and `GET /api/v1/ops/eval-conversations/{conversation_id}` required only `Permission.MANAGE_OPERATORS` (any tenant `ADMIN`), yet queried `is_eval=true` conversations globally across eval tenants. | Added explicit platform-level config `EVAL_VIEWER_OPERATOR_IDS` (comma-separated operator UUIDs, default empty `""`). Added `require_platform_eval_viewer` requiring **both** `Permission.MANAGE_OPERATORS` **and** canonical operator UUID membership in the allowlist. Fails closed (`403`, `code="eval_viewer_forbidden"`) when empty, invalid, or malformed (even if one UUID is valid alongside a malformed token). Never trusts client-supplied `tenant_id`. |
| **Unsafe `body_raw` fallback & partial masking** | `_safe_sandbox_preview_text()` only masked phones/emails, and `get_eval_conversation_detail` fell back to `body_raw` when `body_redacted` was missing or empty. | Removed `_safe_sandbox_preview_text()`, `_SANDBOX_PHONE_RE`, `_SANDBOX_EMAIL_RE`, and all `body_raw` fallbacks. Detail responses return `body_redacted` only when non-empty; missing or whitespace-only values strictly return `"[Message redacted]"`. |
| **Unredacted `courier_remark` exposure** | Both list and detail eval-viewer payloads returned raw `ndr_events.courier_remark`. | Removed `courier_remark` from both eval-viewer response schemas, SQL queries, and frontend UI components. Preserved strictly debugging-safe fields (`id`, `awb`, `brand_name`, `ndr_reason_code`, `attempt_no`, `payment_mode`, `city`, `pincode_masked`, `state`, `owner`, `detected_language`, `started_at`, `updated_at`, non-PII action summaries, and strictly redacted messages). |

---

## 2. Exact Files Changed

### Backend
- `backend/app/core/config.py` — added `eval_viewer_operator_ids: str = ""` and fail-closed `eval_viewer_operator_ids_set` UUID parser.
- `backend/app/api/v1/ops.py` — added `require_platform_eval_viewer` (applied to both list & detail routes), removed `_safe_sandbox_preview_text()` / `body_raw` fallback / `courier_remark`, enforced `"[Message redacted]"` placeholder when `body_redacted` is missing/blank.
- `backend/tests/test_phase5_3d_r2_eval_viewer_security_postgres.py` — new focused PostgreSQL 18 security regression suite (synthetic fixtures only, cleaned up in `finally`).

### Frontend
- `frontend/src/lib/api/ops.ts` — removed `courier_remark` from eval-viewer types.
- `frontend/src/components/operations/eval-conversations-viewer.tsx` — removed `courier_remark`, updated isolation banner and `403` error copy to explain platform-level `EVAL_VIEWER_OPERATOR_IDS` authorization.
- `frontend/src/components/operations/eval-conversation-detail.tsx` — removed `courier_remark`, updated read-only banner, transcript description, and `403` error copy.

### Config & Documentation
- `.env.example` — documented `EVAL_VIEWER_OPERATOR_IDS=`.
- `backend/.env.example` — documented `EVAL_VIEWER_OPERATOR_IDS=`.
- `render.yaml` — added `EVAL_VIEWER_OPERATOR_IDS` (`sync: false`, leave empty to fail closed).
- `docs/PHASE_5_3_DEPLOYMENT_COMPLETED.md` — documented platform-level `EVAL_VIEWER_OPERATOR_IDS`.
- `docs/SUBMISSION_AND_DEMO_GUIDE.md` — documented platform-level `EVAL_VIEWER_OPERATOR_IDS`.
- `docs/PHASE_5_3D_R2_EVAL_VIEWER_SECURITY_REPORT.md` — this report.

---

## 3. Unchanged Guarantees

- Live conversation redaction (`GET /api/v1/conversations/*`) remains untouched (`body_redacted` only).
- Verbatim evaluator API contracts (`POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`) remain unchanged and verified by test.
- Live analytics (`/api/v1/metrics/overview`), shipments (`/api/v1/shipments`), conversations (`/api/v1/conversations`), and actions (`/api/v1/actions`) remain strictly isolated from `is_eval=true` records.
- Both eval-viewer endpoints emit `Cache-Control: private, no-store`.
- No database migrations introduced (`alembic check` clean).

---

## 4. Verification Results

> **Scope note:** The full backend test suite was **not** re-run in this patch turn. Only the targeted verification checks listed below were executed.

| Check | Result | Exit Code |
| --- | --- | :---: |
| `alembic check` (PostgreSQL 18.4) | `No new upgrade operations detected.` | `0` |
| Focused PostgreSQL 18 backend tests (`test_phase5_3d_r2_eval_viewer_security_postgres.py`, `test_auth_rbac_csrf_postgres.py`, `test_api_phase3_postgres.py`, `test_phase4_5b_read_api_hardening_postgres.py`, `test_phase5_3_deploy_config.py`) | **`20 passed, 2 warnings, 0 failed`** | `0` |
| Frontend `npm run typecheck` | Clean | `0` |
| Frontend `npm run lint` | `No ESLint warnings or errors` *(Next.js 16 deprecation notice)* | `0` |
| Frontend unit tests (`node --test tests/*.test.cjs`) | **`62 passed, 0 failed`** (24 suites) | `0` |
| Frontend production build (`npm run build`) | **`12/12 routes built cleanly`** | `0` |

### All 10 Required Security Test Assertions Verified
1. Unauthenticated requests rejected (`401`) on both list & detail.
2. Ordinary `OPERATOR` and `MANAGER` roles rejected (`403`), even if an `OPERATOR` UUID appears in the allowlist.
3. Tenant `ADMIN` without `EVAL_VIEWER_OPERATOR_IDS` membership rejected (`403`), including empty allowlist, malformed allowlist (`"good-uuid,not-a-valid-uuid"`), and client-supplied `?tenant_id=<eval_tid>`.
4. Authorized platform operator (`MANAGE_OPERATORS` + UUID in allowlist, case-insensitive) lists eval sessions (`200`, `Cache-Control: private, no-store`).
5. Authorized platform operator opens eval conversation detail (`200`, `Cache-Control: private, no-store`).
6. Viewer returns strictly `is_eval=true` sessions (live AWB absent from list and returns `404` on detail).
7. Synthetic phone, email, street address, customer name, unredacted `courier_remark`, and `eval_tms_key_enc` never appear in list or detail responses.
8. Missing (`None`) and whitespace-only `body_redacted` never fall back to `body_raw` for either customer or AI messages (strictly returns `"[Message redacted]"`).
9. Live `/api/v1/metrics/overview`, `/api/v1/shipments`, `/api/v1/conversations`, and `/api/v1/actions` exclude eval records.
10. Verbatim `POST /api/eval/*` request/response schema field sets remain unchanged.

---

## 5. Deployment Note for `EVAL_VIEWER_OPERATOR_IDS`

- `EVAL_VIEWER_OPERATOR_IDS` is **platform-level authorization**, NOT ordinary tenant `ADMIN` access.
- Leave it **empty** in environments where global eval-viewer access is not explicitly needed (fails closed with HTTP `403`).
- When enabling it for an evaluator/platform owner on Render, set it strictly to the exact comma-separated operator UUID(s) from the `operators` table.
