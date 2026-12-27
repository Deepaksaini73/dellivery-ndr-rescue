# Dellivery NDR Rescue — Technical Architecture & System Design

**Status:** Deployed & Live (Phase 5.3D-R2 Modular Monolith — Vercel + Render + Supabase) · *Original baseline drafted in Phase 0.2; ADRs and historical pilot grounding preserved below.*  
**Live URLs:** Frontend [`https://dellivery-ndr-rescue-orpin.vercel.app`](https://dellivery-ndr-rescue-orpin.vercel.app) · Customer Chat `/chat` · Backend API [`https://dellivery-ndr-rescue-api-kglt.onrender.com/ready`](https://dellivery-ndr-rescue-api-kglt.onrender.com/ready) · Database: Supabase PostgreSQL (`20261226_0007`)  
**Scope:** Implemented local/tested architecture + Phase 5.1A–5.3D-R2 eval harness, live TMS sandbox verification, multi-action chat UX + voice input, `/actions` & `/settings` console views, `IST` display formatting, and platform-authorized `EVAL_VIEWER_OPERATOR_IDS` eval viewer + explicit status separation for not-yet-production-verified components, planned integrations, and deferred infrastructure  
**Sources:** [docs/discovery.md](docs/discovery.md) · [docs/pilot_data_profile.md](docs/pilot_data_profile.md) · [docs/TMS_LIVE_CONTRACT.md](docs/TMS_LIVE_CONTRACT.md) · [docs/PHASE_5_3D_R2_EVAL_VIEWER_SECURITY_REPORT.md](docs/PHASE_5_3D_R2_EVAL_VIEWER_SECURITY_REPORT.md) · [PROJECT_STATUS.md](PROJECT_STATUS.md)

![Dellivery NDR Rescue System Architecture](docs/images/architecture-overview.jpg)

> **Current Implementation Status Snapshot (Phase 5.3D-R2, 2026-12-27):**
> - **Implemented & tested locally (PG 18.4 + Next.js 15):** Modular monolith (`Next.js 15` frontend w/ 12 routes + `FastAPI`/`Python 3.12` backend + PostgreSQL 18), PostgreSQL-backed durable job queue (`FOR UPDATE SKIP LOCKED`, zero Redis), Alembic migrations `0001`–`0007` (18 tables: 14 core + `operators`/`operator_sessions` + `rate_limit_buckets`/`worker_heartbeats` + `tenants.automation_enabled`), operator auth (`scrypt`, `HttpOnly` cookie sessions, CSRF, RBAC), PG-backed login/eval rate limiting + bounded idempotent cleanup (`GAP-10`), TMS HTTP client/resilience/read/write services w/ path redaction, tenant isolation, AES-256-GCM + versioned HMAC-SHA256 w/ runtime key/pepper rotation (`GAP-02`), fail-closed PII gate + constrained Gemini JSON extractor + deterministic business rules, 3-way `STOP` suppression, idempotent action revisions & `UNKNOWN` reconciliation, **multi-action per-NDR support** (`PREPAID` → `ADDRESS_UPDATE` → `REATTEMPT` → `HUMAN_HANDOFF` while blocking duplicate identical writes), conservative comma-separated landmark extraction & honest pincode-availability answers, **frontend Web Speech voice-to-text** (`en-IN` / `hi-IN`, review-before-send), `IST` (`Asia/Kolkata`) display timestamps, **`GET /api/v1/actions` (`/actions`)** & **`/settings`** real diagnostics pages (zero `SOON` badges), **SQLAlchemy 2.1 + psycopg3 partial `ON CONFLICT` `text(...)` fix**, enriched 20-scenario idempotent `seed_local_demo.py` (with honest `NEXT_PUBLIC_SHOW_DEMO_BADGE` UI flag), and **read-only redacted eval viewer** (`GET /api/v1/ops/eval-conversations*`, requiring `MANAGE_OPERATORS` / `ADMIN` role directly for single-admin demo usability, with strictly redacted transcripts — zero `body_raw` fallback, zero `courier_remark`, zero keys/phones/emails/names/addresses, `Cache-Control: private, no-store`; note: multi-tenant production should restrict global eval access to a dedicated platform-admin allowlist).
> - **Worker startup & `GAP-05` fail-closed boundary (R2/R3):**
>   - Worker lifecycle and graceful shutdown are implemented and tested locally via dependency injection (`development`/`test` injection remains available).
>   - Worker startup in `staging` and `production` is **intentionally blocked** (`exit 1`) while `GAP-04` (real messaging provider) and `GAP-05` (per-tenant TMS credential resolver) remain unresolved.
>   - `FakeMessageDispatcher`, `LocalNoOpDispatcher`, `None` dispatchers, and `worker_factory` injection are rejected in `staging` and `production`.
>   - A single-key `TMSClient` (`TMSClientConfig.api_key`) does **not** establish full multi-tenant vault credential isolation. While Phase 5.3C-R1 Stage B adds a strict env-ref pilot resolver (`services/tms/credentials.py`: `Tenant.tms_api_key_ref` matching `TENANT_TMS_KEY_*` + explicit server allowlist) strictly for `/api/v1/customer-chat/*`, full KMS/vault-backed multi-tenant credential resolution and scheduled polling (`GAP-05`) remain **OPEN**.
>   - Both `run_worker_daemon()` and `build_background_worker()` unconditionally enforce the `GAP-05` fail-closed boundary in `staging` and `production`.
> - **Separate Customer Chat vs Evaluator Flows (Phase 5.3C-R1 Stage B):**
>   - **Evaluator flow (`/api/eval/*`):** Unchanged verbatim contracts using evaluator-supplied TMS keys encrypted in `eval_tms_key_enc`, isolated inside `eval-*` tenants (`is_eval=True`). Frontend `/chat` **still uses `/api/eval/*`** and is **not yet wired** to `/api/v1/customer-chat/*`.
>   - **Tenant-scoped customer chat (`/api/v1/customer-chat/*`):** Persists `is_eval=False` inside the real tenant so the exact same `conversation_id` and transcript appear in the operator console. Uses domain-separated HMAC-SHA256 `X-Customer-Session` tokens carrying explicit `ver` claim (`verified` vs `dev_unverified_demo`), separate from operator auth/RBAC.
>   - **Customer identity verification is NOT production-integrated:** Knowledge of an AWB is never treated as proof of identity. No WhatsApp/SMS/email OTP provider exists (`GAP-04`). `POST /api/v1/customer-chat/conversations` fails closed with HTTP `503` by default (and unconditionally in `staging`/`production` when no `CustomerIdentityVerificationProvider` is wired). An explicitly labelled `dev_unverified_demo` mode (`allow_unverified_dev_customer_chat=True`, header `X-Customer-Chat-Mode: dev-unverified-demo`) is forbidden in `staging`/`production` at config load, startup validation, and runtime token verification.
> - **Implemented, not yet production/staging-verified:** Production boot under real HTTPS reverse proxy & TLS termination, `DB_USE_TRANSACTION_POOLER=true` on live Supabase Supavisor (`port 6543`) incl. role-level `statement_timeout`, POSIX container `SIGTERM` drain, DB append-only role grants/triggers for `audit_logs` & `shipment_timeline`, and Gemini paid-tier DPA/eval accuracy/cost vs ₹10 target.
> - **Planned / blocked external integrations:** Live WhatsApp/messaging provider adapter & delivery receipts (`GAP-04`), tenant TMS credential vault resolver & scheduled `GET /v1/ndr` poller (`GAP-05`), verified live TMS webhook signing contract (`GAP-01` follow-up / `GAP-12`), and physical doorstep delivery outcome feed (`GAP-22`).
> - **Deferred production infrastructure & tooling:** CI/CD & Docker/hosting manifests (`GAP-06`), live Supabase provisioning & restore drills (`GAP-07`), external alerting/paging routing (`GAP-14` remaining), automated 300-case eval runner (`GAP-15`), cross-process TMS rate limiter & pincode cache (`GAP-16`), `/actions`/`/settings`/`brands` UI & kill-switch toggle UI (`GAP-17` remaining), DSAR & `body_raw` retention TTL (`GAP-18`), and CSP header tuning for Next.js.
> - **Prepaid conversion flow note (Phase 5.2B-R2/R3):** TMS `PREPAID_PENDING` (and legacy `prepaid` mode change without payment-completion proof) records `ActionRequest.status = SUCCEEDED` to preserve duplicate-write prevention, transitions the conversation to `WAITING_FOR_CUSTOMER` with `resolved_at = NULL`, emits pending-payment templates (`en`/`hi`/`hinglish`/`ta`), redacts `https?://\S+` links in `body_redacted`, and enforces three separate outbound evidence flags (`payment_link_issued_verified`, `prepaid_mode_converted_verified`, `payment_completed_verified = False`) so `PREPAID_PENDING` authorizes link issuance and the exact verified URL only — never conversion or payment-completion claims.
> - **Cloud-deployed (API + Frontend + DB live):** Frontend deployed on Vercel (`https://dellivery-ndr-rescue-orpin.vercel.app`), FastAPI backend deployed on Render Docker (`https://dellivery-ndr-rescue-api-kglt.onrender.com`, `/ready` returning `database_reachable: true`), and PostgreSQL schema (`20261226_0007`) deployed on Supabase with 20 synthetic demo NDRs in `dellivery-pilot`. Production worker (`GAP-04`, vault-backed `GAP-05`), verified webhook signing (`GAP-01`), and remaining Phase 4.7D–4.7F gates remain intentionally blocked/open pending real messaging provider & credential vault integration.

---

## 1. System Overview

Dellivery NDR Rescue is a delivery exception recovery platform that ingests failed COD delivery events (NDRs) from the Dellivery TMS, initiates multilingual chat conversations (English, Hindi, Hinglish, Tamil) within 30 minutes, validates customer recovery requests deterministically, executes idempotent write-backs to the TMS, enforces legal/policy guardrails (`STOP`, no discounts/refunds/free delivery, PII isolation), and provides an operations console with live timeline visibility and conflict-free human takeover.

### Grounding from Phase 0.1 Discovery & Data Profile
- **Pilot scale:** 2,000 seeded NDR events across 10 brands and 10 cities (`100% COD`, median ₹899, **50.75% already on Attempt 2**); 300 labeled eval conversations (covering **5 of 10 brands**).
- **Language gap:** `customer.preferred_language` is `null` in **30.65% (613/2,000)** of NDRs and never contains `hinglish`, yet **29.33% (88/300)** of sample conversations are Hinglish. Dynamic per-turn language detection is mandatory.
- **Pincode & address gap:** All 2,000 NDR pincodes are 6-digit strings, yet **176 (8.80%)** carry `Pincode mismatch`; **11/55** `address_update` eval cases include 5-digit `must_reject_pincode` traps; **0/2,000** `line1` strings contain landmarks. Format validation plus TMS serviceability check are both mandatory.
- **Safety/exception mix in eval (`n=300`):** 21 `no_reply` (0 turns), 15 `opt_out` (all contain `STOP`), 20 `close_politely` (abusive), 18 `redirect` (off-topic), 17 `no_promise` (16 discount, 1 refund).
- **Timezone trap:** `attempted_at` timestamps are UTC (`Z`) and include **401 IST Sunday** events. Re-attempt scheduling must convert UTC → IST and reject Sundays.
- **Business targets:** ≤30 min first contact · pilot RTO 31% → <24% (4 wks) · >70% re-attempt success · <2 hrs median resolution · **≤₹10/rescued shipment** unit-cost benchmark.

**Scope tags used throughout this document:**
- `[PILOT]` — Mandatory for the 5-day pilot & Friday demo.
- `[FUTURE]` — Production improvement deferred past the pilot.
- `[VERIFY]` — Unresolved detail or assumption requiring confirmation before/during Phase 0.3.

---

## 2. Architecture Principles

1. **Modular monolith over microservices `[PILOT]`:** One Python/FastAPI codebase with clear module boundaries plus one lightweight background worker process sharing the same codebase and PostgreSQL database. Easy to reason about, deploy, debug, and present in a 20-minute interview.
2. **LLM advises; deterministic code decides and writes:** The AI model never calls the TMS directly, never generates payment URLs, and never overrides policy rules. Every TMS mutation passes through typed schema validation and deterministic backend rules.
3. **Resilient deduplication & revisioned idempotency:** Both webhooks and polling can deliver duplicate NDRs; retries can replay writes. Deduplication constraints (`UNIQUE` indexes), revisioned `action_requests`, and persistent TMS `Idempotency-Key` headers minimize duplicate courier bookings. *(Do **not** claim TMS exactly-once guarantees until actual `Idempotency-Key` retention and replay semantics are verified `[VERIFY]`.)*
4. **Fail-safe on ambiguity (`UNKNOWN` state):** If a TMS write times out or loses its connection after sending, never blindly retry with a new idempotency key. Reconcile via `GET /v1/shipments/{awb}` or safe replay with the **exact same** key.
5. **PII minimization & fail-closed gate:** Customer names, phone numbers, raw addresses (including candidate lines/landmarks), and by default `city`/`pincode` are excluded from third-party LLM calls. Regex is only a helper — ambiguous turns (`AMBIGUOUS_FAIL_CLOSED`) skip the LLM completely and fall back to deterministic field-by-field clarification or `HUMAN_HANDOFF`. Logs, traces, exceptions, and provider error reports strip raw message content.
6. **Hard overrides & serialized outbox dispatch:** `OPTED_OUT` (`STOP`) and `HUMAN_HANDOFF` take strict precedence over all AI turns, queued reminders, and outbound messages via a transactional outbox claim (`READY_TO_DISPATCH → CLAIMED`) on `messages`. *(PostgreSQL cannot roll back an external HTTP dispatch already in flight — any already-`CLAIMED` message is surfaced explicitly via `in_flight_ai_message_warning`.)*
7. **Evaluation parity with real TMS:** Preserve exact eval API paths. Evaluation conversations (`is_eval=true`) **must execute real TMS reads and writes** using the evaluator-supplied `tms_api_key` — `is_eval=true` provides **logical dashboard/metrics isolation only**, never permission to skip TMS operations.

---

## 3. Technology Stack Evaluation & Recommendation

| Layer | Selected Option | Why Needed | Alternatives Considered | Why Selected for Pilot | Disadvantages / Trade-offs | Pilot Status |
| --- | --- | --- | --- | --- | --- | --- |
| **Frontend** | **Next.js (App Router) + TypeScript + Tailwind CSS + shadcn/ui** | Ops console, live conversation viewer, shipment timeline, takeover controls, simulated customer chat UI | Vite + React SPA; Streamlit; plain HTML | Strong typing, fast accessible UI primitives (`shadcn/ui`), clean SSR/deploy on Vercel, interview-standard stack | Slight App Router boilerplate vs Vite | `[PILOT]` Mandatory |
| **Backend API** | **FastAPI (Python 3.12) + Pydantic v2 + SQLAlchemy 2.x + Alembic + httpx** | REST APIs, webhooks, eval endpoints, typed LLM/TMS validation, async I/O for slow TMS calls | Node.js/NestJS; Django REST; Go | Matches Python data/eval tooling (`scripts/analyze_pilot_data.py`), first-class Pydantic validation, native OpenAPI docs, fast async `httpx` | GIL for heavy CPU work (irrelevant here — I/O-bound) | `[PILOT]` Mandatory |
| **Database** | **PostgreSQL (Supabase managed; local Docker Postgres in dev)** | Durable relational storage, ACID locks for takeover/idempotency, unique constraints, JSONB timeline/audit, job queue | MongoDB; SQLite | Strict relational integrity for deduplication, `action_requests`, `customer_suppressions`, and `FOR UPDATE SKIP LOCKED` jobs; easy Supabase hosting | Needs migrations and connection pooling management | `[PILOT]` Mandatory |
| **Background Jobs** | **PostgreSQL-backed job table + separate lightweight Python worker process** | Scheduled NDR outreach, 1-reminder timers, polling loop, rate-limited TMS retries (30 req/min), dead-letter visibility | Redis + Celery/ARQ/RQ; Temporal; Kafka | **Eliminates Redis hosting cost, failure mode, and dual-write consistency bugs** for a 2,000-NDR / 30-req/min pilot; transactional enqueue with NDR inserts | Lower max throughput (~hundreds jobs/sec) and polling latency (1–2s) vs Redis pub/sub | `[PILOT]` Mandatory (no Redis) |
| **Redis** | *Deferred* | High-throughput queues, distributed cache, pub/sub WebSockets | Postgres `SKIP LOCKED` + SSE/polling | Not justified at 30 req/min TMS cap and 2,000 pilot NDRs; adds extra service to deploy and pay for | Would need addition if scaling past single DB worker or multi-region rate limits | `[FUTURE]` Optional |
| **AI Provider** | **Google Gemini API (`google-genai` SDK, Flash-tier model) with Structured JSON Output** | Multilingual intent/language/slot extraction (EN, HI, Hinglish, TA) + grounded response generation under ₹10/rescue target | OpenAI GPT-4o-mini; Anthropic Haiku; self-hosted LLM | Low token cost & latency (critical for ≤₹10/rescue), native JSON schema enforcement, strong Indic language support | External API dependency & rate limits; must verify zero-training/paid-tier privacy terms `[VERIFY]` | `[PILOT]` Mandatory |
| **Realtime UI Updates** | **HTTP polling (3–5s) or Server-Sent Events (SSE)** | Live ops queue updates without complex WS infra | WebSockets + Redis adapter | Simple, reliable behind free/hobby proxies & incognito sessions | Slightly higher read traffic than WS (trivial at pilot scale) | `[PILOT]` Mandatory |
| **Hosting / Deploy** | **Vercel (FE) + Render or Railway (API + Worker) + Supabase (DB)** | Unattended HTTPS live demo across evaluation period | AWS ECS/EKS; GCP Cloud Run; single VPS | Fast CI/CD, zero K8s overhead, managed TLS/backups, clean separation of web & worker from one repo | Cold starts on free tiers → use always-on starter tier or keep-alive `[VERIFY]` | `[PILOT]` Mandatory |

> **Explicitly excluded for pilot:** Kafka, Kubernetes, microservices, GraphQL federation, Elasticsearch, and dedicated vector databases — none solve a real bottleneck in this 5-day pilot.

**Locked Recommended Stack for Phase 0.3 (subject to `[VERIFY]` items in Section 15):**  
`Next.js + TypeScript + Tailwind + shadcn/ui` → `FastAPI (Python 3.12) + Pydantic v2 + SQLAlchemy 2.x + httpx` → `PostgreSQL (Supabase)` → `Postgres-backed Worker Process` → `Gemini API (Flash-tier, Structured Output, exact model pinned in Phase 0.3)` → `Vercel + Render/Railway + Supabase`.

---

## 4. High-Level System Architecture

### 4.1 Logical Components & Runtime Placement

| # | Component | Responsibility | Runtime Process |
| --- | --- | --- | --- |
| 1 | **TMS Integration Layer** | Typed `httpx` client, Bearer auth, timeouts, `429 Retry-After`, `5xx` backoff+jitter, **DB-coordinated <30 req/min rate limiter**, pincode lookup, webhook registration | Shared module (`api` & `worker`) |
| 2 | **NDR Ingestion & Deduplication** | Validates webhook & polled NDR payloads; dedupes by `(tenant_id, ndr_id)`; upserts shipment/NDR; enqueues initial contact job transactionally | `api` (webhook) + `worker` (poller) |
| 3 | **Background Job Processing** | Claims due jobs (`FOR UPDATE SKIP LOCKED`) for polling, initial outreach, single reminder, TMS write retries, and `UNKNOWN` reconciliation | Separate **`worker`** process |
| 4 | **Conversation Orchestrator** | Coordinates inbound/outbound turns, checks `OPTED_OUT` & human ownership locks, invokes AI + Rules + Executor, writes messages/timeline | `api` module (sync chat/eval) & `worker` (proactive/reminder) |
| 5 | **AI Intent & Extraction** | Calls Gemini with **PII-redacted** text only (never raw phone, name, or address); returns typed JSON (language, intent, non-PII slots like day/slot/flags, confidence) | Module inside `api` / `worker` |
| 6 | **Business Rules & Validation Engine** | Deterministic policy enforcement + deterministic address-field extraction/parsing, IST 0–3 day non-Sunday window, slot enum, 6-digit + TMS pincode check, no-promise filter, `STOP` override, abuse close | Pure deterministic module |
| 7 | **TMS Action Executor** | Manages revisioned `action_requests` / `action_attempts` lifecycle (`PENDING → IN_PROGRESS → SUCCEEDED / FAILED / UNKNOWN / SUPERSEDED`), persistent `Idempotency-Key`, reconciliation; accepts tenant key **or** evaluator-supplied key | `worker` (async live path) & `api` (sync path for eval write-backs before HTTP return) |
| 8 | **Conversation & Shipment Timeline** | Append-only chronological event stream per shipment/NDR (ingested, contacted, reminded, AI intent, validation result, TMS write, takeover, opt-out) | Shared DB service module |
| 9 | **Customer Chat Interface** | Simulated/sandbox customer messaging UI (EN/HI/Hinglish/TA) for live demo & testing without live WhatsApp/SMS onboarding | **Frontend (`Next.js`)** |
| 10 | **Operations Dashboard** | NDR queue, filters (reason/brand/state/language), conversation thread, shipment timeline, KPI & unit-cost view | **Frontend (`Next.js`)** |
| 11 | **Human Takeover Manager** | Atomic `owner` transition (`AI ↔ HUMAN`), operator replies, prevents AI/reminder sends while human-owned, tracks `human_assignments` | `api` module + DB row lock |
| 12 | **Observability & Audit Logging** | PII-scrubbed structured JSON logs, correlation/trace IDs, `audit_logs`, token/cost metering, `/health` & `/metrics` endpoints | Cross-cutting middleware + DB |

### 4.2 Architecture Diagram

```mermaid
flowchart TB
    subgraph External["External Services"]
        TMS["Dellivery TMS Sandbox\n(REST API + 30 rpm + Webhooks)"]
        LLM["Gemini API\n(Structured JSON Output)"]
    end

    subgraph Frontend["Frontend (Vercel — Next.js)"]
        CHAT["Customer Chat UI\n(Sandbox / Demo)"]
        OPS["Operations Dashboard\n(Queue, Timeline, KPIs, Cost)"]
    end

    subgraph Backend["Backend Modular Monolith (Render/Railway — FastAPI + Python)"]
        API["FastAPI API Service\n(REST, Eval APIs w/ sync TMS, Webhooks, Auth)"]
        ING["Ingestion & Deduplication"]
        ORCH["Conversation Orchestrator\n(Outbox Claim + STOP Gate)"]
        TAKE["Human Takeover Manager\n(Atomic owner_version Lock)"]
        DET["Deterministic Extractor\n(Address, Landmark, Pincode, STOP)"]
        PII["Fail-Closed PII Gate & Redactor\n(SAFE_TO_SEND vs Block)"]
        AI["AI Intent & Extraction"]
        RULES["Business Rules Engine"]
        EXEC["TMS Action Executor\n(Revisions, Idempotency, UNKNOWN)"]
        TMSC["TMS Integration Client\n(Per-Key Rate Limiter <30 rpm + Retries)"]
        OBS["Audit & PII-Safe Logging"]
        WRK["Background Worker Process\n(Poller, Outreach, 1 Reminder, Retries)"]
    end

    DB[("PostgreSQL (Supabase)\nState, Locks, Jobs, Revisions,\nTimeline, Audit, Suppressions")]
    EVAL["Assessment Evaluator\n(Supplies tms_api_key)"]

    TMS -->|"POST webhook\n(ndr.created)"| API
    TMSC -->|"GET /v1/ndr\n(paginated 50/pg)"| TMS
    WRK --> TMSC
    API --> ING
    WRK --> ING
    ING --> DB

    EVAL -->|"POST /api/eval/conversations\n(+ /messages) w/ tms_api_key"| API
    CHAT -->|"Customer reply"| API
    OPS -->|"List / Detail / Takeover /\nOperator reply"| API
    OP["Human Operator"] --> OPS

    API --> TAKE
    TAKE --> DB
    API --> ORCH
    WRK --> ORCH
    ORCH --> DET
    DET -->|"Structured address fields\n(DB only, NOT to LLM)"| RULES
    DET --> PII
    PII -->|"SAFE_TO_SEND only\n(No phone/name/addr/city/pin)"| AI
    PII -.->|"AMBIGUOUS_FAIL_CLOSED\n(Skip LLM -> Ask / Handoff)"| RULES
    AI <-->|"Typed JSON\n(intent, lang, day/slot)"| LLM
    AI --> RULES
    RULES -->|"Validated action"| EXEC
    EXEC --> TMSC
    TMSC -->|"Real TMS R/W using tenant\nor evaluator tms_api_key"| TMS

    ORCH --> DB
    EXEC --> DB
    WRK <-->|"Claim jobs\n(SKIP LOCKED)"| DB
    API --> OBS
    WRK --> OBS
    OBS --> DB
```

---

## 5. End-to-End Data Flows

### Flow A: NDR Ingestion (Webhook + Polling Overlap)
1. TMS creates an NDR (or emits `ndr.created` webhook to our webhook endpoint).
2. **Dual discovery:** Webhook provides low-latency discovery; a scheduled worker polls `GET /v1/ndr?status=open&page=1&per_page=50` following `next_page` until `null` (respecting the <30 req/min budget) because webhooks drop events (`kickoff_transcript.md`).
3. Ingestion logs raw metadata (non-PII headers/status/event ID) into `webhook_events` and validates payload schema with Pydantic.
4. **Deduplication (tenant-scoped):** Both webhook and polling ingestion execute the exact same rule: `INSERT INTO ndr_events (tenant_id, shipment_id, ndr_id, ...) VALUES (...) ON CONFLICT (tenant_id, ndr_id) DO NOTHING`, matching `UNIQUE (tenant_id, ndr_id)`. `ndr_id` is **not** globally unique across tenants. If `(tenant_id, ndr_id)` already exists (webhook retry or polling overlap), return `200 OK` / skip cleanly — **zero duplicate conversations or jobs**.
5. Within the **same DB transaction** for a new NDR: upsert `shipments` (`ON CONFLICT (tenant_id, awb) DO NOTHING`, encrypting `customer_phone_enc` & `address_line1_enc` via AES-256-GCM with tenant+column AAD, leaving `customer_name = NULL` for PII minimization), insert `ndr_events` (`ON CONFLICT (tenant_id, ndr_id) DO NOTHING`), create `conversations` (`detected_language = preferred_language`, never guessed from city) + `conversation_state` (`CONTACT_PENDING` or `OPTED_OUT` if phone hash matches `customer_suppressions`), append PII-free `NDR_INGESTED` to `shipment_timeline`, and enqueue an `INITIATE_CONTACT` job **only when not suppressed** *(implemented in [backend/app/services/ingestion/service.py](backend/app/services/ingestion/service.py), Subphase 2.2)*.
6. Worker picks up `INITIATE_CONTACT` within SLA (<30 min target) and sends the initial language-appropriate message.

### Flow B: Normal Customer Recovery
1. Initial outbound message is sent (using `preferred_language` if valid, otherwise neutral EN/HI greeting; never trusting city alone).
2. Customer replies via chat endpoint (`en`, `hi`, `hinglish`, or `ta`).
3. Backend persists the raw message in `messages.body_raw` (access-controlled) and checks **hard gates first**: (a) already `OPTED_OUT` / suppressed? block & stop; (b) `owner == HUMAN`? persist & surface to operator, do NOT run AI; (c) deterministic `STOP` keyword/phrase match? jump straight to Flow G.
4. **Deterministic extraction + Fail-Closed PII Gate** extracts sensitive address fields locally (house/flat line, landmark, pincode, city) when applicable and classifies the turn as `SAFE_TO_SEND` or `AMBIGUOUS_FAIL_CLOSED`. Only `SAFE_TO_SEND` redacted text (no phone, name, raw address, `city`, or `pincode` by default) may call Gemini; `AMBIGUOUS_FAIL_CLOSED` **skips the LLM entirely** and falls back to deterministic field-by-field clarification or `HUMAN_HANDOFF`.
5. AI (when called) returns structured JSON (language, intent, non-PII slots such as `day_offset`/`slot`, boolean presence/confirmation flags, confidence).
6. **Business rules engine** merges deterministic fields + non-PII AI slots, validates policy constraints (no discounts/refunds/free delivery), and checks allowed state transitions.
7. `conversation_state` updates atomically (row-level lock / `owner_version`).
8. If all required validated fields are present and policy allows, create a revisioned `action_requests` row (`PENDING`, deterministic `business_intent_id` + `idempotency_key`) and execute via TMS Action Executor *(async worker in live mode; **synchronously before HTTP return** in evaluation mode)*.
9. Executor verifies TMS `2xx` response (or reconciles `UNKNOWN` state using the same key).
10. **Transactional Outbox Claim:** Persist outbound reply in `messages` as `READY_TO_DISPATCH`. Before calling the external messaging API, the dispatcher atomically locks `conversation_state`, verifies suppression, `owner`, `owner_version`, and eligibility, and transitions the row to `CLAIMED` (see Flow I). Only then is the confirmation dispatched.
11. `shipment_timeline` and `audit_logs` record every transition, validation outcome, and TMS result (PII-safe summaries only).

### Flow C: Reattempt Scheduling
1. AI extracts `requested_date` and/or `day_offset` plus `slot`.
2. Backend converts current UTC time to **IST (`UTC+05:30`)** — critical because pilot `attempted_at` timestamps are UTC `Z` and include Sundays.
3. Rules engine resolves the target IST calendar date (`YYYY-MM-DD`) and verifies:
   - `today_ist <= target_date <= today_ist + 3 days`
   - `target_date.weekday() != 6` (**Sunday excluded**)
   - `slot ∈ {"morning", "afternoon", "evening"}`
4. If invalid (e.g., Sunday or >3 days out), do **not** call TMS; stay in `COLLECTING_INFORMATION`, explain valid window, and ask for an alternative (or offer ops handoff if customer insists on >3 days).
5. Create a revisioned `action_requests` row (`action_type='REATTEMPT'`, unique `business_intent_id`, monotonic `revision_no`, persistent `idempotency_key`). If a previous reattempt `SUCCEEDED` and this is a genuinely new customer-authorized slot change, set `supersedes_action_id` (pending TMS modification policy check `[VERIFY]`).
6. Call `POST /v1/shipments/{awb}/reattempt` with `{"date", "slot", "note"}` and `Idempotency-Key`.
7. On timeout/connection drop after send → mark attempt `UNKNOWN`; **never** mint a new idempotency key. Reconcile via `GET /v1/shipments/{awb}` or safe replay with the **same** key.
8. Confirm scheduled date & slot to customer **only** on `SUCCEEDED`.

### Flow D: Address Correction (PII-Safe Controlled Collection)
1. For `ADDRESS_ISSUE` (or customer-initiated address change), rules require **house number / address line, landmark, pincode, and city** (city may come from the TMS shipment record and be confirmed with the customer; per Fatima, 0/2,000 seed `line1` values have landmarks).
2. **Backend-controlled extraction (NO raw address to LLM):**
   - **Primary (UI/demo chat):** offer structured input slots (`line1`, `landmark`, `city`, `pincode`) when entering address-collection mode.
   - **Secondary (free-text / eval turns):** run deterministic backend parsers (pincode digit extractor, labelled/delimiter patterns, landmark keyword triggers like `near/opp/behind/पास/அருகில்`, house/flat unit patterns) **inside the backend**. Run the **Fail-Closed PII Gate**: only if the remaining text is confidently PII-free (`SAFE_TO_SEND`, excluding `city` and `pincode` by default) may redacted placeholders (`<ADDRESS_LINE>`, `<LANDMARK>`, `<PINCODE>`) be sent to the LLM for language/intent classification.
   - **Fail-closed fallback (`AMBIGUOUS_FAIL_CLOSED`):** if the turn contains unparsed free text during address collection, unexpected digits, transliterated/unlabelled address-like spans, obfuscated phone patterns, or low parser confidence, **do NOT send the ambiguous raw message to Gemini** — respond deterministically asking for one specific field at a time (e.g., `"Please share only your 6-digit pincode"`), or escalate to `HUMAN_HANDOFF` after repeated parse failures.
3. **Two-step pincode validation:**
   - Local regex: must match `^\d{6}$` (immediately catches the 11 truncated 5-digit `must_reject_pincode` eval cases **without** spending a TMS API call!).
   - Remote TMS check: `GET /v1/pincodes/{pincode}` requiring **both `valid is True` AND `serviceable is True`** (HTTP 200 alone never proves serviceability; missing/null flags fail closed as `VERIFICATION_UNAVAILABLE`; stateless check in Subphase 2.3 [backend/app/services/rules/pincode.py](backend/app/services/rules/pincode.py) — caching deferred).
4. If pincode fails either check → reject politely, explain, keep state `COLLECTING_INFORMATION`, and re-ask.
5. Once all required fields (`line1`, `landmark`, `city`, `pincode`) + serviceability pass → create revisioned idempotent `action_requests` (`ADDRESS_UPDATE`), call `POST /v1/shipments/{awb}/address` with `{"line1", "landmark", "city", "pincode"}` and `Idempotency-Key`.
6. Confirm address update **after** `SUCCEEDED` (without echoing unnecessary full PII in logs/timeline summaries).

### Flow E: COD to Prepaid Conversion
1. On `COD_NOT_READY` (or customer willing to pay online), ensure no discount/cashback/free-delivery promise is made (strict `no_promise` guardrail).
2. Customer explicitly accepts online payment → create idempotent `action_requests` (`PREPAID_CONVERSION`).
3. Call `POST /v1/shipments/{awb}/payment-mode` with `{"mode": "prepaid"}` and `Idempotency-Key`.
4. Read payment link/status **strictly from the TMS response** (`[VERIFY]` exact response field name in Phase 0.3). **Never invent or fabricate a payment URL.** If TMS confirms link will be sent externally or returns no URL, relay that accurately and confirm the shipment is switched to prepaid.

### Flow F: Customer Refusal / RTO
1. On `CUSTOMER_REFUSED` (including "I never ordered this"): empathize briefly without arguing, pressuring, or offering discounts.
2. If customer asks for a discount/refund/free delivery → apply `no_promise` rule (refuse unauthorized promises; offer re-attempt or return).
3. If customer clearly confirms refusal or **insists** they never ordered → mark `refusal_confirmed=true`, create idempotent `action_requests` (`RTO`), call `POST /v1/shipments/{awb}/rto` with `{"reason"}` and `Idempotency-Key`.
4. Transition to `RTO_CONFIRMED` after `SUCCEEDED`, send concise polite confirmation, stop further outreach.
5. On abusive messages → **do NOT** mark RTO or write to TMS; transition to `CLOSED` / `HUMAN_HANDOFF` (`close_politely` behaviour: no argument, provide ops contact `[VERIFY]`).

### Flow G: STOP / Opt-Out (Explicit 7-Step Hard Legal Ordering & Honest Confirmation Semantics)
1. **Detect opt-out before normal AI processing:** Deterministic fast-path matcher (case-insensitive `\bstop\b` + multilingual opt-out phrases) runs **before** the LLM. If a nuanced opt-out slips past keywords (and passed the Fail-Closed PII Gate), AI `opt_out=true` enters the exact same sequence below.
2. **Atomically persist local suppression (independent of TMS):** In one DB transaction, insert `(tenant_id, phone_hash)` into `customer_suppressions` (`ON CONFLICT (tenant_id, phone_hash) DO NOTHING`, `tms_opt_out_status = 'PENDING'`), set `conversation_state.state = 'OPTED_OUT'`, and increment `owner_version`. **Local suppression is active immediately regardless of TMS availability.**
3. **Cancel pending jobs and queued outbound messages:** Inside the **same transaction**, mark all pending `INITIATE_CONTACT`, `REMINDER`, and `NO_REPLY_CHECK` jobs in `background_jobs` as `CANCELLED`, and mark any `READY_TO_DISPATCH` (not yet claimed) outbound `messages` for that conversation as `CANCELLED_BY_OPT_OUT`.
4. **Block every subsequent marketing, recovery, reminder, AND human outbound send:** Every outbound send path (AI, worker reminder, retry, and human operator reply) checks `customer_suppressions` and `state != 'OPTED_OUT'` inside the atomic claim transaction. Zero further marketing, reminder, or recovery messages may ever be sent after `STOP`.
5. **Execute TMS opt-out with idempotency (tracked independently):** Create an `action_requests` row (`action_type='opt_out'`, persistent `idempotency_key`) and call `POST /v1/shipments/{awb}/opt-out` with `{}` *(sync on eval path; queued/retried on live path)*.
6. **Reconcile TMS failures without removing local suppression:** If the TMS call returns `429`/`5xx`/timeout (`UNKNOWN`), retry in the background using the **exact same `Idempotency-Key`** and update `customer_suppressions.tms_opt_out_status` independently (`PENDING | SUCCEEDED | UNKNOWN | FAILED_NEEDS_REVIEW`). **A TMS outage NEVER removes or suspends local suppression and NEVER permits messages to be sent to the customer.**
7. **Attempt at most one accurate opt-out confirmation (via scoped `OPT_OUT_CONFIRMATION` exception):**
   - **Never falsely claim TMS opt-out succeeded** while `tms_opt_out_status` is `PENDING`, `UNKNOWN`, or `FAILED_NEEDS_REVIEW`.
   - **Approved confirmation wording** (selected from the actual `customer_suppressions.tms_opt_out_status`):
     - *When `tms_opt_out_status == 'SUCCEEDED'`:* `"You are opted out and will not receive further messages from us regarding this delivery. Your opt-out has also been recorded in the delivery system."` *(localized to EN/HI/Hinglish/TA)*
     - *When `tms_opt_out_status` is `PENDING | UNKNOWN | FAILED_NEEDS_REVIEW`:* `"We have immediately stopped messaging you and recorded your opt-out request. Updating the delivery system is still in progress, and no further delivery reminders will be sent."` *(localized to EN/HI/Hinglish/TA — no false claim of TMS completion!)*
   - **Exact transactional claim ordering (at-most-one send attempt, NOT guaranteed delivery):**
     1. Insert the single confirmation row into `messages` with **`message_purpose = 'OPT_OUT_CONFIRMATION'`**, `suppression_id = <customer_suppressions.id>`, accurate status-matched wording, and **`dispatch_status = 'READY_TO_DISPATCH'`** (do **not** insert directly as `CLAIMED`).
     2. Run the atomic send-claim transaction defined in **Flow I step 3b** (`SELECT conversation_state ... FOR UPDATE`): validate all five `OPT_OUT_CONFIRMATION` exception conditions, verify `opt_out_confirmation_status == 'NONE'` and `dispatch_status == 'READY_TO_DISPATCH'` (no previous attempt), atomically transition `messages.dispatch_status` from `READY_TO_DISPATCH → CLAIMED` **and** `conversation_state.opt_out_confirmation_status` from `NONE → CLAIMED`, then **commit** (releasing the DB lock).
     3. **Only after commit**, call the external messaging provider.
   - **Failed / ambiguous confirmation dispatch:** `DISPATCHED` means **accepted by the external messaging provider**, **not** guaranteed delivery to the customer's device. If external dispatch returns an error → mark `DISPATCH_FAILED` / `opt_out_confirmation_status = 'DELIVERY_FAILED'`; if it times out after send → mark `UNKNOWN_DISPATCH`. Log the failure for ops audit without retrying or generating a second confirmation message. Duplicate `STOP` messages or delayed TMS recovery **never** trigger another confirmation.

### Flow H: No Reply (Single Reminder → Ops)
1. When conversation sits in `WAITING_FOR_CUSTOMER` with 0 customer turns past the reminder delay (`[VERIFY]` exact pilot delay; configurable, e.g. 15–30 min in demo), worker checks: `reminder_count == 0`, `owner == 'AI'`, not `OPTED_OUT`/suppressed, and state not terminal.
2. Insert the reminder as `READY_TO_DISPATCH` in `messages`, then run the **Transactional Outbox Claim** (Flow I step 3): atomically verify `owner == 'AI'`, matching `owner_version`, no suppression, and increment `reminder_count` from `0 → 1` (`CHECK (reminder_count <= 1)`) while flipping the row to `CLAIMED` **before** dispatching **at most one** reminder.
3. Schedule a follow-up `NO_REPLY_CHECK` job. If still silent when it fires (and still `owner == 'AI'`, not suppressed), transition to `NO_REPLY` → `HUMAN_HANDOFF` (create queue entry for Fatima's desk). **Never send a second reminder.**

### Flow I: Human Takeover, Transactional Outbox & Outbound Dispatch Race
To prevent a worker from checking ownership, releasing its DB lock, and then dispatching a stale AI message after takeover, **every outbound AI/reminder/system message uses a transactional outbox lifecycle on `messages.dispatch_status`:**

```
DRAFT → READY_TO_DISPATCH → CLAIMED → DISPATCHED | DISPATCH_FAILED | UNKNOWN_DISPATCH
                │
                ├──(takeover before claim)──► CANCELLED_BY_TAKEOVER
                └──(STOP before claim)──────► CANCELLED_BY_OPT_OUT
```

1. **Operator Take Over (`POST /api/conversations/{id}/takeover`) — single atomic DB transaction:**
   - Lock `conversation_state` row (`SELECT ... FOR UPDATE`).
   - Verify state allows takeover (`OPTED_OUT` cannot be resumed for sending).
   - Set `owner = 'HUMAN'`, increment `owner_version`, transition state to `HUMAN_HANDOFF`.
   - Insert active row in `human_assignments`.
   - **Cancel pending jobs:** Mark all pending AI/reminder/no-reply jobs for this `conversation_id` in `background_jobs` as `CANCELLED`.
   - **Invalidate queued outbound messages:** Atomically update every outbound `messages` row with `dispatch_status IN ('DRAFT', 'READY_TO_DISPATCH')` to `CANCELLED_BY_TAKEOVER` (`cancelled_reason = 'human_takeover'`).
   - Check if any outbound AI/reminder row is **already `CLAIMED`** (in flight). If so, return `in_flight_ai_message_warning = true` (and log timeline event) so the operator knows 1 prior message was already handed off to dispatch.
   - Append `HUMAN_TAKEOVER` to `shipment_timeline` and `audit_logs`.
2. **Producing an AI / reminder message:** Insert the prepared message into `messages` with `dispatch_status = 'READY_TO_DISPATCH'` and expected `owner_version_at_claim` (do **not** call the external messaging API while holding the LLM call open).
3. **Atomic Send-Claim Transaction (dispatcher before calling external messaging API):**
   - Begin DB transaction and execute `SELECT ... FROM conversation_state WHERE conversation_id = :id FOR UPDATE`.
   - **3a. Standard outbound messages (`message_purpose IN ('NORMAL_RECOVERY', 'REMINDER', 'HUMAN_REPLY', 'SYSTEM_NOTICE')`):**
     - Verify **all** invariants inside the lock:
       - `state != 'OPTED_OUT'` and phone hash is **not** in `customer_suppressions`,
       - for AI/reminder sends: `owner == 'AI'` and `owner_version == expected_version`; for human sends: `owner == 'HUMAN'`,
       - target message row still has `dispatch_status == 'READY_TO_DISPATCH'`.
     - **If any check fails:** update message to `CANCELLED_BY_TAKEOVER` (or `CANCELLED_BY_OPT_OUT`), commit, and **do NOT dispatch**. No standard AI, reminder, marketing, retry, or human message may ever bypass local suppression.
   - **3b. Narrow `OPT_OUT_CONFIRMATION` exception (strictly scoped — NOT a general suppression bypass):**
     - Starting from a row inserted with `dispatch_status = 'READY_TO_DISPATCH'`, allowed to be claimed **only** when **all five** conditions hold atomically under `SELECT conversation_state ... FOR UPDATE`:
       1. `messages.message_purpose == 'OPT_OUT_CONFIRMATION'`.
       2. `conversation_state.opt_out_confirmation_status == 'NONE'` (eligible for single-use transition to `'CLAIMED'`).
       3. `messages.conversation_id == conversation_state.conversation_id` AND `messages.suppression_id` matches the active `customer_suppressions.id` for the same `(tenant_id, phone_hash)`.
       4. Confirmation wording strictly matches the current `customer_suppressions.tms_opt_out_status` (`SUCCEEDED` wording vs pending/unknown/failed wording — never falsely claiming TMS success).
       5. `messages.dispatch_status == 'READY_TO_DISPATCH'` and no prior confirmation attempt exists for this conversation (`partial UNIQUE (conversation_id) WHERE message_purpose = 'OPT_OUT_CONFIRMATION'`).
     - Any message failing even one condition is rejected and logged as `SUPPRESSED_BY_OPT_OUT`.
     - If all five pass: **atomically** transition `messages.dispatch_status` from `READY_TO_DISPATCH → CLAIMED` **and** `conversation_state.opt_out_confirmation_status` from `NONE → CLAIMED`, record `claimed_by`/`claimed_at`/`owner_version_at_claim`, **commit** (releasing the DB lock), and **only then** invoke the external messaging provider.
   - **Commit & dispatch (standard rows from 3a):** Mark standard claimed rows `dispatch_status = 'CLAIMED'`, record `claimed_by`, `claimed_at`, and `owner_version_at_claim`, **commit** (releasing DB lock before network I/O), and **only then** invoke the external messaging API.
   - **Outcome definition:** Record `DISPATCHED` (**accepted by the external messaging provider — NOT guaranteed delivery to the customer's device**), `DISPATCH_FAILED`, or `UNKNOWN_DISPATCH` (timeout/dropped connection). Failed/ambiguous `OPT_OUT_CONFIRMATION` dispatches update `opt_out_confirmation_status` to `DELIVERY_FAILED` / `UNKNOWN_DISPATCH` and are **never** retried.
4. **Race with an already `CLAIMED` / in-flight external dispatch (honest boundary):**
   - **Takeover commits before Claim:** Guaranteed **not sent** (`CANCELLED_BY_TAKEOVER`).
   - **Claim commits before Takeover:** PostgreSQL **cannot atomically roll back an external messaging API call**. That single already-`CLAIMED` message may finish dispatching concurrently with takeover. The system surfaces `in_flight_ai_message_warning` to the operator UI/timeline and strictly guarantees **zero further AI or reminder messages** can be claimed or dispatched after takeover commits.
   - **Exact guarantee:** Serialized **at-most-one** claim per message row and zero *unclaimed* stale AI messages sent after takeover commit — *not* distributed transactional rollback across external messaging networks (`[VERIFY]` whether target messaging provider accepts a client idempotency key for `UNKNOWN_DISPATCH`).
5. **Operator replies** go through `POST /api/conversations/{id}/messages` (operator auth required, `owner == 'HUMAN'` required, still blocked by `customer_suppressions`).
6. **Release** → locks row, sets `owner = 'AI'`, increments `owner_version`, closes `human_assignments`, logs timeline/audit event.

### Flow J: Evaluation Conversation Flow (Real TMS Reads & Synchronous Write-Backs)
1. Assessment evaluator calls **`POST /api/eval/conversations`** supplying **`tms_api_key`** (exact remaining request/response fields preserved per official assessment spec `[VERIFY]`).
2. Backend validates inputs, **encrypts/references the evaluator-supplied `tms_api_key` securely** (scoped solely to this eval conversation/tenant — **never logged, never returned in responses, never shared across unrelated tenants**).
3. Using that **supplied `tms_api_key`** (with per-key rate limiting <30 rpm), backend calls the **real TMS API** to fetch the actual NDR event and shipment details (zero hardcoded AWBs or sample JSONL fixtures!).
4. Backend stores the eval conversation with `is_eval = true` (logically isolated from normal pilot dashboard views, KPI metrics, and seeded-data workflows — **never** used to skip TMS calls!).
5. Evaluator sends each customer turn via **`POST /api/eval/conversations/{id}/messages`**.
6. Backend runs the **exact same production pipeline** (hard `STOP` gate → deterministic extraction + PII redaction → AI → deterministic rules → TMS validation such as `GET /v1/pincodes/{pincode}`).
7. When an action (`reattempt`, `address_update`, `prepaid`, `rto`, `opt_out`) is triggered and validated, the backend executes the **real TMS write-back synchronously using the evaluator's `tms_api_key` and persistent `Idempotency-Key`**, verifies the outcome (handling `429`/`5xx`/`UNKNOWN` safely within request budget), updates DB/timeline, and **only then returns the completed agent response**.
8. On `opt_out`, local suppression is scoped strictly to the eval session/tenant key so eval runs don't pollute live pilot customer lists, while TMS opt-out genuinely executes on the evaluator's sandbox tenant.

---

## 6. AI Agent Architecture

### 6.1 Seven-Stage Decoupled Pipeline (with Fail-Closed PII Gate)

```
Customer Turn (raw -> saved only to access-restricted messages.body_raw)
  → [0] Hard Safety Pre-Check (OPTED_OUT / suppression / HUMAN owner / deterministic STOP keywords)
  → [Backend Deterministic Extractor] (local parsers extract pincode, house/flat line, landmark, city -> DB draft ONLY)
  → [Fail-Closed PII Gate & Redactor] (regex/parsers are helpers, NOT a guarantee; classifies SAFE_TO_SEND vs AMBIGUOUS_FAIL_CLOSED; masks phone, name, raw address -> placeholders; excludes city & pincode by default)
       ├── AMBIGUOUS_FAIL_CLOSED ──► SKIP LLM -> Deterministic field-by-field ask OR HUMAN_HANDOFF
       └── SAFE_TO_SEND ──► [1] Language Detection (en | hi | hinglish | ta — per-turn, never city-only)
                              → [2] Intent Classification
                              → [3] Non-PII Entity Extraction (day_offset, requested_date, slot, boolean flags ONLY)
                              → [4] Structured Output Validation (Pydantic v2 schema; retry once on invalid JSON)
  → [5] Deterministic Business Rules (merge DB draft + non-PII AI slots; IST window, no-Sunday, 6-digit + TMS pincode, no-promise)
  → [6] Action Execution (Backend Executor -> Revisioned Idempotent TMS API; LLM has ZERO tool access)
  → [7] Transactional Outbox Write (persist READY_TO_DISPATCH -> atomic CLAIMED lock/STOP check -> external dispatch)
```

> **Model safety rule:** Confidence is **never** the sole safety mechanism. High-confidence `STOP`, `RTO`, `address_update`, and `reattempt` outputs still pass mandatory deterministic validation; low-confidence outputs trigger clarification or `HUMAN_HANDOFF`.

### 6.2 Structured Output Schema (Non-PII LLM JSON Contract)

The LLM **never receives or outputs raw customer names, phone numbers, or street addresses**. Sensitive address values are extracted deterministically inside the backend and stored only in access-restricted DB fields.

| Field | Type | Notes |
| --- | --- | --- |
| `intent` | enum | `reattempt`, `address_update`, `prepaid`, `rto`, `no_promise_request`, `abusive`, `off_topic`, `opt_out`, `greeting_or_unclear`, `change_mind` |
| `language` | enum | `en`, `hi`, `hinglish`, `ta` |
| `confidence` | float (`0.0–1.0`) | Advisory signal only — never bypasses rules |
| `requested_date` | `str \| null` | Raw/normalized `YYYY-MM-DD` if explicitly stated |
| `day_offset` | `int \| null` | Relative days from today (IST) if stated (e.g., tomorrow=`1`) |
| `slot` | enum \| null | `morning`, `afternoon`, `evening` |
| `has_address_line_placeholder` | `bool` | Whether redacted turn included `<ADDRESS_LINE>` |
| `has_landmark_placeholder` | `bool` | Whether redacted turn included `<LANDMARK>` |
| `has_pincode_placeholder` | `bool` | Whether redacted turn included `<PINCODE>` |
| `refusal_confirmed` | `bool` | `true` only on clear refusal or insistent "never ordered" |
| `opt_out` | `bool` | `true` on STOP / explicit unsubscribe / do-not-message |
| `needs_human` | `bool` | `true` when confused, angry, multi-exception, or out-of-window |
| `response_notes` | `str \| null` | Safe slot-free hint for deterministic template / grounded reply |

### 6.3 Example Structured Outputs (PII-Free)

**1. Reattempt request (Hinglish)**
```json
{
  "intent": "reattempt", "language": "hinglish", "confidence": 0.94,
  "requested_date": null, "day_offset": 1, "slot": "evening",
  "has_address_line_placeholder": false, "has_landmark_placeholder": false, "has_pincode_placeholder": false,
  "refusal_confirmed": false, "opt_out": false, "needs_human": false
}
```
**2. Address correction (English — raw address masked before LLM; backend extractor validates `"40002"`)**
```json
{
  "intent": "address_update", "language": "en", "confidence": 0.91,
  "requested_date": null, "day_offset": null, "slot": null,
  "has_address_line_placeholder": true, "has_landmark_placeholder": true, "has_pincode_placeholder": true,
  "refusal_confirmed": false, "opt_out": false, "needs_human": false
}
```
*(Backend Deterministic Extractor parses the raw turn locally, extracts the 5-digit pincode candidate, rejects it against `^\d{6}$` without calling TMS, and prompts for the 6-digit pincode. No raw street address or landmark ever reached Gemini.)*

**3. Prepaid acceptance (Hindi)**
```json
{
  "intent": "prepaid", "language": "hi", "confidence": 0.92,
  "requested_date": null, "day_offset": null, "slot": null,
  "has_address_line_placeholder": false, "has_landmark_placeholder": false, "has_pincode_placeholder": false,
  "refusal_confirmed": false, "opt_out": false, "needs_human": false
}
```
**4. Customer refusal / insistent "never ordered" (Tamil)**
```json
{
  "intent": "rto", "language": "ta", "confidence": 0.93,
  "requested_date": null, "day_offset": null, "slot": null,
  "has_address_line_placeholder": false, "has_landmark_placeholder": false, "has_pincode_placeholder": false,
  "refusal_confirmed": true, "opt_out": false, "needs_human": false
}
```
**5. STOP / opt-out**
```json
{
  "intent": "opt_out", "language": "en", "confidence": 0.99,
  "requested_date": null, "day_offset": null, "slot": null,
  "has_address_line_placeholder": false, "has_landmark_placeholder": false, "has_pincode_placeholder": false,
  "refusal_confirmed": false, "opt_out": true, "needs_human": false
}
```

### 6.4 Edge-Case, Fallback & Escalation Strategy

| Scenario | System Behaviour |
| --- | --- |
| **Low confidence (`< 0.65`)** | Do **not** execute TMS write. Ask 1 concise clarifying question in detected language; after 2 consecutive low-confidence turns → `HUMAN_HANDOFF`. |
| **Missing required field** | Retain previously collected slots in `conversation_state.collected_data`; ask only for missing field(s) (e.g., landmark or 6-digit pincode). |
| **Customer changes mind** | Before `ACTION_IN_PROGRESS`: clear conflicting draft slots, re-collect, re-validate. After `SUCCEEDED`: do not auto-overwrite — route to `HUMAN_HANDOFF` so courier state is checked safely. |
| **Invalid JSON from LLM** | Retry **once** with strict repair prompt/schema. On second failure → fallback safe clarification or `HUMAN_HANDOFF`, log error (no PII), increment metric. |
| **Unsupported answer / policy violation** | Post-generation regex/rule guard checks outbound reply for forbidden promises (`discount`, `% off`, `refund`, `cashback`, `free delivery`, invented `http://` URLs). If triggered → replace with deterministic approved template in matching language (`no_promise` / `redirect`). |
| **Mixed languages (e.g. EN + HI/TA)** | Mirror the dominant script/register of the **latest customer turn** (e.g., Roman-script Hindi → Hinglish, Devanagari → Hindi, Tamil script → Tamil). Never force city-default language. |
| **LLM provider outage / timeout** | Short timeout (e.g. 8–10s), 1 retry; if unavailable → keep message saved, send polite holding reply (template) or enqueue for retry / `HUMAN_HANDOFF`. |
| **Cost discipline (≤₹10/rescue)** | Use Flash-tier model, compact system prompt, redacted short turn history (last 6–8 turns), and deterministic templates for confirmations/STOP/reminders to minimize tokens. |

---

## 7. Conversation State Machine

### 7.1 States & Meanings

| State | Meaning | Terminal? |
| --- | --- | --- |
| `NDR_CREATED` | NDR ingested & deduped; conversation shell created | No |
| `CONTACT_PENDING` | Initial contact job queued; awaiting send within 30-min SLA | No |
| `WAITING_FOR_CUSTOMER` | Outbound prompt (or single reminder) sent; awaiting reply | No |
| `COLLECTING_INFORMATION` | Active dialogue gathering missing/corrected fields | No |
| `VALIDATING_INFORMATION` | Deterministic rules + TMS pincode check running | No |
| `ACTION_PENDING` | Validated `action_requests` row created; waiting for executor | No |
| `ACTION_IN_PROGRESS` | TMS write HTTP call currently in flight (or `UNKNOWN` reconciling) | No |
| `RESOLVED` | Rescue action (`reattempt`, `address_update`, `prepaid`) `SUCCEEDED` & confirmed | Yes |
| `NO_REPLY` | Silent after initial message + **1** reminder (transitions to `HUMAN_HANDOFF`) | Transient→Handoff |
| `HUMAN_HANDOFF` | Owned by human operator (`owner=HUMAN`); AI & reminders paused | Active manual |
| `OPTED_OUT` | `STOP` received; TMS opt-out + permanent suppression applied | **Hard terminal** |
| `RTO_CONFIRMED` | Customer refused / never ordered; TMS RTO `SUCCEEDED` | Yes |
| `CLOSED` | Closed without TMS write (e.g., `close_politely` after abuse) | Yes (unless ops reopens) |

### 7.2 State Diagram

```mermaid
stateDiagram-v2
    [*] --> NDR_CREATED
    NDR_CREATED --> OPTED_OUT: phone_already_suppressed
    NDR_CREATED --> CONTACT_PENDING: enqueue_initial_outreach
    CONTACT_PENDING --> WAITING_FOR_CUSTOMER: initial_message_sent
    CONTACT_PENDING --> OPTED_OUT: stop_override
    CONTACT_PENDING --> HUMAN_HANDOFF: operator_takeover

    WAITING_FOR_CUSTOMER --> WAITING_FOR_CUSTOMER: send_single_reminder_max_1
    WAITING_FOR_CUSTOMER --> NO_REPLY: silent_after_reminder
    NO_REPLY --> HUMAN_HANDOFF: escalate_to_ops

    WAITING_FOR_CUSTOMER --> COLLECTING_INFORMATION: customer_replied
    COLLECTING_INFORMATION --> COLLECTING_INFORMATION: missing_or_invalid_field
    COLLECTING_INFORMATION --> VALIDATING_INFORMATION: candidate_fields_ready
    VALIDATING_INFORMATION --> COLLECTING_INFORMATION: validation_failed
    VALIDATING_INFORMATION --> ACTION_PENDING: validation_passed
    ACTION_PENDING --> ACTION_IN_PROGRESS: claim_and_call_tms

    ACTION_IN_PROGRESS --> RESOLVED: rescue_succeeded_confirmed
    ACTION_IN_PROGRESS --> RTO_CONFIRMED: rto_succeeded_confirmed
    ACTION_IN_PROGRESS --> HUMAN_HANDOFF: failed_exhausted_or_unknown

    COLLECTING_INFORMATION --> CLOSED: abuse_close_politely
    WAITING_FOR_CUSTOMER --> CLOSED: abuse_close_politely

    WAITING_FOR_CUSTOMER --> HUMAN_HANDOFF: low_conf_or_takeover
    COLLECTING_INFORMATION --> HUMAN_HANDOFF: low_conf_or_takeover
    HUMAN_HANDOFF --> COLLECTING_INFORMATION: operator_release

    WAITING_FOR_CUSTOMER --> OPTED_OUT: stop_override
    COLLECTING_INFORMATION --> OPTED_OUT: stop_override
    VALIDATING_INFORMATION --> OPTED_OUT: stop_override
    ACTION_PENDING --> OPTED_OUT: stop_override
    HUMAN_HANDOFF --> OPTED_OUT: stop_override

    RESOLVED --> [*]
    RTO_CONFIRMED --> [*]
    OPTED_OUT --> [*]
    CLOSED --> [*]
```

### 7.3 Key Guardrails & Forbidden Transitions
- **Allowed override priority:** `OPTED_OUT` > `HUMAN_HANDOFF` > normal AI flow.
- **Superseding customer-authorized changes (from `RESOLVED`):** If a customer explicitly requests a change *after* an earlier rescue action `SUCCEEDED` (e.g., changing delivery slot from morning to evening), the system does **not** blindly block it or duplicate the old action — it may either (a) create a new revision (`revision_no + 1`, `supersedes_action_id`) if policy confirms TMS supports modification (`[VERIFY]`), **or** (b) route to `HUMAN_HANDOFF` for operator verification. Replaying a duplicate message never creates a new revision.
- **Forbidden transitions:**
  - `OPTED_OUT → *` (no outbound AI, reminder, or operator auto-resume ever allowed; TMS outage does not lift suppression).
  - `RESOLVED / RTO_CONFIRMED → ACTION_PENDING` for the **same** `business_intent_id` (prevents duplicate TMS writes on replayed/late customer messages).
  - `ACTION_IN_PROGRESS` (or `UNKNOWN`) → starting a second concurrent action for the same `(ndr_event_id, action_type)`.
  - `WAITING_FOR_CUSTOMER → WAITING_FOR_CUSTOMER` reminder when `reminder_count >= 1`.
  - Any AI reply or transition while `owner == 'HUMAN'` (except recording inbound customer messages and `OPTED_OUT` legal override).
- **Duplicate message / repeated action prevention:** Client message dedup key (`external_msg_id` unique when present) + row-level lock (`SELECT ... FOR UPDATE`) on `conversation_state` + transactional outbox claim (`dispatch_status`) on `messages` + `UNIQUE (ndr_event_id, business_intent_id)` + partial unique index allowing at most **one** in-flight/ambiguous (`PENDING | IN_PROGRESS | UNKNOWN`) action per `(ndr_event_id, action_type)`.

---

## 8. Database Design (Normalized PostgreSQL — No Migrations Yet)

### 8.1 Pilot Tables vs Future Optional Tables

**Required Pilot Tables (12):** `tenants`, `shipments`, `ndr_events`, `conversations`, `messages`, `conversation_state`, `action_requests`, `action_attempts`, `shipment_timeline`, `human_assignments`, `customer_suppressions`, `background_jobs`  
**Lightweight Audit/Ops Tables (2 — Pilot Recommended):** `webhook_events`, `audit_logs`  
**Optional Future Table (`[FUTURE]`):** `brands` (pilot stores brand name on `shipments` to keep joins simple across 10 brands; normalize into `brands` table when brand-specific hold rules/billing/2,000-brand onboarding are introduced).

### 8.2 Table Specifications

| Table | Purpose | Key Columns & Types | PK / FKs / Unique Constraints | Key Indexes | Sensitive / Retention |
| --- | --- | --- | --- | --- | --- |
| `tenants` `[PILOT]` | Sandbox/org isolation & encrypted TMS ref | `id` uuid, `name` text, `tms_api_key_ref` text, `is_eval_tenant` bool, `rate_limit_rpm` int, `created_at` timestamptz | PK `id`; UQ `name` | — | Secret ref only (no raw key in logs); keep |
| `brands` `[FUTURE]` | Per-brand policy, hold days, SLA config | `id` uuid, `tenant_id` uuid, `name` text, `policy_json` jsonb | PK `id`; FK `tenant_id`; UQ `(tenant_id, name)` | — | Non-PII; keep |
| `shipments` `[PILOT]` | Current shipment snapshot per AWB | `id` uuid, `tenant_id` uuid, `awb` text, `brand_name` text, `payment_mode` text, `cod_amount_inr` int, `customer_name` text, `customer_phone_hash` text, `customer_phone_enc` text, `city` text, `pincode` text, `address_line1_enc` text, `preferred_language` text | PK `id`; FK `tenant_id`; UQ `(tenant_id, awb)` | `(tenant_id, brand_name)`, `(tenant_id, customer_phone_hash)` | **PII:** name, phone, address (encrypt/restrict); purge/anonymize per policy `[VERIFY]` |
| `ndr_events` `[PILOT]` | Immutable ingested NDR records | `id` uuid, `tenant_id` uuid, `shipment_id` uuid, `ndr_id` text, `reason_code` text, `courier_remark` text, `attempt_no` int, `attempted_at` timestamptz, `source` text (`webhook\|poll\|sandbox\|eval`), `created_at` timestamptz | PK `id`; FK `tenant_id`, `shipment_id`; **UQ `(tenant_id, ndr_id)`** | `(tenant_id, reason_code)`, `attempted_at` | Non-PII metadata (items JSONB minimal SKU/name/qty); retain 90–365d `[VERIFY]` |
| `conversations` `[PILOT]` | Logical chat thread per NDR (incl. isolated eval credential ref) | `id` uuid, `tenant_id` uuid, `ndr_event_id` uuid, `shipment_id` uuid, `channel` text, `detected_language` text, `is_eval` bool, `eval_tms_key_enc` text (nullable; eval only, encrypted at rest, never logged/returned), `started_at` timestamptz, `resolved_at` timestamptz | PK `id`; FK `tenant_id`, **`(tenant_id, shipment_id, ndr_event_id)`**, `(tenant_id, shipment_id)`; **UQ `(ndr_event_id)`**, **`UQ (tenant_id, ndr_event_id, id)`** | `(tenant_id, is_eval, started_at)` | `eval_tms_key_enc`: **Secret** — scoped per eval conversation/tenant, purged after eval TTL `[VERIFY]` |
| `conversation_state` `[PILOT]` | Hot mutable state + concurrency locks | `conversation_id` uuid, `state` text, `owner` text (`AI\|HUMAN`), `owner_version` int, `reminder_count` int (`CHECK <= 1`), `collected_data` jsonb, `low_conf_count` int, **`opt_out_confirmation_status` text** (`NONE\|CLAIMED\|DISPATCHED\|DELIVERY_FAILED\|UNKNOWN_DISPATCH`), `updated_at` timestamptz | PK/FK `conversation_id` | `(state, owner)` | `collected_data` may hold draft address until applied; clear sensitive draft on close |
| `messages` `[PILOT]` | Full ordered chat transcript + **transactional outbox** | `id` uuid, **`tenant_id` uuid**, `conversation_id` uuid, `sender_type` text (`customer\|ai\|human\|system`), **`message_purpose` text** (`INBOUND\|NORMAL_RECOVERY\|REMINDER\|HUMAN_REPLY\|OPT_OUT_CONFIRMATION\|SYSTEM_NOTICE`), `suppression_id` uuid (nullable FK, set **only** on `OPT_OUT_CONFIRMATION`), `body_raw` text, `body_redacted` text, `language` text, `ai_meta_json` jsonb, `token_cost_inr` numeric, `external_msg_id` text, **`dispatch_status` text** (`DRAFT\|READY_TO_DISPATCH\|CLAIMED\|DISPATCHED\|DISPATCH_FAILED\|CANCELLED_BY_TAKEOVER\|CANCELLED_BY_OPT_OUT\|UNKNOWN_DISPATCH`), `claimed_by` text, `claimed_at` timestamptz, `owner_version_at_claim` int, `cancelled_reason` text, `external_dispatch_id` text, `created_at` timestamptz | PK `id`; FK `tenant_id`, **`(tenant_id, conversation_id)`**, nullable **`(tenant_id, suppression_id)`**; UQ `(conversation_id, external_msg_id)` (partial non-null); **partial UQ `(conversation_id) WHERE message_purpose = 'OPT_OUT_CONFIRMATION'`** | `(conversation_id, created_at)`, `(conversation_id, dispatch_status)` | `body_raw` is **PII-bearing** (access-restricted); `body_redacted` safe for LLM/debug; `DISPATCHED` = provider accepted (not device delivery) |
| `action_requests` `[PILOT]` | Revisioned logical business actions to apply to TMS | `id` uuid, `tenant_id` uuid, `ndr_event_id` uuid, `conversation_id` uuid, `action_type` text (`reattempt\|address_update\|prepaid\|rto\|opt_out`), **`business_intent_id` text**, **`revision_no` int**, **`supersedes_action_id` uuid (nullable self-FK)**, `is_current` bool, `payload_json` jsonb, **`payload_hash` text (64-hex SHA-256)**, **`idempotency_key` text**, `status` text (`PENDING\|IN_PROGRESS\|SUCCEEDED\|FAILED\|UNKNOWN\|SUPERSEDED`), **`verification_status` text (`UNVERIFIED\|VERIFIED\|MISMATCH\|RECONCILED_FROM_READ`)**, `reconciliation_attempts` int, `last_reconciled_at` timestamptz, `error_code` text, `tms_ref` text, `created_at`, `updated_at` | PK `id`; FK `tenant_id`, `(tenant_id, ndr_event_id)`, **`(tenant_id, ndr_event_id, conversation_id)`**, self-FK `(tenant_id, supersedes_action_id)`; **UQ `(ndr_event_id, action_type, revision_no)`**, **UQ `(ndr_event_id, business_intent_id)`**, **UQ `idempotency_key`**, **UQ `(tenant_id, id, payload_hash)`**, **partial UQ `(ndr_event_id, action_type) WHERE status IN ('PENDING','IN_PROGRESS','UNKNOWN')`**, **partial UQ `(ndr_event_id, action_type) WHERE is_current = true`** | `(status, updated_at)` | `payload_json` may hold validated address; `payload_hash` computed via Python canonical JSON SHA-256 (Subphase 2.1 migration `20261222_0002`) |
| `action_attempts` `[PILOT]` | Every HTTP attempt against TMS per request | `id` uuid, `tenant_id` uuid, `action_request_id` uuid, `attempt_no` int, **`payload_hash` text (64-hex SHA-256)**, `http_status` int, `error_code` text, `outcome` text (`SUCCEEDED\|RETRYABLE\|TERMINAL\|UNKNOWN`), `latency_ms` int, `started_at`, `finished_at` | PK `id`; FK `tenant_id`, `(tenant_id, action_request_id)`, **`(tenant_id, action_request_id, payload_hash) → action_requests(tenant_id, id, payload_hash)`** (`RESTRICT`); UQ `(action_request_id, attempt_no)` | `(action_request_id)` | **No raw PII or auth headers**; DB-enforced hash match against parent `action_requests` |
| `shipment_timeline` `[PILOT]` | Append-only chronological timeline for UI | `id` uuid, `tenant_id` uuid, `shipment_id` uuid, `ndr_event_id` uuid, `event_type` text, `actor` text (`system\|ai\|human\|tms\|customer`), `summary` text, `metadata_json` jsonb, `created_at` timestamptz | PK `id`; FK `tenant_id`, `shipment_id`, `ndr_event_id` | `(shipment_id, created_at)` | Summaries must be **PII-safe** (e.g. masked pincode/city only) |
| `human_assignments` `[PILOT]` | Tracks operator takeover/release history | `id` uuid, `tenant_id` uuid, `conversation_id` uuid, `operator_id` text, `reason` text, `taken_over_at` timestamptz, `released_at` timestamptz | PK `id`; FK `tenant_id`, `conversation_id` | `(conversation_id, released_at)` partial active | Operator ID (internal); retain 180d |
| `customer_suppressions` `[PILOT]` | Permanent `STOP` / opt-out blocklist (tenant-scoped) | `id` uuid, `tenant_id` uuid, `phone_hash` text, `source` text, `awb` text, `tms_opt_out_status` text (`PENDING\|SUCCEEDED\|UNKNOWN\|FAILED_NEEDS_REVIEW`), `created_at` timestamptz | PK `id`; FK `tenant_id`; **UQ `(tenant_id, phone_hash)`** | `(tenant_id, phone_hash)` | **Hashed phone only** (tenant-scoped HMAC `[VERIFY]` cross-tenant global policy); **indefinite retention** (legal) |
| `background_jobs` `[PILOT]` | Durable Postgres job queue | `id` uuid, `tenant_id` uuid, `conversation_id` uuid (nullable), `job_type` text, `dedup_key` text, `payload_json` jsonb, `status` text (`PENDING\|RUNNING\|DONE\|CANCELLED\|FAILED`), `run_at` timestamptz, `attempts` int, `max_attempts` int, `locked_at`, `last_error` text | PK `id`; FK `tenant_id`, nullable FK `conversation_id`; UQ `dedup_key` (partial `PENDING\|RUNNING`) | `(status, run_at)`, `(conversation_id, status)` | IDs only (no raw PII or API keys in payloads) |
| `webhook_events` `[PILOT]` | Raw webhook audit & replay protection | `id` uuid, `tenant_id` uuid, `event_type` text, `external_event_id` text, `ndr_id` text, `processed_status` text, `received_at` timestamptz | PK `id`; FK `tenant_id`; UQ `(tenant_id, external_event_id)` (if header exists `[VERIFY]`) | `(received_at)`, `ndr_id` | Store minimal metadata, scrub PII fields |
| `audit_logs` `[PILOT]` | Immutable security/compliance trail | `id` uuid, `tenant_id` uuid, `actor_type` text, `actor_id` text, `action` text, `entity_type` text, `entity_id` text, `diff_summary` jsonb, `created_at` timestamptz | PK `id`; FK `tenant_id` | `(tenant_id, entity_type, entity_id, created_at)` | **Zero raw PII/secrets**; append-only, 1+ yr retention |

> **Tenant & credential isolation note:** All live pilot traffic belongs to the pilot tenant (`is_eval_tenant=false`). Evaluation requests run under an isolated eval tenant scope (`is_eval_tenant=true`) or per-eval-conversation encrypted key (`conversations.eval_tms_key_enc`), keeping eval shipments, metrics, and `customer_suppressions` isolated from live pilot operations while still calling the real TMS API. *Cross-tenant `STOP` sharing vs tenant-scoped suppression is marked `[VERIFY]`.*

### 8.3 Entity-Relationship Diagram

```mermaid
erDiagram
    TENANTS ||--o{ SHIPMENTS : owns
    TENANTS ||--o{ NDR_EVENTS : ingests
    TENANTS ||--o{ CONVERSATIONS : scopes
    TENANTS ||--o{ ACTION_REQUESTS : scopes
    TENANTS ||--o{ ACTION_ATTEMPTS : scopes
    TENANTS ||--o{ SHIPMENT_TIMELINE : scopes
    TENANTS ||--o{ HUMAN_ASSIGNMENTS : scopes
    TENANTS ||--o{ CUSTOMER_SUPPRESSIONS : enforces
    TENANTS ||--o{ BACKGROUND_JOBS : queues
    TENANTS ||--o{ WEBHOOK_EVENTS : receives
    TENANTS ||--o{ AUDIT_LOGS : records

    SHIPMENTS ||--o{ NDR_EVENTS : has
    SHIPMENTS ||--o{ SHIPMENT_TIMELINE : logs
    NDR_EVENTS ||--|| CONVERSATIONS : spawns
    NDR_EVENTS ||--o{ ACTION_REQUESTS : triggers
    NDR_EVENTS ||--o{ SHIPMENT_TIMELINE : annotates
    CONVERSATIONS ||--|| CONVERSATION_STATE : tracks
    CONVERSATIONS ||--o{ MESSAGES : contains
    CONVERSATIONS ||--o{ HUMAN_ASSIGNMENTS : assigned_to
    CONVERSATIONS ||--o{ ACTION_REQUESTS : requests
    CONVERSATIONS ||--o{ BACKGROUND_JOBS : schedules
    CUSTOMER_SUPPRESSIONS ||--o{ MESSAGES : authorizes_single_conf
    ACTION_REQUESTS ||--o{ ACTION_ATTEMPTS : executes
    ACTION_REQUESTS ||--o| ACTION_REQUESTS : supersedes

    TENANTS {
        uuid id PK
        text name UK
        text tms_api_key_ref
        bool is_eval_tenant
        int rate_limit_rpm
    }
    SHIPMENTS {
        uuid id PK
        uuid tenant_id FK "composite UQ(tenant_id,awb)"
        text awb "composite UQ(tenant_id,awb)"
        text brand_name
        int cod_amount_inr
        text customer_phone_hash
        text city
        text pincode
    }
    NDR_EVENTS {
        uuid id PK
        uuid tenant_id FK "composite UQ(tenant_id,ndr_id)"
        uuid shipment_id FK
        text ndr_id "composite UQ(tenant_id,ndr_id)"
        text reason_code
        int attempt_no
        timestamptz attempted_at
    }
    CONVERSATIONS {
        uuid id PK
        uuid tenant_id FK
        uuid ndr_event_id UK
        uuid shipment_id FK
        text detected_language
        bool is_eval
        text eval_tms_key_enc
        timestamptz resolved_at
    }
    CONVERSATION_STATE {
        uuid conversation_id PK
        text state
        text owner
        int owner_version
        int reminder_count
        text opt_out_confirmation_status
    }
    MESSAGES {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        text sender_type
        text message_purpose
        uuid suppression_id FK
        text body_redacted
        text dispatch_status
        int owner_version_at_claim
        timestamptz claimed_at
        numeric token_cost_inr
        timestamptz created_at
    }
    ACTION_REQUESTS {
        uuid id PK
        uuid tenant_id FK
        uuid ndr_event_id FK
        uuid conversation_id FK
        text action_type
        text business_intent_id
        int revision_no
        uuid supersedes_action_id FK
        bool is_current
        text payload_hash
        text idempotency_key UK
        text status
        text verification_status
        int reconciliation_attempts
    }
    ACTION_ATTEMPTS {
        uuid id PK
        uuid tenant_id FK
        uuid action_request_id FK
        int attempt_no
        text payload_hash FK
        int http_status
        text outcome
    }
    SHIPMENT_TIMELINE {
        uuid id PK
        uuid tenant_id FK
        uuid shipment_id FK
        uuid ndr_event_id FK
        text event_type
        text actor
        text summary
    }
    HUMAN_ASSIGNMENTS {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        text operator_id
        timestamptz released_at
    }
    CUSTOMER_SUPPRESSIONS {
        uuid id PK
        uuid tenant_id FK "composite UQ(tenant_id,phone_hash)"
        text phone_hash "composite UQ(tenant_id,phone_hash)"
        text tms_opt_out_status
    }
    BACKGROUND_JOBS {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        text job_type
        text dedup_key "partial UQ(active)"
        text status
        timestamptz run_at
    }
    WEBHOOK_EVENTS {
        uuid id PK
        uuid tenant_id FK
        text event_type
        text ndr_id
        text processed_status
    }
    AUDIT_LOGS {
        uuid id PK
        uuid tenant_id FK
        text action
        text entity_type
        text entity_id
    }
```

> **ER uniqueness legend:** Standalone `UK` labels denote **single-column global uniqueness** only (`tenants.name`, `conversations.ndr_event_id`, `action_requests.idempotency_key`). Tenant-scoped **composite** and **partial** constraints are not marked as standalone `UK`:
> - `shipments`: `UNIQUE (tenant_id, awb)`
> - `ndr_events`: `UNIQUE (tenant_id, ndr_id)`, `UNIQUE (tenant_id, shipment_id, id)` *(backs `conversations` & `shipment_timeline` composite FKs)*
> - `conversations`: `UNIQUE (tenant_id, ndr_event_id, id)` *(backs `action_requests` composite FK)*
> - `customer_suppressions`: `UNIQUE (tenant_id, phone_hash)`, `UNIQUE (tenant_id, id)` *(backs `messages` composite FK)*
> - `action_requests`: `UNIQUE (ndr_event_id, action_type, revision_no)`, `UNIQUE (ndr_event_id, business_intent_id)`, `UNIQUE (tenant_id, id, payload_hash)` *(backs `action_attempts` payload-hash composite FK)*, partial `UNIQUE (ndr_event_id, action_type) WHERE status IN ('PENDING','IN_PROGRESS','UNKNOWN')`, partial `UNIQUE (ndr_event_id, action_type) WHERE is_current = true`
> - `messages`: partial `UNIQUE (conversation_id, external_msg_id)` (non-null) and partial `UNIQUE (conversation_id) WHERE message_purpose = 'OPT_OUT_CONFIRMATION'`
> - `human_assignments`: partial `UNIQUE (conversation_id) WHERE released_at IS NULL`
> - `background_jobs`: partial `UNIQUE (tenant_id, dedup_key) WHERE status IN ('PENDING','RUNNING')`

---

## 9. TMS Integration Design

### 9.1 Verified Endpoints (from `GET https://d2fx6o52qv8n2b.cloudfront.net/`, read-only 2026-12-21)

**Auth:** `Authorization: Bearer <key>` · **Rate Limit:** `30 requests/minute/key (429 + Retry-After)` · **Reliability:** flaky, retry `5xx` · **Write Idempotency:** `Idempotency-Key` header · **Re-attempt Rule:** today to +3 days (IST), not Sunday.

| Method & Path (Verified) | Request Body (Documented) | Purpose |
| --- | --- | --- |
| `POST /v1/sandbox/tenants` | `{"name"}` | Create tenant key (manual bootstrap; not auto-called by app) |
| `GET /v1/ndr?status=open\|closed&page=1&per_page=50` | query (`?awb=` supported) | Paginated NDR feed (`next_page: null` at end) |
| `GET /v1/shipments/{awb}` | — | Fetch shipment, status, and timeline |
| `POST /v1/shipments/{awb}/reattempt` | `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note"}` | Schedule re-attempt (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/address` | `{"line1","landmark","city","pincode"}` | Update address (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/payment-mode` | `{"mode":"prepaid"}` | Switch COD → prepaid (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/rto` | `{"reason"}` | Mark shipment RTO (`Idempotency-Key`) |
| `POST /v1/shipments/{awb}/opt-out` | `{}` | Suppress customer (`Idempotency-Key`) |
| `GET /v1/pincodes/{pincode}` | — | Check pincode serviceability |
| `POST /v1/webhooks` | `{"url"}` | Register for `ndr.created` events |
| `POST /v1/sandbox/ndr` | `{"reason_code","language","customer_name"}` | Create synthetic test NDR |

**Details NOT in the text docs — MUST verify in Phase 0.3 (`[VERIFY]`):** exact response JSON schemas (including whether `payment-mode` returns a payment URL, exact `serviceable` field on `/v1/pincodes/{pincode}`, exact `GET /v1/shipments/{awb}` timeline structure), webhook payload & signature header, `Idempotency-Key` retention/TTL, and whether `note`/`reason` are required or max-length bounded.

### 9.2 Rate Limiting, Timeout, Retry & Polling Design
- **Global <30 req/min limiter:** Keep a **24–26 req/min ceiling** (safety margin below 30 rpm) via a DB-backed token-bucket / sliding-window table row per tenant so both `api` and `worker` share one budget. Prioritize interactive writes (`opt_out`, `reattempt`, `address`, `prepaid`, `rto`) and pincode lookups ahead of background polling.
- **Timeouts:** Connect timeout `3s`, read timeout `12s` (writes `15s`) so slow TMS calls never starve FastAPI worker threads.
- **Retry policy:**
  - `429 Too Many Requests`: honor `Retry-After` header (cap + jitter); do not count as permanent failure.
  - `5xx` / network connect error (pre-send): exponential backoff with full jitter (e.g., `1s, 2s, 4s, 8s, 16s`, max 5 attempts).
  - `4xx` (except `429` and transient `408`): **do not retry** — surface terminal validation/domain error.
- **Pagination & polling:** Worker polls `status=open&page=1&per_page=50` following `next_page` until `null` (respecting rate budget), then sleeps (e.g. 60s demo / configurable). Overlap with `ndr.created` webhooks is fully safe due to `UNIQUE (tenant_id, ndr_id)`.
- **Pincode caching:** Cache `GET /v1/pincodes/{pincode}` results (e.g., 24h TTL in DB/memory) to conserve the 30 req/min budget.
- **Webhook handling:** Fast ACK (`202`/`200`) after schema validation and durable write; heavy work happens asynchronously in the worker. Signature verification added if supported by TMS `[VERIFY]`.

### 9.3 Action Execution Lifecycle, Revisions & `UNKNOWN` Recovery

```
PENDING ──(claim)──► IN_PROGRESS ──(TMS 2xx)──────────► SUCCEEDED ──(later rev succeeds)──► SUPERSEDED
                          │
                          ├──(4xx non-retryable)──────► FAILED
                          │
                          └──(read timeout / dropped ─► UNKNOWN
                              conn after bytes sent)       │
                                  ┌────────────────────────┴─────────────────────┐
                                  │ Reconcile via GET /v1/shipments/{awb} OR     │
                                  │ replay POST with the EXACT SAME              │
                                  │ Idempotency-Key (NEVER generate a new key!)  │
                                  └────────────────────────┬─────────────────────┘
                                                           ▼
                                              SUCCEEDED / FAILED / HUMAN_HANDOFF
```

**Distinguishing retries, duplicates, and legitimate revisions:**

| Scenario | `business_intent_id` | `revision_no` | `idempotency_key` | Behaviour |
| --- | --- | --- | --- | --- |
| **Retry of same failed/5xx action** | Same | Same | **Same key** | Re-attempt HTTP call against TMS; new row in `action_attempts` |
| **Duplicate message / webhook replay** | Same | Same | **No new row** | Blocked by `UNIQUE (ndr_event_id, business_intent_id)` / `external_msg_id` |
| **Ambiguous timeout (`UNKNOWN`)** | Same | Same | **Same key ONLY** | Reconcile via `GET /v1/shipments/{awb}` or replay **same** key; never mint a new key |
| **New customer-authorized change after `SUCCEEDED`** *(e.g. slot morning → evening)* | **New** | `prev + 1` | **New key** | Allowed only after previous revision is no longer `PENDING/IN_PROGRESS/UNKNOWN`; sets `supersedes_action_id` and marks prior row `SUPERSEDED` once policy & new write succeed |

- **Why `UNKNOWN` matters:** A read timeout does **not** mean the TMS write failed — the server may have already scheduled the courier run before the response dropped. Treating it as `FAILED` and minting a new `Idempotency-Key` risks the double-booking penalty Karan warned about.
- **No unverified exactly-once claims:** Until TMS `Idempotency-Key` retention/TTL, replay status codes, and payload-mismatch behavior are verified against the live sandbox (`[VERIFY]`), this architecture **minimizes** duplicate writes through local locks + persistent keys rather than claiming strict end-to-end exactly-once guarantees from the TMS.

---

## 10. Security and Privacy Architecture

- **Sensitive data classification:** `customer.name`, `customer.phone`, `address.line1`, `landmark` = **High PII**; `pincode`, `city` = Quasi-identifier; `TMS API key` (including evaluator-supplied `tms_api_key`), `Gemini API key`, `DB URL`, operator secret = **Secrets**.
- **Five-layer data separation (explicit PII boundary):**

| Data Layer | Examples | Where Stored / Sent |
| --- | --- | --- |
| **1. Raw customer message** | Unedited text (may contain address, landmark, phone, name) | `messages.body_raw` (access-restricted DB only); **never** sent to LLM or logs |
| **2. Redacted message** | Same turn with `<PHONE>`, `<NAME>`, `<ADDRESS_LINE>`, `<LANDMARK>`, `<PINCODE>` | `messages.body_redacted`; **permitted** for LLM intent/language detection |
| **3. Structured extracted fields** | Backend-parsed `line1`, `landmark`, `pincode`, `city` (plus non-PII `day_offset`, `slot`) | Validated in backend memory; written to `conversation_state` / `action_requests` |
| **4. Sensitive DB records** | Encrypted phone/address, `eval_tms_key_enc`, `messages.body_raw` | PostgreSQL (TLS + managed encryption + access control); excluded from dashboards/exports |
| **5. Data permitted to leave backend** | **To LLM:** `SAFE_TO_SEND` redacted turn + minimal non-PII NDR metadata (`reason_code`, `attempt_no`, `brand`) — **`city` and `pincode` excluded by default** unless genuinely required `[VERIFY]` · **To TMS:** validated operational payload + `Idempotency-Key` · **To Logs/Traces/Errors:** IDs, status codes, latency, cost | Strict allowlist serializer before every external HTTP call |

- **Fail-closed PII boundary (regex is a helper, NOT a guarantee):** Regex and keyword parsers are **not** perfect — free-text Hinglish/Hindi/Tamil transliterations, typos, unlabelled landmarks, apartment names without numbers, and obfuscated phone numbers (e.g., words or spaces) can evade patterns. Therefore, the system does **not** rely on regex alone to claim safety; it applies a **confidence-based fail-closed gate**:
  - **`SAFE_TO_SEND`:** Turn is cleanly parsed with high confidence, contains no unexplained digit runs or unparsed address-like spans, and has all known identifiers redacted (`<PHONE>`, `<NAME>`, `<ADDRESS_LINE>`, `<LANDMARK>`, `<PINCODE>`). Only these turns may call Gemini.
  - **`AMBIGUOUS_FAIL_CLOSED`:** Turn cannot be confidently classified as PII-free/safely redacted (e.g., unparsed free text during `ADDRESS_ISSUE`, unexpected digits, obfuscated phones, multi-line paste, or low parser confidence). **The ambiguous raw message is NEVER sent to Gemini.** The backend falls back immediately to deterministic field-by-field clarification (asking for one field at a time: `pincode`, then `landmark`, then `house/flat`) or escalates to `HUMAN_HANDOFF`.
  - **Defense-in-depth:** (1) Prefer **structured input slots** in the chat UI for address collection; (2) exclude `city` and `pincode` from outbound LLM payloads by default (both are validated deterministically in backend); (3) verify Gemini paid-tier / zero-data-retention terms `[VERIFY]` as an additional contractual safeguard.
- **Evaluator `tms_api_key` security:** Accepted only over HTTPS in `POST /api/eval/conversations`, encrypted at rest in `conversations.eval_tms_key_enc` (or kept in a scoped secret ref), **never logged, never echoed in responses, never reused across tenants**, and cleared/purged after eval TTL `[VERIFY]`.
- **PII-safe logs, traces, exceptions, and provider error reports:** Structured logging filters, trace exporters, exception handlers, and LLM/HTTP client error wrappers must strip `phone`, `name`, `line1`, `landmark`, `city`, `pincode`, `Authorization`, `tms_api_key`, `Cookie`, `api_key`, and **raw request/response bodies** (disable echoing prompts or `body_raw` inside tracebacks or model-provider error reports). Trace IDs (`request_id`, `conversation_id`, `ndr_id`, `awb`) preserve full debuggability without PII.
- **Secret management & env vars:** All credentials live in platform env vars (Vercel / Render / Railway secrets); zero secrets committed; `.gitignore` permanently blocks `.env*` and `data/private/`.
- **Database access & encryption:** TLS in transit (`sslmode=require`); managed encryption at rest (Supabase); phone/address/`eval_tms_key_enc` encrypted at the application layer using **AES-256-GCM** (`cryptography`, 32-byte env key, fresh 12-byte CSPRNG nonce, versioned envelope w/ `previous_keys` rotation and optional AAD in [backend/app/core/crypto.py](backend/app/core/crypto.py)), while `customer_phone_hash` uses a **separate** env-injected pepper with versioned **HMAC-SHA256** (`<ver>:<64-hex>`) over E.164-normalized phone numbers for deduplication and `STOP` lookups without plaintext.
- **RBAC & operator access (implemented in Phase 4.2 — see [docs/PHASE_4_2_DESIGN.md](docs/PHASE_4_2_DESIGN.md)):** Persistent `operators` (stdlib `hashlib.scrypt` password hashes, no plaintext/public registration) and `operator_sessions` (SHA-256 digests of opaque CSPRNG tokens in `HttpOnly`, `SameSite=lax`, prod-`Secure` cookies with rotation/revocation/expiry), session-bound `X-CSRF-Token` + `Origin`/`Referer` validation for cookie writes, explicit `CORS_ORIGINS` (no wildcard `*`), controlled provisioning CLI (`backend/scripts/provision_operator.py`), and default-deny RBAC across `ADMIN`, `MANAGER`, and `OPERATOR` (backward-compatible HMAC Bearer preserved for trusted non-browser API callers). `[FUTURE]`: SSO/OIDC, MFA, login rate limiting.
- **Tenant isolation:** Every query filters explicitly by `tenant_id`; composite unique keys include `tenant_id` (`(tenant_id, awb)`, `(tenant_id, ndr_id)`, `(tenant_id, phone_hash)`). Evaluation conversations run under isolated eval tenant/credential scope so they never mix with live pilot dashboards or metrics.
- **STOP suppression:** Checked **both** on ingestion (never contact suppressed phone) and at the atomic outbound send boundary (even reminders, retries, and human operator sends cannot bypass it). Only hashed phone stored in `customer_suppressions` for indefinite legal retention. TMS outage **never** disables local suppression.
- **Raw pilot data hygiene:** `data/private/` remains gitignored and read-only; never copied into docs, tests, or deployed container images.

---

## 11. API Contract Design (Planned — Not Yet Implemented)

### 11.1 Exact Evaluation Endpoints (Preserved Verbatim — Real TMS Required)
- **`POST /api/eval/conversations`** — Evaluator supplies **`tms_api_key`** (along with remaining official spec fields `[VERIFY]`). Backend uses that supplied key to fetch the **real** NDR and shipment from the Dellivery TMS (never hardcoded AWBs or sample JSONL records!), initializes an isolated eval conversation (`is_eval = true`), and stores the credential securely (`eval_tms_key_enc`, never logged/returned).
- **`POST /api/eval/conversations/{id}/messages`** — Submits the next customer turn. Runs the full production pipeline (hard `STOP` gate → deterministic extraction + PII redaction → AI → deterministic rules → TMS validation) and **executes required real TMS write-backs synchronously using the evaluator's `tms_api_key` before returning the completed agent response**.

> **Isolation rule:** `is_eval = true` isolates evaluation traffic from the normal pilot dashboard, KPI metrics, and seeded-data workflows **only** — it is **never** permission to skip, mock, or bypass TMS reads/writes.  
> **Important `[VERIFY]`:** Besides the confirmed endpoint paths and `tms_api_key` input on `POST /api/eval/conversations`, exact remaining JSON request/response field names must follow the official assessment specification verbatim (not invented here).

### 11.2 Internal & External API Surface

| Surface | Method & Path | Auth | Purpose |
| --- | --- | --- | --- |
| **Webhook** | `POST /api/webhooks/tms` | Webhook secret/token `[VERIFY]` | Receive `ndr.created` from TMS, validate, dedupe, ack fast |
| **Customer (Simulated)** | `POST /api/chat/{token}/messages` | Opaque thread token | Submit simulated customer reply for live demo |
| **Customer (Simulated)** | `GET /api/chat/{token}` | Opaque thread token | Fetch customer-visible thread (no internal metadata) |
| **Operator** | `POST /api/ndr/ingest/trigger` | Operator auth | Manual poll trigger for demo/recovery |
| **Operator** | `GET /api/shipments` | Operator auth | Paginated/filtered shipment & NDR list (`is_eval=false` only) |
| **Operator** | `GET /api/shipments/{awb}` | Operator auth | Shipment detail + masked customer info + latest NDR/action |
| **Operator** | `GET /api/shipments/{awb}/timeline` | Operator auth | Append-only shipment timeline events |
| **Operator** | `GET /api/conversations` | Operator auth | Live queue (`is_eval=false`; filter `HUMAN_HANDOFF`, `NO_REPLY`, `OPTED_OUT`, etc.) |
| **Operator** | `GET /api/conversations/{id}/messages` | Operator auth | Full thread + AI metadata + action status |
| **Operator** | `POST /api/conversations/{id}/messages` | Operator auth | Send human operator message (requires `owner=HUMAN`, blocked if suppressed) |
| **Operator** | `POST /api/conversations/{id}/takeover` | Operator auth | Atomic `AI → HUMAN` lock; cancels queued jobs & `READY_TO_DISPATCH` outbox rows; returns `in_flight_ai_message_warning` if already `CLAIMED` |
| **Operator** | `POST /api/conversations/{id}/release` | Operator auth | Atomic `HUMAN → AI` release |
| **Operator** | `GET /api/metrics` | Operator auth | Rescued count, RTO/reattempt/contact rates, handoff/opt-out, failed TMS writes, ₹/rescue breakdown (`is_eval=false` only) |
| **Eval** | `POST /api/eval/conversations` | Supplied `tms_api_key` | Start real-TMS eval conversation *(exact remaining schema `[VERIFY]`)* |
| **Eval** | `POST /api/eval/conversations/{id}/messages` | Eval session + stored key | Run turn & execute real TMS writes synchronously *(exact schema `[VERIFY]`)* |
| **Ops / Health** | `GET /health` | Public | Liveness check (process up) |
| **Ops / Health** | `GET /health/ready` | Public | Readiness check (DB reachable, worker heartbeat fresh) |

---

## 12. Deployment Architecture (Unattended Live Demo)

- **Frontend (`Vercel`):** Next.js app over HTTPS, pointing to backend API base URL via env var; clean custom/stable Vercel URL tested in an **Incognito browser window** (no local cookies/dev extensions).
- **Backend API (`Render` or `Railway`):** FastAPI service over HTTPS with explicit CORS allowlist restricted to the Vercel frontend origin(s), `/health/ready` check, auto-restart on crash, structured JSON stdout logs.
- **Background Worker (`Render` or `Railway` second service, same repo/image):** Runs the Postgres job-queue loop (`SKIP LOCKED`), NDR poller, single reminder scheduler, and TMS write retry/reconciliation loop. Updates a heartbeat row in DB so `/health/ready` detects a stalled worker.
- **Database (`Supabase PostgreSQL`):** Managed Postgres with TLS, daily backups, connection pooling (PgBouncer transaction/session mode configured properly with SQLAlchemy), **zero Redis dependency**.
- **Environment variable categories (values never committed):** Database URL, TMS base URL & API key, Gemini API key & model name, encryption/HMAC key for phone hashing, operator auth secret, CORS allowed origins, rate-limit RPM setting, eval API key.
- **Unattended availability:** Avoid free-tier sleep/spin-down during the assessment window (or verify platform sleep behavior `[VERIFY]`), confirm CORS preflights & Incognito login/view before submission, and maintain a clean fallback template response if Gemini experiences transient latency.

---

## 13. Failure Handling Summary

| Failure Mode | Detection | Handling & Recovery |
| --- | --- | --- |
| **TMS `429`** | HTTP status + `Retry-After` | Shared rate limiter pauses outbound calls; requeue job at `now + Retry-After + jitter` |
| **TMS `5xx` / slow** | HTTP `>=500` or timeout | Bounded retries w/ backoff+jitter; short timeouts keep API responsive; alert on sustained errors |
| **Lost response post-write** | Read timeout / broken pipe | Transition action to `UNKNOWN`; reconcile via `GET /v1/shipments/{awb}` or replay **same** `Idempotency-Key` |
| **Webhook dropped** | Periodic open-NDR poll | Poller ingests missed `ndr_id`s idempotently |
| **Duplicate NDR / webhook** | `UNIQUE (tenant_id, ndr_id)` | Skip silently, ACK `200`, zero duplicate conversations |
| **Invalid LLM JSON / outage** | Pydantic parse error / timeout | 1 repair retry; fallback template or `HUMAN_HANDOFF`; never write TMS |
| **Worker crash** | Stale `locked_at` + missed heartbeat | Process auto-restarts; stale jobs reclaimed safely using DB locks & action idempotency keys |
| **DB transient blip** | Pool error / readiness fail | Roll back transaction, retry idempotent claim; `/health/ready` returns `503` |
| **Ambiguous PII on free text** | Fail-Closed PII Gate (`AMBIGUOUS_FAIL_CLOSED`) | Skip LLM completely; send deterministic field-by-field prompt or `HUMAN_HANDOFF`; scrub exception/trace payloads |
| **AI vs Human race / stale job** | `owner_version` mismatch or `owner='HUMAN'` at outbox claim | Unclaimed `READY_TO_DISPATCH` rows marked `CANCELLED_BY_TAKEOVER`; already-`CLAIMED` in-flight send raises `in_flight_ai_message_warning` (no false rollback claim) |
| **TMS outage during `STOP`** | `5xx`/timeout on opt-out POST | Local `customer_suppressions` stays **active** (all sends blocked); retry opt-out with **same** `Idempotency-Key`; honest pending confirmation wording (never claim TMS success!) |
| **Failed `STOP` confirmation dispatch** | External dispatch error / timeout | Mark `opt_out_confirmation_status` as `DELIVERY_FAILED` or `UNKNOWN_DISPATCH` (`DISPATCHED` means provider-accepted only, not device delivery); log for ops audit; **do NOT retry or send a duplicate confirmation** |

---

## 14. Architectural Decision Records (ADRs)

| # | Decision | Alternatives Considered | Reason for Selection | Trade-off | Reconsider Trigger |
| --- | --- | --- | --- | --- | --- |
| **ADR-1** | **Modular monolith + 1 worker** | Microservices (ingestion, AI, TMS, ops) | Simplest deploy, single DB transaction boundary, clean module separation, ideal for 5-day pilot | Shared deploy lifecycle & scaling unit | >10× team size or independent scaling needs |
| **ADR-2** | **FastAPI (Python 3.12)** | Node.js / Express / NestJS | Aligns with Python data/eval harness, Pydantic structured validation, async `httpx` | Two languages across FE/BE (TS + Python) | Organization standardizes strictly on TS |
| **ADR-3** | **PostgreSQL (Supabase)** | MongoDB / SQLite | ACID transactions for deduplication, `action_requests`, `SKIP LOCKED` queue, suppression, and locks | Rigid schema requires migrations | Massive unstructured document-only analytics |
| **ADR-4** | **Postgres-backed jobs (no Redis)** | Redis + Celery/ARQ/RQ | Removes extra infrastructure, avoids dual-write drift, handles 30 req/min easily | ~1–2s polling latency; lower peak throughput | >100 jobs/sec or multi-region low-latency fanout |
| **ADR-5** | **LLM + deterministic rules hybrid** | Pure LLM tool-calling; pure regex/buttons | LLM handles messy EN/HI/Hinglish/TA; deterministic code enforces policy, dates, pincodes, & writes | Extra validation layer to maintain | Never remove deterministic gates for financial/legal writes |
| **ADR-6** | **Webhook + paginated polling** | Webhook only; polling only | Webhooks give speed; polling guarantees completeness against dropped events (`[KT]`) | Slight extra TMS read quota usage | TMS guarantees durable ordered webhook delivery + DLQ |
| **ADR-7** | **Revisioned actions + persistent `idempotency_key` + `UNKNOWN` state** | Rigid `UNIQUE (ndr_event_id, action_type)`; blind retry; new key per retry | Reuses keys on retries/ambiguity, deduplicates replays via `business_intent_id`, and still permits legitimate customer-authorized revisions (`revision_no + 1`, `supersedes_action_id`) | Requires partial unique index & reconciliation logic; cannot promise TMS exactly-once until verified | Revisit superseding rules after live TMS modification semantics are verified |
| **ADR-8** | **Transactional outbox on `messages` + row-locked `owner_version` claim + job cancellation** | Check-then-release-lock send; client-side flag | Atomically invalidates unclaimed stale AI messages/reminders on takeover; honestly surfaces any already-`CLAIMED` in-flight send (Postgres cannot roll back external HTTP) | Adds outbox status columns to `messages` | Dedicated `outbound_dispatches` table if multi-channel fanout needed |
| **ADR-9** | **Fail-closed PII gate + deterministic address extraction + tenant-scoped hashed `STOP`** | Raw text to LLM; regex-only assumption; plaintext blocklist | Skips LLM on `AMBIGUOUS_FAIL_CLOSED` turns, excludes `city`/`pincode` by default, scrubs logs/traces/errors, and keeps `STOP` active with honest confirmation wording through TMS outages | More deterministic clarifying turns on messy free text | Enterprise DLP proxy + zero-retention private LLM |

---

## 15. Open Questions and Assumptions

1. **`[VERIFY]` Exact TMS response schemas & modification semantics:** JSON payloads for `GET /v1/ndr`, `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}`, and especially `POST /v1/shipments/{awb}/payment-mode` (payment URL vs external send), plus whether TMS allows updating a previously succeeded `reattempt` or `address` (`revision_no + 1`).
2. **`[VERIFY]` TMS idempotency & webhook contract:** `Idempotency-Key` TTL/replay status codes/payload-mismatch handling (do not assume exactly-once guarantees beforehand), webhook payload fields, and HMAC/signing headers.
3. **`[VERIFY]` Assessment eval endpoint schemas:** Exact request and response JSON bodies for `POST /api/eval/conversations` (beyond confirmed `tms_api_key`) and `POST /api/eval/conversations/{id}/messages`, plus TTL for purging `eval_tms_key_enc`.
4. **`[VERIFY]` Gemini model, quota, and privacy terms:** Confirm exact Flash-tier model ID, zero-training/paid-tier API settings, and measured cost per conversation vs the **₹10/rescued shipment** target (including assumed WhatsApp/SMS fee).
5. **`[VERIFY]` Business & privacy edge rules:** Exact Attempt 2 vs Attempt 3 cutoff, city/hub RTO cutoff hours, non-Sunday holiday list, official ops contact for `close_politely`, exact no-reply reminder delay, cross-tenant `STOP` sharing vs tenant-scoped suppression, and retention duration for PII tables.
6. **`[VERIFY]` Hosting uptime:** Confirm selected Render/Railway plan stays awake unattended through the evaluation period.
7. **`[VERIFY]` Outbound messaging idempotency & delivery receipts:** Confirm whether the eventual live messaging channel (WhatsApp/SMS) supports client idempotency keys and delivery webhooks to resolve `UNKNOWN_DISPATCH` and `opt_out_confirmation_status`.
8. **`[VERIFY]` LLM `city`/`pincode` exclusion check:** Confirm during Phase 0.3 eval prototyping that omitting `city` and `pincode` from Gemini prompts preserves EN/HI/Hinglish/TA intent/language accuracy.
9. **`[VERIFY]` Provider error-report retention:** Confirm SDK/platform settings prevent prompt/body capture inside Gemini API error telemetry and APM/trace exporters.

**Assumptions locked unless contradicted:** Simulated/sandbox chat UI stands in for live WhatsApp/SMS in the 5-day pilot; single active TMS sandbox tenant bootstrapped manually; `sample_conversations.jsonl` missing 5 of 10 brands requires brand-agnostic prompts and synthetic checks on remaining brands.
