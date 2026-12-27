# Phase 3.5 — API, Dashboard Backend & Integration Design

## 1. Auth & RBAC (`backend/app/core/auth.py`)
- Fail-closed HMAC-SHA256 compact bearer token verification (`hmac.compare_digest`, expiry, tenant UUID, role).
- Secret loaded via `OPERATOR_AUTH_SECRET` (`>= 16` chars); zero hardcoded production secrets, zero external JWT dependency.
- Roles: `ADMIN`, `MANAGER`, `OPERATOR`.
  - `ADMIN` / `MANAGER`: full permissions including `RESOLVE_UNKNOWN`, `RELEASE_TAKEOVER`, and `VIEW_SUPPRESSIONS`.
  - `OPERATOR`: `VIEW_SHIPMENTS`, `VIEW_CONVERSATIONS`, `VIEW_METRICS`, `TAKEOVER`, `REPLY`.
- All queries scope strictly to `principal.tenant_id` (cross-tenant IDs return `404` — prevents IDOR).

## 2. Exact API Routes
- **Evaluator (exact assessment contracts):**
  - `POST /api/eval/conversations` (`{awb, tms_api_key}` → `{conversation_id, messages:[{text}]}`)
  - `POST /api/eval/conversations/{conversation_id}/messages` (`{text}` → `{messages:[{text}]}`)
- **Operator & Webhook (`/api/v1/...`):**
  - `GET /api/v1/shipments`, `GET /api/v1/shipments/{awb}`, `GET /api/v1/shipments/{awb}/timeline`
  - `GET /api/v1/conversations`, `GET /api/v1/conversations/{id}`, `POST /api/v1/conversations/{id}/takeover`, `POST /api/v1/conversations/{id}/release`, `POST /api/v1/conversations/{id}/messages`
  - `POST /api/v1/actions/{action_request_id}/resolve-unknown` (`MANAGER`/`ADMIN` only)
  - `GET /api/v1/suppressions` (`MANAGER`/`ADMIN` only)
  - `POST /api/v1/webhooks/tms` (signature verification `[UNVERIFIED]` in live TMS contract — returns `signature_verified: false` honestly!)
  - `GET /api/v1/metrics` (`is_eval=False` only)
