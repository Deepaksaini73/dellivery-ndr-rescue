# Phase 3.1 — Conversation Intelligence & AI Recovery Architecture Design

**Status:** **DESIGN ONLY — Awaiting Review & Approval**  
**Code / Migrations Added:** **None** (zero application code, migrations, API routes, workers, or live Gemini/TMS/Supabase calls)  
**Verified Baseline:** Phase 0 (`COMPLETE`), Phase 1 (`1.1–1.5`, `COMPLETE`; note: split across `PHASE_1_1_COMPLETED.md`–`PHASE_1_5_COMPLETED.md` + `TMS_LIVE_CONTRACT.md`, no monolithic `PHASE_1_COMPLETED.md`), Phase 2 (`COMPLETE`, including critical correctness fixes, migration `20261222_0004`, **`380 passed, 0 failed, 0 skipped`** on temporary local PostgreSQL 18).

---

## 1. Existing Authoritative Repository Interfaces Reused

All Phase 3 modules build directly on existing tested Phase 0–2 interfaces without duplicating logic or altering approved Phase 0–2 behavior:

| Layer | Existing Module / Symbol | Actual Inspected Interface / Behavior |
| --- | --- | --- |
| **Crypto & Hashing** | [crypto.py](../backend/app/core/crypto.py), [hashing.py](../backend/app/core/hashing.py) | `PIIEnvelopeCipher` (AES-256-GCM + AAD), `PhoneHasher.hash_phone_candidates()`, `compute_payload_hash()`, `is_valid_sha256_hex()` |
| **Advisory Locks** | [locks.py](../backend/app/core/locks.py) | `acquire_suppression_advisory_locks(session, tenant_id=..., candidate_hashes=...)` — sorted signed big-endian int64 `pg_advisory_xact_lock` |
| **Ingestion** | [ingestion/service.py](../backend/app/services/ingestion/service.py) | `NdrIngestionService.ingest_event(session, tenant=..., raw_event=..., source=...)` |
| **Rules & STOP** | [rules/policy.py](../backend/app/services/rules/policy.py), [rules/pincode.py](../backend/app/services/rules/pincode.py), [rules/address.py](../backend/app/services/rules/address.py) | `classify_stop_intent(text)`, `validate_reattempt_policy(target_date=..., slot=..., now_utc=...)`, `PincodePolicy.validate_pincode_serviceability()`, `validate_address_fields()`, `validate_address_with_serviceability()`, `evaluate_contact_eligibility()`, `evaluate_promise_guard()` |
| **Actions** | [actions/revisions.py](../backend/app/services/actions/revisions.py), [actions/executor.py](../backend/app/services/actions/executor.py), [actions/reconciler.py](../backend/app/services/actions/reconciler.py), [actions/semantic_verifier.py](../backend/app/services/actions/semantic_verifier.py) | `ActionRevisionCreator.create_revision(...)`, `ActionPreflightValidator.record_preflight_failure(...)` *(requires fresh session unless `allow_nested_savepoint=True`)*, `ActionExecutor.execute_action(...)` *(enforces `tms_client.retry_max_attempts == 1` AND `write_service._client is tms_client`)*, `ActionReconciler.claim_due_unknown()` / `recover_expired_in_progress()` / `reconcile_claimed_action()` / internal-only `resolve_unknown_manually()` *(increments `claim_token`; caller must enforce auth/RBAC)*, `verify_single_evidence()` |
| **Suppression** | [suppression/service.py](../backend/app/services/suppression/service.py) | `SuppressionService.process_inbound_message(...)`, `apply_explicit_opt_out(...)`, `sync_tms_opt_out_status(...)`, `enqueue_opt_out_confirmation(...)`, `build_opt_out_confirmation_text(...)` |
| **Outbox & Takeover** | [outbox/service.py](../backend/app/services/outbox/service.py) | `TransactionalOutboxService.create_outbound_message(...)`, `claim_outbound_message(...)`, `dispatch_claimed_message(..., expected_claim_token=...)` *(mandatory token + post-lock lease expiry check + one-shot `CLAIMED → DISPATCH_STARTED`)*, `recover_expired_dispatches()`, `takeover_conversation()`, `release_conversation()`, `MessageDispatcher` protocol |
| **TMS** | [tms/reads.py](../backend/app/services/tms/reads.py), [tms/writes.py](../backend/app/services/tms/writes.py) | `TMSReadService` (`discover_ndrs`, `get_shipment`, `check_pincode`), `TMSWriteService` (`schedule_reattempt`, `update_address`, `convert_to_prepaid`, `mark_rto`, `opt_out`) |
| **API Schemas** | [schemas/eval.py](../backend/app/schemas/eval.py), [schemas/conversation.py](../backend/app/schemas/conversation.py), [schemas/shipment.py](../backend/app/schemas/shipment.py) | Exact preserved eval contracts: `POST /api/eval/conversations` (`{awb, tms_api_key: SecretStr}` → `{conversation_id, messages:[{text}]}`), `POST /api/eval/conversations/{id}/messages` (`{text}` → `{messages:[{text}]}`) |
| **Models & Enums** | [models/enums.py](../backend/app/models/enums.py), [models/conversation.py](../backend/app/models/conversation.py), [models/ops.py](../backend/app/models/ops.py) | All 14 approved tables incl. `messages` (`uq_messages_conv_external_msg_id`, `ai_meta_json`, `token_cost_inr`, `dispatch_status` w/ `DISPATCH_STARTED`, `dispatch_claim_token`, `dispatch_lease_expires_at`), `conversation_state` (`state`, `owner`, `owner_version`, `reminder_count <= 1`, `collected_data`, `low_conf_count`, `opt_out_confirmation_status`), `background_jobs`, `audit_logs`, `shipment_timeline` |

> **Schema finding:** **No new database tables or migrations are required** for the Phase 3 conversation intelligence core. Sensitive address draft values stored inside `conversation_state.collected_data` JSONB must be AES-256-GCM encrypted with `aad=f"{tenant_id}:collected_data.<field>"`.

---

## 2. High-Level Architecture Diagram

```mermaid
flowchart TB
    subgraph Channels["Inbound Channels & Callers"]
        EVAL["Evaluator API\nPOST /api/eval/conversations\n(+ /messages, SecretStr key)"]
        CHAT["Live Chat / Webhook\n(Future Provider Adapter)"]
        OPS["Operator Console API\n(Auth + RBAC Required)"]
    end

    subgraph Phase3["Phase 3 — Conversation Intelligence (New Modules)"]
        ORCH["ConversationOrchestrator\n(Turn Pipeline Coordinator)"]
        NORM["TextNormalizer & LanguageDetector\n(en | hi | hinglish | ta | unknown)"]
        DET["DeterministicFieldExtractor\n(Pincode, House/Flat, Landmark, City, Abuse)"]
        PII["FailClosedPIIGate & Redactor\n(SAFE_TO_SEND vs AMBIGUOUS_FAIL_CLOSED)"]
        AI["GeminiExtractor\n(Structured Pydantic Output Adapter)"]
        PLAN["RecoveryPolicyPlanner\n(Deterministic Action & State Authority)"]
        RESP["ResponseGenerator & SafetyGuard\n(Templates + No-Promise Validator)"]
        COST["UnitCostTracker\n(token_cost_inr per turn vs ₹10 target)"]
    end

    subgraph Phase2["Approved Phase 2 Foundation (Reused Verbatim)"]
        SUP["SuppressionService\n(STOP + Advisory Locks)"]
        RULES["Rules Engine\n(IST, Pincode, Address, Promise)"]
        REV["ActionRevisionCreator\n+ ActionPreflightValidator"]
        EXEC["ActionExecutor\n(max_attempts=1, claim_token)"]
        REC["ActionReconciler\n(SKIP LOCKED, GET-only)"]
        OUT["TransactionalOutboxService\n(DISPATCH_STARTED + Mandatory Token)"]
    end

    subgraph External["External Services"]
        GEMINI["Google Gemini API\n(Flash-tier JSON Schema)"]
        TMS["Dellivery TMS API\n(30 rpm, 26 rpm limiter)"]
        MSG["MessageDispatcher\n(WhatsApp/SMS — Unselected)"]
    end

    DB[("PostgreSQL 18\n(14 Approved Tables,\nMigrations 0001–0004)")]

    EVAL -->|"Sync turn w/ eval key"| ORCH
    CHAT -->|"Persist + enqueue/run"| ORCH
    OPS -->|"Takeover/Release/Reply"| OUT

    ORCH --> SUP
    ORCH --> NORM
    NORM --> DET
    DET -->|"Address draft (encrypted DB only)"| PLAN
    DET --> PII
    PII -->|"SAFE_TO_SEND redacted text ONLY"| AI
    AI <-->|"Typed JSON Schema\n(NO raw PII, NO tools)"| GEMINI
    AI -->|"Validated AIExtractionResult"| PLAN
    PII -.->|"AMBIGUOUS_FAIL_CLOSED\n(Skip LLM completely)"| PLAN
    PLAN --> RULES
    RULES -->|"Pincode GET outside lock"| TMS
    PLAN --> RESP
    RESP -->|"No-promise & PII check"| OUT
    PLAN -->|"Create revision"| REV
    REV --> EXEC
    EXEC -->|"Single POST w/ Idempotency-Key"| TMS
    REC -->|"GET-only reconcile"| TMS
    OUT -->|"DISPATCH_STARTED outside lock"| MSG
    AI --> COST
    COST --> DB
    ORCH --> DB
    SUP --> DB
    REV --> DB
    EXEC --> DB
    REC --> DB
    OUT --> DB
```

---

## 3. Complete 20-Step Inbound Conversation Pipeline

**Sync vs Background Execution Mode:**
- **Live / Async mode (`is_eval=False`):** FastAPI persists the inbound message, applies hard safety gates (Steps 1–6), and enqueues `PROCESS_INBOUND` in `background_jobs` (fast `202` response). Worker runs Steps 7–20. Action execution (`EXECUTE_ACTION`), reconciliation (`RECONCILE_ACTION`), and outbox dispatch (`DISPATCH_OUTBOX`) run in dedicated short job executions with zero DB locks held during external HTTP I/O.
- **Evaluation mode (`is_eval=True`):** `POST /api/eval/conversations/{id}/messages` runs **Steps 1–20 synchronously before returning HTTP `200`** using the evaluator's decrypted `tms_api_key` scoped to a single-attempt `TMSClient` (`RetryPolicy(max_attempts=1)`), preserving real TMS writes and strict assessment parity. *(`is_eval=true` isolates dashboard/metrics ONLY — never skips TMS!)*

| Step | Action | Live Mode | Eval Mode | Exact Safety / Reuse Contract |
| --- | --- | --- | --- | --- |
| 1 | Receive & validate inbound message | Sync (API) | Sync (API) | Pydantic `StrictRequestModel` (`extra="forbid"`, non-blank, bounded length `<= 4000` chars). Zero raw text logged. |
| 2 | Resolve tenant, shipment, NDR & conversation | Sync (API) | Sync (API) | Tenant-scoped lookup verifying `conversation.ndr_event_id` and `conversation.shipment_id` consistency. |
| 3 | Check persistent phone suppression | Sync (API) | Sync (API) | Decrypt phone in memory → `hash_phone_candidates()` → `acquire_suppression_advisory_locks()` → check `customer_suppressions` + `state != OPTED_OUT`. Fail closed on missing/corrupt phone. |
| 4 | Check explicit `STOP` & ambiguous opt-out | Sync (API) | Sync (API) | `SuppressionService.process_inbound_message()` using `classify_stop_intent()`. Explicit `STOP` → immediate local suppression + cancel queued jobs/pre-start messages + enqueue `OPT_OUT` revision + single honest `OPT_OUT_CONFIRMATION` (never calls Gemini!). `AMBIGUOUS` (incl. Tamil/unsupported scripts) → fail closed (skip Gemini, deterministic clarification or `HUMAN_HANDOFF`). |
| 5 | Check active human ownership & takeover | Sync (API) | Sync (API) | If `owner == HUMAN`: persist inbound message in `messages` (`INBOUND`), record timeline flag for operator, **do NOT invoke AI or create actions**. |
| 6 | Check duplicate message & idempotency | Sync (API) | Sync (API) | Insert `messages` row (`message_purpose='INBOUND'`, `dispatch_status=NULL`) using `ON CONFLICT (conversation_id, external_msg_id) DO NOTHING` when `external_msg_id` is supplied. Duplicate returns prior safe result with zero duplicate LLM/TMS calls. |
| 7 | Load minimal conversation context | Background Job | Sync | Load ONLY safe non-PII summary: `state`, `owner`, `owner_version`, `detected_language`, `ndr.reason_code`, `attempt_no`, `payment_mode`, `cod_amount_inr`, `latest_action` status, non-PII draft flags (e.g., `has_line1: bool`, `has_landmark: bool`, `has_pincode: bool`), and last ≤6 `body_redacted` turns. **Never** load `body_raw` or decrypted phone/address into AI context! |
| 8 | Normalize message text | Background Job | Sync | Collapse excessive whitespace, normalize curly quotes/Unicode NFC, cap max length, strip invisible control chars (preserve original in access-restricted `messages.body_raw` only). |
| 9 | Detect language (per turn) | Background Job | Sync | Detect `en`, `hi`, `hinglish`, `ta`, or `unknown` from **current turn text** (Devanagari/Tamil Unicode script ranges + Hinglish lexical markers). Never rely solely on `preferred_language` (30.65% null, 0% `hinglish` in pilot NDRs) or city. |
| 10 | Deterministic extraction & Fail-Closed PII Gate | Background Job | Sync | Extract pincode (6-digit or 5-digit trap), structured house/flat line, landmark, city, and abuse signals locally → store sensitive draft fields **encrypted** in `collected_data`. Classify turn as `SAFE_TO_SEND` vs `AMBIGUOUS_FAIL_CLOSED`. Regex is a helper, **not** a guarantee — unclassifiable address-like strings, transliterated PII, or uncertain masking → `AMBIGUOUS_FAIL_CLOSED` (skip Gemini!). Exclude `city` and `pincode` from LLM prompt by default. |
| 11 | Construct safe AI input | Background Job | Sync | Build immutable `SafeAIInput` DTO containing ONLY `body_redacted` (placeholders `[PHONE]`, `[ADDRESS]`, `[NAME]`, `[PINCODE]`, `[CITY]`), `detected_language`, `ndr_reason_code`, `attempt_no`, `payment_mode`, boolean `collected_flags`, and last ≤6 redacted turns. |
| 12 | Invoke Gemini structured extraction | Background Job | Sync | Call Flash-tier Gemini API (outside any DB lock!) with strict JSON schema, bounded timeout (e.g. `10s`), `temperature=0`, zero tool definitions. Record latency & `token_cost_inr` (never log prompt or response body!). |
| 13 | Validate AI output (strict Pydantic v2) | Background Job | Sync | Validate against `AIExtractionResult` (`extra="forbid"`, `frozen=True`, `schema_version`). On invalid JSON/schema mismatch: **at most 1 repair/retry**, then fall back deterministically to `clarify_or_handoff` without raising unhandled error. |
| 14 | Apply deterministic business rules | Background Job | Sync | Merge encrypted DB draft + non-PII AI slots (AI never overrides verified DB draft or `STOP`). Validate via Phase 2.3: IST 0–3 day non-Sunday reattempt, 6-digit + TMS `valid=true AND serviceable=true` pincode (`GET` outside DB lock!), exact `{"mode": "prepaid"}`, bounded RTO reason. |
| 15 | Determine next permitted recovery action | Background Job | Sync | Pure `RecoveryPolicyPlanner` selects exact permitted `PlannerDecision`: `ASK_MISSING_FIELD`, `CREATE_ACTION`, `POLITE_CLOSE_ABUSE`, `REDIRECT_OFF_TOPIC`, `NO_PROMISE_DECLINE`, `HUMAN_HANDOFF`, `OPT_OUT_FLOW`, or `NO_ACTION_INFO`. Never authorizes unauthorized actions regardless of AI confidence. |
| 16 | Generate customer response | Background Job | Sync | Render deterministic multilingual template (EN/HI/Hinglish/TA) parameterized strictly from backend-verified facts (e.g., actual verified reattempt date/slot, real transient `payment_link` from TMS only, honest TMS pending wording). |
| 17 | Validate response safety | Background Job | Sync | Run `evaluate_promise_guard()` + output linter blocking banned promises (refund, discount, free delivery, exact arrival time, fabricated payment URL, unverified serviceability, false TMS completion claim) and blocking accidental raw PII echo. |
| 18 | Create action revision (& execute) | Background Job | Sync | If `PlannerDecision` requires a TMS action: call `ActionRevisionCreator.create_revision(...)` with deterministic `business_intent_id` (e.g., `f"conv-{conversation_id.hex}-turn-{inbound_msg_id.hex}-{action_type.value}"`). In live mode, enqueue `EXECUTE_ACTION` job; in eval mode, execute synchronously via `ActionExecutor.execute_action(...)` using evaluator's single-attempt `TMSClient`. *(Reconcile `UNKNOWN` via `ActionReconciler` — never blindly replay!)* |
| 19 | Persist & dispatch via transactional outbox | Background Job | Sync | Persist outbound message via `TransactionalOutboxService.create_outbound_message(...)` (`READY_TO_DISPATCH`, capturing `owner_version_at_claim`). Claim via `claim_outbound_message()`, then dispatch via `dispatch_claimed_message(..., expected_claim_token=claim.dispatch_claim_token)` outside DB locks. |
| 20 | Record PII-safe audit trail & timeline | Background Job | Sync | Write safe metadata to `messages.ai_meta_json` (schema version, intent, confidence, `pii_gate_status`, `token_cost_inr`, zero prompt text!), `shipment_timeline`, and `audit_logs`. |

---

## 4. Message-Processing Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    actor Cust as Customer / Evaluator
    participant API as FastAPI / Orchestrator
    participant DB as PostgreSQL 18
    participant SUP as Suppression & Outbox
    participant PII as Det. Extractor + PII Gate
    participant LLM as Gemini Flash (No Tools)
    participant RULE as Rules + Planner
    participant ACT as Revision + Executor
    participant TMS as Dellivery TMS

    Cust->>API: Inbound text (+ optional external_msg_id)
    API->>DB: Resolve tenant/shipment/NDR/conv + dedup INBOUND
    API->>SUP: Check suppression & classify_stop_intent()
    alt Explicit STOP
        SUP->>DB: Advisory lock + customer_suppressions + OPTED_OUT + cancel jobs/CLAIMED
        API->>ACT: Create OPT_OUT revision (+ sync exec on eval)
        API->>SUP: Enqueue honest OPT_OUT_CONFIRMATION (READY_TO_DISPATCH)
        API-->>Cust: Confirmation (status-matched, no false TMS claim)
    else Human Owner Active
        API->>DB: Persist INBOUND message only (skip AI)
        API-->>Cust: Accepted for operator queue
    else Normal AI Turn
        API->>PII: Normalize + lang detect + extract addr draft (DB enc) + PII gate
        alt AMBIGUOUS_FAIL_CLOSED
            PII->>RULE: Skip LLM completely (fallback ask / handoff)
        else SAFE_TO_SEND
            PII->>LLM: SafeAIInput (redacted only; no phone/name/addr/city/pin)
            LLM-->>PII: Structured JSON
            PII->>RULE: Strict Pydantic AIExtractionResult (max 1 retry)
        end
        opt Address Update w/ 6-digit pincode
            RULE->>TMS: GET /v1/pincodes/{pin} (outside DB lock)
            TMS-->>RULE: {valid, serviceable}
        end
        RULE->>API: Validated PlannerDecision + safe response
        opt Action Required
            API->>ACT: create_revision() (deterministic business_intent_id)
            ACT->>TMS: Single POST w/ Idempotency-Key (outside DB lock)
            TMS-->>ACT: 2xx snapshot / 4xx / 5xx / timeout
            ACT->>DB: Fenced Phase C (SUCCEEDED / FAILED / UNKNOWN)
        end
        API->>SUP: Outbox create -> claim -> DISPATCH_STARTED (post-lock expiry)
        SUP-->>Cust: Response (provider accepted != device delivery)
    end
```

---

## 5. AI Trust Boundary Diagram

```mermaid
flowchart LR
    subgraph Trusted["Trusted Backend & DB Boundary"]
        RAW["messages.body_raw\n(Access-restricted)"]
        ENC["Encrypted Draft\n(AES-256-GCM + AAD)"]
        DET["Deterministic Extractor\n& Fail-Closed PII Gate"]
        AUTH["Rules Engine +\nRecoveryPolicyPlanner"]
        DB[("PostgreSQL 18")]
        EXE["ActionExecutor +\nTransactionalOutbox"]
    end

    subgraph Untrusted["External Third-Party AI Boundary"]
        GEM["Google Gemini API\n(Stateless JSON Extractor)"]
    end

    RAW --> DET
    DET -->|"house/flat, landmark, pincode, city"| ENC
    ENC --> DB
    DET -->|"Redacted SAFE_TO_SEND ONLY\n(No phone/name/addr/city/pin)"| GEM
    GEM -->|"Strict Pydantic AIExtractionResult\n(Zero authority, zero promises)"| AUTH
    AUTH -->|"Deterministic decision"| EXE
    EXE --> DB
    GEM -. "FORBIDDEN:\nNo TMS, No SQL, No Actions,\nNo STOP/Takeover Override" .-> EXE
```

### AI Responsibilities vs Hard Prohibitions

| Gemini **MAY** Identify / Extract | Gemini **MUST NEVER** Do |
| --- | --- |
| Primary & secondary customer intent | Directly call the Dellivery TMS API |
| Delivery availability & confirmation flags | Directly read or modify PostgreSQL |
| Reattempt preference, relative `day_offset` / ISO date, preferred slot (`morning`/`afternoon`/`evening`) | Create, approve, execute, or supersede `ActionRequest` revisions |
| Address correction intent & non-PII slot presence flags (`has_house_no`, `has_landmark`, `has_pincode`) | Override `STOP` suppression or `HUMAN` takeover |
| Payment preference (`prepaid` / `cod`) | Decide whether a business action is authorized |
| Never-ordered, wrong-customer, wrong-order claims | Invent shipment status, ETA, payment links, or pincode serviceability |
| Explicit refusal, confusion, abuse, off-topic chatter, or customer questions | Promise refunds, discounts, compensation, or free delivery |
| Language (`en`/`hi`/`hinglish`/`ta`/`unknown`) & coarse sentiment | Convert low-confidence/ambiguous extraction into a confident promise |

---

## 6. Structured AI Contracts (Pydantic v2 Blueprint)

All contracts use `ConfigDict(extra="forbid", frozen=True)`. **Zero free-form unvalidated AI JSON crosses the boundary.**

```python
# Blueprint (Phase 3.2 implementation — NOT created in Phase 3.1)
class AIIntent(StrEnum):
    REATTEMPT_REQUEST = "REATTEMPT_REQUEST"
    AVAILABILITY_CONFIRM = "AVAILABILITY_CONFIRM"
    ADDRESS_CORRECTION = "ADDRESS_CORRECTION"
    PREPAID_CONVERSION = "PREPAID_CONVERSION"
    REFUSAL_RTO = "REFUSAL_RTO"
    NEVER_ORDERED = "NEVER_ORDERED"
    WRONG_CUSTOMER_OR_ORDER = "WRONG_CUSTOMER_OR_ORDER"
    OPT_OUT_REQUEST = "OPT_OUT_REQUEST"
    DISCOUNT_OR_REFUND_REQUEST = "DISCOUNT_OR_REFUND_REQUEST"
    ABUSE_OR_HOSTILE = "ABUSE_OR_HOSTILE"
    OFF_TOPIC_REDIRECT = "OFF_TOPIC_REDIRECT"
    SHIPMENT_QUESTION = "SHIPMENT_QUESTION"
    UNCLEAR_OR_AMBIGUOUS = "UNCLEAR_OR_AMBIGUOUS"

class DetectedLanguage(StrEnum):
    EN = "en"
    HI = "hi"
    HINGLISH = "hinglish"
    TA = "ta"
    UNKNOWN = "unknown"

class CustomerSentiment(StrEnum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    FRUSTRATED = "frustrated"
    ABUSIVE = "abusive"
    UNKNOWN = "unknown"

class ExtractedNonPIIEntities(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    day_offset: int | None = Field(default=None, ge=0, le=30)
    requested_date_iso: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    slot: Literal["morning", "afternoon", "evening"] | None = None
    payment_preference: Literal["prepaid", "cod"] | None = None
    confirmed_action: bool | None = None
    has_address_details_in_turn: bool = False
    has_landmark_in_turn: bool = False
    has_pincode_in_turn: bool = False
    explicitly_denies_order: bool = False
    requests_human: bool = False

class AIExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal["1.0"] = "1.0"
    intent: AIIntent
    secondary_intent: AIIntent | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    language: DetectedLanguage
    language_confidence: float = Field(ge=0.0, le=1.0)
    unsupported_language_detected: bool = False
    sentiment: CustomerSentiment = CustomerSentiment.UNKNOWN
    entities: ExtractedNonPIIEntities = Field(default_factory=ExtractedNonPIIEntities)
    missing_fields: tuple[str, ...] = ()
    is_ambiguous: bool = False
    ambiguity_reason_code: str | None = None
```

### Schema Versioning & Invalid-Output Handling
- Every AI response carries `schema_version = "1.0"` and is persisted in `messages.ai_meta_json` (without raw prompt/customer text).
- Breaking changes bump `schema_version` (`"2.0"`) so historical audit rows remain parseable.
- Invalid JSON, extra fields, out-of-range `confidence`, or wrong types trigger **at most 1 retry** with a strict repair instruction; second failure returns deterministic `AIExtractionFallback(reason_code="ai_schema_invalid")` and routes to safe clarification or `HUMAN_HANDOFF` after `low_conf_count >= 2`.

---

## 7. Multilingual Handling Policy

Pilot data proves `preferred_language` is `null` in **30.65%** of NDRs and `hinglish` is **0%** in NDR seed vs **29.33%** in sample conversations.

| Language | Deterministic Detection | Fast-Path `STOP` Coverage | Fallback / Safety Policy |
| --- | --- | --- | --- |
| **English (`en`)** | Latin script + English heuristics | **Implemented (Phase 2.3)** | Confidence `< 0.65` → deterministic English clarification |
| **Hindi (`hi`)** | Devanagari Unicode (`U+0900–U+097F`) | **Implemented (Phase 2.3)** | Confidence `< 0.65` → Devanagari clarification |
| **Hinglish (`hinglish`)** | Latin script + curated Hinglish lexical markers | **Implemented (Phase 2.3)** | Confidence `< 0.65` → Hinglish clarification |
| **Tamil (`ta`)** | Tamil Unicode (`U+0B80–U+0BFF`) | **NOT implemented — fails closed as `AMBIGUOUS`** | **Honest limitation:** Tamil & Romanized Tamil understanding is **not** assumed accurate without eval verification; deterministic Tamil `STOP` stays `AMBIGUOUS` (skip LLM, route to deterministic confirmation / human ops). Template replies exist for `ta`, but uncertain Tamil turns escalate to `HUMAN_HANDOFF`. |
| **Other / Unknown** | Other non-Latin scripts (`U+0980–U+0B7F`, etc.) or mixed/short unreadable text | **Fails closed as `AMBIGUOUS`** | Skip Gemini; send safe language-choice prompt or escalate to `HUMAN_HANDOFF`. |

---

## 8. Privacy & PII Flow Matrix

```mermaid
flowchart LR
    M["Inbound Message\n(Contains phone/addr/landmark)"] --> RAW["messages.body_raw\n(Access-restricted DB)"]
    M --> DET["Deterministic Extractor\n(In-memory local Python)"]
    DET -->|"line1, landmark\n(AES-256-GCM + AAD)"| DRAFT["conversation_state.collected_data"]
    DET -->|"Regex + heuristics +\nfail-closed classifier"| GATE{"PII Gate"}
    GATE -->|"SAFE_TO_SEND\n(Placeholders only)"| LLM["Gemini API\n(No phone/name/addr/city/pin)"]
    GATE -->|"AMBIGUOUS_FAIL_CLOSED"| SKIP["Skip LLM\nDeterministic Ask / Handoff"]
```

| Data Element | Stored in DB? | Sent to Gemini? | Allowed in Logs / Traces / Audit? |
| --- | --- | --- | --- |
| Raw customer phone | Encrypted (`customer_phone_enc`) + HMAC (`customer_phone_hash`) | **NEVER** | **NEVER** |
| Customer name | Minimized (`None` in ingestion) | **NEVER** | **NEVER** |
| Raw street address / landmark | Encrypted (`address_line1_enc` / `collected_data` `*_enc`) | **NEVER** | **NEVER** |
| `city` & `pincode` | Yes (DB fields; masked in public API) | **NO (excluded by default)** | **NO** (generic codes only) |
| Raw customer message | `messages.body_raw` (access-restricted) | **NEVER** | **NEVER** |
| Redacted text (`[PHONE]`, `[ADDRESS]`) | `messages.body_redacted` | **Only if `SAFE_TO_SEND`** | **NO** (never log prompt payloads) |
| `ai_meta_json` (intent, conf, cost, schema_ver) | Yes (`messages.ai_meta_json`) | N/A | **YES** (non-PII operational metrics) |
| Evaluator `tms_api_key` | Encrypted (`eval_tms_key_enc`) | **NEVER** | **NEVER** |
| Payment link | **Transient in-memory only** (`repr=False`) | **NEVER** | **NEVER** |

---

## 9. Deterministic Recovery Policies (All 15 Cases)

| Scenario | Deterministic Rule & Permitted Outcome |
| --- | --- |
| **1. Reattempt scheduling** | Validate `date` (IST today through `+3` days, **no Sunday**) & `slot` (`morning`/`afternoon`/`evening`) via `validate_reattempt_policy()`. Create `REATTEMPT` revision; confirm date/slot only *after* TMS verification. |
| **2. Availability confirmation** | If missing `date` or `slot`, ask deterministically; once confirmed and valid, create `REATTEMPT` revision. |
| **3. Address correction & pincode** | Require `line1`, `landmark`, `city`, and 6-digit pincode (reject 5-digit traps locally before calling TMS). Call `TMSReadService.check_pincode()` outside DB lock; accept **ONLY** when `valid is True AND serviceable is True`. Missing/null flags fail closed. |
| **4. Prepaid conversion** | Create `PREPAID` revision with exact `{"mode": "prepaid"}`. Share payment link **only** when TMS returned a real `http://`/`https://` URL (never fabricate). |
| **5. Never-ordered claims** | **Never** trigger ordinary reattempt. Confirm customer denial; if persistent, create `RTO` revision (`reason="Customer denies placing order"`), else route to `HUMAN_HANDOFF`. |
| **6. Wrong customer / wrong order** | Do **not** schedule reattempt or share other customer's order details. Escalate to `HUMAN_HANDOFF` (or mark `RTO` if explicitly confirmed & policy allows). |
| **7. Explicit `STOP`** | Immediately invoke `SuppressionService.process_inbound_message()` → permanent local suppression, `OPTED_OUT`, cancel jobs & pre-start messages, enqueue `OPT_OUT` action, send at most 1 honest `OPT_OUT_CONFIRMATION`. |
| **8. Ambiguous opt-out** | Fail closed: skip Gemini, do **not** send promotional/recovery follow-up, route to deterministic confirmation or `HUMAN_HANDOFF`. |
| **9. Abusive messages** | Zero TMS writes, zero arguments. Send single polite closing (`close_politely`, referencing official ops contact placeholder until client confirms exact contact), transition to `HUMAN_HANDOFF`. |
| **10. Unclear / unrelated responses** | `OFF_TOPIC_REDIRECT` redirects politely once; `UNCLEAR_OR_AMBIGUOUS` increments `low_conf_count` → after 2 consecutive unclear turns, escalate to `HUMAN_HANDOFF`. |
| **11. Silence / one-reminder policy** | `reminder_count` hard-capped at `1` (`CHECK <= 1`). After configured delay (`[VERIFY]`), send max 1 `REMINDER` via outbox (only if `owner=AI` & not suppressed); if still silent on `NO_REPLY_CHECK`, transition `NO_REPLY → HUMAN_HANDOFF`. |
| **12. Human takeover** | `owner == HUMAN` pauses AI completely; takeover cancels pending AI jobs & pre-start `CLAIMED` messages and reports already-`DISPATCH_STARTED` messages via `in_flight_ai_message_warning`. |
| **13. Unsupported languages** | Fail closed as `AMBIGUOUS` (skip LLM for `STOP`-risk safety); send safe language prompt or escalate to `HUMAN_HANDOFF`. |
| **14. Invalid / contradictory AI output** | Schema failure → max 1 retry → deterministic fallback. Contradictory slots (e.g., `OPT_OUT` + `REATTEMPT` or `NEVER_ORDERED` + `slot`) always resolve to the **safer** state (`AMBIGUOUS` / `HUMAN_HANDOFF` / no write). |
| **15. Discount / refund / free-delivery demands** | Strictly decline via `evaluate_promise_guard()`; never promise refunds, discounts, compensation, or exact courier arrival times. |

---

## 10. Conversation State Machine & Concurrency / Failure Matrix

Reuses **exact** `ConversationStateCode` enum values from [models/enums.py](../backend/app/models/enums.py):

```mermaid
stateDiagram-v2
    [*] --> NDR_CREATED
    NDR_CREATED --> OPTED_OUT: phone_already_suppressed
    NDR_CREATED --> CONTACT_PENDING: enqueue_INITIATE_CONTACT
    CONTACT_PENDING --> WAITING_FOR_CUSTOMER: initial_msg_dispatched
    CONTACT_PENDING --> OPTED_OUT: stop_override
    CONTACT_PENDING --> HUMAN_HANDOFF: operator_takeover

    WAITING_FOR_CUSTOMER --> WAITING_FOR_CUSTOMER: single_reminder_sent_max_1
    WAITING_FOR_CUSTOMER --> NO_REPLY: silent_after_reminder
    NO_REPLY --> HUMAN_HANDOFF: escalate_to_ops

    WAITING_FOR_CUSTOMER --> COLLECTING_INFORMATION: customer_replied
    COLLECTING_INFORMATION --> COLLECTING_INFORMATION: ask_missing_field_or_clarify
    COLLECTING_INFORMATION --> VALIDATING_INFORMATION: all_fields_present
    VALIDATING_INFORMATION --> COLLECTING_INFORMATION: invalid_date_or_pincode
    VALIDATING_INFORMATION --> ACTION_PENDING: rules_pass_revision_created
    ACTION_PENDING --> ACTION_IN_PROGRESS: executor_phase_a_claimed
    ACTION_IN_PROGRESS --> RESOLVED: verified_non_rto_success
    ACTION_IN_PROGRESS --> RTO_CONFIRMED: verified_rto_success
    ACTION_IN_PROGRESS --> HUMAN_HANDOFF: failed_or_exhausted_unknown
    ACTION_IN_PROGRESS --> COLLECTING_INFORMATION: customer_revises_after_terminal

    WAITING_FOR_CUSTOMER --> HUMAN_HANDOFF: abuse_or_low_conf_or_takeover
    COLLECTING_INFORMATION --> HUMAN_HANDOFF: abuse_or_low_conf_or_takeover
    VALIDATING_INFORMATION --> HUMAN_HANDOFF: unverified_tms_or_takeover
    RESOLVED --> CLOSED: conversation_closed
    RTO_CONFIRMED --> CLOSED: conversation_closed

    WAITING_FOR_CUSTOMER --> OPTED_OUT: explicit_stop
    COLLECTING_INFORMATION --> OPTED_OUT: explicit_stop
    VALIDATING_INFORMATION --> OPTED_OUT: explicit_stop
    ACTION_PENDING --> OPTED_OUT: explicit_stop
    ACTION_IN_PROGRESS --> OPTED_OUT: explicit_stop
    HUMAN_HANDOFF --> OPTED_OUT: explicit_stop
```

### Error & Failure Handling Matrix

| Failure Mode | System Behavior | Retry Policy | DB State / Escalation |
| --- | --- | --- | --- |
| Duplicate inbound `external_msg_id` | Deduped via `uq_messages_conv_external_msg_id` | None | Return prior safe result; 0 extra LLM/TMS calls |
| Concurrent inbound messages (same conv) | Per-conversation turn lock (`conversation_state FOR UPDATE` inside short txn; turn sequencing via `owner_version`/job dedup) | Job backoff | No lost state updates; outbox `owner_version` prevents stale replies |
| Gemini timeout / `429` / `5xx` | Outside DB locks; circuit-safe failure | Max 1 bounded retry on transient timeout/5xx | Increment `low_conf_count` → deterministic clarification or `HUMAN_HANDOFF` |
| Gemini invalid JSON / schema violation | Strict Pydantic rejection | Max 1 repair attempt | Safe fallback; `ai_meta_json` records `ai_schema_invalid` (zero prompt logged) |
| PII gate returns `AMBIGUOUS_FAIL_CLOSED` | **Skip Gemini completely** | None | Deterministic field-by-field ask or `HUMAN_HANDOFF` |
| TMS pincode check unavailable | Fail closed (`VERIFICATION_UNAVAILABLE`) | Do not guess serviceable | Ask customer to wait / retry later or `HUMAN_HANDOFF` |
| TMS write `UNKNOWN` / `5xx` / timeout | Handled by Phase 2 `ActionExecutor` + `ActionReconciler` | **Zero blind replay** (`allow_ambiguous_replay=False`) | Stay `UNKNOWN`; notify customer honestly ("updating delivery system is in progress") |
| Outbox `UNKNOWN_DISPATCH` / worker crash | Handled by `recover_expired_dispatches()` | **Zero blind resend** | Marked `UNKNOWN_DISPATCH`; ops audit |
| Human takeover during AI turn | `owner_version` changes before outbox claim / `_begin_dispatch()` | None | AI reply cancelled (`CANCELLED_BY_TAKEOVER`); `in_flight_ai_message_warning` if already `DISPATCH_STARTED` |
| Background worker crash | PostgreSQL `background_jobs` lease (`SKIP LOCKED`) & Phase 2 recovery sweeps | Bounded `max_attempts` | `EXECUTE_ACTION` / `RECONCILE_ACTION` / `DISPATCH_OUTBOX` recover safely |

**Background Job Types Reusing `background_jobs`:** `INITIATE_CONTACT` (existing in Phase 2.2), `PROCESS_INBOUND`, `EXECUTE_ACTION`, `RECONCILE_ACTION`, `DISPATCH_OUTBOX`, `REMINDER`, `NO_REPLY_CHECK`.

---

## 11. Detailed Phase 3 Implementation Sequence (Consolidated: 3.2 → 3.5)

*(Zero unnecessary migrations — all modules reuse existing 14 tables and migrations `0001`–`0004` unless an actual schema gap is discovered during implementation. All previously planned responsibilities from the earlier 6-subphase breakdown are preserved intact.)*

**Dependency Order:** `Phase 3.2 (AI Foundation)` → `Phase 3.3 (Conversation Intelligence)` → `Phase 3.4 (Background Processing & Worker)` → `Phase 3.5 (API, Dashboard Backend & Integration)`.

| Subphase | Files to Create / Modify | Responsibilities & Public Interfaces | Key Tests, Security Scenarios & Acceptance Criteria |
| --- | --- | --- | --- |
| **3.2 — AI Foundation** *(combines former 3.2 + 3.3)* | `backend/app/services/ai/{__init__,contracts,language,extractor,pii_gate,gemini_client,cost}.py` | Strict Pydantic v2 contracts (`AIIntent`, `AIExtractionResult`, `SafeAIInput`, `schema_version="1.0"`, `extra="forbid"`, `frozen=True`); `detect_language()`; `extract_deterministic_fields()` (pincode, house/flat, landmark, city, abuse); `evaluate_pii_gate()` (`SAFE_TO_SEND` vs `AMBIGUOUS_FAIL_CLOSED`); AES-256-GCM encrypted draft helper; `AIExtractor` protocol; `GeminiStructuredExtractor` (using `GEMINI_API_KEY` & `GEMINI_MODEL`, `temperature=0`, bounded timeout, max-1-retry JSON repair, zero-PII prompt/response logging); `FakeAIExtractor` mock adapter; `compute_turn_cost_inr()` | Pure unit tests + mocked HTTP: EN/HI/Hinglish/TA detection, Tamil fail-closed, 5-digit pincode trap, phone/name/address/landmark redaction, transliterated PII fails closed, zero `city`/`pincode` leakage to `SafeAIInput`, valid schema, invalid JSON repair (max 1), timeout, 5xx/429 fallback, zero prompt text in logs, cost calculation vs ₹10 benchmark. **Depends on:** Phase 2 crypto/rules only. |
| **3.3 — Conversation Intelligence** *(combines former 3.4 + 3.5)* | `backend/app/services/conversation/{__init__,planner,responses,safety_guard,orchestrator}.py` | Deterministic `RecoveryPolicyPlanner.plan()` covering all 15 recovery scenarios; multilingual EN/HI/Hinglish/TA response templates (`no_promise`, honest TMS-pending wording, `close_politely`, `redirect`); `validate_outbound_safety()` (reusing `evaluate_promise_guard()` + PII echo guard); `ConversationOrchestrator.handle_inbound_turn()` integrating Steps 1–20 cleanly with Phase 2 `SuppressionService`, `ActionRevisionCreator`, `ActionExecutor`, `TransactionalOutboxService`, duplicate `external_msg_id` (`uq_messages_conv_external_msg_id`), encrypted `collected_data` drafts, and `is_eval=true` synchronous real-TMS orchestration | Unit decision-matrix tests across all 15 recovery scenarios + no-promise guard blocking refunds/discounts/fabricated URLs + zero raw PII echoed; PG18 integration tests: full reattempt/address/prepaid/RTO/STOP/abuse/no-promise/ambiguous-Tamil flows, duplicate message idempotency, concurrent turns, human-owner skip, `STOP` & takeover races, eval sync write-back parity w/ mocked TMS. **Depends on:** Phase 3.2 + Phase 2 services. |
| **3.4 — Background Processing & Worker** *(former 3.6)* | `backend/app/workers/{__init__,runner,handlers}.py` | Lightweight PostgreSQL `background_jobs` (`SELECT ... FOR UPDATE SKIP LOCKED`) worker loop claiming and processing `INITIATE_CONTACT`, `PROCESS_INBOUND`, `EXECUTE_ACTION`, `RECONCILE_ACTION`, `DISPATCH_OUTBOX`, `REMINDER` (`reminder_count <= 1`), and `NO_REPLY_CHECK`; periodic sweeps invoking `ActionReconciler.recover_expired_in_progress()` and `TransactionalOutboxService.recover_expired_dispatches()`; concurrency safety, bounded retries, and graceful shutdown | PG18 worker tests: job claiming/concurrency safety (`SKIP LOCKED`), max 1 reminder enforced, `NO_REPLY → HUMAN_HANDOFF`, `STOP`/takeover cancels queued jobs, expired action & outbox lease recovery without blind resend, crash/restart safety, graceful shutdown. **Depends on:** Phase 3.3 + Phase 2 reconciler/outbox. |
| **3.5 — API, Dashboard Backend & Integration** *(former 3.7)* | `backend/app/api/v1/{eval,conversations,shipments,webhooks}.py`, auth/RBAC dependency module | Exact preserved evaluator API contracts (`POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` with sync real TMS using `SecretStr` key, isolated `is_eval=true`); authenticated operator APIs with real RBAC (shipment/conversation list/detail/timeline, metrics excluding `is_eval=true`, takeover, release, operator reply, internal-only `resolve_unknown_manually()` gated behind real auth+RBAC); webhook ingestion endpoint (`ndr.created`) feeding `NdrIngestionService` | FastAPI `TestClient` + PG18 end-to-end integration tests: exact eval JSON contract, `tms_api_key` never logged/returned, `is_eval` dashboard/metrics isolation, real RBAC enforcement rejecting unauthorized operator & manual-resolution calls, webhook deduplication, full API→orchestrator→action/outbox flows with mocked TMS/Gemini. **Depends on:** Phase 3.3 + Phase 3.4. |

---

## 12. Testing Strategy
- **Unit (offline, zero network):** Language detection, deterministic address/pincode extraction, fail-closed PII gate (including adversarial transliterations & unlabelled landmarks), strict Pydantic AI contracts, mocked Gemini failures/retries, recovery planner truth table (all 15 policies), response no-promise guard, unit-cost calculation.
- **PostgreSQL 18 Integration:** Orchestrator full turn lifecycle, `external_msg_id` deduplication, encrypted `collected_data` round-trip w/ AAD, concurrent inbound turns, `STOP` vs AI turn race, takeover vs AI turn race, single-reminder `CHECK <= 1`, worker crash/recovery sweeps, `is_eval=true` metrics isolation.
- **Safety / Privacy Regression:** Capture JSON logs across all orchestrator & Gemini adapter tests asserting zero raw phones, names, addresses, `body_raw`, prompts, `payment_link`, or `tms_api_key`.
- **Offline Eval Harness (Phase 3.5+ / Phase 4):** Replay 300-case `sample_conversations.jsonl` strictly locally (gitignored) grading exact business action, 11 five-digit `must_reject_pincode` traps, 15 `STOP` cases, 20 `close_politely` abuse cases, 17 `no_promise` cases, 21 `no_reply` cases. *(Note: eval covers only 5 of 10 brands — keep prompts brand-agnostic.)*

---

## 13. Open Questions & Risks
1. **Gemini model ID, privacy terms & measured unit cost:** Confirm exact Flash-tier model ID, zero-training/paid-tier API terms, and measured INR/rescued-shipment vs **₹10** benchmark (`GEMINI_API_KEY` not yet configured).
2. **Tamil & Romanized Tamil accuracy:** Deterministic Tamil `STOP` remains unimplemented (fails closed as `AMBIGUOUS`); Romanized Tamil detection needs empirical evaluation before relaxing fail-closed escalation.
3. **PII gate false-negative risk:** Regex/heuristics cannot catch 100% of free-form names/landmarks; `AMBIGUOUS_FAIL_CLOSED` mitigates this at the cost of extra deterministic turns/handoffs.
4. **Operational policy gaps (`[VERIFY]`):** Exact reminder delay duration, Attempt 2 vs 3 cutoff, non-Sunday holiday calendar, official ops contact for `close_politely`, cross-tenant `STOP` policy, and PII retention TTL.
5. **External TMS/provider `[UNVERIFIED]` items:** Long-term `Idempotency-Key` TTL, read-after-write lag, live `429 Retry-After` format, `5xx` body shape, webhook payload/signing headers, post-RTO/opt-out write ordering, `payment_link` expiry, and live WhatsApp/SMS provider selection & delivery receipts.
6. **Authentication/RBAC design:** `resolve_unknown_manually()` and operator endpoints require a concrete auth/RBAC mechanism in Subphase `3.5` before any endpoint is exposed.
