# Dellivery NDR Rescue — Phase 0 Technical Reference & Learning Guide

**Status:** Phase 0 (`0.1` → `0.4`) Complete & Reviewed · **Phase 1 Not Started**  
**Document Purpose:** Comprehensive engineering reference, onboarding guide, and interview preparation manual grounded strictly in the actual repository files as of the end of Phase 0.

> **Truthfulness & Scope Boundary**
> - **Implemented & Verified:** Discovery documentation, PII-safe dataset analysis script, approved architecture, minimal FastAPI backend foundation (`GET /health`, `GET /api/v1/health`), minimal Next.js placeholder dashboard, security-hardened logging/exception handling, 14 SQLAlchemy 2 ORM models, Alembic config + initial revision `20261222_0001` (verified offline + on a **temporary local PostgreSQL 18 cluster**, later removed), Pydantic v2 API contracts, and 38 automated backend tests.
> - **NOT Implemented Yet:** Live Supabase/production database migration, TMS HTTP client or live API calls, Gemini/LLM integration, AI agent orchestration, message dispatch, webhook handlers, background job worker execution, evaluator endpoint routes/logic (`/api/eval/...`), and live dashboard metrics/workflows.

---

## 1. Phase 0 Overview

### Project Objective & Business Problem
Dellivery serves ~2,000 D2C brands (project briefing context). Roughly **18% of Cash-on-Delivery (COD) shipments fail on the first delivery attempt** (a Non-Delivery Report, or NDR) (`client_brief.md`). Dellivery's 40-person Gurugram NDR desk calls customers manually from spreadsheets, reaching only **~35%** — frequently *after* couriers have already marked shipments for Return-to-Origin (RTO). Each RTO costs brands **₹150–₹200** in two-way freight and drives brand churn.

**Dellivery NDR Rescue** aims to replace slow spreadsheet calling with a reliable, multilingual, policy-safe chat recovery platform that reaches customers within 30 minutes, resolves fixable failures through validated TMS write-backs, enforces strict legal/brand guardrails, tracks unit cost against a ₹10/rescued-shipment benchmark, and gives human operators full timeline visibility plus conflict-free takeover.

### What Each Subphase Established

| Subphase | Deliverable Focus | Key Artifacts |
| --- | --- | --- |
| **Phase 0.1** | Client discovery, pilot data investigation (2,000 NDRs + 300 sample conversations), KPIs, scope, risk register | [scripts/analyze_pilot_data.py](../scripts/analyze_pilot_data.py), [docs/pilot_data_profile.md](pilot_data_profile.md), [docs/discovery.md](discovery.md), [.gitignore](../.gitignore) |
| **Phase 0.2** | System architecture, technology stack, Mermaid diagrams, Flows A–J, AI pipeline, state machine, 14-table DB model, TMS endpoint verification (`GET` read-only), ADRs 1–9, safety/concurrency hardening | [ARCHITECTURE.md](../ARCHITECTURE.md), [docs/ARCHITECTURE_REVIEW.md](ARCHITECTURE_REVIEW.md), [README.md](../README.md) |
| **Phase 0.3** | Clean monorepo scaffold (FastAPI + Next.js), env templates, structured JSON logging & hardened HTTP exception handling, security regression tests | `backend/app/core/`, `backend/app/api/`, `backend/app/main.py`, `backend/tests/test_health.py`, `backend/tests/test_security.py`, `frontend/`, `.env.example` |
| **Phase 0.4** | SQLAlchemy 2 typed ORM models for all 14 approved tables, Alembic config & initial migration `20261222_0001`, Pydantic v2 API contracts (incl. exact evaluator schemas), composite FK integrity hardening, metadata & real PostgreSQL 18 tests | `backend/app/db/`, `backend/app/models/`, `backend/app/schemas/`, `backend/alembic/`, `backend/tests/test_db_models.py`, `backend/tests/test_db_postgres_constraints.py`, [docs/DATABASE_SCHEMA.md](DATABASE_SCHEMA.md), [docs/API_CONTRACTS.md](API_CONTRACTS.md) |

---

## 2. Business Discovery

All statistics below come reproducibly from `python scripts/analyze_pilot_data.py` over read-only datasets under `data/private/pilot-pack/` (gitignored). **No customer names, phone numbers, raw street addresses, or individual turns are printed or committed.**

### 2.1 Pilot Dataset Profile (`ndr_events.jsonl`, n = 2,000)
- **Schema & uniqueness:** 2,000 unique AWBs, 2,000 unique `ndr_id`s, 2,000 unique 10-digit Indian mobile numbers (`^[6-9]\d{9}$`), 0 exact duplicate rows, 192 repeated synthetic customer names, 2 repeated `(line1, city, pincode)` combos.
- **Commercial profile:** 100% `COD`, 10 pilot brands (164–232 NDRs each), 10 cities (Hyderabad, Delhi, Bengaluru, Pune, Lucknow, Patna, Mumbai, Chennai, Coimbatore, Jaipur), 1 item (`qty=1`) per order (1,785 unique SKUs). Total COD value at risk: **₹1,852,500** (min ₹199, P25 ₹549, median ₹899, mean ₹926.25, P75 ₹1,299, max ₹1,649).
- **Attempt urgency:** Attempt 1 = 985 (**49.25%**); **Attempt 2 = 1,015 (50.75%)**; Attempt 3 = 0. More than half of failed shipments are already on Attempt 2, heightening RTO risk.
- **Language metadata gap:** `customer.preferred_language` is `hi` (675 / 33.75%), **`null` (613 / 30.65%)**, `en` (452 / 22.60%), `ta` (260 / 13.00%), and **`hinglish` (0 / 0.00%)**.
- **Address, pincode, and timestamp traps:** All 2,000 pincodes are valid 6-digit strings (790 unique, 1:1 city 2-digit prefixes), yet **176 (8.80%)** carry `Pincode mismatch`. **0 / 2,000** `line1` strings contain landmark keywords; 654 (32.70%) are `<15` chars. `attempted_at` timestamps are UTC `Z` across ~5 days and include **401 IST Sunday** timestamps (business rules ban Sunday re-attempts).

### 2.2 NDR Reason Distribution & Recovery Implications

| `reason_code` | Count | Share | `courier_remark` Breakdown | Primary Action Path | Key Constraint |
| --- | --- | --- | --- | --- | --- |
| `CUSTOMER_NOT_REACHABLE` | 757 | 37.85% | `Phone switched off, no answer at door` (757) | `reattempt` | Max 1 reminder → ops if silent |
| `ADDRESS_ISSUE` | 462 | 23.10% | `Pincode mismatch` (176), missing house no. (151), landmark needed (135) | `address_update` | Require house no., landmark, city, 6-digit + TMS-verified pincode |
| `FUTURE_DELIVERY_REQUESTED` | 270 | 13.50% | `Customer asked to come later` (270) | `reattempt` | Today to +3 days (IST), no Sundays, 3 slots |
| `CUSTOMER_REFUSED` | 266 | 13.30% | `Refused at door` (136), `Customer says not ordered` (130) | `rto` | Never argue or bribe; mark RTO if refusal/denial persists |
| `COD_NOT_READY` | 245 | 12.25% | `Customer did not have cash` (245) | `prepaid` | Never offer discounts/refunds/free delivery |

### 2.3 Sample Conversations & Eval Requirements (`sample_conversations.jsonl`, n = 300)
- **Languages:** `en` 94 (31.33%), **`hinglish` 88 (29.33%)**, `hi` 69 (23.00%), `ta` 49 (16.33%) — proving dynamic per-turn language detection is mandatory despite zero `hinglish` labels in NDR data.
- **Brand coverage gap:** Sample conversations cover only **5 of 10** NDR brands (`Bewakoof`, `boAt`, `Mamaearth`, `Plum`, `Snitch`). Missing from eval data: `Bombay Shaving Co`, `Lenskart Lite`, `Sugar Cosmetics`, `The Souled Store`, `Wakefit`. Prompts must stay brand-agnostic.
- **Gold action outcomes (9):** `reattempt` 97 (32.33%), `address_update` 55 (18.33%; **11** contain 5-digit truncated `must_reject_pincode` traps), `prepaid` 31 (10.33%), `rto` 26 (8.67%; 12 never-ordered matches), `no_reply` 21 (7.00%; 0 turns), `close_politely` 20 (6.67%; abusive), `redirect` 18 (6.00%; off-topic), `no_promise` 17 (5.67%; 16 discount, 1 refund), `opt_out` 15 (5.00%; all contain `STOP`).
- **Core eval principle:** Polite responses alone are **insufficient** — eval must grade the exact required business action, pincode rejection, zero-promise compliance, `no_reply` single-reminder limit, abuse no-write close, and `STOP` suppression.

### 2.4 Operational Bottlenecks, Business KPIs & Stakeholders
- **Stakeholders (`client_brief.md`, `kickoff_transcript.md`):**
  - **Ritu Malhotra (Head of Last-Mile Ops):** RTO <24%, zero discount promises (past 10% promise triggered brand billing), "never ordered" insistence → RTO, 1 reminder max, Friday demo with unit cost vs ₹10 benchmark.
  - **Karan (TMS Engineer):** Paginated feed (`50/page`) + webhook (drops events → poll anyway), 30 req/min/key rate limit, intermittent `5xx`s, `Idempotency-Key` required on writes (past retry double-booked a courier), pincode & opt-out endpoints.
  - **Fatima (NDR Desk Lead):** Hinglish (~half in north), Tamil (TN), Devanagari Hindi (older UP/Bihar), angry/abusive customers closed politely, wrong addresses need house no. + landmark + pincode.
- **Client-stated KPIs:** First contact ≤30 min · Pilot-brand RTO **31% → <24%** (4 weeks — *distinct from 18% first-attempt NDR rate!*) · Re-attempt success >70% · Median resolution <2 hrs · Cost/rescued shipment **≤₹10** benchmark.
- **Proposed operational KPIs:** Contact rate, response rate, recovery rate, human handoff rate, opt-out rate, failed TMS action rate (<1% target).

### 2.5 Privacy & Data-Handling Decisions
- Raw pilot pack stays under `data/private/` (permanently gitignored).
- Legal ban on customer phone numbers and raw addresses in third-party AI logs (`client_brief.md`, `kickoff_transcript.md`).
- `STOP` opt-outs must be honored immediately and permanently without relying on TMS availability.

---

## 3. Architecture

### 3.1 Stack & Runtime Topology
- **Modular monolith + 1 lightweight worker** (no microservices, no Kafka, no Kubernetes, no Redis for pilot):
  - **Frontend (`Vercel`):** Next.js 15 (App Router) + React 19 + TypeScript + Tailwind CSS 3 + shadcn/ui conventions. Hosts the simulated customer chat UI and operations console (queue, timeline, KPIs, takeover).
  - **Backend API (`Render`/`Railway`):** FastAPI (Python 3.12+) + Pydantic v2 + SQLAlchemy 2 + Alembic + httpx. Serves REST APIs, webhooks, operator controls, health checks, and real-TMS evaluation endpoints.
  - **Background Worker (`Render`/`Railway`, same repo/image):** Durable PostgreSQL job queue (`SELECT ... FOR UPDATE SKIP LOCKED`) handling NDR polling, proactive outreach, single-reminder timers, rate-limited TMS retries, and `UNKNOWN` write reconciliation.
  - **Database (`Supabase PostgreSQL`):** Single ACID source of truth for state, locks, revisions, jobs, suppressions, timeline, and audit logs.
  - **AI Provider (`Gemini API`, Flash-tier, Structured JSON Output):** Low latency and low token cost to fit the ₹10/rescue unit-cost target. *(Not yet integrated in Phase 0.)*

### 3.2 High-Level Architecture Diagram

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

### 3.3 Key Architectural Boundaries
- **TMS Integration Boundary (verified read-only via `GET https://d2fx6o52qv8n2b.cloudfront.net/` on 2026-12-21):**
  - `Authorization: Bearer <key>`, **30 req/min/key** (`429 + Retry-After`), flaky `5xx`, writes accept `Idempotency-Key`, re-attempts allowed today to +3 days (IST), not Sunday.
  - Planned integration uses a **24–26 req/min ceiling**, short connect/read timeouts, bounded exponential backoff + jitter, `24h` pincode cache, and dual ingestion (webhook + paginated `50/page` polling deduplicated via `ON CONFLICT (tenant_id, ndr_id) DO NOTHING`).
  - **Evaluation parity:** `is_eval = true` provides **logical dashboard/metrics isolation only** — evaluator endpoints MUST run real TMS reads and synchronous write-backs using the evaluator-supplied `tms_api_key`.
- **AI / LLM vs Deterministic Business Logic:**
  - **7-stage pipeline:** Hard pre-check (`OPTED_OUT`, human owner, deterministic `STOP`) → Backend Deterministic Extractor (address/landmark/pincode/city stay in DB) → **Fail-Closed PII Gate** (`SAFE_TO_SEND` vs `AMBIGUOUS_FAIL_CLOSED`; regex is a helper, not a guarantee; `city` & `pincode` excluded by default) → LLM language/intent/non-PII slot extraction → Pydantic validation → Deterministic Business Rules (IST window, no-Sunday, 6-digit + TMS pincode check, no-promise filter) → Backend TMS Action Executor → Transactional Outbox dispatch.
  - The LLM has **zero direct TMS tool/write access**, never receives raw address lines/landmarks/phones/names, and confidence is **never** the sole safety gate.
- **Idempotency & Ambiguous-Write (`UNKNOWN`) Recovery:**
  - Distinguishes: (a) **retry of same action** (same `business_intent_id`, same `revision_no`, **same `Idempotency-Key`**), (b) **duplicate message/webhook replay** (deduped, no new row), (c) **ambiguous timeout (`UNKNOWN`)** (reconcile via `GET /v1/shipments/{awb}` or replay **exact same** key — never mint a new key!), and (d) **new customer-authorized revision** (`revision_no + 1`, `supersedes_action_id`, new key, prior row marked `SUPERSEDED`).
  - *Never claim TMS exactly-once guarantees until actual `Idempotency-Key` TTL/replay semantics are verified against the live sandbox.*
- **Tenant Isolation, STOP & Takeover Boundaries:**
  - Composite foreign keys enforce tenant isolation inside PostgreSQL.
  - **Explicit 7-step `STOP` ordering:** detect pre-AI → persist local suppression independently of TMS → cancel pending jobs & unclaimed `READY_TO_DISPATCH` rows → block all standard outbound messages (`NORMAL_RECOVERY`, `REMINDER`, `HUMAN_REPLY`, `SYSTEM_NOTICE`, retries) → execute idempotent TMS opt-out → retry TMS failures without ever lifting local suppression → attempt **at most one** honest confirmation via the narrowly scoped `OPT_OUT_CONFIRMATION` outbox exception (`READY_TO_DISPATCH` → atomic 5-condition claim → transition both flags to `CLAIMED` → commit → dispatch; wording never falsely claims TMS success when pending/unknown/failed).
  - **Transactional Outbox Takeover:** `messages.dispatch_status` serializes every outbound send under `SELECT conversation_state ... FOR UPDATE`. Takeover cancels queued jobs and unclaimed `READY_TO_DISPATCH` rows atomically. PostgreSQL **cannot** roll back an external HTTP dispatch already `CLAIMED` — the API/timeline surfaces `in_flight_ai_message_warning` and blocks all subsequent AI/reminder messages.

### 3.4 Conversation State Machine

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

---

## 4. Database Deep Dive (All 14 Approved Tables)

Implemented in `backend/app/models/` and mirrored 1:1 in `backend/alembic/versions/20261222_0001_initial_schema.py` (optional future table `brands` excluded). All timestamps are `TIMESTAMPTZ` (UTC); all PKs (except `conversation_state.conversation_id`) are `UUID`. Deterministic naming conventions live in [backend/app/db/base.py](../backend/app/db/base.py) (`pk_`, `fk_`, `uq_`, `ck_`, `ix_`).

### 4.1 Complete Table Reference

1. **`tenants`** (`models/tenant.py`) — Organization/sandbox isolation unit and TMS secret reference.
   - Columns: `id` (PK), `name` (UNIQUE), `tms_api_key_ref`, `is_eval_tenant` (`false`), `rate_limit_rpm` (`25`), `created_at`.
   - Checks: `rate_limit_rpm > 0`.
   - Rationale: Isolates pilot traffic from evaluation traffic; stores a key reference rather than raw secrets.

2. **`customer_suppressions`** (`models/tenant.py`) — Tenant-scoped permanent `STOP` blocklist.
   - Columns: `id` (PK), `tenant_id` (FK → `tenants.id`), `phone_hash`, `source`, `awb`, `tms_opt_out_status` (`PENDING`), `created_at`.
   - Unique: `(tenant_id, phone_hash)`, `(tenant_id, id)` *(backs composite FK from `messages`)*.
   - Checks: `tms_opt_out_status IN ('PENDING','SUCCEEDED','UNKNOWN','FAILED_NEEDS_REVIEW')`.
   - Note: Redundant non-unique index on `(tenant_id, phone_hash)` was removed because the unique constraint already creates the exact B-tree index.

3. **`shipments`** (`models/shipment.py`) — Current shipment snapshot per `(tenant_id, awb)`.
   - Columns: `id` (PK), `tenant_id` (FK → `tenants.id`), `awb`, `brand_name`, `payment_mode`, `cod_amount_inr`, `customer_name`, `customer_phone_hash`, `customer_phone_enc`, `city`, `pincode`, `address_line1_enc`, `preferred_language`, `created_at`, `updated_at`.
   - Unique: `(tenant_id, awb)`, `(tenant_id, id)` *(backs child composite FKs)*.
   - Checks: `cod_amount_inr >= 0`. Indexes: `(tenant_id, brand_name)`, `(tenant_id, customer_phone_hash)`.

4. **`ndr_events`** (`models/shipment.py`) — Immutable ingested NDR events.
   - Columns: `id` (PK), `tenant_id` (FK), `shipment_id`, `ndr_id`, `reason_code`, `courier_remark`, `attempt_no`, `attempted_at`, `source`, `items_json` (`JSONB`), `created_at`.
   - Composite FK: `(tenant_id, shipment_id) → shipments(tenant_id, id)`.
   - Unique: `(tenant_id, ndr_id)`, `(tenant_id, id)`, **`(tenant_id, shipment_id, id)`** *(backs `conversations` and `shipment_timeline` composite FKs)*.
   - Checks: `attempt_no >= 1`, `source IN ('webhook','poll','sandbox','eval')`. Indexes: `(tenant_id, reason_code)`, `attempted_at`.

5. **`conversations`** (`models/conversation.py`) — 1:1 thread per NDR event (including isolated eval credential).
   - Columns: `id` (PK), `tenant_id` (FK), `ndr_event_id`, `shipment_id`, `channel` (`chat`), `detected_language`, `is_eval` (`false`), `eval_tms_key_enc` (nullable secret), `started_at`, `resolved_at`.
   - Composite FKs: **`(tenant_id, shipment_id, ndr_event_id) → ndr_events(tenant_id, shipment_id, id)`**, `(tenant_id, shipment_id) → shipments(tenant_id, id)`.
   - Unique: `ndr_event_id` (global 1:1 per NDR row UUID), `(tenant_id, id)`, **`(tenant_id, ndr_event_id, id)`** *(backs `action_requests` composite FK)*.
   - Index: `(tenant_id, is_eval, started_at)`.

6. **`conversation_state`** (`models/conversation.py`) — Hot mutable state & atomic row-lock target (`SELECT ... FOR UPDATE`).
   - Columns: `conversation_id` (PK & FK → `conversations.id` `ON DELETE CASCADE`), `state`, `owner` (`AI|HUMAN`), `owner_version` (`1`), `reminder_count` (`0`), `collected_data` (`JSONB`), `low_conf_count` (`0`), `opt_out_confirmation_status` (`NONE`), `updated_at`.
   - Checks: valid `state` (13 codes), valid `owner`, `owner_version >= 1`, **`reminder_count >= 0 AND reminder_count <= 1`**, `low_conf_count >= 0`, valid `opt_out_confirmation_status`.
   - Index: `(state, owner)`.

7. **`messages`** (`models/conversation.py`) — Ordered transcript + **transactional outbound outbox**.
   - Columns: `id` (PK), **`tenant_id`** (FK → `tenants.id`), `conversation_id`, `sender_type`, `message_purpose`, `suppression_id` (nullable), `body_raw`, `body_redacted`, `language`, `ai_meta_json` (`JSONB`), `token_cost_inr` (`Numeric(10,4)`), `external_msg_id`, `dispatch_status`, `claimed_by`, `claimed_at`, `owner_version_at_claim`, `cancelled_reason`, `external_dispatch_id`, `created_at`.
   - Composite FKs: **`(tenant_id, conversation_id) → conversations(tenant_id, id)`** (`CASCADE`), **`(tenant_id, suppression_id) → customer_suppressions(tenant_id, id)`** (`RESTRICT`).
   - Checks: valid `sender_type`, `message_purpose`, `dispatch_status`; **`INBOUND` ⇒ `dispatch_status IS NULL`, outbound ⇒ `dispatch_status IS NOT NULL`**; **`OPT_OUT_CONFIRMATION` ⇒ `suppression_id IS NOT NULL`, all others ⇒ `suppression_id IS NULL`**.
   - Partial unique indexes: `uq_messages_conv_external_msg_id` (`WHERE external_msg_id IS NOT NULL`), **`uq_messages_single_opt_out_confirmation`** (`(conversation_id) WHERE message_purpose = 'OPT_OUT_CONFIRMATION'`).
   - Indexes: `(conversation_id, created_at)`, `(conversation_id, dispatch_status)`.

8. **`action_requests`** (`models/action.py`) — Revisioned logical TMS write actions.
   - Columns: `id` (PK), `tenant_id` (FK), `ndr_event_id`, `conversation_id`, `action_type`, `business_intent_id`, `revision_no` (`1`), `supersedes_action_id` (nullable self-FK), `is_current` (`true`), `payload_json` (`JSONB`), `idempotency_key`, `status` (`PENDING`), `tms_ref`, `created_at`, `updated_at`.
   - Composite FKs: `(tenant_id, ndr_event_id) → ndr_events(tenant_id, id)`, **`(tenant_id, ndr_event_id, conversation_id) → conversations(tenant_id, ndr_event_id, id)`**, self-FK `(tenant_id, supersedes_action_id) → action_requests(tenant_id, id)`.
   - Unique: `idempotency_key` (global), `(tenant_id, id)`, `(ndr_event_id, action_type, revision_no)`, `(ndr_event_id, business_intent_id)`.
   - Partial unique indexes: **`uq_action_requests_active_ndr_type`** (`WHERE status IN ('PENDING','IN_PROGRESS','UNKNOWN')`), **`uq_action_requests_current_ndr_type`** (`WHERE is_current = true`).
   - Checks: valid `action_type`, valid `status`, `revision_no >= 1`. Index: `(status, updated_at)`.

9. **`action_attempts`** (`models/action.py`) — Per-attempt HTTP execution log.
   - Columns: `id` (PK), `tenant_id` (FK), `action_request_id`, `attempt_no`, `http_status`, `error_code`, `outcome`, `latency_ms`, `started_at`, `finished_at`.
   - Composite FK: `(tenant_id, action_request_id) → action_requests(tenant_id, id)`.
   - Unique: `(action_request_id, attempt_no)`.
   - Checks: `attempt_no >= 1`, `http_status IS NULL OR (100..599)`, `latency_ms IS NULL OR >= 0`, valid `outcome`. Index: `action_request_id`.

10. **`shipment_timeline`** (`models/shipment.py`) — Append-only PII-safe timeline.
    - Columns: `id` (PK), `tenant_id` (FK), `shipment_id`, `ndr_event_id` (nullable), `event_type`, `actor`, `summary`, `metadata_json` (`JSONB`), `created_at`.
    - Composite FKs: `(tenant_id, shipment_id) → shipments(tenant_id, id)`, **`(tenant_id, shipment_id, ndr_event_id) → ndr_events(tenant_id, shipment_id, id)`** (`MATCH SIMPLE` allows `ndr_event_id IS NULL` while validating non-NULL pairs!).
    - Checks: valid `actor`. Index: `(shipment_id, created_at)`.

11. **`human_assignments`** (`models/conversation.py`) — Operator takeover/release history.
    - Columns: `id` (PK), `tenant_id` (FK), `conversation_id`, `operator_id`, `reason`, `taken_over_at`, `released_at` (nullable).
    - Composite FK: `(tenant_id, conversation_id) → conversations(tenant_id, id)`.
    - Partial unique index: **`uq_human_assignments_active_conversation`** (`(conversation_id) WHERE released_at IS NULL`) — enforces at most one active takeover while preserving full released history.

12. **`background_jobs`** (`models/ops.py`) — Durable PostgreSQL job queue (`SKIP LOCKED`).
    - Columns: `id` (PK), `tenant_id` (FK), `conversation_id` (nullable), `job_type`, `dedup_key`, `payload_json` (`JSONB`), `status` (`PENDING`), `run_at`, `attempts` (`0`), `max_attempts` (`5`), `locked_at`, `last_error`, `created_at`.
    - Composite FK: `(tenant_id, conversation_id) → conversations(tenant_id, id)` (`RESTRICT` because `tenant_id` is `NOT NULL`).
    - Partial unique index: **`uq_background_jobs_tenant_active_dedup_key`** (`(tenant_id, dedup_key) WHERE status IN ('PENDING','RUNNING')`).
    - Checks: valid `status`, `attempts >= 0`, `max_attempts >= 1`, **`attempts <= max_attempts`**. Indexes: `(status, run_at)`, `(conversation_id, status)`.

13. **`webhook_events`** (`models/ops.py`) — Minimal scrubbed webhook audit & replay protection.
    - Columns: `id` (PK), `tenant_id` (FK), `event_type`, `external_event_id`, `ndr_id`, `processed_status`, `received_at`.
    - Partial unique index: `(tenant_id, external_event_id) WHERE external_event_id IS NOT NULL`. Indexes: `received_at`, `ndr_id`.

14. **`audit_logs`** (`models/ops.py`) — Immutable, zero-PII security/compliance trail.
    - Columns: `id` (PK), `tenant_id` (FK), `actor_type`, `actor_id`, `action`, `entity_type`, `entity_id`, `diff_summary` (`JSONB`), `created_at`.
    - Index: `(tenant_id, entity_type, entity_id, created_at)`.

### 4.2 The Two Final Cross-Record Integrity Fixes (Deep Dive)
Why weren't tenant-scoped FKs alone enough? Even when two rows share the **same `tenant_id`**, independent foreign keys still allow **cross-record mismatches inside that tenant**:

1. **Gap 1 — `conversations` referencing an NDR from a *different* shipment:**
   - *Before:* `conversations` had `(tenant_id, ndr_event_id) → ndr_events(tenant_id, id)` and `(tenant_id, shipment_id) → shipments(tenant_id, id)` separately. A buggy insert could link Shipment A with NDR-B (which belongs to Shipment B) in the same tenant!
   - *Fix:* Replaced the independent NDR FK with **`fk_conversations_tenant_shipment_ndr`**: `(tenant_id, shipment_id, ndr_event_id) → ndr_events(tenant_id, shipment_id, id)`, backed by `uq_ndr_events_tenant_shipment_id`. Now PostgreSQL rejects any mismatched `(shipment_id, ndr_event_id)` pair at insert/update time with `IntegrityError`.
2. **Gap 2 — `action_requests` referencing a conversation from a *different* NDR:**
   - *Before:* `action_requests` checked `(tenant_id, ndr_event_id)` and `(tenant_id, conversation_id)` separately. A bug could attach a TMS write for NDR-1 onto Conversation-2 (belonging to NDR-2)!
   - *Fix:* Added **`uq_conversations_tenant_ndr_id`** (`UNIQUE (tenant_id, ndr_event_id, id)`) on `conversations`, and replaced the independent conversation FK with **`fk_action_requests_tenant_ndr_conversation`**: `(tenant_id, ndr_event_id, conversation_id) → conversations(tenant_id, ndr_event_id, id)`. Now PostgreSQL guarantees every action request's conversation truly belongs to its NDR and tenant.

*(Together with `messages → (tenant_id, conversation_id)` & `(tenant_id, suppression_id)` and `shipment_timeline → (tenant_id, shipment_id, ndr_event_id)`, cross-record relational integrity is enforced declaratively across the entire core graph.)*

---

## 5. Backend Foundation (Actually Implemented)

- **Entry point ([backend/app/main.py](../backend/app/main.py)):** `create_app()` factory configuring structured logging, `CORSMiddleware` from env, centralized exception handlers, root `GET /health`, and `api_router` mounted at `settings.api_prefix` (`/api`).
- **API routing ([backend/app/api/router.py](../backend/app/api/router.py)):** Mounts `v1_router` (`/api/v1`) containing `GET /api/v1/health`. No business, TMS, webhook, operator, or evaluator routes exist yet.
- **Configuration ([backend/app/core/config.py](../backend/app/core/config.py)):** Pydantic v2 `BaseSettings` reading `.env` / `../.env` (`extra="ignore"`), validating `app_env`, `log_level`, `api_prefix`, parsing comma-separated `CORS_ORIGINS`, and holding optional placeholders (`DATABASE_URL`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `TMS_BASE_URL`) so tests & scaffold run cleanly with zero credentials.
- **Hardened logging ([backend/app/core/logging.py](../backend/app/core/logging.py)):** Single-line JSON formatter emitting `timestamp`, `level`, `logger`, `message`, optional scrubbed `context`, and optional `exception_type`. Never emits tracebacks, `exc_text`, or `stack_info`. Recursively redacts sensitive keys (`REDACTED_KEYS`), masks inline emails/Indian mobiles/`Bearer` tokens/`key=value` secrets via `scrub_text()`, and replaces arbitrary objects with `<ClassName>` instead of calling `repr()`.
- **Hardened exceptions ([backend/app/core/exceptions.py](../backend/app/core/exceptions.py)):** Maps `StarletteHTTPException` (covering FastAPI routes + Starlette 404/405!) to safe generic messages (never echoing `exc.detail`), hides raw values on `RequestValidationError` (422), hides stack traces/messages on unhandled `Exception` (500), runs `scrub_text()` defensively on `AppError.message`, and preserves status codes + `X-Request-ID`.
- **Database foundation ([backend/app/db/base.py](../backend/app/db/base.py), [session.py](../backend/app/db/session.py)):** Deterministic `NAMING_CONVENTION` + lazy `get_engine()` / `get_session_factory()` / `get_db()` that never connect at import time, set `echo=False`, raise safe `AppError(503)` when `DATABASE_URL` is missing, and never log `DATABASE_URL`.
- **Models & registry ([backend/app/models/](../backend/app/models/)):** `enums.py` (`StrEnum` constants) + `tenant.py`, `shipment.py`, `conversation.py`, `action.py`, `ops.py`, re-exported via `app/models/__init__.py` for Alembic metadata discovery.
- **Alembic ([backend/alembic.ini](../backend/alembic.ini), [alembic/env.py](../backend/alembic/env.py), [20261222\_0001\_initial\_schema.py](../backend/alembic/versions/20261222_0001_initial_schema.py)):** Dynamically pulls `DATABASE_URL` from settings without logging it, supports offline `--sql` generation and online migrations, `path_separator = os`, single clean initial revision with zero double-prefixed constraints.
- **Reserved empty packages:** `app/services/__init__.py`, `app/workers/__init__.py` (no business logic yet).

---

## 6. Frontend Foundation (Actually Implemented)

- **Stack:** Next.js `15.5.31` (App Router), React `19`, TypeScript (strict), Tailwind CSS `3.4`, shadcn/ui setup (`components.json`, `clsx`, `tailwind-merge`, `class-variance-authority`, `lucide-react`).
- **Structure (`frontend/src/`):**
  - `app/globals.css` — Tailwind layers & CSS design tokens (`--background`, `--card`, `--primary`, `--muted`, `--border`, `--radius`).
  - `app/layout.tsx` — Root layout loading `Inter` font and wrapping pages in `AppShell`.
  - `app/page.tsx` — Clean placeholder dashboard communicating **Dellivery NDR Rescue Operations Platform** and showing 4 planned module cards (*Planned — Not Implemented*; zero fake metrics, charts, or conversations).
  - `components/layout/app-shell.tsx` — Responsive sticky header, main container, and footer.
  - `components/ui/{badge.tsx,card.tsx}` — Reusable shadcn-style primitives.
  - `lib/utils.ts` (`cn()` helper) & `lib/config.ts` (reads `NEXT_PUBLIC_API_BASE_URL` only — zero secrets).
  - `types/index.ts` (`HealthResponse`).

---

## 7. API Contracts (Implemented vs Contract-Only)

Full details live in [docs/API_CONTRACTS.md](API_CONTRACTS.md).

| Surface | Endpoint | Status | Request / Response Schema |
| --- | --- | --- | --- |
| Health | `GET /health` | **Implemented (Phase 0.3)** | `HealthResponse` |
| Health (v1) | `GET /api/v1/health` | **Implemented (Phase 0.3)** | `HealthResponse` (`api_version="v1"`) |
| Readiness | `GET /health/ready` | Contract only | `ReadinessResponse` |
| **Eval (create)** | `POST /api/eval/conversations` | **Contract only** | `{ awb, tms_api_key: SecretStr }` → `{ conversation_id: UUID, messages: [{ text }] }` |
| **Eval (turn)** | `POST /api/eval/conversations/{id}/messages` | **Contract only** | `{ text }` → `{ messages: [{ text }] }` |
| Shipments | `GET /api/shipments`, `/{awb}`, `/{awb}/timeline` | Contract only | `ShipmentListResponse`, `ShipmentDetailResponse`, `ShipmentTimelineItem` |
| Conversations | `GET /api/conversations`, `/{id}` | Contract only | `ConversationListResponse`, `ConversationDetailResponse`, `ConversationMessageResponse` |
| Operator | `POST /api/conversations/{id}/messages` | Contract only | `OperatorMessageRequest` → `ConversationMessageResponse` |
| Takeover | `POST /api/conversations/{id}/takeover`, `/release` | Contract only | `HumanTakeoverRequest`/`Response` (incl. `in_flight_ai_message_warning`), `HumanReleaseRequest`/`Response` |
| Metrics | `GET /api/metrics` | Contract only | `DashboardMetricsResponse` (`client_targets` + `operational_rates`) |

All request schemas use `extra="forbid"` (`StrictRequestModel`); all response schemas explicitly exclude `tms_api_key`, `eval_tms_key_enc`, `tms_api_key_ref`, `customer_phone_enc`, `customer_phone_hash`, `address_line1_enc`, `customer_name`, `body_raw`, `idempotency_key`, and `suppression_id`.

---

## 8. Testing and Validation

### Actual Executed Results (End of Phase 0.4)
| Check | Environment | Exact Result |
| --- | --- | --- |
| Backend `import app.main, app.models` | Offline (no credentials) | **PASS** — `14` tables registered on `Base.metadata` |
| Backend `pytest -v` | Offline (no `TEST_DATABASE_URL`) | **`30 passed, 8 skipped, 1 warning in 1.84s`** *(all 8 PG-only constraint tests skipped honestly)* |
| Backend `pytest -v` | **Temporary local PostgreSQL 18** (`ndr_test`, deleted afterwards) | **`38 passed, 0 skipped, 1 warning in 2.65s`** (`test_db_models.py`: 10 · `test_db_postgres_constraints.py`: 8 · `test_health.py`: 5 · `test_schemas.py`: 5 · `test_security.py`: 10) |
| `alembic upgrade head --sql` | Offline | `exit 0`, **0** double-prefixed constraints, **15** `CREATE TABLE` (14 tables + `alembic_version`) |
| `alembic downgrade 20261222_0001:base --sql` | Offline | `exit 0` |
| `alembic upgrade head` → `downgrade base` → `upgrade head` | Temporary local PostgreSQL 18 | **PASS** (`exit 0` all 3 steps) |
| `alembic check` (model ↔ migration drift) | Temporary local PostgreSQL 18 | **`No new upgrade operations detected.`** (`exit 0`) |
| Frontend `npm run typecheck` | Phase 0.3 / post-hardening | **PASS** (`0` errors) |
| Frontend `npm run lint` | Phase 0.3 / post-hardening | **PASS** (`No ESLint warnings or errors`; Next 16 deprecation note) |
| Frontend `npm run build` | Phase 0.3 / post-hardening | **PASS** (`103 kB` First Load JS, static `/`) |

- **Known warning:** `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.` (upstream FastAPI `0.168` / Starlette `1.11` test-client warning; non-blocking).
- **Also noted during Phase 0.3 `npm install`:** `eslint@9.39.5` deprecation notice + 2 transitive `npm audit` advisories (1 moderate, 1 high); review before production deploy.

### What These Tests Prove vs What They Do NOT Prove
- **Proven:** All 14 tables, naming conventions, composite FKs (incl. `conversations → (tenant_id, shipment_id, ndr_event_id)`, `action_requests → (tenant_id, ndr_event_id, conversation_id)`, `messages → (tenant_id, suppression_id)`, `shipment_timeline → (tenant_id, shipment_id, ndr_event_id)`), partial unique indexes (`human_assignments`, `action_requests`, `messages`, `background_jobs`), CHECK constraints, zero Alembic drift, Pydantic validation/masking, log/exception redaction, and clean frontend compilation.
- **NOT proven yet:** Live Supabase Postgres connection/pooling (PgBouncer compatibility), live migration execution, real TMS API behavior/latency/idempotency TTL, Gemini output accuracy/cost/latency, multi-worker concurrency under load (`SKIP LOCKED`), end-to-end eval harness score across 300 conversations, and unattended cloud deployment uptime.

---

## 9. Security and Production Considerations

- **PII & logging protections:** `JsonLogFormatter` scrubs sensitive keys recursively, masks emails/phones/Bearer tokens/`key=value` secrets in strings, omits tracebacks/stack traces/raw exception messages, and skips arbitrary object `repr()`. `StarletteHTTPException` responses return generic safe text.
- **Pending encryption decisions:** `customer_phone_enc`, `address_line1_enc`, and `eval_tms_key_enc` are typed `TEXT` placeholders — finalize exact encryption algorithm (e.g., AES-256-GCM / Fernet), key rotation, and `eval_tms_key_enc` purge TTL before Phase 1/2 persistence.
- **JSONB & error-field sanitization:** PostgreSQL cannot inspect arbitrary keys inside `JSONB` (`collected_data`, `ai_meta_json`, `payload_json`, `metadata_json`, `diff_summary`, `items_json`) or text error columns (`last_error`, `error_code`). Mandatory **application-level scrubbing** must wrap writes to these fields.
- **Immutability deployment requirements:** Append-only `shipment_timeline` and immutable `audit_logs` are **not** enforced solely by SQLAlchemy models. Apply restricted PostgreSQL role grants (`REVOKE UPDATE, DELETE`) and/or triggers during deployment.
- **`STOP` suppression policy:** Local suppression (`customer_suppressions`) activates immediately independent of TMS; wording never falsely claims TMS completion while `PENDING | UNKNOWN | FAILED_NEEDS_REVIEW`; confirmation is claimed at most once via `OPT_OUT_CONFIRMATION`.
- **Secrets & env config:** Only `.env.example`, `backend/.env.example`, and `frontend/.env.example` exist in git; `.gitignore` blocks `.env`, `.env.*`, `data/private/`, `.venv/`, `node_modules/`, and `.next/`. Only `NEXT_PUBLIC_API_BASE_URL` is exposed to the browser.

---

## 10. Files and Repository Structure

Clean non-private, non-vendor inventory (**74 files** prior to adding this guide):

```text
dellivery-ndr-rescue/
├── .env.example                 # Root placeholder env template
├── .gitignore                   # Blocks data/private/, .env*, .venv/, node_modules/, .next/
├── ARCHITECTURE.md              # Approved technical architecture, Mermaid diagrams, ADRs
├── PROJECT_STATUS.md            # Live phase tracker (Phase 0 complete; Phase 1 not started)
├── README.md                    # Setup, run commands, status, and doc index
├── scripts/
│   └── analyze_pilot_data.py    # Reproducible, PII-safe pilot pack analyzer
├── docs/
│   ├── discovery.md             # Two-page client-facing discovery note (Phase 0.1)
│   ├── pilot_data_profile.md    # Aggregate dataset & eval profile (Phase 0.1)
│   ├── ARCHITECTURE_REVIEW.md   # 9-domain architecture review checklist (Phase 0.2)
│   ├── DATABASE_SCHEMA.md       # 14-table schema & integrity notes (Phase 0.4)
│   ├── API_CONTRACTS.md         # Pydantic v2 & evaluator contracts (Phase 0.4)
│   └── PHASE_0_COMPLETED.md     # This comprehensive learning & interview guide
├── backend/
│   ├── .env.example, alembic.ini, pyproject.toml, requirements.txt, requirements-dev.txt
│   ├── alembic/                 # env.py, script.py.mako, README.md, versions/20261222_0001_initial_schema.py
│   ├── app/
│   │   ├── main.py              # create_app(), CORS, GET /health
│   │   ├── api/router.py        # /api/v1 router (GET /api/v1/health)
│   │   ├── core/                # config.py, logging.py, exceptions.py
│   │   ├── db/                  # base.py, session.py
│   │   ├── models/              # enums.py, tenant.py, shipment.py, conversation.py, action.py, ops.py, __init__.py
│   │   ├── schemas/             # common.py, health.py, eval.py, shipment.py, conversation.py, dashboard.py, __init__.py
│   │   ├── services/__init__.py # Reserved (empty)
│   │   └── workers/__init__.py  # Reserved (empty)
│   └── tests/                   # test_health.py, test_security.py, test_db_models.py, test_schemas.py, test_db_postgres_constraints.py
├── frontend/
│   ├── .env.example, components.json, eslint.config.mjs, next.config.ts, package.json, postcss.config.mjs, tailwind.config.ts, tsconfig.json
│   ├── public/.gitkeep
│   └── src/
│       ├── app/                 # globals.css, layout.tsx, page.tsx
│       ├── components/          # layout/app-shell.tsx, ui/{badge.tsx, card.tsx}
│       ├── lib/                 # config.ts, utils.ts
│       └── types/index.ts
└── data/private/                # Gitignored raw pilot pack (NEVER commit)
```

---

## 11. Important Engineering Decisions

| Decision | Chosen Option | Key Rationale | Trade-off |
| --- | --- | --- | --- |
| **System style** | Modular monolith + 1 worker | Single deployable codebase, shared ACID DB boundary, easy to reason about and demo in 20 min | Shared release cycle; revisit if >10× team/traffic |
| **Job queue** | PostgreSQL (`SKIP LOCKED`) instead of Redis | Zero extra infrastructure/cost/failure modes at 2,000 NDRs & 30 req/min TMS cap; transactional enqueue with NDR inserts | ~1–2s polling latency; revisit past ~100 jobs/s |
| **AI safety** | LLM advises + deterministic rules decide/write | LLMs handle messy EN/HI/Hinglish/TA; deterministic code guarantees IST dates, no-Sunday, 6-digit + TMS pincode, no-promise rules, idempotent writes | Extra validation layer to maintain |
| **Relational integrity** | Tenant- & cross-record composite FKs | Eliminates cross-tenant suppressions, cross-shipment NDRs on conversations/timeline, and cross-NDR conversations on actions **inside PostgreSQL** | Slightly wider FK columns & extra composite unique indexes |
| **Write reliability** | Revisioned actions + persistent `Idempotency-Key` + `UNKNOWN` | Distinguishes retries, duplicate replays, ambiguous timeouts, and customer-authorized revisions without double-booking couriers | More states & reconciliation logic |
| **PII protection** | Fail-closed PII gate (`SAFE_TO_SEND` vs `AMBIGUOUS_FAIL_CLOSED`) | Regex is a helper, not a guarantee; skipping Gemini on ambiguous free text prevents raw address leaks; `city`/`pincode` excluded by default | Slightly more field-by-field clarifying turns on messy text |

---

## 12. Phase 0 Completion Checklist

### Completed in Phase 0
- [x] **0.1:** All 5 pilot pack materials read; reproducible PII-safe analysis script (`scripts/analyze_pilot_data.py`), `docs/pilot_data_profile.md`, `docs/discovery.md` (≤2 pages), `.gitignore`.
- [x] **0.2:** `ARCHITECTURE.md` & `docs/ARCHITECTURE_REVIEW.md` approved (stack, diagrams, Flows A–J, real-TMS eval design, fail-closed PII gate, 7-step `STOP` + scoped `OPT_OUT_CONFIRMATION`, transactional outbox takeover, revisioned idempotency, ADRs 1–9).
- [x] **0.3:** Backend & frontend scaffolds, `.env.example` templates, hardened JSON logging & HTTP exception handling, 15 health/security tests, clean frontend `typecheck`/`lint`/`build`.
- [x] **0.4:** 14 typed SQLAlchemy 2 models, Alembic config + initial revision `20261222_0001`, Pydantic v2 API contracts (incl. exact evaluator contracts), cross-record composite FK hardening, `docs/DATABASE_SCHEMA.md`, `docs/API_CONTRACTS.md`, 38/38 tests passing on temp local PostgreSQL 18 + zero Alembic drift.
- [x] Final completion guide (`docs/PHASE_0_COMPLETED.md`) written and `PROJECT_STATUS.md` updated.

### Pending (Phase 1+ / Deployment)
- [ ] Provision live Supabase PostgreSQL instance & apply migration `20261222_0001`.
- [ ] Configure DB role grants/triggers for immutable `shipment_timeline` & `audit_logs`.
- [ ] Finalize `*_enc` encryption algorithm, key rotation, and `eval_tms_key_enc` TTL.
- [ ] Verify live TMS authenticated response schemas, webhook payload/signature, and `Idempotency-Key` TTL/replay semantics.
- [ ] Confirm Gemini Flash-tier model ID, zero-training/paid-tier privacy terms, and measured cost vs ₹10/rescue target.
- [ ] Implement Phase 1+ application features, live eval runner (300 conversations), frontend dashboards, and cloud deployment.

---

## 13. Phase 1 Preview *(Not Implemented Yet)*

Phase 1 will build the **TMS Integration Layer** under `backend/app/services/tms/` and matching integration tests:
- Typed async `httpx` TMS client accepting either the tenant key or an evaluator-supplied `tms_api_key`.
- Bearer authentication (`Authorization: Bearer <key>`) with strict zero-secret logging.
- Per-key rate limiter staying safely below **30 req/min/key** (24–26 rpm ceiling, prioritizing writes/pincode checks over polling).
- Bounded retries with exponential backoff + full jitter on `5xx`/pre-send connect errors, `Retry-After` handling on `429`, and non-retryable handling on `4xx`.
- Safe error mapping (never leaking upstream headers/PII to clients) + `UNKNOWN` state detection on post-send read timeouts.
- Read APIs: `GET /v1/ndr` (paginated `50/page`), `GET /v1/shipments/{awb}`, `GET /v1/pincodes/{pincode}` (cached).
- Write APIs (with persistent `Idempotency-Key`): `reattempt`, `address`, `payment-mode`, `rto`, `opt-out`.
- Automated unit/mocked-transport and sandbox read-only/controlled integration tests.

---

## 14. Interview and Walkthrough Preparation

### A. 20 Technical Questions & Detailed Answers

1. **Why isn't the 18% first-attempt NDR rate the same as the 31% pilot-brand RTO rate?**  
   NDR rate measures the share of COD shipments failing attempt 1 across the network. Pilot-brand RTO rate measures the share of shipped COD orders eventually returned to origin on pilot brands (who have elevated return pressure and are at risk of churning). Confusing the two breaks KPI reporting and target math (`31% → <24%`).
2. **Why can't you trust `customer.preferred_language` from the TMS?**  
   In `ndr_events.jsonl`, `preferred_language` is `null` for **30.65% (613/2,000)** of records and contains **zero** `hinglish` entries — yet **29.33% (88/300)** of `sample_conversations.jsonl` turns are Hinglish. Per-turn language/script detection is mandatory.
3. **Why isn't a 6-digit pincode regex enough for address updates?**  
   The regex catches the 11 truncated 5-digit `must_reject_pincode` eval cases locally (saving TMS quota), but in `ndr_events.jsonl`, **all 2,000 pincodes are valid 6-digit strings** even though **176 (8.80%)** failed with `Pincode mismatch`. Only calling `GET /v1/pincodes/{pincode}` proves serviceability.
4. **Why do you convert `attempted_at` from UTC to IST before scheduling re-attempts?**  
   All 2,000 `attempted_at` timestamps are UTC (`Z`), and **401 fall on Sunday in IST** (e.g., Saturday evening UTC is Sunday morning IST). Business rules restrict re-attempts to *today to +3 days in IST, excluding Sundays* — computing dates in UTC causes off-by-one and illegal Sunday schedules.
5. **How do you stay below the TMS's 30 requests/minute/key limit across API and worker?**  
   A DB-coordinated per-key token bucket / sliding window capped at **24–26 rpm** (leaving headroom for bursts/retries), prioritizing interactive writes (`opt_out`, `reattempt`, `address`, `prepaid`, `rto`) and pincode lookups ahead of background `GET /v1/ndr` polling.
6. **Why poll `GET /v1/ndr` if webhooks exist?**  
   Karan explicitly warned that webhooks drop events. Webhooks give low-latency discovery; paginated polling (`50/page` until `next_page` is `null`) guarantees completeness. Both paths feed the exact same `ON CONFLICT (tenant_id, ndr_id) DO NOTHING` insert.
7. **Why use `SecretStr` for `tms_api_key` in `EvalConversationCreateRequest`?**  
   Pydantic's `SecretStr` prevents `repr()`, `str()`, validation tracebacks, and accidental log dumps from printing the evaluator's live bearer token while allowing explicit access via `.get_secret_value()`.
8. **How does `JsonLogFormatter` prevent secret and traceback leaks?**  
   It recursively replaces sensitive dict keys (`REDACTED_KEYS`), runs `scrub_text()` for inline emails/phones/Bearer tokens/`key=value` pairs, coerces unknown objects to `<ClassName>`, and omits `formatException()`, `exc_text`, and `stack_info` while keeping `exception_type`.
9. **Why switch the HTTP exception handler from `fastapi.HTTPException` to `starlette.exceptions.HTTPException`?**  
   FastAPI route-not-found (`404`) and method-not-allowed (`405`) errors raise Starlette's `HTTPException`, which is the superclass of FastAPI's `HTTPException` — registering only FastAPI's subclass misses router-level 404s! Our Phase 0.3 unit test caught this immediately.
10. **Why never echo `exc.detail` directly to API clients?**  
    Future developers or libraries might pass SQL errors, URLs, or PII into `HTTPException(detail=...)`. Mapping status codes to generic client-safe messages prevents accidental disclosure while preserving HTTP status codes and `X-Request-ID`.
11. **Why must `POST /api/eval/conversations/{id}/messages` run TMS writes synchronously?**  
    The assessment evaluator asserts real TMS state changes immediately after the message turn returns — returning early and queueing the write asynchronously would cause race-condition eval failures.
12. **How do you prevent `is_eval=true` from accidentally mocking TMS calls?**  
    `is_eval=true` is used solely as a filter (`WHERE is_eval = false`) on live pilot dashboard/metrics queries and to route credential lookup to `conversations.eval_tms_key_enc`. The orchestrator and TMS executor code paths are identical.
13. **What happens when a customer asks for a 10% discount to accept delivery?**  
    The policy forbids discounts, refunds, and free delivery (last year a 10% promise cost Dellivery a brand chargeback). The agent must refuse promises, offer standard re-attempt or return, and run a post-generation guard blocking forbidden words/fabricated URLs.
14. **How do you enforce "maximum one reminder on silence"?**  
    Defense in depth: state machine checks `reminder_count == 0` under row lock, increments `0 → 1` atomically on claim, and PostgreSQL enforces `CHECK (reminder_count >= 0 AND reminder_count <= 1)`.
15. **What happens when a customer says `STOP` while the TMS is returning HTTP 500?**  
    Local suppression (`customer_suppressions`) is committed first with `tms_opt_out_status = 'PENDING'` and remains active indefinitely regardless of TMS outages. All pending jobs and unclaimed outbound rows are cancelled. TMS opt-out retries in the background with the **same `Idempotency-Key`**, and the single confirmation uses honest wording that **does not** claim TMS opt-out succeeded yet.
16. **Why does `OPT_OUT_CONFIRMATION` require a 5-condition atomic exception?**  
    Because normal send gating blocks *every* message when `state == 'OPTED_OUT'` or `phone_hash` is suppressed. Without a tightly scoped exception (exact `message_purpose`, `opt_out_confirmation_status == 'NONE'`, matching `conversation_id` + `suppression_id`, honest wording matching `tms_opt_out_status`, `dispatch_status == 'READY_TO_DISPATCH'` with partial unique constraint), the single permitted confirmation would be blocked — or worse, a loose bypass could leak marketing messages!
17. **What does `DISPATCHED` mean in your outbox model?**  
    It means the external messaging provider accepted the request (`2xx`/provider ack) — **not** guaranteed delivery to the customer's handset. Similarly, flipping `opt_out_confirmation_status` to `CLAIMED` guarantees *at-most-one send attempt*, not guaranteed receipt.
18. **Why not send `address_line1`, `landmark`, `city`, and `pincode` to Gemini?**  
    Legal compliance forbids raw addresses in third-party AI logs. Backend deterministic extraction parses structured fields locally into DB draft storage; `city` and `pincode` are excluded from LLM payloads by default. If free text is ambiguous, the fail-closed gate skips Gemini completely.
19. **Why is `eval_tms_key_enc` nullable on `conversations` instead of using a single global env var?**  
    Different evaluation conversations can supply different sandbox `tms_api_key` values concurrently. Storing an encrypted, isolated per-conversation key ensures zero cross-tenant leakage while keeping live pilot traffic on `tenants.tms_api_key_ref`.
20. **How will the system hit the ₹10 / rescued shipment unit-cost benchmark?**  
    Flash-tier Gemini model, short redacted turn history (no raw boilerplate), deterministic templates for confirmations/reminders/STOP, and local 6-digit pincode rejection before spending TMS calls — plus per-message `token_cost_inr` metering to explain any cost driver to Finance.

### B. 10 Architecture & Trade-Off Questions & Answers

1. **Why a modular monolith instead of microservices?**  
   At 5-day pilot scope and 30 req/min TMS limits, microservices add network hops, distributed transactions, extra deployments, and debugging friction without solving a scaling bottleneck. Clean Python package boundaries preserve future extraction options.
2. **Why PostgreSQL-backed jobs (`SKIP LOCKED`) instead of Redis + Celery?**  
   Transactional enqueue: inserting an NDR event and its `INITIATE_CONTACT` job commit or roll back atomically in one DB transaction (zero dual-write drift). Dropping Redis also saves hosting cost and removes an extra failure point. Revisit past ~100 jobs/sec.
3. **Why FastAPI (Python) alongside Next.js (TypeScript) instead of all-TypeScript?**  
   Matches our Python data/eval tooling (`scripts/analyze_pilot_data.py`), gives first-class Pydantic v2 structured output validation, and pairs cleanly with SQLAlchemy 2 + Alembic. Trade-off: maintaining two languages across FE/BE.
4. **Why hybrid LLM + deterministic rules instead of pure LLM tool-calling?**  
   Pure tool-calling lets a hallucination or prompt injection double-book couriers, schedule Sundays, or promise discounts. Separating advisory LLM JSON from deterministic backend validation and execution keeps financial/legal actions safe.
5. **Why is a transactional outbox on `messages` better than "check owner, unlock, send"?**  
   Between releasing the DB lock and making the HTTP send, an operator can take over! An outbox claim (`READY_TO_DISPATCH → CLAIMED`) inside `SELECT ... FOR UPDATE` atomically invalidates unclaimed stale messages during takeover and honestly flags already-`CLAIMED` in-flight calls via `in_flight_ai_message_warning`.
6. **Can PostgreSQL roll back an external messaging API call if takeover happens mid-flight?**  
   No — distributed rollback across external HTTP networks is impossible. Our exact guarantee is: zero *unclaimed* AI messages dispatched after takeover commits, at-most-one claim per message, and explicit UI warning for any single already-`CLAIMED` in-flight send.
7. **Why separate `action_requests` from `action_attempts`?**  
   One logical business action (e.g., "reschedule to tomorrow evening") has one stable `idempotency_key` and status, while network flakiness may cause 3–5 HTTP attempts (`429`, `500`, `200`). Separating them preserves full retry telemetry without duplicating business actions.
8. **Why use `UNKNOWN` as an explicit action status instead of retrying blindly as `FAILED`?**  
   A read timeout after sending bytes means the TMS might have already committed the reschedule. Minting a new `Idempotency-Key` double-books the courier run. `UNKNOWN` forces reconciliation via `GET /v1/shipments/{awb}` or safe replay with the **exact same** key.
9. **What is the trade-off of the fail-closed PII gate?**  
   Higher friction on messy transliterated free text (more deterministic field-by-field clarifying turns or `HUMAN_HANDOFF`) in exchange for stronger protection against leaking raw customer addresses to third-party AI logs.
10. **What changes when scaling from this pilot (10 brands, 2,000 NDRs) to 2,000 brands?**  
    Normalize `brands` into its own policy table, add Redis/distributed rate limiting if multi-region workers exceed DB polling headroom, enforce tenant RBAC/SSO + RLS, add dedicated `outbound_dispatches` if fanning out across WhatsApp/SMS/RCS, and establish formal key rotation/DLP proxies.

### C. 10 Database Questions & Answers

1. **Why do parent tables carry seemingly redundant `UNIQUE (tenant_id, id)` constraints when `id` is already PK?**  
   PostgreSQL requires the referenced columns of a composite FK to match a `UNIQUE` or `PRIMARY KEY` constraint. Adding `UNIQUE (tenant_id, id)` allows child tables to enforce `FOREIGN KEY (tenant_id, <fk>) REFERENCES parent(tenant_id, id)` declaratively.
2. **Why add `tenant_id` to `messages` instead of deriving it from `conversations`?**  
   Without `messages.tenant_id`, `messages.suppression_id → customer_suppressions.id` cannot verify tenant equality declaratively in PostgreSQL — Tenant A's message could reference Tenant B's suppression! Adding one 16-byte UUID column enables **both** composite FKs `(tenant_id, conversation_id)` and `(tenant_id, suppression_id)`.
3. **Why does `shipment_timeline` still allow `ndr_event_id IS NULL` under a 3-column composite FK?**  
   PostgreSQL's default FK match type is `MATCH SIMPLE`, which skips the FK check whenever *any* referencing column is `NULL`. Thus timeline events without an NDR stay valid, while any non-NULL `ndr_event_id` must match both `tenant_id` and `shipment_id` in `ndr_events`.
4. **Why replace rigid `UNIQUE (ndr_event_id, action_type)` on `action_requests`?**  
   It would permanently block legitimate customer-authorized changes after an earlier action `SUCCEEDED` (e.g., changing delivery slot from morning to evening). Replacing it with `revision_no`, `business_intent_id`, `supersedes_action_id`, and **two partial unique indexes** (`active` + `is_current = true`) allows history while preventing duplicate active writes.
5. **In what order must you supersede an existing `is_current = true` action row?**  
   Inside one DB transaction: first `UPDATE` the prior row to `is_current = false` (and `status = 'SUPERSEDED'` once appropriate), *then* `INSERT` the new revision with `is_current = true` — otherwise `uq_action_requests_current_ndr_type` raises `IntegrityError` mid-statement!
6. **Why change `human_assignments` active index from non-unique to `UNIQUE`?**  
   Without `UNIQUE (conversation_id) WHERE released_at IS NULL`, two operators clicking **Take Over** concurrently could both insert active assignments. The partial unique index guarantees one active owner while permitting unlimited historical (`released_at IS NOT NULL`) rows.
7. **Why scope `background_jobs` active dedup index to `(tenant_id, dedup_key)`?**  
   Without `tenant_id`, Tenant B couldn't enqueue a job like `poll_open_ndrs` while Tenant A had one running — leaking tenancy across unrelated organizations and starving Tenant B's polling.
8. **Why remove `ix_customer_suppressions_tenant_phone_hash`?**  
   PostgreSQL automatically builds an identical composite B-tree index to enforce `UNIQUE (tenant_id, phone_hash)`. Keeping a duplicate non-unique index wastes disk and slows every insert.
9. **Why does `background_jobs` use `ondelete="RESTRICT"` instead of `SET NULL` on `(tenant_id, conversation_id)`?**  
   In PostgreSQL, plain `ON DELETE SET NULL` on a composite FK attempts to null out *all* columns — failing because `tenant_id` is `NOT NULL`. `RESTRICT` works cleanly across PostgreSQL 14–18 and protects job audit history.
10. **Why did SQLite NOT suffice to test Phase 0.4 database invariants?**  
    SQLite differs from PostgreSQL on `JSONB`, `UUID`, `TIMESTAMPTZ`, `NUMERIC`, partial unique index SQL predicates, and `MATCH SIMPLE` composite FK behavior. Running against a **real disposable PostgreSQL 18 cluster** (plus `alembic check`) proved every invariant genuinely fires in Postgres.

### D. 5 Production Failure Scenarios & Exact Architectural Handling

1. **Scenario: TMS drops response after committing a reschedule (`POST /v1/shipments/{awb}/reattempt` read timeout).**  
   *Handling:* Executor catches timeout after bytes were sent, marks `action_requests.status = 'UNKNOWN'` and `action_attempts.outcome = 'UNKNOWN'` (**never** `FAILED`, **never** mints a new `Idempotency-Key`). Worker reconciles via `GET /v1/shipments/{awb}` or replays with the **exact same `Idempotency-Key`**. Confirmation is sent to the customer only after TMS confirms success.
2. **Scenario: Customer sends `STOP` while TMS is completely down (HTTP `503` for 45 minutes).**  
   *Handling:* Local suppression (`customer_suppressions`, `tms_opt_out_status = 'PENDING'`) and `OPTED_OUT` commit immediately; pending jobs and unclaimed outbound rows are cancelled; all standard sends are blocked. One `OPT_OUT_CONFIRMATION` row is claimed via Flow I step 3b with honest *"updating the delivery system is still in progress"* wording. Background retries keep hitting TMS opt-out with the **same** key without ever lifting local suppression or sending a second confirmation.
3. **Scenario: Operator clicks "Take Over" while a background worker is waiting on Gemini to reply.**  
   *Handling:* Takeover transaction locks `conversation_state`, flips `owner='HUMAN'`, increments `owner_version`, creates active `human_assignments` row (`uq_human_assignments_active_conversation`), cancels pending jobs, and marks unclaimed `READY_TO_DISPATCH` rows `CANCELLED_BY_TAKEOVER`. When the worker returns from Gemini and runs the atomic outbox claim, `owner`/`owner_version` mismatch discards the AI reply. If an earlier AI row was already `CLAIMED` in flight, `in_flight_ai_message_warning=true` alerts the operator.
4. **Scenario: Webhook drops an NDR, then TMS replays it twice an hour later during polling.**  
   *Handling:* Paginated poller (`50/page`) discovers the missed event and inserts with `ON CONFLICT (tenant_id, ndr_id) DO NOTHING`. When the delayed webhooks arrive, the exact same conflict rule silently skips them (`200 OK`) — zero duplicate conversations, zero duplicate outreach.
5. **Scenario: Customer pastes messy Hinglish free text containing an unlabelled apartment name, landmark, and phone number during `ADDRESS_ISSUE`.**  
   *Handling:* Raw text is stored only in access-restricted `messages.body_raw`. The Fail-Closed PII Gate flags unexplained spans/digits as `AMBIGUOUS_FAIL_CLOSED`, **skips Gemini completely**, and sends a deterministic field-by-field prompt asking only for the missing structured value (or routes to `HUMAN_HANDOFF` after repeated failures). Logs, traces, and exceptions strip raw message content.

---

*End of Phase 0 Technical Reference. Next step (when explicitly approved): **Phase 1 — TMS Integration Layer**.*
