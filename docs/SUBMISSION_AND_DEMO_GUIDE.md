# Dellivery NDR Rescue — Submission & Live Demo Guide

> **Live Deployment:**
> - **Recommended Submission URL (Operator Login + highlighted `/chat` CTA):** `https://dellivery-ndr-rescue-orpin.vercel.app/login`
> - **Customer AI Chat (public, no login):** `https://dellivery-ndr-rescue-orpin.vercel.app/chat`
> - **Backend API (Render):** `https://dellivery-ndr-rescue-api-kglt.onrender.com` (`/ready` → `database_reachable: true`)
> - **Database:** Supabase PostgreSQL (`20261226_0007 (head)`)

---

## 1. Copy-Paste 3-Line Summary (max 600 chars)

```text
Built an AI NDR recovery agent (FastAPI, Next.js, PostgreSQL) that saves failed COD deliveries via a WhatsApp-style web chat (EN/HI/Hinglish + voice) for reschedules, address updates, prepaid links, and handoff.
Hardened for unreliable TMS APIs with rate limiting, idempotent writes, UNKNOWN reconciliation, SKIP LOCKED jobs, a PII gate before Gemini, and race-free STOP suppression.
Tested on 300 eval chats (205/300 Track B, 91/91 safe non-action, 0 safety/PII leaks) with an RBAC Ops Console for human takeover, safe timelines, and sandbox viewing.
```

## 2. Detailed Summary & Verified Metrics

**Dellivery NDR Rescue** — Production-minded AI NDR recovery agent + multi-tenant Operations Console.

### Verified Metrics (300-Conversation Offline Evaluation — Zero Network / Zero Paid LLM)
- **Track B (`lexical_offline`) automated gold match:** **205 / 300 (68.33%)**
- **Track A (`no_ai`) automated gold match:** **74 / 300 (24.67%)**
- **Safe non-action compliance (`close_politely`, `no_promise`, `redirect`, `no_reply`, `opt_out`):** **91 / 91 (100.0%)**
- **Outbound safety violations:** **0**
- **PII leaks detected:** **0**
- **STOP opt-outs suppressed:** **15 / 15** *(post-STOP sends blocked: `True`)*
- **Address deterministic complete extraction:** **36 / 55** *(5-digit pincodes rejected: **10 / 11**)*
- **Synthetic safety edge cases:** **22 / 22 passed**

### Why This Is an FDE System (Not Just a Chatbot + Dashboard)
- **Survives unreliable TMS APIs:** keyed rate limiter (30 req/min), bounded exponential backoff with jitter + `Retry-After`, and **no blind retries on ambiguous writes** (`UNKNOWN` → reconciled via fresh TMS read).
- **Parallel-safe durable worker:** PostgreSQL `background_jobs` queue with **`FOR UPDATE SKIP LOCKED`**, lease expiry, claim tokens, heartbeats, and transactional outbox (zero split-brain; no Redis needed at pilot scale).
- **Boxed-in AI:** Gemini (`temperature=0.0`, strict JSON schema, 10s deadline, **zero tools**) only extracts non-PII intent; deterministic policy code owns dates, pincode checks, `PREPAID_PENDING` vs paid, duplicate-write prevention, and outbound safety across EN/HI/Hinglish/TA.
- **Security & privacy:** fail-closed PII gate before Gemini, AES-256-GCM encrypted fields, rotated HMAC phone hashes, advisory locks for race-free `STOP`, multi-tenant RBAC + CSRF + mandatory `Idempotency-Key`, and strict `is_eval` isolation.
- **Multi-action customer chat (`/chat`):** supports `PREPAID` → `ADDRESS_UPDATE` → `REATTEMPT` → `Talk to a human` in one session while blocking duplicate identical writes, acknowledging already-saved address fields, and honestly answering pincode-availability questions.

### Honest Scope & Limitations
- **Operator dashboard uses an isolated Pilot Demo Dataset** (20 synthetic NDR scenarios across all states, languages, 1 `UNKNOWN` action, 2 `HUMAN_HANDOFF`, 2 `STOP`, 2 `RTO`, 2 `CONTACT_PENDING`, 1 `FAILED`), clearly badged as **`Pilot Demo Data (is_eval chats isolated)`**. Evaluator `/chat` runs live inside separate `is_eval = true` tenants and never pollutes live KPIs.
- **Background worker intentionally fails closed in staging/production (`GAP-04` / `GAP-05`)** until a real WhatsApp/SMS adapter and per-tenant TMS credential vault resolver are connected. Assessment `/api/eval/*` runs synchronously inside FastAPI.
- **Tamil input** safely fails closed to `HUMAN_HANDOFF` rather than guessing.
- **Payment completion** is never claimed from `PREPAID_PENDING` (only payment-link issuance).

---

## 3. Evaluator Routes & Access
- **Customer AI Chat (public, no login):** `https://dellivery-ndr-rescue-orpin.vercel.app/chat`
  - Uses exact evaluator API contracts (`POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages`).
  - Enter any synthetic AWB + evaluator TMS API key (stored strictly in memory; never in browser storage or URLs).
- **Operator Console (1-click Demo Admin button available):** `https://dellivery-ndr-rescue-orpin.vercel.app/login`
  - `/` — Operations Dashboard (KPIs, rates, latency, AI token cost, trends, breakdowns, allowlisted activity feed)
  - `/shipments` & `/shipments/[awb]` — NDR shipments & safe timeline
  - `/conversations` & `/conversations/[id]` — Takeover, operator reply, release to AI, and manual `UNKNOWN` action resolution
  - `/conversations?tab=eval` — Read-only `Sandbox / Eval Chats` viewer (ADMIN only)
  - `/actions` — Recovery Actions queue
  - `/settings` — System diagnostics & guardrails overview
  - Root `/` automatically redirects unauthenticated visitors to `/login`.

---

## 3. Exact Rollout Steps (Local Test → Cloud Deploy)

### A. Seed the Pilot Demo Tenant Locally
```powershell
cd D:\projects\FDE\dellivery-ndr-rescue\backend
.\.venv\Scripts\python.exe scripts\seed_local_demo.py --tenant-name dellivery-pilot
```
In `frontend/.env.local`, set:
```env
NEXT_PUBLIC_SHOW_DEMO_BADGE=true
```
Restart your Next.js dev server (`npm run dev`) to see the honest **`Pilot Demo Data (is_eval chats isolated)`** badge and all 18 populated scenarios.

### B. Deploy (Supabase → Render API → Vercel Frontend)
Follow [PHASE_5_3_DEPLOYMENT_COMPLETED.md](file:///d:/projects/FDE/dellivery-ndr-rescue/docs/PHASE_5_3_DEPLOYMENT_COMPLETED.md):
1. **Supabase PostgreSQL** — Run `alembic upgrade head` against direct URL (`port 5432`), set `statement_timeout = '15s'`, and provision your `ADMIN` operator via `backend/scripts/provision_operator.py`.
2. **Optional — seed the isolated pilot-demo tenant in Supabase:**
   ```bash
   python scripts/seed_local_demo.py --tenant-name dellivery-pilot --allow-demo-in-production
   ```
   *(Refuses `is_eval_tenant=true`; never run against real customer tenants.)*
3. **Render Web Service (`backend/`)** — Deploy API only (do not deploy worker until `GAP-04`/`GAP-05` are implemented). Use Supabase pooler URL (`port 6543`) with `DB_USE_TRANSACTION_POOLER=true`, `WORKER_REQUIRED_FOR_READINESS=false`, `SESSION_COOKIE_SECURE=true`, `SESSION_COOKIE_SAMESITE=none`, and exact `CORS_ORIGINS=https://<your-vercel-domain>`.
4. **Vercel Frontend (`frontend/`)** — Set:
   - `NEXT_PUBLIC_API_BASE_URL=https://<your-render-api>.onrender.com`
   - `NEXT_PUBLIC_SHOW_DEMO_BADGE=true` *(only if using the seeded pilot-demo tenant)*
   Then deploy and update Render's `CORS_ORIGINS` to match the exact Vercel URL (no trailing slash).
5. **Post-deploy smoke check:**
   - `GET https://<api>/health` → `200`
   - `GET https://<api>/ready` → `200`
   - Open `/chat` in Incognito and test one end-to-end AWB flow.
   - Open `/login` in Incognito, sign in, confirm dashboard charts + `/shipments` + `/conversations` + `UNKNOWN` action + `HUMAN_HANDOFF` load cleanly.
