# Subphase 2.4A — Revisioned Action Executor & `UNKNOWN` Reconciliation (Design — Final Revised)

**Status:** Design & inspection ONLY (final review corrections applied) · **No application code, migrations, or tests changed**  
**Scope:** Detailed technical design for Subphase 2.4B implementation. Grounded strictly in actual Phase 0–2.3 repository code, migrations `20261222_0001`–`20261222_0002`, and verified live TMS sandbox observations ([docs/TMS_LIVE_CONTRACT.md](TMS_LIVE_CONTRACT.md)).

---

## 1. Current Implementation Findings

### 1.1 Existing Database Models & Constraints
Inspected [action.py](../backend/app/models/action.py), [enums.py](../backend/app/models/enums.py), [conversation.py](../backend/app/models/conversation.py), [tenant.py](../backend/app/models/tenant.py), and migrations `20261222_0001` + `20261222_0002`:

- **`ActionRequest` (`action_requests`):**
  - Columns: `id` (UUID PK), `tenant_id` (FK `tenants.id`, `RESTRICT`), `ndr_event_id`, `conversation_id`, `action_type`, `business_intent_id`, `revision_no` (`default=1`, `CHECK >= 1`), `supersedes_action_id` (nullable self-FK), `is_current` (`bool`, `default=true`), `payload_json` (`JSONB NOT NULL`), `payload_hash` (`TEXT NOT NULL`, `CHECK ~ '^[0-9a-f]{64}$'`), `idempotency_key` (`TEXT NOT NULL`), `status` (`PENDING | IN_PROGRESS | SUCCEEDED | FAILED | UNKNOWN | SUPERSEDED`), `verification_status` (`TEXT` w/ CHECK constraint `ck_action_requests_verification_status_valid`: `UNVERIFIED | VERIFIED | MISMATCH | RECONCILED_FROM_READ` — **not** a native PG `ENUM` type!), `reconciliation_attempts` (`int >= 0`), `last_reconciled_at` (`TIMESTAMPTZ`), `error_code` (`TEXT`), `tms_ref` (`TEXT`), `created_at`, `updated_at`.
  - Unique constraints:
    - `uq_action_requests_idempotency_key`: `UNIQUE (idempotency_key)`
    - `uq_action_requests_tenant_id`: `UNIQUE (tenant_id, id)`
    - `uq_action_requests_tenant_id_payload_hash`: `UNIQUE (tenant_id, id, payload_hash)`
    - `uq_action_requests_ndr_type_revision`: `UNIQUE (ndr_event_id, action_type, revision_no)`
    - `uq_action_requests_ndr_business_intent`: `UNIQUE (ndr_event_id, business_intent_id)`
  - Partial unique indexes:
    - `uq_action_requests_active_ndr_type`: `UNIQUE (ndr_event_id, action_type) WHERE status IN ('PENDING', 'IN_PROGRESS', 'UNKNOWN')`
    - `uq_action_requests_current_ndr_type`: `UNIQUE (ndr_event_id, action_type) WHERE is_current = true`
  - Composite FKs (`ON DELETE RESTRICT`):
    - `(tenant_id, ndr_event_id) → ndr_events(tenant_id, id)`
    - `(tenant_id, ndr_event_id, conversation_id) → conversations(tenant_id, ndr_event_id, id)`
    - `(tenant_id, supersedes_action_id) → action_requests(tenant_id, id)`
- **`ActionAttempt` (`action_attempts`):**
  - Columns: `id` (UUID PK), `tenant_id`, `action_request_id`, `attempt_no` (`>= 1`), `payload_hash` (`TEXT NOT NULL`, `CHECK ~ '^[0-9a-f]{64}$'`), `http_status` (`NULL` or `100..599`), `error_code` (`TEXT`), `outcome` (`SUCCEEDED | RETRYABLE | TERMINAL | UNKNOWN`), `latency_ms` (`NULL` or `>= 0`), `started_at`, `finished_at`.
  - Unique: `UNIQUE (action_request_id, attempt_no)`.
  - Composite FKs (`ON DELETE RESTRICT`):
    - `fk_action_attempts_tenant_request`: `(tenant_id, action_request_id) → action_requests(tenant_id, id)`
    - `fk_action_attempts_tenant_request_payload_hash`: `(tenant_id, action_request_id, payload_hash) → action_requests(tenant_id, id, payload_hash)`
- **Existing Enums ([enums.py](../backend/app/models/enums.py)):** `ActionType`, `ActionStatus`, `ActionAttemptOutcome`, `ActionVerificationStatus`, `TimelineActor`, `ConversationStateCode`, `TmsOptOutStatus`.
- **Existing suppression & crypto gap discovered:**
  - `customer_suppressions` ([tenant.py](../backend/app/models/tenant.py)) enforces `UNIQUE (tenant_id, phone_hash)`, but **no row exists before a customer's first `STOP`** — so row-level locking on `customer_suppressions` or `conversation_state` alone cannot serialize a `STOP` in Conversation A against an action claim in Conversation B for the same `(tenant_id, phone_hash)`.
  - `PhoneHasher.hash_phone_candidates(raw_phone)` ([crypto.py](../backend/app/core/crypto.py)) returns all versioned HMAC-SHA256 candidates (active + rotated `previous_peppers`).
  - No STOP/suppression writer exists in code yet (planned for Subphase 2.5); `evaluate_contact_eligibility()` currently performs an unlocked `SELECT`. Subphase 2.4B/2.5 must wrap both in the shared PostgreSQL transaction-scoped advisory lock specified in §11.1.

### 1.2 Existing Core & TMS Interfaces
Inspected [hashing.py](../backend/app/core/hashing.py), [crypto.py](../backend/app/core/crypto.py), [client.py](../backend/app/services/tms/client.py), [retry.py](../backend/app/services/tms/retry.py), [reads.py](../backend/app/services/tms/reads.py), [writes.py](../backend/app/services/tms/writes.py), and [rules/](../backend/app/services/rules/):

- **Hashing:** `canonical_payload_json(payload)`, `compute_payload_hash(payload)`, `is_valid_sha256_hex(value)`.
- **Crypto:** `PIIEnvelopeCipher` (AES-256-GCM w/ AAD & rotation), `PhoneHasher` (versioned HMAC-SHA256 w/ `hash_phone_candidates()`).
- **Read service:** `TMSReadService.get_shipment(awb) -> TMSShipmentResponse(requested_awb, awb, payload)` and `TMSReadService.check_pincode(pincode) -> TMSPincodeResponse(requested_pincode, pincode, serviceable, valid, payload)`.
- **Write service (`TMSWriteService`):**
  - `schedule_reattempt(awb: str, request: TMSReattemptRequest, *, idempotency_key: str) -> TMSWriteResponse`
  - `update_address(awb: str, request: TMSAddressUpdateRequest, *, idempotency_key: str) -> TMSWriteResponse`
  - `convert_to_prepaid(awb: str, request: TMSPaymentModeRequest | None = None, *, idempotency_key: str) -> TMSWriteResponse`
  - `mark_rto(awb: str, request: TMSRtoRequest, *, idempotency_key: str) -> TMSWriteResponse`
  - `opt_out(awb: str, *, idempotency_key: str) -> TMSWriteResponse`
- **Critical discovery — Retry ownership (`RetryPolicy.max_attempts`):**
  - `RetryPolicy.max_attempts` defaults to **`4`** ([retry.py](../backend/app/services/tms/retry.py)).
  - `TMSClient.request()` does **not** accept a per-call `max_attempts` argument and exposes only `is_closed` and `base_url`.
  - **Design solution (zero breaking API changes):** Construct the Executor's `TMSClient` with `RetryPolicy(max_attempts=1)`, preserving Bearer auth, path redaction, shared `KeyedRateLimiterRegistry` (26 req/60s/key), timeouts, `Idempotency-Key` forwarding, frozen payloads, and `retry_on_ambiguous_timeout=False`, while giving the Executor **exact 1:1 tracking of every HTTP call in `action_attempts`**. *(Optionally add a read-only `retry_max_attempts: int` property on `TMSClient` in 2.4B to assert `== 1` at initialization.)*

---

## 2. Proposed Action Lifecycle

- **`PENDING`:** Immutable revision created after preflight validation, **or** returned after a **confirmed pre-send** transient failure (`429`, `ConnectError`, `ConnectTimeout` with `ambiguous=False`). Ready for same-key execution.
- **`IN_PROGRESS`:** Leased by one worker (`claimed_by`, `claim_expires_at`, incremented `claim_token`) with one `action_attempts` row pre-committed (`outcome='UNKNOWN'`) right before calling TMS.
- **`SUCCEEDED`:** Confirmed applied by exact semantic verification of either the write response (`VERIFIED`), a reconciliation `GET /v1/shipments/{awb}` (`RECONCILED_FROM_READ`), or independent authoritative human verification (`MANUALLY_VERIFIED` — added safely via migration `0003`, never reusing `RECONCILED_FROM_READ`).
- **`FAILED`:** Confirmed **not applied** (preflight failure, non-retryable `4xx` such as `400`/`401`/`403`/`404`/`422`, or exhausted confirmed pre-send retries where no ambiguous write occurred).
- **`UNKNOWN`:** Uncertain whether TMS executed the write (`5xx`, `ReadTimeout`/`WriteTimeout`/`PoolTimeout`/`asyncio.TimeoutError`/`RemoteProtocolError`, `ambiguous=True`, `TMSResponseError`, `204`/empty/incomplete `2xx`, HTTP `200` semantic mismatch, or expired `IN_PROGRESS` lease). Blocks competing actions via `uq_action_requests_active_ndr_type`. **Ambiguous-write replay is DISABLED by default.**
- **`SUPERSEDED`:** Earlier `SUCCEEDED` revision replaced **only after** a newer customer-authorized revision itself reaches `SUCCEEDED`.

---

## 3. State-Transition Diagram

```mermaid
stateDiagram-v2
    [*] --> PENDING: Create immutable revision\n(new intent_id, key, payload_hash)
    PENDING --> FAILED: Preflight fails\n(no HTTP sent)
    PENDING --> IN_PROGRESS: Lock + increment claim_token\n+ commit attempt N (outcome=UNKNOWN)

    IN_PROGRESS --> SUCCEEDED: 2xx + semantic check PASSES\n(verification_status=VERIFIED)
    IN_PROGRESS --> FAILED: Non-retryable 4xx\n(confirmed rejected)
    IN_PROGRESS --> PENDING: Pre-send lease guard abort\n(no HTTP sent; claim_token matches;\nattempt=RETRYABLE, http_status=NULL)
    IN_PROGRESS --> PENDING: Confirmed pre-send failure ONLY\n(429, ConnectError, ConnectTimeout;\nambiguous=False; retries left;\nsame key + payload + hash)
    IN_PROGRESS --> FAILED: Confirmed pre-send retries exhausted\n(no ambiguous write ever occurred)
    IN_PROGRESS --> UNKNOWN: 5xx write response\nOR ambiguous timeout/drop (ambiguous=True)\nOR 204/empty/incomplete/mismatch 2xx\nOR expired IN_PROGRESS lease

    UNKNOWN --> SUCCEEDED: Reconciliation GET matches\nexact requested payload\n(RECONCILED_FROM_READ)\nOR audited human verification\n(MANUALLY_VERIFIED)
    UNKNOWN --> UNKNOWN: GET fails OR result not observed\nOR semantic MISMATCH\n(no auto-replay; increment\nreconciliation_attempts + backoff;\nescalate to human after cap)
    UNKNOWN --> IN_PROGRESS: GUARDED ONLY (DEFAULT DISABLED):\ndocumented TMS TTL + read consistency\nAND non-MISMATCH AND same key + hash

    SUCCEEDED --> SUPERSEDED: Newer authorized rev N+1\nreaches SUCCEEDED
```

> **Diagram invariants:**
> - `5xx` write responses **always** enter `UNKNOWN` (never `PENDING`).
> - Ambiguous timeouts/drops **always** enter `UNKNOWN`.
> - Only confirmed pre-send failures (`429`, `ConnectError`, `ConnectTimeout`) may return to `PENDING` for same-key retry.
> - Semantic verification `MISMATCH` **never** triggers blind replay.
> - `UNKNOWN` **never** transitions to `FAILED` merely because reconciliation `GET` fails or does not yet show the result.

---

## 4. Immutable Revision Design & Lifecycle Clarification

### 4.1 Field Semantics
- **`business_intent_id`:** Caller-supplied stable identifier representing **one** customer-authorized logical intent within an NDR (unique per `ndr_event_id` via `uq_action_requests_ndr_business_intent`). Duplicate triggers or retried conversation turns reusing the same `business_intent_id` return the existing row instead of creating a duplicate revision or key.
- **`supersedes_action_id`:** Nullable self-FK pointing to the **immediately preceding `SUCCEEDED` revision** that a new customer-authorized revision aims to replace (never pointing to a `FAILED` attempt).
- **`is_current`:** Indicates the **latest created** revision row for `(ndr_event_id, action_type)`, enforced by partial `UNIQUE (ndr_event_id, action_type) WHERE is_current = true`. *(Note: `is_current=true` denotes the latest attempted/active revision — NOT necessarily the last `SUCCEEDED` outcome!)*

### 4.2 Exact Transition Rules & Constraint Consistency

| Event | Prior `SUCCEEDED` Rev `N` | Prior `FAILED` Rev `N` | New Rev `N+1` | Competing Revision Allowed? |
| --- | --- | --- | --- | --- |
| **Normal first action** | *(none)* | *(none)* | `rev=1`, `is_current=true`, `status='PENDING'`, `supersedes=NULL` | **No** (`uq_action_requests_active_ndr_type`) |
| **Earlier action is `PENDING` / `IN_PROGRESS` / `UNKNOWN`** | — | — | **REJECTED** (`action_already_active`) | **No** — strictly blocked at DB & service layer |
| **Customer changes mind after Rev `N` `SUCCEEDED`** | In same txn: `is_current=false`; **`status` stays `'SUCCEEDED'`** | — | `rev=N+1`, `is_current=true`, `status='PENDING'`, `supersedes=revN.id`, **new `business_intent_id`**, **new `idempotency_key`** | **No** while Rev `N+1` is active |
| **Rev `N+1` reaches `SUCCEEDED`** | In same txn: **`status='SUPERSEDED'`** (`is_current` stays `false`; timeline/audit history preserved!) | — | `status='SUCCEEDED'`, `is_current=true` | Only a future Rev `N+2` |
| **Rev `N+1` reaches `FAILED`** *(e.g. `422` rejected)* | **`status` stays `'SUCCEEDED'`** (`is_current=false`; remains last known applied TMS outcome in timeline/audit!) | — | `status='FAILED'`, `is_current=true` *(surfaces failed latest attempt honestly)* | Yes — Rev `N+2` flips `revN+1.is_current=false`, sets `supersedes=revN.id` *(last `SUCCEEDED`)* |
| **Rev `N+1` becomes `UNKNOWN`** | **`status` stays `'SUCCEEDED'`** (`is_current=false`) | — | `status='UNKNOWN'`, `is_current=true` | **No** — `uq_action_requests_active_ndr_type` blocks Rev `N+2` until resolved |
| **Retry after Rev `N` `FAILED`** *(no prior `SUCCEEDED`)* | — | In same txn: `is_current=false`; `status` stays `'FAILED'` | `rev=N+1`, `is_current=true`, `status='PENDING'`, `supersedes=NULL`, **new `business_intent_id`**, **new `idempotency_key`** | **No** while active |

### 4.3 Creation & Immutability Rules
1. Lock parent `ndr_events` row (`SELECT id FROM ndr_events WHERE tenant_id = :tid AND id = :nid FOR UPDATE`) to serialize concurrent revision creation.
2. Validate payload through the Phase 1.4/2.3 request model, canonicalize via `.to_payload()`, and compute `payload_hash = compute_payload_hash(canonical_payload)`.
3. Mint an opaque, PII-free `idempotency_key` (`f"act-{tenant_id.hex[:8]}-{action_id.hex}"`, well under `128` chars). **Never** reuse an existing key for a different payload revision.
4. Enforce **DB-level immutability** via the `BEFORE UPDATE` trigger in migration `0003` (§5).
5. Preserve all existing `shipment_timeline` and `audit_logs` records for prior `SUCCEEDED` revisions.

---

## 5. Database Constraint Plan & Recommended Migration `0003`

**Approved migrations `20261222_0001` and `20261222_0002` stay completely untouched.** All existing tenant-scoped composite FKs (`ON DELETE RESTRICT`), `uq_action_requests_tenant_id_payload_hash`, `fk_action_attempts_tenant_request_payload_hash`, partial unique indexes, and CHECK constraints remain preserved verbatim.

**Recommended additive migration: `20261222_0003_action_leases_and_immutability.py`**

| Addition on `action_requests` | Type / Constraint | Purpose |
| --- | --- | --- |
| `claimed_by` | `TEXT NULL` | Identifies the worker/process holding the current execution or reconciliation lease |
| `claim_expires_at` | `TIMESTAMPTZ NULL` | Explicit lease expiration timestamp for safe crash reclamation (avoids guessing from `updated_at`) |
| `next_reconcile_at` | `TIMESTAMPTZ NULL` | Backoff scheduling timestamp for `UNKNOWN` reconciliation sweeps |
| `claim_token` | `BIGINT NOT NULL DEFAULT 0` (`CHECK claim_token >= 0`) | Monotonic **fencing token** incremented on every claim/reclaim so a stale alive worker cannot overwrite a newer recovery worker's result |
| `ck_action_requests_verification_status_valid` | Replaced `CHECK` constraint (`TEXT` column, **not** native PG `ENUM`) | Adds `'MANUALLY_VERIFIED'` alongside `'UNVERIFIED'`, `'VERIFIED'`, `'MISMATCH'`, `'RECONCILED_FROM_READ'` so independent human confirmation is never mislabeled as `RECONCILED_FROM_READ` |
| `trg_action_requests_immutable_fields` | `BEFORE UPDATE` PL/pgSQL trigger | Raises exception if any immutable field changes (`IS DISTINCT FROM`): `id`, `tenant_id`, `ndr_event_id`, `conversation_id`, `action_type`, `business_intent_id`, `revision_no`, `supersedes_action_id`, `payload_json`, `payload_hash`, `idempotency_key`, `created_at` |

**Legitimate mutable columns explicitly permitted by the trigger:** `status`, `verification_status`, `is_current`, `reconciliation_attempts`, `last_reconciled_at`, `next_reconcile_at`, `claimed_by`, `claim_expires_at`, `claim_token`, `error_code`, `tms_ref`, `updated_at`.

**Safe trigger behavior:** Check each immutable column explicitly using `NEW.<col> IS DISTINCT FROM OLD.<col>` (handles `NULL` cleanly for `supersedes_action_id`) and raise `ERRCODE 'check_violation'` with a generic PII-free message (`'action_requests defining fields are immutable'`).

**Verification status enum alignment (`backend/app/models/enums.py` in 2.4B.1):** Add `ActionVerificationStatus.MANUALLY_VERIFIED = "MANUALLY_VERIFIED"`. Because `verification_status` is stored as `TEXT` + `CHECK` (not a native PostgreSQL `CREATE TYPE ... ENUM`), upgrading avoids `ALTER TYPE ... ADD VALUE` transaction restrictions cleanly.

**Reversible `downgrade()`:**
1. `DROP TRIGGER IF EXISTS trg_action_requests_immutable_fields ON action_requests`
2. `DROP FUNCTION IF EXISTS prevent_action_request_immutable_update()`
3. Check `SELECT COUNT(*) FROM action_requests WHERE verification_status = 'MANUALLY_VERIFIED'` — **abort with explicit error if `> 0`** (never silently rewrite verified audit records!).
4. Replace `ck_action_requests_verification_status_valid` back to the original 4 values (`'UNVERIFIED'`, `'VERIFIED'`, `'MISMATCH'`, `'RECONCILED_FROM_READ'`).
5. `DROP CONSTRAINT ck_action_requests_claim_token_non_negative`
6. Drop partial indexes and columns `claim_token`, `next_reconcile_at`, `claim_expires_at`, `claimed_by`.

**Index support:** Add partial index `ix_action_requests_reconcile_due` on `(next_reconcile_at)` `WHERE status = 'UNKNOWN'` (and `(claim_expires_at)` `WHERE status = 'IN_PROGRESS'`) for fast worker sweeps without scanning completed rows.

---

## 6. Executor Preflight Sequence (Before Any TMS Write)

1. **Tenant ownership:** `action_request.tenant_id == caller_tenant_id`.
2. **Status & executability:** Must be `PENDING` (never `SUCCEEDED`, `FAILED`, `SUPERSEDED`, `UNKNOWN`, or non-expired `IN_PROGRESS`).
3. **Immutable revision identity:** Non-blank `idempotency_key`, `business_intent_id`, `revision_no >= 1`.
4. **Canonical payload hash check:** Recompute `h = compute_payload_hash(payload_json)`; verify `is_valid_sha256_hex(stored_hash)` **AND** `h == stored_hash` (blocks tampering or key-payload mismatch before any network call).
5. **No conflicting active action (excluding self!):** The current action's own `PENDING` status MUST NOT cause its preflight to fail. Verify with tenant isolation:
   ```sql
   SELECT EXISTS (
       SELECT 1
       FROM action_requests
       WHERE tenant_id = :tenant_id
         AND ndr_event_id = :ndr_event_id
         AND action_type = :action_type
         AND status IN ('PENDING', 'IN_PROGRESS', 'UNKNOWN')
         AND id != :action_request_id
   );
   ```
   *(If `EXISTS` is `true`, abort before any TMS call with `error_code = 'conflicting_active_action'`.)*
6. **STOP / suppression gate (checked BEFORE claiming, under lock order §11):**
   - For all actions **except `opt_out`**: run `evaluate_contact_eligibility()` (fail-closed rotated HMAC lookup) AND confirm `conversation_state.state != 'OPTED_OUT'`.
   - `opt_out` remains allowed while locally suppressed so TMS opt-out can complete.
7. **Deterministic business-policy re-check:**
   - `reattempt`: `validate_reattempt_policy()` against frozen `date`/`slot` with current IST clock.
   - `address_update`: `validate_address_with_serviceability()` requiring **both `valid is True` AND `serviceable is True`**.
   - `prepaid`: `payload_json == {"mode": "prepaid"}`.
   - `rto`: non-blank `reason`.
   - `opt_out`: `payload_json == {}`.

**PII-safe preflight failure recording:** Transition `status = 'FAILED'`, `error_code = <generic_code>`, append PII-free `ACTION_PREFLIGHT_FAILED` to `shipment_timeline` and `audit_logs`. Zero `action_attempts` row created because no HTTP call occurred. *(Exception: if `conflicting_active_action` fires, leave the conflicting row untouched and reject the duplicate attempt without disturbing the active action.)*

---

## 7. TMS Execution Sequence (Zero DB Lock During HTTP I/O)

**Phase A — Atomic Claim & Pre-Commit (short DB txn, strict lock order `phone_suppression_advisory_lock(s) → conversation_state → action_requests`):**
1. Perform an unlocked read to resolve `ndr_event_id`, `conversation_id`, `shipment_id`, and `shipments.customer_phone_enc`. Decrypt `customer_phone_enc` strictly in memory with `PIIEnvelopeCipher.decrypt(..., aad=f"{tenant_id}:customer_phone_enc")` and compute `candidate_hashes = phone_hasher.hash_phone_candidates(phone)`. *(For non-`opt_out` actions: if phone is missing or cannot be decrypted, **fail closed** — abort without calling TMS!)*
2. Acquire locks in strict global hierarchy order:
   - **Shared tenant+phone advisory locks (for non-`opt_out` actions):** `SELECT pg_advisory_xact_lock(:key)` for every key in `sorted(set(advisory_keys(tenant_id, candidate_hashes)))` (§11.1). Works even when no `customer_suppressions` row exists yet!
   - Lock `conversation_state` (`SELECT state, owner, owner_version FROM conversation_state WHERE conversation_id = :cid FOR UPDATE`) — checks latest `state != 'OPTED_OUT'` and runs `evaluate_contact_eligibility()` against `customer_suppressions` inside this same transaction!
   - Lock `action_requests` (`SELECT ... FROM action_requests WHERE tenant_id = :tid AND id = :aid FOR UPDATE`).
3. Re-verify preflight invariants (§6, including `id != :action_request_id` on the active-action check) under lock.
4. Increment `claim_token = claim_token + 1`, record `my_token = claim_token`, set `claimed_by = worker_id`, `claim_expires_at = now + lease_duration` *(derived from `max_total_deadline_seconds + commit_margin` — see §11.2, NOT just `total_timeout_seconds`!)*.
5. Insert `ActionAttempt(tenant_id, action_request_id, attempt_no=MAX+1, payload_hash=req.payload_hash, outcome='UNKNOWN', started_at=now)`.
6. Set `action_requests.status = 'IN_PROGRESS'`, `updated_at = now`.
7. **COMMIT** (releases both row locks and transaction-scoped advisory locks **before** external HTTP call).

> **External STOP race boundary:** Across *any* two conversations sharing `(tenant_id, phone_hash)`, if a `STOP` event arrives *before* Phase A commits, the shared `pg_advisory_xact_lock` serializes them so the non-`opt_out` action is blocked before sending. If `STOP` arrives *after* Phase A commits, PostgreSQL **cannot atomically cancel** an already-started external TMS HTTP request. Local `customer_suppressions` takes effect immediately for all future messages/actions, the already-dispatched write finishes safely under `claim_token` fencing (verified/reconciled truthfully without hiding what happened), and **no further recovery actions or messages** may proceed. No claim of exactly-once or atomic external cancellation is made.

**Phase B — Pre-Send Lease Guard & Single-Attempt TMS HTTP Call:**
- **Pre-send lease guard (immediately before placing bytes on the wire):** Check `clock_now < claim_expires_at - min_http_budget` (where `min_http_budget >= max_total_deadline_seconds`).
  - **If insufficient lease time remains (NO TMS HTTP call is made!):** Open a short fenced DB transaction locking `action_requests` (`FOR UPDATE`), compute `elapsed_ms = max(0, int((now - attempt_started_at) * 1000))`, and verify `row.claim_token == my_token`:
    - **Token matches:** Finalize the pre-committed `ActionAttempt` (`outcome='RETRYABLE'`, `http_status=NULL`, `error_code='lease_insufficient_before_send'`, `finished_at=now`, `latency_ms=elapsed_ms`). Update `action_requests` (`status='PENDING'`, `claimed_by=NULL`, `claim_expires_at=NULL`, `error_code='lease_insufficient_before_send'`, `updated_at=now`). Commit and return cleanly **without** calling TMS.
    - **Token does NOT match (stale worker!):** Do **NOT** modify `action_requests`, do **NOT** clear the newer worker's lease, and do **NOT** reset its status. Finalize only this worker's own pre-allocated `ActionAttempt` (`outcome='RETRYABLE'`, `http_status=NULL`, `error_code='lease_insufficient_before_send_fenced'`, `finished_at=now`, `latency_ms=elapsed_ms`) and log `stale_worker_fenced`.
- **Attempt vs HTTP-dispatch accounting:** `action_attempts` tracks **claimed execution attempts**. Pre-send-aborted attempts carry `http_status IS NULL` and `error_code IN ('lease_insufficient_before_send', 'lease_insufficient_before_send_fenced')` — operational metrics, retry-budget limits, and network-call counts **must exclude** these from actual HTTP dispatches so aborted lease checks are never miscounted as network requests.
- **If sufficient lease remains:** Call existing `TMSWriteService` method (`schedule_reattempt`, `update_address`, `convert_to_prepaid`, `mark_rto`, or `opt_out`) backed by `TMSClient` with `RetryPolicy(max_attempts=1)`, `max_total_deadline_seconds` bounded strictly below the lease duration, shared rate limiter (`26 rpm/key`), path redaction, and `retry_on_ambiguous_timeout=False`.

**Phase C — Fenced Outcome Commit (short DB txn, locks `action_requests` only — or `conversation_state → action_requests` if checking/updating conversation state):**
1. **If superseding or touching only `action_requests`:** `SELECT ... FROM action_requests WHERE tenant_id = :tid AND id = :aid FOR UPDATE` (never lock `action_requests` first and then acquire `conversation_state` or `ndr_events`!).
2. **Fencing check:** If `row.claim_token != my_token`: **stale worker detected!** Do **not** mutate `action_requests` or supersede prior revisions; finalize only this worker's own `action_attempts` row (`finished_at`, `latency_ms`, `http_status`, `error_code`) and log a safe `stale_worker_fenced` event!
3. If `claim_token == my_token` (active owner):
   - **Write returned `2xx`:** Run §8 semantic verifier on `response.payload`.
     - **PASS** → `attempt.outcome='SUCCEEDED'`, `status='SUCCEEDED'`, `verification_status='VERIFIED'`, clear lease (`claimed_by=NULL`, `claim_expires_at=NULL`), supersede prior `SUCCEEDED` row if `supersedes_action_id` is set, write PII-free `ACTION_SUCCEEDED` timeline event.
     - **`204` / missing / incomplete / contradictory snapshot** → `attempt.outcome='UNKNOWN'`, `status='UNKNOWN'`, `verification_status='MISMATCH'` (if contradictory) or `'UNVERIFIED'` (if missing/204), `error_code='semantic_verification_mismatch' | 'missing_write_snapshot'`, clear lease, set `next_reconcile_at = now + initial_backoff`, write PII-free `audit_logs` + `shipment_timeline` event.
   - **Non-retryable `4xx` (`400/401/403/404/422`):** `attempt.outcome='TERMINAL'`, `status='FAILED'`, `error_code=exc.code`, clear lease.
   - **Confirmed pre-send failure (`429`, `ConnectError`, `ConnectTimeout`, `ambiguous=False`):** `attempt.outcome='RETRYABLE'`, `status='PENDING'` (if pre-send retry budget remains; else `'FAILED'`), clear lease. Same `idempotency_key` + `payload_json` + `payload_hash` reused on next run.
   - **Uncertain failure (`5xx`, `ReadTimeout`/`WriteTimeout`/`PoolTimeout`/`asyncio.TimeoutError`/`RemoteProtocolError`, `ambiguous=True`, `TMSResponseError`):** `attempt.outcome='UNKNOWN'`, `status='UNKNOWN'`, `error_code=exc.code`, clear lease, set `next_reconcile_at = now + initial_backoff`.
   - Always record `attempt.finished_at` and `attempt.latency_ms`.

---

## 8. Per-Action Semantic Verification

`HTTP 200` (or `204`) **never** independently establishes success:

| Action | Required Verified Snapshot Condition | Failure / Incomplete Result |
| --- | --- | --- |
| **`reattempt`** | `isinstance(s.get("next_attempt"), dict)` AND `s["next_attempt"].get("date") == payload["date"]` AND `s["next_attempt"].get("slot") == payload["slot"]` | `UNKNOWN` (`MISMATCH` or `UNVERIFIED` if absent) |
| **`address_update`** | `isinstance(s.get("address"), dict)` AND stripped `line1`, `landmark`, `city`, and `pincode` match exact frozen `payload` values | `UNKNOWN` |
| **`prepaid`** | `s.get("payment_mode") == "prepaid"`. Accept `payment_link` transiently **only** if TMS returned a real `http://`/`https://` URL — never invent one! | `UNKNOWN` |
| **`rto`** | `s.get("status") == "RTO_CONFIRMED"` *(exact value verified in Phase 2.1 synthetic probe)* | `UNKNOWN` |
| **`opt_out`** | `s.get("opted_out") is True` *(strict identity `is True`)* | `UNKNOWN` |

- Silent cached `HTTP 200` mismatch (observed in Phase 1.5 when reusing a key with a different `slot`) fails this exact check, marks `UNKNOWN` (`verification_status='MISMATCH'`), and **never** triggers blind replay.

---

## 9. `UNKNOWN` State & Reconciliation Algorithm (Replay Disabled by Default)

**Critical safety rule:** A `GET /v1/shipments/{awb}` snapshot that does **not** show the intended outcome does **NOT** prove the original write failed — `GET` may return temporarily stale state after TMS accepted the write. **Do not claim repeated `GET` requests prove the write was never applied.**

1. Claim due `UNKNOWN` row (or expired `IN_PROGRESS` row) atomically under `FOR UPDATE`, incrementing `claim_token`, setting `claimed_by`/`claim_expires_at`, and transitioning expired `IN_PROGRESS` → `UNKNOWN`. **Commit** before HTTP I/O.
2. Re-verify `compute_payload_hash(payload_json) == stored payload_hash` before reconciliation.
3. Call `read_service.get_shipment(awb)` **outside any DB lock**.
4. Acquire short `FOR UPDATE` txn and verify `claim_token == my_token` (if fenced out, exit without mutating `action_requests`):
   - **Verifier PASSES (exact intended result observed):** `status = 'SUCCEEDED'`, `verification_status = 'RECONCILED_FROM_READ'`, `reconciliation_attempts += 1`, `last_reconciled_at = now`, `next_reconcile_at = NULL`, `error_code = NULL`, clear lease, supersede prior `SUCCEEDED` row if `supersedes_action_id` is set, emit PII-free `ACTION_RECONCILED_SUCCEEDED` timeline event.
   - **Verifier FAILS (result not observed / mismatch) OR `GET` fails transiently:**
     - **Keep `status = 'UNKNOWN'`** (never transition to `FAILED`!).
     - Increment `reconciliation_attempts`, set `last_reconciled_at = now`, clear lease.
     - If `reconciliation_attempts < max_reconcile_attempts`: schedule exponential backoff `next_reconcile_at = now + backoff`.
     - If `reconciliation_attempts >= max_reconcile_attempts`: set `next_reconcile_at = NULL`, `error_code = 'reconciliation_exhausted_needs_human'`, emit PII-free audit/timeline alert for human operator review.
5. **Ambiguous-write replay policy (`allow_ambiguous_replay = False` by default):**
   - Because TMS `Idempotency-Key` TTL/retention and read-after-write consistency remain **`[UNVERIFIED]`**, **automatic replay of `UNKNOWN` writes is DISABLED by default**.
   - Replay may be enabled in the future **only** when documented TMS evidence verifies both idempotency retention **and** read consistency — and even then strictly for non-`MISMATCH` rows using the **exact persisted `idempotency_key`, frozen `payload_json`, and verified `payload_hash`** (never minting a new key).

### 9.1 Audited Human Resolution Procedure for Exhausted `UNKNOWN` Actions
Once `reconciliation_attempts >= max_reconcile_attempts` (`error_code = 'reconciliation_exhausted_needs_human'`), `status` **remains `'UNKNOWN'`** (active-action protection via `uq_action_requests_active_ndr_type` stays intact!) until an authorized **operations lead / admin** (authenticated operator with explicit resolution permission; never AI or automated worker) records a manual resolution transaction (`FOR UPDATE` on `action_requests`):

| Evidence Category | Permitted Status Transition | Required Evidence & Fields |
| --- | --- | --- |
| **1. Independently verified applied outcome** *(e.g. courier ops / TMS support confirms exact intended date/slot/address/prepaid/RTO/opt-out applied)* | `UNKNOWN → SUCCEEDED` (**`verification_status = 'MANUALLY_VERIFIED'`** — NOT `RECONCILED_FROM_READ`!, clear lease & `next_reconcile_at`, supersede prior `SUCCEEDED` row if `supersedes_action_id` is set) | `operator_id`, `evidence_type`, `evidence_ref` (ticket/TMS support log ref — no raw PII), `reason_code`, `resolution_reason`, timestamp, `audit_logs` + PII-free `shipment_timeline` entry (`ACTION_MANUALLY_RESOLVED_SUCCEEDED`) |
| **2. Still inconclusive** *(conflicting or insufficient evidence)* | **Retain `UNKNOWN`** (`next_reconcile_at = NULL` or operator-scheduled re-check; **do NOT create any competing action!**) | `operator_id`, `evidence_type`, `resolution_reason`, timestamp, `audit_logs` note (`ACTION_HUMAN_REVIEW_STILL_UNKNOWN`) |
| **3. Confirmed non-execution** *(ONLY after authoritative written/operational confirmation from TMS/courier that the original write was never applied — **a negative `GET` alone NEVER authorizes `FAILED`!**)* | `UNKNOWN → FAILED` (`error_code = 'manually_confirmed_not_applied'`, clear lease & `next_reconcile_at`; unlocks future customer-authorized revision with a **new** `business_intent_id` & `idempotency_key`) | `operator_id`, `evidence_type`, `evidence_ref`, `reason_code`, `resolution_reason`, explicit `confirmed_not_applied=true` attestation, timestamp, `audit_logs` + PII-free `shipment_timeline` entry (`ACTION_MANUALLY_RESOLVED_FAILED`) |

**Verification status accuracy contract:**
- **`VERIFIED`:** Direct write-response snapshot matched the requested immutable payload.
- **`RECONCILED_FROM_READ`:** Follow-up `GET /v1/shipments/{awb}` matched the requested immutable payload.
- **`MANUALLY_VERIFIED`:** Authorized human operator independently confirmed execution via external authoritative evidence (added cleanly via migration `0003` CHECK update).
- **`MISMATCH`:** Contradictory `2xx` snapshot (e.g., silent cached `HTTP 200` mismatch).
- **`UNVERIFIED`:** No verified snapshot yet (e.g., initial state, `HTTP 204`, missing payload).

- **Prohibited shortcut:** Neither automated workers nor operators may transition `UNKNOWN → FAILED` based solely on a missing/stale `GET` snapshot or exhausted read retries.
- **Required audit record (`audit_logs`):** `tenant_id`, `actor_type='human'`, `actor_id=operator_id`, `action='resolve_unknown_action'`, `entity_type='action_request'`, `entity_id=str(action_request_id)`, `created_at=timestamp`, `diff_summary` containing `{old_status, new_status, verification_status, evidence_type, evidence_ref, reason_code, resolution_reason}` (**zero raw PII, addresses, phone numbers, or idempotency keys**).

---

## 10. Process Crash & Recovery Matrix

| Scenario | Persisted DB State After Crash | Next Worker Action | `GET` Required First? | Replay Allowed (Default)? | Stays `UNKNOWN` If Inconclusive? | Duplicate / Conflict Protection |
| --- | --- | --- | --- | --- | --- | --- |
| **A. Attempt committed; worker crashes before sending HTTP** | `IN_PROGRESS` (expired lease), `claim_token=T`, `attempt.outcome='UNKNOWN'`, `finished_at=NULL` | Reclaim (`claim_token=T+1`) → `UNKNOWN` → run read-first reconciliation | **Yes** | **No** *(disabled by default; escalate after bounded `GET`s)* | **Yes** | `uq_action_requests_active_ndr_type` + `claim_token` fence |
| **B. TMS applied write; worker crashes before recording response** | `IN_PROGRESS` (expired lease), `claim_token=T`, `attempt.outcome='UNKNOWN'` | Reclaim (`T+1`) → `UNKNOWN` → `GET` observes intended state → `SUCCEEDED` (`RECONCILED_FROM_READ`) | **Yes** | **No** | **Yes** | `GET` short-circuit + `claim_token` fence |
| **C. Write response received; worker crashes before semantic verification** | `IN_PROGRESS` (expired lease), `claim_token=T`, `attempt.outcome='UNKNOWN'` | Reclaim (`T+1`) → `UNKNOWN` → `GET` independently verifies exact snapshot | **Yes** | **No** | **Yes** | Pre-committed `UNKNOWN` attempt + `claim_token` fence |
| **D. Snapshot verified; worker crashes before DB success commit** | `IN_PROGRESS` (expired) or `UNKNOWN`, `claim_token=T` | Reclaim (`T+1`) → re-run `GET` → verifier passes → commit `SUCCEEDED` (`RECONCILED_FROM_READ`) | **Yes** | **No** | **Yes** | Idempotent fenced state transition |
| **E. Reconciliation `GET` fails repeatedly** | `UNKNOWN`, `reconciliation_attempts` growing, `next_reconcile_at` backing off | Retry `GET` with backoff; after cap, keep `UNKNOWN` + escalate to human review | **Yes** | **No** | **Yes** | `status='UNKNOWN'` stays locked in active partial UQ |

---

## 11. Concurrency, Lock Ordering & Lease Timing Strategy

### 11.1 Global Lock Ordering & Tenant-Wide Phone Suppression Serialization
Every transaction acquires locks strictly in top-down order:
**`phone_suppression_advisory_lock(s) [sorted int64] → ndr_events → conversation_state → action_requests`**.
No transaction may acquire an earlier lock after a later lock. **Zero HTTP calls execute inside any DB transaction or row lock.**

**Shared tenant-and-phone-hash advisory lock derivation (`pg_advisory_xact_lock`):**
- Because `customer_suppressions` has **no row before the first `STOP`**, locking `conversation_state` alone cannot serialize a `STOP` in Conversation A against a non-`opt_out` action claim in Conversation B belonging to the same `(tenant_id, phone_hash)`.
- Compute one signed 64-bit integer key per candidate hash from `PhoneHasher.hash_phone_candidates(raw_phone)`:
  ```python
  raw_digest = hashlib.sha256(
      f"ndr_suppression_lock:{tenant_id}:{candidate_phone_hash}".encode("utf-8")
  ).digest()
  lock_key = struct.unpack(">q", raw_digest[:8])[0]
  ```
- **Works with zero existing rows:** `pg_advisory_xact_lock(lock_key)` operates independently of whether a `customer_suppressions` row exists yet and auto-releases at transaction `COMMIT`/`ROLLBACK`.
- **HMAC rotation & deadlock prevention:** Deduplicate and acquire **all** candidate keys in **ascending sorted order** (`for k in sorted(set(keys)): SELECT pg_advisory_xact_lock(k)`). Both the suppression writer (Subphase 2.5) and the outbound action gate (Subphase 2.4B) use the **exact same** helper.
- **Tenant isolation:** `tenant_id` is mixed into the lock-key digest so tenants never intentionally block one another (negligible 64-bit hash-collision chance causes only brief serialization, never cross-tenant data leakage).
- **Fail-closed contract:** If `raw_phone`/`customer_phone_enc` is missing, cannot be decrypted, or lock/suppression lookup fails, the outbound action gate **fails closed** (blocks non-`opt_out` actions!).

| Transaction | Locks Acquired (In Order) | Notes |
| --- | --- | --- |
| **Revision creation** | `phone_suppression_advisory_lock(s) [sorted]` *(when checking STOP)* → `ndr_events` → `conversation_state` → `action_requests` | Serializes concurrent revisions across tenant+phone and NDR |
| **Executor claim & preflight (Phase A)** | `phone_suppression_advisory_lock(s) [sorted]` *(non-`opt_out`)* → `conversation_state` → `action_requests` | Serializes against `STOP` across **all conversations** for the same `(tenant_id, phone_hash)` before claiming |
| **Executor pre-send abort (Phase B)** | `action_requests` *(only)* | Checks `claim_token == my_token`; finalizes aborted `ActionAttempt` (`RETRYABLE`, `http_status=NULL`) |
| **Executor outcome commit (Phase C)** | `action_requests` *(only; plus `supersedes_action_id` target ordered by `id` if superseding)* | Checks `claim_token == my_token`; never reaches upward to advisory locks, `conversation_state`, or `ndr_events` |
| **`UNKNOWN` reconciliation claim & commit** | `action_requests` *(only)* | Same `claim_token` fencing; read-only `GET` runs strictly outside DB lock |
| **Expired-lease recovery** | `action_requests` *(only)* | Conditional `UPDATE ... WHERE status='IN_PROGRESS' AND claim_expires_at < :now` increments `claim_token` |
| **STOP / suppression write (Subphase 2.5)** | `phone_suppression_advisory_lock(s) [sorted]` → `conversation_state` → `customer_suppressions` insert → `background_jobs`/`messages` cancel | Inserts suppression & checks eligibility under the **exact same** advisory lock(s) as Executor Phase A across all conversations of that `(tenant_id, phone_hash)` |
| **Human `UNKNOWN` resolution** | `action_requests` *(only)* | Sets `MANUALLY_VERIFIED` (not `RECONCILED_FROM_READ`) when independently confirmed; records `audit_logs` + `shipment_timeline` inside same txn |

*(Note: Because `pg_advisory_xact_lock` is held strictly inside short DB transactions and released before any HTTP call, a `STOP` arriving in Conversation A after Conversation B commits Phase A still encounters the honest external race boundary documented in §7.)*

### 11.2 Lease Timing Derived From Actual Rate-Limiter Behavior
Inspecting [rate_limiter.py](../backend/app/services/tms/rate_limiter.py) and [client.py](../backend/app/services/tms/client.py):
- `TMSClient.request()` bounds **both** rate-limit waiting **and** HTTP execution within `deadline = clock() + RetryPolicy.max_total_deadline_seconds` (default **`45.0s`**).
- If the rolling-window rate limiter cannot grant a slot before `deadline`, `acquire(deadline=deadline)` immediately returns `False` and raises `TMSTimeoutError(ambiguous=False)` — so wait + HTTP **cannot** exceed `max_total_deadline_seconds` under the client's actual contract.
- **Approach A (Bounded Lease Derived From Total Deadline):**
  - `lease_duration_seconds >= RetryPolicy.max_total_deadline_seconds + commit_safety_margin` (with defaults: `45.0s` max rate-limit wait + HTTP deadline + `45.0s` DB commit/GC/clock-skew margin = **`90.0s`** minimum lease — **NOT** `60s` based only on `total_timeout_seconds = 15s`!).
  - **Pre-send guard:** Immediately before invoking `TMSWriteService` in Phase B, verify remaining lease (`claim_expires_at - now`) exceeds `max_total_deadline_seconds` (or abort safely before sending bytes on the wire).
  - **Config rule:** If a deployment ever increases `max_total_deadline_seconds` (or removes the deadline cap), `lease_duration_seconds` **must** scale proportionally **or** switch to a `claim_token`-fenced lease renewal/heartbeat — a hardcoded `60s` lease must never be assumed sufficient.

### 11.3 Expired Lease Reclamation & Stale Worker Fencing
- Worker B reclaims a row only via:
  `UPDATE action_requests SET claimed_by = :w_b, claim_expires_at = :new_exp, claim_token = claim_token + 1, status = 'UNKNOWN' WHERE id = :aid AND status = 'IN_PROGRESS' AND claim_expires_at < :now RETURNING claim_token`
- Under PostgreSQL row locking, **at most one** recovery worker wins the `UPDATE` and receives `claim_token = T+1`.
- **Stale alive worker fencing:** If Worker A wakes up past `claim_expires_at` with `my_token = T`, its Phase C `WHERE claim_token = :my_token` check **fails cleanly** (`row.claim_token == T+1`). Worker A **cannot** overwrite `action_requests`, clear Worker B's lease, or supersede any revision — it finalizes only its own pre-allocated `action_attempts` row and logs `stale_worker_fenced`.
- **Honest external boundary:** Fencing prevents DB split-brain overwrites; it cannot forcibly abort an HTTP packet already placed on the wire. Combined with disabled default replay (`allow_ambiguous_replay = False`), Worker B performs read-only `GET` reconciliation rather than firing a duplicate write.

---

## 12. Security, PII & Payment-Link Protection

- **Payment link security (do NOT store plaintext in `action_requests`):**
  - Payment links may contain sensitive bearer/checkout tokens. **Recommendation:** Do **not** add a `payment_link` column to `action_requests`. Return the verified real `payment_link` transiently in memory for immediate customer dispatch (only when `payment_mode == "prepaid"` and TMS returned a real `http://`/`https://` URL; never fabricate).
  - *If a concrete future requirement demands persistence* (e.g., customer re-requests the link): add a dedicated encrypted column (`payment_link_enc` using Phase 2.1 AES-256-GCM with AAD `f"{tenant_id}:payment_link_enc"`), restrict access to internal/authorized operator flows, redact from all logs/traces/timelines/`audit_logs`, and purge after payment/cancellation/retention TTL. **Do not invent TMS payment-link expiry guarantees (`[UNVERIFIED]`).**
- **PII protection:** Never emit `payload_json`, `idempotency_key`, raw upstream bodies, AWBs, pincodes, or addresses in logs, exceptions, `shipment_timeline`, or `audit_logs`. `TMSWriteService` models keep sensitive fields & `payload`/`payment_link`/`requested_awb` `repr=False`. `TMSClient` redacts paths to route templates.
- **Eval key isolation:** Future evaluator flows pass the evaluator-supplied key into a scoped single-attempt `TMSClient` without logging or caching it globally.

---

## 13. Proposed Test Plan (Subphase 2.4B)

- **Unit & mocked-TMS tests:** Canonical hash mismatch preflight block; `RetryPolicy(max_attempts=1)` exact 1:1 attempts; full semantic verifier matrix for all 5 actions incl. silent `HTTP 200` `slot` mismatch, `HTTP 204`/empty/`{}`, `payment_link` non-fabrication, `RTO_CONFIRMED`, strict `opted_out is True`; pre-send (`429`/`ConnectError`) vs uncertain (`5xx`/`ReadTimeout`) vs terminal (`4xx`) routing; `allow_ambiguous_replay=False` default guarantee; preflight STOP/stale-reattempt/unserviceable-pincode blocking (while allowing `opt_out`).
- **Real temporary PostgreSQL 18 tests:**
  - Migration `20261222_0003` upgrade, immutability trigger blocking mutation of every immutable column while allowing lifecycle updates, downgrade, re-upgrade, `alembic check`.
  - Revision lifecycle: Rev 1 `SUCCEEDED` → Rev 2 `PENDING` (`rev1.status` stays `SUCCEEDED`, `rev1.is_current=false`) → Rev 2 `FAILED` (`rev1.status` stays `SUCCEEDED`!) → Rev 3 `SUCCEEDED` (`supersedes=rev1.id`, `rev1.status='SUPERSEDED'`).
  - Rev 2 `UNKNOWN` blocks Rev 3 via `uq_action_requests_active_ndr_type`.
  - Concurrent revision creation race (`Barrier(2)`).
  - Lease expiry reclamation & **stale worker `claim_token` fencing test** (Worker A wakes up late and is rejected without overwriting Worker B's state!).
  - Crash Scenarios A–E (verifying `GET` missing result retains `UNKNOWN`, does NOT replay, and escalates to human after cap).

---

## 14. Known Limitations & Unverified TMS Behavior

- **No exactly-once guarantee:** Long-term `Idempotency-Key` TTL/retention and concurrent duplicate in-flight writes remain **`[UNVERIFIED]`**.
- **Read-after-write consistency `[UNVERIFIED]`:** Whether `GET /v1/shipments/{awb}` can lag briefly behind a `200` write is unverified — hence missing results retain `UNKNOWN` and default replay is disabled.
- **Silent mismatch trap:** Reusing a key with a different payload silently returns the cached `HTTP 200` (verified in Phase 1.5).
- **Live `429 Retry-After` format & `5xx` body shape `[UNVERIFIED]`.**
- **Write-ordering rules** (e.g. `address` after `reattempt`, `reattempt` after `rto`/`opt-out`) **`[UNVERIFIED]`**.
- **Payment-link expiry/redemption behavior `[UNVERIFIED]`**.

---

## 15. Implementation Order (Subphase 2.4B)

1. **2.4B.1:** Migration `20261222_0003_action_leases_and_immutability.py` (`claimed_by`, `claim_expires_at`, `next_reconcile_at`, `claim_token`, partial indexes, `BEFORE UPDATE` immutability trigger) + optional read-only `TMSClient.retry_max_attempts` property + PG18 migration/trigger tests.
2. **2.4B.2:** Pure semantic verifier (`backend/app/services/actions/verifier.py`) + truth-table unit tests.
3. **2.4B.3:** Immutable revision creator & preflight validator (`backend/app/services/actions/revisions.py`) + PG18 revision/concurrency tests.
4. **2.4B.4:** Fenced single-attempt Executor (`backend/app/services/actions/executor.py`) + mocked-TMS & PG18 tests (incl. silent `200` mismatch & `claim_token` fencing).
5. **2.4B.5:** Read-only-by-default `UNKNOWN` Reconciler & expired-lease recovery (`backend/app/services/actions/reconciler.py`) + Crash Scenarios A–E PG18 tests + `docs/PHASE_2_4_COMPLETED.md`.

---

## 16. Summary of Final Review Corrections Applied

### Round 1 Review Corrections
1. **`UNKNOWN` replay safety:** Disabled ambiguous-write replay by default (`allow_ambiguous_replay = False`); missing `GET` result retains `UNKNOWN` and escalates after bounded attempts (never claims `GET` proves non-execution; never generates a new key).
2. **Migration `0003` recommended:** Specified `20261222_0003_action_leases_and_immutability.py` with `claimed_by`, `claim_expires_at`, `next_reconcile_at`, monotonic `claim_token` fencing token, partial sweep indexes, `BEFORE UPDATE` immutability trigger, and reversible `downgrade()`.
3. **Payment-link security:** Removed plaintext `payment_link` column from `action_requests`; transient in-memory return by default, with encrypted `payment_link_enc` + access/redaction/purge policy specified if persistence is ever required.
4. **Revision lifecycle clarified:** Explicitly defined `is_current`, `supersedes_action_id`, `business_intent_id`, and exact transitions when rev `N+1` succeeds, fails, or becomes `UNKNOWN` (preserving prior `SUCCEEDED` row and timeline/audit history).
5. **State diagram fixed:** `5xx` writes and ambiguous failures strictly enter `UNKNOWN`; only confirmed pre-send failures (`429`, `ConnectError`, `ConnectTimeout`) return to `PENDING`; semantic mismatch never blind-replays; `UNKNOWN` never becomes `FAILED` due to unavailable reconciliation.
6. **Concurrency & fencing specified:** Added monotonic `claim_token` fencing so a stale alive worker whose lease expired cannot overwrite a recovery worker's state, with zero HTTP calls inside DB transactions.

### Round 2 Final Review Corrections
7. **Active-action self-conflict fixed (§6):** Specified tenant-scoped `EXISTS` query explicitly excluding `id != :action_request_id` so the action's own `PENDING` status never fails preflight.
8. **Per-transaction lock ordering table & external STOP race boundary (§7, §11.1):** Mapped every transaction strictly to `ndr_events → conversation_state → action_requests` (Phase A locks `conversation_state` before `action_requests`), documented the non-atomic boundary when `STOP` arrives after Phase A commits.
9. **Lease timing derived from actual rate-limiter deadline (§7, §11.2):** Replaced naive `60s` rationale with `lease_duration >= max_total_deadline_seconds + commit_safety_margin` (default `45s + 45s = 90s`), grounded in `RollingWindowRateLimiter.acquire(deadline=deadline)`, plus pre-send remaining-lease guard.
10. **Audited human resolution procedure for exhausted `UNKNOWN` actions (§9.1):** Defined authorized roles, required evidence/audit fields, permitted transitions (applied verified / still inconclusive / confirmed non-execution), and explicit ban on using a negative `GET` alone to mark `FAILED`.

### Round 3 Final Review Corrections
11. **Tenant-wide phone suppression serialization (§1.2, §7, §11.1):** Added shared `pg_advisory_xact_lock` derived from `SHA-256("ndr_suppression_lock:<tenant_id>:<candidate_phone_hash>")[:8]` across all sorted `PhoneHasher.hash_phone_candidates()` keys — works with zero existing `customer_suppressions` rows, handles HMAC rotation deadlock-free, serializes `STOP` vs outbound action claims across *all* conversations sharing `(tenant_id, phone_hash)`, and preserves global hierarchy `phone_suppression_advisory_lock(s) → ndr_events → conversation_state → action_requests`.
12. **Accurate human verification status (§1.1, §2, §3, §5, §9.1):** Replaced inaccurate reuse of `RECONCILED_FROM_READ` with new additive `ActionVerificationStatus.MANUALLY_VERIFIED` (safe `TEXT + CHECK` update in migration `0003`, explicit downgrade guard refusing silent loss if any `MANUALLY_VERIFIED` rows exist).
13. **Pre-send-aborted attempt persistence (§7, §11.1):** Specified fenced `claim_token` check, `ActionAttempt` finalization (`outcome='RETRYABLE'`, `http_status=NULL`, `error_code='lease_insufficient_before_send'` / `'_fenced'`, `finished_at`, `latency_ms`), conditional reset to `PENDING` (clearing lease only if token still matches), and clear distinction between claimed execution attempts vs actual HTTP dispatches.
