# Phase 4.7C — Assessment Deployment Compatibility Analysis

**Date:** 2026-12-26  
**Latest Verified Code Baseline:** Phase 4.7C *(pending independent review)*

---

## 1. Key Distinction: Assessment Website-Chat vs Multi-Tenant Production

The assessment explicitly allows **"a WhatsApp-style web chat you build"** — therefore a real WhatsApp Business API integration (Meta Cloud API, Twilio, Telegram, Gupshup) is **NOT mandatory** for tomorrow's assessment deployment.

| Dimension | A. Assessment Website-Chat Deployment | B. Full Multi-Tenant Production Deployment |
| --- | --- | --- |
| **Customer channel** | Built-in web chat calling `/api/eval/*` (exact evaluator contracts) | Real external WhatsApp/messaging provider (`GAP-04`, deferred) |
| **TMS credentials** | Evaluator supplies `tms_api_key` per request (`POST /api/eval/conversations`); encrypted in memory/DB with `PIIEnvelopeCipher` (`aad=f"{tenant_id}:eval_tms_key_enc"`) and purged after retention TTL | Per-tenant credential vault resolver over `Tenant.tms_api_key_ref` (`GAP-05`, **OPEN**) |
| **Autonomous background worker required?** | **NO** — `/api/eval/conversations` and `/api/eval/conversations/{id}/messages` execute **synchronously** inside FastAPI (incl. real TMS reads/writes & semantic verification) before returning | **YES** — requires scheduled `GET /v1/ndr` poller, async reminders, and outbox dispatcher |
| **API readiness (`GET /ready`)** | Returns **`200 ready`** with `worker_required_for_readiness=false` (default) and honestly reports `worker_heartbeat_fresh=null` when no worker runs | Set `WORKER_REQUIRED_FOR_READINESS=true` so `/ready` returns `503` if worker heartbeat is missing or stale |
| **Production worker startup gate** | **Still blocked** (`exit 1` in `staging`/`production` while `GAP-04` and `GAP-05` remain open) — **zero security gates removed!** | Unblocked only after `GAP-04` & `GAP-05` are implemented and verified |

---

## 2. Exact Assessment Flow & Endpoints

1. **Create conversation:** `POST /api/eval/conversations`
   - Request: `{"awb":"...","tms_api_key":"..."}` *(no operator auth; protected by generous IP rate limit `EVAL_CREATE_RATE_LIMIT_IP_MAX=60/60s`)*
   - Calls real `GET /v1/ndr` using caller's `tms_api_key`, creates/reuses isolated `eval-<sha256>` tenant (`is_eval=true`), encrypts key, generates greeting, returns `{"conversation_id":"...","messages":[{"text":"..."}]}`.
2. **Send customer turn:** `POST /api/eval/conversations/{id}/messages`
   - Request: `{"text":"..."}` *(no operator auth; protected by generous IP rate limit `EVAL_MESSAGE_RATE_LIMIT_IP_MAX=120/60s`)*
   - Executes `STOP` check → human takeover check → `tenants.automation_enabled` kill switch → fail-closed PII gate → Gemini structured extraction → deterministic policy planner → real idempotent TMS write & verification **synchronously** before returning `{"messages":[{"text":"..."}]}`.
3. **Operator Console (Next.js):**
   - `/login` (`scrypt` + `HttpOnly` cookie + CSRF + PG-backed IP/email rate limit)
   - `/` (Dashboard), `/shipments`, `/shipments/[awb]`, `/conversations`, `/conversations/[id]` (takeover, release, mandatory `Idempotency-Key` replies, manual `UNKNOWN` resolution)
   - `/api/v1/ops/observability` (`VIEW_METRICS` required, `Cache-Control: private, no-store`)
   - `/health` (DB-free liveness), `/ready` & `/api/v1/ready` (DB + honest worker heartbeat readiness)

---

## 3. Production Security Gates That Remain Active (Unweakened)

- `POST /api/v1/webhooks/tms` remains disabled (`503`) by default and forbidden in `staging`/`production` (`GAP-01`).
- `python -m app.workers`, `run_worker_daemon()`, and `build_background_worker()` remain unconditionally fail-closed (`exit 1` / `WorkerConfigurationError`) in `staging`/`production` while `GAP-04` and `GAP-05` remain open (`GAP-03`, `GAP-05`).
- `FakeMessageDispatcher`, `LocalNoOpDispatcher`, `None` dispatchers, and `worker_factory` remain rejected in `staging`/`production`.
- `SESSION_COOKIE_SECURE=false` remains forbidden when `APP_ENV=production`.
- `/docs`, `/redoc`, and `/openapi.json` remain disabled when `APP_ENV=production`.
- All 8 sensitive API prefixes (`/api/v1/{shipments,conversations,actions,auth,operators,suppressions,ops}` and `/api/eval`) emit `Cache-Control: private, no-store`.
- `STOP` suppression always executes **before** the automation kill switch and **before** Gemini.

---

## 4. Required Environment Configuration Before Deploying the Assessment API

- `APP_ENV=production`
- `DATABASE_URL` (Supabase PostgreSQL; set `DB_USE_TRANSACTION_POOLER=true` for port `6543` and configure DB-role `ALTER ROLE <app_role> SET statement_timeout = '15s';`)
- `PII_ENCRYPTION_KEY`, `PII_ENCRYPTION_KEY_VERSION` (+ optional `PII_ENCRYPTION_PREVIOUS_KEYS`)
- `PHONE_HMAC_PEPPER`, `PHONE_HMAC_PEPPER_VERSION` (+ optional `PHONE_HMAC_PREVIOUS_PEPPERS`)
- `OPERATOR_AUTH_SECRET` (`>= 16` chars)
- `CORS_ORIGINS` (exact HTTPS Vercel frontend origin; no `*`)
- `AI_ENABLED=true`, `GEMINI_API_KEY`, `GEMINI_MODEL` *(paid-tier DPA recommended before customer traffic)*
- `WORKER_REQUIRED_FOR_READINESS=false` *(assessment API mode without autonomous worker)*
- `ALLOW_UNVERIFIED_WEBHOOKS=false`

---

## 5. Honest Remaining Blockers & Frontend Chat UI Status

1. **Public customer-facing `/chat` page is now IMPLEMENTED & LOCALLY TESTED (Phase 4.7C-R1):** `frontend/src/app/chat/page.tsx` + `frontend/src/components/chat/customer-chat.tsx` call `/api/eval/*` directly with `credentials: "omit"` and in-memory-only TMS key handling. *(Live TMS sandbox verification through `/chat` remains `NOT VERIFIED` until tested with an evaluator-authorized key.)*
2. **Deployment artifacts prepared, NOT yet deployed:** `backend/Dockerfile`, `backend/.dockerignore`, `render.yaml`, and `frontend/vercel.json` exist; live Supabase provisioning (`0001`–`0007`), append-only DB grants, Render API, and Vercel frontend deployment remain pending operator execution (`GAP-06` partial / `GAP-07` open).
3. **Autonomous background worker in `staging`/`production`:** Intentionally blocked until `GAP-04` and `GAP-05` are implemented.
4. **Live Supavisor (`port 6543`) & POSIX `SIGTERM` drain:** Not yet verified in a live Linux staging container (`GAP-03` / `GAP-07` / `GAP-11`).
