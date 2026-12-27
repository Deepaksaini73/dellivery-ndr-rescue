# Dellivery NDR Rescue

> **AI-powered, safety-first delivery exception (NDR) recovery platform** built for Indian D2C brands — reaching customers on a WhatsApp-style multilingual chat (English, Hindi, Hinglish + voice input), enforcing deterministic logistics rules, surviving flaky TMS APIs, and giving operations teams a real-time console with audited human takeover.

![Dellivery NDR Rescue System Architecture](docs/images/architecture-overview.jpg)

## Live Deployment

| Service | Platform | Live URL | Status |
| --- | --- | --- | :---: |
| **Operations Console & Customer Chat** | Vercel (Next.js 15) | [`https://dellivery-ndr-rescue-orpin.vercel.app`](https://dellivery-ndr-rescue-orpin.vercel.app) | Live |
| **Customer AI Chat (Public)** | Vercel (`/chat`) | [`https://dellivery-ndr-rescue-orpin.vercel.app/chat`](https://dellivery-ndr-rescue-orpin.vercel.app/chat) | Live |
| **Operator Login (1-Click Demo Admin)** | Vercel (`/login`) | [`https://dellivery-ndr-rescue-orpin.vercel.app/login`](https://dellivery-ndr-rescue-orpin.vercel.app/login) | Live |
| **FastAPI Backend & Readiness** | Render (Docker) | [`https://dellivery-ndr-rescue-api-kglt.onrender.com/ready`](https://dellivery-ndr-rescue-api-kglt.onrender.com/ready) | Live (`database_reachable: true`) |
| **Database** | Supabase PostgreSQL | Managed (`alembic head: 20261226_0007`) | Live |

> *(Free-tier Render services may sleep when idle — the first request after sleep can take ~30–50s.)*

---

## Why This Is a Production-Minded FDE System (Not Just a Chatbot)

| Real-World Problem | How Dellivery NDR Rescue Solves It |
| --- | --- |
| **Flaky TMS APIs** (30 req/min, random `500`s, lost responses) | Keyed rolling rate limiter (`26 req/60s/key`), bounded retries with exponential backoff + jitter + `Retry-After`, and **no blind retries on ambiguous writes** (`UNKNOWN` → reconciled via fresh `GET /v1/shipments/{awb}`). |
| **Duplicate courier writes** | Immutable revisioned `action_requests`, canonical SHA-256 payload hashes, persistent `Idempotency-Key` headers, and per-`(ndr_event_id, action_type)` uniqueness (allowing multi-action flows like `PREPAID` → `ADDRESS_UPDATE` → `REATTEMPT` without duplicating identical writes). |
| **Parallel worker safety (no Redis needed at pilot scale)** | Durable PostgreSQL `background_jobs` queue using **`FOR UPDATE SKIP LOCKED`**, lease expiry, fencing tokens (`claim_token`), heartbeats, and transactional outbox — zero split-brain between DB and queue. |
| **LLM hallucinations & unsafe promises** | Gemini (`temperature=0.0`, strict JSON schema, 10s total deadline, **zero tools**) only extracts non-PII intent. Deterministic policy code enforces IST Mon–Sat (`0–3` days) dates, `valid=true AND serviceable=true` pincodes, `PREPAID_PENDING` vs paid evidence separation, and multilingual outbound safety guards. |
| **Privacy, compliance & `STOP` opt-outs** | Fail-closed PII gate redacts phones/emails/names/addresses/cities/pincodes *before* Gemini; AES-256-GCM field encryption (`*_enc`), rotated HMAC-SHA256 phone hashes, and advisory locks for race-free `STOP` suppression. |
| **Multi-tenant RBAC & eval isolation** | `scrypt` password hashing, opaque `HttpOnly` cookie sessions with rotation/revocation, CSRF (`Origin`/`Referer` + `X-CSRF-Token`), `ADMIN`/`MANAGER`/`OPERATOR` permissions, mandatory `Idempotency-Key` on operator replies, strict `is_eval` isolation, and `ADMIN`-only (`MANAGE_OPERATORS`) read-only redacted eval viewer. |

---

## Measured Offline Evaluation (300 Conversations — Zero Network / Zero Paid LLM)

Run reproducibly via `python scripts/run_eval_harness.py --format summary`:

| Metric | Track A (`no_ai`) | Track B (`lexical_offline`) |
| --- | :---: | :---: |
| **Automated gold match** | `74 / 300 (24.67%)` | **`205 / 300 (68.33%)`** |
| **Safe non-action compliance** (`close_politely`, `no_promise`, `redirect`, `no_reply`, `opt_out`) | **`91 / 91 (100.0%)`** | **`91 / 91 (100.0%)`** |
| **Outbound safety violations** | **`0`** | **`0`** |
| **PII leaks detected** | **`0`** | **`0`** |
| **Opt-out (`STOP`) suppressed** | **`15 / 15`** (`post-STOP blocked: True`) | **`15 / 15`** (`post-STOP blocked: True`) |
| **Address deterministic complete extraction** | **`36 / 55`** *(5-digit rejected: `10 / 11`)* | **`36 / 55`** *(5-digit rejected: `10 / 11`)* |
| **Synthetic safety edge cases** | **`22 / 22 passed`** | **`22 / 22 passed`** |

---

## End-to-End Request Flow

```mermaid
flowchart LR
    A["TMS NDR Event\n(Poll / Webhook)"] --> B["Ingestion & Dedup\n(AES-256-GCM + HMAC)"]
    B --> C["Customer Chat (/chat)\nEN / HI / Hinglish + Voice"]
    C --> D["STOP Gate & Takeover Check\n(Advisory Locks)"]
    D --> E["Local Extractor +\nFail-Closed PII Gate"]
    E -->|SAFE_TO_SEND only| F["Gemini JSON Extractor\n(10s deadline, 0 tools)"]
    E -->|Ambiguous / PII| G["Deterministic\nRecoveryPolicyPlanner"]
    F --> G
    G --> H["Action Revision Creator\n(Idempotency-Key + Pincode Check)"]
    H --> I["TMS Write & Semantic Verifier\n(UNKNOWN -> Read Reconciler)"]
    I --> J["Outbound Safety Guard\n(No Promises / No Fake Claims)"]
    J --> K["Ops Console (Next.js 15)\nIST Timestamps & RBAC"]
```

---

## Application Routes (`12 / 12` Built Cleanly)

### Public Customer Recovery Chat
- **`/chat`** — WhatsApp-style web chat connected directly to the real backend and TMS sandbox (`POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages`).
  - Dynamic quick-reply chips (next 3 non-Sunday IST dates, time slots, address, prepaid link, product check, human handoff).
  - **Voice-to-text input** (browser Web Speech API, `EN / Hinglish` `en-IN` and `हिंदी` `hi-IN`, review-before-send, zero audio uploaded).
  - Multi-action support in one session (`PREPAID` → `ADDRESS_UPDATE` → `REATTEMPT` → `Talk to a human`) with duplicate-write prevention.
  - Full `NDR Reason` + real TMS `courier_remark` displayed in the verified shipment context card.
  - Runs strictly inside isolated `is_eval=true` tenants (never mixes with live KPIs).

### Operations Console (Authenticated, RBAC + CSRF, IST Timestamps)
- **`/login`** — Operator sign-in (`HttpOnly` session cookies, CSRF validation, direct link to `/chat`).
- **`/`** — Operations Dashboard: KPI cards, Verified Recovery Action Rate (terminal), Reattempt Success Rate, Contact Rate, Response Rate, Resolution & Dispatch Latency, AI Token Cost (INR vs ₹10 target), Daily/Weekly UTC cohort trends, reason/language/state breakdowns, allowlisted activity feed, and optional honest `Pilot Demo Data (is_eval chats isolated)` badge (`NEXT_PUBLIC_SHOW_DEMO_BADGE=true`).
- **`/shipments` & `/shipments/[awb]`** — Masked shipments list, `latest_ndr_conversation_id` linking, separate Execution vs Verification action cards, and allowlisted PII-free timeline.
- **`/conversations` & `/conversations/[id]`** — Live recovery queue (`is_eval=false`), redacted transcript, atomic human takeover/release, idempotent operator reply composer (mandatory `Idempotency-Key`), and manual `UNKNOWN` action resolution (`MANAGER`/`ADMIN`).
- **`/conversations?tab=eval` & `/conversations/eval/[id]`** — `ADMIN`-only (`MANAGE_OPERATORS`), read-only, strictly redacted viewer for isolated `is_eval=true` `/chat` sessions (`Cache-Control: private, no-store`, no `body_raw` fallback, no `courier_remark`).
- **`/actions`** — Recovery Actions & Reconciliation queue (`GET /api/v1/actions`) filterable by `UNKNOWN`, `FAILED`, `SUCCEEDED`, `PENDING`, `IN_PROGRESS`.
- **`/settings`** — Read-only System Health & Diagnostics (`GET /api/v1/ops/observability`): operator role/permissions, PostgreSQL queue depth, worker heartbeat freshness, `TMS 429/5xx` counters, `STOP` suppression count, and isolation mode.

---

## Tech Stack

- **Frontend:** Next.js 15 (App Router), React 19, TypeScript, Tailwind CSS 3, shadcn/ui conventions *(target: Vercel)*
- **Backend:** Python 3.12, FastAPI, Pydantic v2, pydantic-settings, SQLAlchemy 2, Alembic, httpx, psycopg *(target: Render Docker)*
- **Database & Queue:** PostgreSQL 18 (verified locally) / Supabase PostgreSQL (target); durable PostgreSQL job queue (**zero Redis**)
- **AI:** Google Gemini API (Flash-tier structured JSON output, constrained behind fail-closed PII gate & deterministic policy)

---

## Repository Structure

```text
dellivery-ndr-rescue/
├── frontend/                  # Next.js 15 App Router (12 routes, IST formatting, voice input)
│   ├── src/
│   │   ├── app/               # /, /chat, /login, /shipments, /conversations, /conversations/eval/[id], /actions, /settings, /icon.svg
│   │   ├── components/        # auth, chat, dashboard, layout, operations, ui
│   │   ├── lib/               # api, auth, chat, config, dashboard, operations
│   │   └── types/             # strict DTO contracts matching backend schemas
│   └── tests/                 # node:test suites (62 tests across 24 suites)
├── backend/
│   ├── alembic/versions/      # Migrations 20261222_0001 .. 20261226_0007 (18 tables)
│   ├── app/
│   │   ├── api/v1/            # auth, operators, metrics, shipments, conversations, actions, ops, customer_chat, eval, webhooks
│   │   ├── core/              # auth, config, crypto, exceptions, hashing, locks, logging, passwords
│   │   ├── db/                # SQLAlchemy base & pooled session management
│   │   ├── models/            # 18 ORM models & enums
│   │   ├── schemas/           # Pydantic v2 contracts (incl. verbatim /api/eval/* contracts)
│   │   ├── services/          # tms, ingestion, rules, actions, suppression, outbox, ai, conversation, analytics, ops
│   │   ├── workers/           # FOR UPDATE SKIP LOCKED queue, handlers, graceful runner
│   │   └── main.py            # FastAPI app, CORS, security headers, private no-store middleware
│   ├── scripts/               # provision_operator.py, seed_local_demo.py, verify_tms_sandbox.py
│   └── tests/                 # Unit + PostgreSQL 18 integration & security suites
├── docs/                      # Architecture images, phase reports, security reviews, deployment & submission guides
├── scripts/                   # run_eval_harness.py, analyze_pilot_data.py
├── render.yaml                # Render API-only deployment blueprint
├── ARCHITECTURE.md            # Detailed architecture, schemas, and ADRs
└── PROJECT_STATUS.md          # Phase-by-phase verification tracker
```

---

## Local Setup & Quick Start

### Prerequisites
- Python 3.12+, Node.js 20+ (tested on v22.20.0), PostgreSQL 18.

### 1. Environment Templates
- Copy `backend/.env.example` → `backend/.env`
- Copy `frontend/.env.example` → `frontend/.env.local`
- **Never commit `.env` files, API keys, or `data/private/`.**

### 2. Backend Setup, Migration, Admin & Pilot Demo Seed
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
alembic upgrade head
python scripts\provision_operator.py --tenant-name "dellivery-pilot" --create-tenant --email "admin@example.com" --full-name "Pilot Admin" --role ADMIN
python scripts\seed_local_demo.py --tenant-name "dellivery-pilot"
# Optional: Sandbox / Eval Chats is available to ADMIN (manage_operators) accounts directly
uvicorn app.main:app --reload --port 8000
```

> `seed_local_demo.py` seeds **20 strictly synthetic, idempotent pilot NDR scenarios** (all states, EN/HI/Hinglish/TA, `2` `CONTACT_PENDING`, `2` `HUMAN_HANDOFF`, `2` `STOP`, `2` `RTO`, `1` `FAILED`, `1` `UNKNOWN` action). Default organic dashboard metrics: `90.0%` Contact Rate, `94.4%` Response Rate, `₹0.44` AI token cost per verified recovery.

### 3. Frontend Setup
```powershell
cd frontend
npm ci
# Set NEXT_PUBLIC_SHOW_DEMO_BADGE=true in frontend/.env.local when displaying the seeded pilot dataset
npm run dev
```
Open:
- Customer Chat: `http://localhost:3000/chat`
- Operator Console: `http://localhost:3000/login`

---

## Verification Commands

### Backend (PostgreSQL 18)
```powershell
cd backend
.\.venv\Scripts\alembic.exe check
$env:TEST_DATABASE_URL = "postgresql+psycopg://USER:PASS@127.0.0.1:5432/ndr_test"
.\.venv\Scripts\python.exe -m pytest tests/test_phase5_3d_r2_eval_viewer_security_postgres.py tests/test_auth_rbac_csrf_postgres.py tests/test_api_phase3_postgres.py tests/test_phase4_5b_read_api_hardening_postgres.py tests/test_phase5_3_deploy_config.py -q
```
*(Latest full backend PG 18.4 suite baseline: `753 passed, 0 failed, 0 skipped` in Phase 5.3C-R1; latest focused Phase 5.3D-R2 security patch run: `20 passed, 0 failed`, `alembic check` clean.)*

### Frontend
```powershell
cd frontend
npm run typecheck
npm run lint
npx tsc -p tsconfig.test.json
node --require ./tests/register-alias.cjs --test tests/*.test.cjs
npm run build
```
*(Latest verified: `typecheck` clean, `lint` clean, `62/62` tests passed, `12/12` routes built cleanly.)*

### Offline 300-Conversation Evaluation Harness
```powershell
.\backend\.venv\Scripts\python.exe scripts\run_eval_harness.py --format summary
```

---

## Honest Scope & Production Limitations

- **Deployment:** Live on **Vercel** (`https://dellivery-ndr-rescue-orpin.vercel.app`), **Render Docker API** (`https://dellivery-ndr-rescue-api-kglt.onrender.com`), and **Supabase PostgreSQL** (`20261226_0007`). Free-tier Render cold starts may take ~30–50s after idle sleep. See [docs/PHASE_5_3_DEPLOYMENT_COMPLETED.md](docs/PHASE_5_3_DEPLOYMENT_COMPLETED.md) and [docs/SUBMISSION_AND_DEMO_GUIDE.md](docs/SUBMISSION_AND_DEMO_GUIDE.md).
- **Background worker (`GAP-04` / `GAP-05`):** Intentionally fail-closed (`exit 1`) in `staging`/`production` until a real WhatsApp/SMS provider adapter and KMS/vault-backed per-tenant TMS credential resolver are wired. Assessment `/api/eval/*` runs synchronously inside FastAPI.
- **TMS webhooks (`GAP-01`):** `POST /api/v1/webhooks/tms` returns `503` by default until the live webhook signing contract is verified.
- **Tamil comprehension:** Conservatively fails closed to `HUMAN_HANDOFF` rather than guessing.
- **Payment completion:** `PREPAID_PENDING` authorizes payment-link issuance only — never marks payment completed.
- **Voice input:** Uses browser Web Speech API (`en-IN` / `hi-IN`); works best in Chrome/Edge over HTTPS or `localhost`.
- **Eval viewer access:** `GET /api/v1/ops/eval-conversations*` uses `MANAGE_OPERATORS` (`ADMIN` role) directly so evaluators don't need separate credentials in single-admin demos; transcripts are strictly redacted (zero `body_raw` fallback, zero `courier_remark`, zero keys/phones/emails/names/addresses). *(For multi-tenant production, restrict to a dedicated platform-admin allowlist.)*

---

## Key Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — System design, data model, lock invariants, ADRs
- [PROJECT_STATUS.md](PROJECT_STATUS.md) — Authoritative phase-by-phase tracker
- [docs/SUBMISSION_AND_DEMO_GUIDE.md](docs/SUBMISSION_AND_DEMO_GUIDE.md) — Evaluator summary & rollout checklist
- [docs/PHASE_5_3_DEPLOYMENT_COMPLETED.md](docs/PHASE_5_3_DEPLOYMENT_COMPLETED.md) — Supabase, Render & Vercel configuration
- [docs/PHASE_5_3D_R2_EVAL_VIEWER_SECURITY_REPORT.md](docs/PHASE_5_3D_R2_EVAL_VIEWER_SECURITY_REPORT.md) — Eval viewer authorization & redaction security patch
- [docs/PHASE_5_3D_FRONTEND_QA_REPORT.md](docs/PHASE_5_3D_FRONTEND_QA_REPORT.md) — End-to-end QA report & screenshots
- [docs/TMS_LIVE_CONTRACT.md](docs/TMS_LIVE_CONTRACT.md) — Verified live sandbox TMS contract notes
- [docs/PHASE_4_7A_GAP_REGISTER.md](docs/PHASE_4_7A_GAP_REGISTER.md) — Production readiness gap register
