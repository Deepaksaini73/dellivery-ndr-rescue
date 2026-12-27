# Phase 4.7C-R1 — Assessment Deployment Guide

**Date:** 2026-12-26 · **Architecture:** Vercel (`frontend/`) + Render API (`backend/Dockerfile`, **no worker service**) + Supabase PostgreSQL

---

## 1. Minimum Required Services

1. **Supabase PostgreSQL** (Database only — no Redis)
2. **Render Web Service** (FastAPI API from `backend/Dockerfile`; health check `/ready`)
3. **Vercel** (Next.js App Router from `frontend/` using `frontend/vercel.json`)

> **Important:** Do **not** deploy a separate background worker service in `staging`/`production` while `GAP-04` and `GAP-05` remain unresolved (startup intentionally exits `1`). The assessment website-chat `/api/eval/*` flow executes **synchronously** inside FastAPI.

---

## 2. Step-by-Step Deployment Procedure

### Step 1 — Database (Supabase)
1. Provision a Supabase PostgreSQL project.
2. Copy the **Direct** connection URL (port `5432`) for running migrations and the **Supavisor transaction pooler** URL (port `6543`) for runtime API traffic.
3. Run Alembic migrations from `backend/`:
   ```powershell
   $env:DATABASE_URL="postgresql+psycopg://USER:PASS@HOST:5432/postgres"
   alembic upgrade head
   ```
4. Apply DB-role statement timeout for Supavisor transaction pooling:
   ```sql
   ALTER ROLE <app_role> SET statement_timeout = '15s';
   ```
5. Provision the first `ADMIN` operator account (via `backend/scripts/provision_operator.py`).

### Step 2 — Backend API (Render via `render.yaml`)
Create a Render Blueprint / Docker Web Service pointing at `backend/Dockerfile` with `healthCheckPath: /ready`, and configure these environment variables (**never commit real values**):

| Variable | Value / Notes |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | Supabase pooler URL (`postgresql+psycopg://...`:6543/postgres) |
| `DB_USE_TRANSACTION_POOLER` | `true` (when using port `6543`) |
| `WORKER_REQUIRED_FOR_READINESS` | `false` *(keeps assessment API `200 ready` without a worker)* |
| `ALLOW_UNVERIFIED_WEBHOOKS` | `false` |
| `SESSION_COOKIE_SECURE` | `true` |
| `CORS_ORIGINS` | Exact HTTPS Vercel origin (e.g. `https://your-app.vercel.app`, no `*`) |
| `OPERATOR_AUTH_SECRET` | Random secret `>= 16` chars |
| `PII_ENCRYPTION_KEY` / `PII_ENCRYPTION_KEY_VERSION` | 32-byte URL-safe base64 key / `v1` |
| `PHONE_HMAC_PEPPER` / `PHONE_HMAC_PEPPER_VERSION` | Random secret `>= 16` chars / `v1` |
| `AI_ENABLED` | `true` |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | Gemini API key & pinned Flash-tier model ID |

Verify after boot:
- `GET https://<api-host>/health` → `200 {"status":"ok",...}`
- `GET https://<api-host>/ready` → `200 {"status":"ready","database_reachable":true,"worker_heartbeat_fresh":null,"worker_required":false}`

### Step 3 — Frontend (Vercel)
Import `frontend/` in Vercel (picks up `frontend/vercel.json`) and set:
- `NEXT_PUBLIC_API_BASE_URL` = `https://<api-host>` *(must use HTTPS; baked at build time!)*

Verify in an **Incognito browser window**:
1. Open `https://<web-host>/chat` (no login required), test with an evaluator AWB + TMS key.
2. Open `https://<web-host>/` (redirects to `/login`), sign in with your provisioned operator account, inspect the conversation and dashboard.

---

## 3. Cookie / Cross-Origin Note

Because `HttpOnly` operator session cookies use `SameSite=Lax` by default, verify login cookie behavior when Vercel (`https://app.vercel.app`) and Render (`https://api.onrender.com`) are on different top-level domains. If cross-site cookies are blocked by the browser, use a custom subdomain under one parent domain (e.g. `ops.yourdomain.com` + `api.yourdomain.com`) or proxy `/api/*` through Vercel.
