# Phase 5.3 — Deployment Audit, Blocker Fixes & Manual Rollout Package

**Date:** 2026-12-26  
**Status:** **`NOT YET DEPLOYED — READY FOR MANUAL DEPLOYMENT`**  
**Public Frontend URL:** `NOT DEPLOYED` *(no Vercel CLI/account or Git remote available in this environment)*  
**Public Backend URL:** `NOT DEPLOYED` *(no Render CLI/account or Git remote available in this environment)*  
**Worker Deployment Status:** **INTENTIONALLY BLOCKED** in `staging`/`production` (`exit 1`) while **`GAP-04`** (real WhatsApp/SMS adapter) and **`GAP-05`** (per-tenant TMS credential vault resolver) remain unresolved. Assessment `/api/eval/*` runs synchronously inside FastAPI.

> **Honesty notice:** This workspace is **not** a Git repository, and `vercel`, `render`, `supabase`, and `gh` CLIs are **not installed** here (no connected deployment plugins/accounts either). Zero live cloud deployments or live database mutations were performed, and no public URLs are claimed.

---

## 1. Phase A — Deployment Audit Summary

| Component | Build / Start Command | Health / Notes |
| --- | --- | --- |
| **Frontend (Vercel, Root `frontend/`)** | Install: `npm ci` · Build: `npm run build` · Start: managed by Vercel (`npm run start`) | 8 routes built cleanly (`/` `/chat` `/login` `/shipments` `/shipments/[awb]` `/conversations` `/conversations/[id]` `/_not-found`). |
| **Backend API (Render Docker, Root `backend/`)** | Dockerfile: `./Dockerfile` (`python:3.12-slim`) · Start: `exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'` | Liveness: `GET /health` · Readiness: `GET /ready` (configured in `render.yaml`) and `GET /api/v1/ready`. |
| **Background Worker** | `python -m app.workers` | Intentionally fails closed (`exit 1`) in `staging`/`production` until `GAP-04` and `GAP-05` are implemented. |
| **Database (Supabase PostgreSQL)** | Direct URL (`port 5432`) for `cd backend && alembic upgrade head` (`20261222_0001` → `20261226_0007`) · Pooler URL (`port 6543`) for runtime API | Set `DB_USE_TRANSACTION_POOLER=true` on port `6543` and apply `ALTER ROLE <app_role> SET statement_timeout = '15s';`. |

### Exact Evaluator Contracts Verified (Unchanged)
- `POST /api/eval/conversations`:
  - Request: `{"awb": str, "tms_api_key": SecretStr}`
  - Response: `{"conversation_id": UUID, "messages": [{"text": str}]}`
- `POST /api/eval/conversations/{conversation_id}/messages`:
  - Request: `{"text": str}`
  - Response: `{"messages": [{"text": str}]}`
- Public `/chat` uses `credentials: "omit"`, keeps `tms_api_key` strictly in memory, never sends operator cookies or CSRF headers, and never stores keys in browser storage or URLs.

---

## 2. Phase B — Deployment Blockers Fixed Locally

| File | Blocker Found | Fix Applied |
| --- | --- | --- |
| `backend/Dockerfile` | Uvicorn lacked `--proxy-headers`, so behind Render's TLS reverse proxy `request.client.host` collapsed to the proxy IP (breaking per-IP rate limiting) and `request.url.scheme` appeared as `http`. | Added `--proxy-headers --forwarded-allow-ips='*'` to Uvicorn startup `CMD`. |
| `backend/app/core/config.py` | `session_cookie_samesite="none"` was permitted even when `effective_session_cookie_secure` was `False` (browsers reject `SameSite=None` without `Secure`). | Added validation rejecting `session_cookie_samesite == "none"` when `not effective_session_cookie_secure`. |
| `render.yaml` | `SESSION_COOKIE_SAMESITE` was unset, defaulting to `"lax"`, which blocks operator session cookies on direct cross-origin `*.vercel.app` ↔ `*.onrender.com` `fetch()` calls. | Explicitly set `SESSION_COOKIE_SAMESITE: "none"` (with comment to switch to `"lax"` if using a shared parent custom domain or Vercel `/api/*` rewrite proxy). |
| `frontend/src/lib/config/env.ts` | Production builds silently fell back to `http://localhost:8000` when `NEXT_PUBLIC_API_BASE_URL` was omitted or malformed. | Kept `http://localhost:8000` default strictly for non-production; production builds mark `apiBaseUrlValid = false` and `apiBaseUrl = ""` when missing/invalid. |
| `backend/tests/test_phase5_3_deploy_config.py` | No focused test covering `SameSite=None` + `Secure` validation, cross-origin `Set-Cookie` attributes, wildcard CORS rejection, or exact eval schema fields. | Added 4 unit tests verifying all of the above. |

---

## 3. Required Environment Variable Names (Values Never Printed)

### Backend API (Render Web Service)
- `APP_ENV` (`production`)
- `DATABASE_URL` (Supabase Supavisor pooler URL on port `6543`)
- `DB_USE_TRANSACTION_POOLER` (`true`)
- `WORKER_REQUIRED_FOR_READINESS` (`false`)
- `ALLOW_UNVERIFIED_WEBHOOKS` (`false`)
- `SESSION_COOKIE_SECURE` (`true`)
- `SESSION_COOKIE_SAMESITE` (`none` for `*.vercel.app` ↔ `*.onrender.com`; `lax` for same-site domain/proxy)
- `CORS_ORIGINS` (exact HTTPS Vercel production origin, no `*`, no trailing slash)
- `OPERATOR_AUTH_SECRET` (`>= 16` chars CSPRNG)
- `PII_ENCRYPTION_KEY` (base64url-encoded 32-byte key) & `PII_ENCRYPTION_KEY_VERSION` (`v1`)
- `PHONE_HMAC_PEPPER` (`>= 16` chars; recommend 32+ random bytes) & `PHONE_HMAC_PEPPER_VERSION` (`v1`)
- `AI_ENABLED` (`true` or `false`)
- `GEMINI_API_KEY` & `GEMINI_MODEL` (required when `AI_ENABLED=true`)
- Optional: `TMS_BASE_URL` (defaults to `https://d2fx6o52qv8n2b.cloudfront.net`), `LOG_LEVEL` (`INFO`), `PII_ENCRYPTION_PREVIOUS_KEYS`, `PHONE_HMAC_PREVIOUS_PEPPERS`, DB pool/timeout overrides.
- Eval viewer (`GET /api/v1/ops/eval-conversations*`) requires `MANAGE_OPERATORS` (`ADMIN` role) directly with strictly redacted transcripts (no `body_raw` fallback, no `courier_remark`). *(For multi-tenant production, restrict global eval access to a dedicated platform-admin allowlist.)*

### Frontend (Vercel)
- `NEXT_PUBLIC_API_BASE_URL` (exact HTTPS Render backend URL, baked at build time — must be set before building!)

---

## 4. Local Pre-Deployment Verification Results

| Check | Exact Command | Result | Exit Code |
| --- | --- | --- | :---: |
| Backend deploy/hardening/security tests | `pytest tests/test_phase5_3_deploy_config.py tests/test_phase4_7b_hardening.py tests/test_phase4_7b_r2_worker_security.py tests/test_phase4_7b_r3_gap05_boundary.py tests/test_health.py tests/test_security.py -q --tb=short -o addopts=""` | **`42 passed, 1 warning in 13.51s`** | `0` |
| Frontend typecheck | `npm run typecheck` | Clean | `0` |
| Frontend lint | `npm run lint` | `No ESLint warnings or errors` | `0` |
| Frontend unit/API tests | `npx tsc -p tsconfig.test.json && node --require ./tests/register-alias.cjs --test tests/*.test.cjs` | **`57/57 passed` (22 suites)** | `0` |
| Frontend production build | `NEXT_PUBLIC_API_BASE_URL=https://dellivery-ndr-rescue-api.onrender.com npm run build` | **`8/8 routes built cleanly`** | `0` |

*(Backend `5.2B-R3` full PostgreSQL 18.4 regression was already verified clean at `738 passed, 10 warnings in 49.85s` and `alembic check` clean in the preceding turn.)*

---

## 5. Manual Steps Required to Go Live

1. **Initialize Git & push to a private repository** (GitHub/GitLab — verify `.env`, `backend/.env`, `frontend/.env.local`, `data/private/`, and `exports/` remain ignored!).
2. **Supabase PostgreSQL:**
   - Using the **direct** connection URL (`port 5432`): run `cd backend && alembic upgrade head`.
   - Execute `ALTER ROLE <app_role> SET statement_timeout = '15s';`.
   - Provision initial `ADMIN` operator via `backend/scripts/provision_operator.py`.
3. **Render Web Service (API only — do NOT create a worker service yet):**
   - Deploy from `render.yaml` (or Docker service with Root `backend/`, Dockerfile `./Dockerfile`, Health Check `/ready`).
   - Set all secret environment variables listed in Section 3. Leave `CORS_ORIGINS` updated once the exact Vercel URL is assigned (then redeploy/restart).
4. **Vercel Frontend:**
   - Import the repo with Root Directory `frontend/`.
   - Set `NEXT_PUBLIC_API_BASE_URL` to the actual `https://<api>.onrender.com` URL and deploy.
   - Update Render's `CORS_ORIGINS` to the exact `https://<app>.vercel.app` origin (no trailing slash).
5. **Post-Deployment Verification (Phase D):**
   - Check `GET https://<api>/health` → `200`, `GET https://<api>/ready` → `200 {"status":"ready","database_reachable":true,"worker_required":false}`.
   - Open `https://<web>/chat` in Incognito and verify render + `/api/eval/*` CORS preflight.
   - Open `https://<web>/login` in Incognito, sign in with the provisioned `ADMIN` operator, confirm session cookie persistence across reload (`/api/v1/auth/me` → `200`), and verify tenant isolation.
   - Note browser third-party cookie behavior: if Safari/Chrome blocks `SameSite=None` cookies across `*.vercel.app` and `*.onrender.com`, switch to a shared parent custom domain (`ops.<domain>` + `api.<domain>`) or add a Next.js rewrite proxy for `/api/*`, then set `SESSION_COOKIE_SAMESITE=lax`.

---

## 6. Remaining Blockers

- **External deployment access:** No Git remote, Vercel CLI/token, Render CLI/token, or Supabase CLI/token present in this environment.
- **Background worker (`GAP-04` & `GAP-05`):** Intentionally blocked in `staging`/`production` until a real messaging provider adapter and per-tenant TMS credential vault resolver are implemented.
- **Payment completion confirmation:** No verified TMS contract yet (`payment_completed_verified` stays `False`).
- **Third-party cookies:** Cross-eTLD+1 `SameSite=None; Secure` cookies can be restricted by privacy-strict browsers; custom domain or Vercel proxy is the durable fix.
