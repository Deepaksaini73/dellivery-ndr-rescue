# Phase 2 — Safety, Rules, Execution & Suppression Foundation (Completed)

**Status:** **`COMPLETE`** (all subphases `2.1`, `2.2`, `2.3`, `2.4A`, `2.4B.1–2.4B.5`, `2.5`, and critical review fixes verified on real temporary PostgreSQL 18)  
**Latest Verified Suite:** **`380 passed, 0 failed, 0 skipped, 1 warning`** (`19.69s`, temp PG18) · `alembic upgrade head → downgrade -1 → upgrade head → alembic check`: **`No new upgrade operations detected.`**  
**Database Migrations:** `20261222_0001`, `20261222_0002`, `20261222_0003`, `20261222_0004` *(outbox `DISPATCH_STARTED`, fencing token & lease expiry; see [docs/PHASE_2_CRITICAL_FIXES_COMPLETED.md](PHASE_2_CRITICAL_FIXES_COMPLETED.md); live Supabase not yet migrated)*.

---

## 1. Architecture Overview

Phase 2 delivers the complete deterministic, fail-closed, crash-safe backend foundation sitting between external events/future AI orchestration (Phase 3) and the external Dellivery TMS + messaging provider:

- **Crypto & Canonical Hashing (`2.1`):** `app/core/hashing.py` (deterministic canonical JSON SHA-256) and `app/core/crypto.py` (AES-256-GCM envelope w/ tenant+column AAD, versioned HMAC-SHA256 `PhoneHasher` w/ pepper rotation).
- **Ingestion & Deduplication (`2.2`):** `app/services/ingestion/` — atomic tenant-scoped `ON CONFLICT` ingestion for shipments/NDRs/jobs, PII minimization (`customer_name=None`), immediate suppression blocking.
- **Deterministic Business Rules (`2.3`):** `app/services/rules/` — IST 0–3 day non-Sunday reattempt policy, `valid=true AND serviceable=true` pincode validator, address validation, rotated-HMAC suppression eligibility, no-promise guard, 3-way STOP detector failing closed on Tamil/unsupported scripts.
- **Revisioned Action Lifecycle & Reconciliation (`2.4A`, `2.4B.1–2.4B.5`):**
  - `app/core/locks.py` — shared `pg_advisory_xact_lock` key derivation & sorted acquisition.
  - `app/services/actions/semantic_verifier.py` — pure verifier for all 5 TMS writes (hardened AWB identity & RTO `next_attempt: null`).
  - `app/services/actions/revisions.py` — immutable `ActionRequest` creation, idempotent `business_intent_id`, self-excluded active-action check, preflight validator.
  - `app/services/actions/executor.py` — `RetryPolicy(max_attempts=1)` single-attempt fenced executor with `90s` deadline-derived lease, pre-send guard, pre-committed `UNKNOWN` attempt, `claim_token` fencing, transient `payment_link`.
  - `app/services/actions/reconciler.py` — `FOR UPDATE SKIP LOCKED` expired-lease recovery & `UNKNOWN` reconciliation via read-only `GET`, `allow_ambiguous_replay=False`, authorized manual resolution (`MANUALLY_VERIFIED`).
- **STOP Suppression & Transactional Outbox (`2.5`):**
  - `app/services/suppression/service.py` — atomic local suppression (independent of TMS), ambiguous fail-closed handling, cross-conversation locking, honest status-matched opt-out confirmation copy.
  - `app/services/outbox/service.py` — `messages` transactional outbox, 5-condition `OPT_OUT_CONFIRMATION` exception, `MessageDispatcher` protocol (+ test-only `FakeMessageDispatcher`), atomic human takeover/release w/ `owner_version`.

---

## 2. Fourteen Critical Failure & Concurrency Scenarios

1. **Normal successful TMS action:** Revision created (`PENDING`, rev 1) → Phase A commits `IN_PROGRESS` + `claim_token=1` + `ActionAttempt(UNKNOWN)` → Phase B sends single `POST` w/ persisted key → semantic verifier passes → Phase C commits `SUCCEEDED` (`VERIFIED`), clears lease, records PII-free `ACTION_SUCCEEDED` timeline event.
2. **Duplicate business intent:** Same `(tenant_id, ndr_event_id, business_intent_id)` with matching payload returns existing row (`created=False`, same key, zero duplicate row). Different payload raises `ActionConflictError("business_intent_payload_mismatch")`.
3. **Customer changes a previously successful reattempt:** Locks `ndr_events` → flips rev 1 `is_current=false` (keeping `status='SUCCEEDED'`!) → creates rev 2 (`PENDING`, `supersedes_action_id=rev1.id`, new intent & key). Only when rev 2 reaches `SUCCEEDED` does rev 1 transition to `SUPERSEDED`; if rev 2 fails, rev 1 remains `SUCCEEDED`.
4. **TMS `5xx`:** Single-attempt executor never auto-retries `5xx` writes → Phase C marks `UNKNOWN` (`attempt.UNKNOWN`), clears lease, schedules `next_reconcile_at`.
5. **Ambiguous timeout:** `ReadTimeout` / `WriteTimeout` / `PoolTimeout` / `RemoteProtocolError` / `ambiguous=True` → `UNKNOWN`, never returned to `PENDING`, never mints a new idempotency key.
6. **Worker crash after pre-commit:** Row stays `IN_PROGRESS` with pre-committed `ActionAttempt(UNKNOWN)` until `claim_expires_at < now`, then `recover_expired_in_progress()` reclaims it into `UNKNOWN` for read-only `GET` reconciliation.
7. **Expired lease and stale worker:** Recovery worker bumps `claim_token` (`1 → 2`). If the original worker wakes up and tries to commit with `claim_token=1`, fencing rejects mutation of `action_requests`, finalizes only its own `ActionAttempt`, and logs `stale_worker_fenced`.
8. **`UNKNOWN` reconciliation success:** `reconcile_claimed_action()` calls `GET /v1/shipments/{awb}` outside DB locks → semantic verifier confirms exact requested outcome + matching AWB → transitions `UNKNOWN → SUCCEEDED` (`RECONCILED_FROM_READ`) and supersedes prior `SUCCEEDED` row if applicable.
9. **`UNKNOWN` reconciliation exhaustion:** Repeated failed/stale/negative `GET`s keep `status='UNKNOWN'` (never `FAILED`!). After `max_reconcile_attempts`, sets `next_reconcile_at=NULL`, `error_code='reconciliation_exhausted_needs_human'`, and writes PII-free audit/timeline alert.
10. **Human manual resolution:** Internal-only `resolve_unknown_manually()` (real auth/RBAC must be enforced by the future operator API route) increments `claim_token` to fence any in-flight reconciler and supports `VERIFIED_APPLIED` (`SUCCEEDED` + `MANUALLY_VERIFIED`), `STILL_INCONCLUSIVE` (remains `UNKNOWN`), or `CONFIRMED_NOT_APPLIED` (explicit `confirmed_not_applied=True` + `evidence_ref` → `FAILED`).
11. **`STOP` while another conversation is active:** Shared sorted `pg_advisory_xact_lock` on `(tenant_id, candidate_phone_hash)` serializes Conversation A's `STOP` with Conversation B's action/outbox claim even before any `customer_suppressions` row exists.
12. **`STOP` during outbound message claim:** Unclaimed `DRAFT`/`READY_TO_DISPATCH` and pre-start `CLAIMED` rows cancel to `CANCELLED_BY_OPT_OUT`. `_begin_dispatch()` rechecks suppression immediately before entering `DISPATCH_STARTED`. If a message already entered `DISPATCH_STARTED` before `STOP` committed, PostgreSQL cannot unsend it; `STOP` sets `in_flight_message_warning=True` honestly and blocks all subsequent claims.
13. **Human takeover during AI message processing:** `takeover_conversation()` atomically sets `owner='HUMAN'`, increments `owner_version`, cancels pending AI/reminder jobs plus `DRAFT`/`READY_TO_DISPATCH`/pre-start `CLAIMED` AI messages (`CANCELLED_BY_TAKEOVER`), and flags already-`DISPATCH_STARTED` AI messages via `in_flight_ai_message_warning`. Release increments `owner_version` again and never revives cancelled messages.
14. **TMS opt-out outage while local suppression remains active:** Local `customer_suppressions` and `OPTED_OUT` take effect immediately regardless of TMS availability. `tms_opt_out_status` tracks `PENDING | UNKNOWN | FAILED_NEEDS_REVIEW` independently, confirmation wording never falsely claims TMS completion, and `OPT_OUT` action execution stays allowed while locally suppressed.

---

## 3. Remaining `[UNVERIFIED]` TMS & Provider Limitations
- Long-term `Idempotency-Key` TTL/retention and concurrent duplicate write semantics.
- Read-after-write consistency lag on `GET /v1/shipments/{awb}`.
- Live `429 Retry-After` header format and `5xx` error body shape.
- Webhook registration, payload schema, and HMAC signing headers.
- Post-RTO / post-opt-out write-ordering restrictions and `payment_link` expiry.
- Live WhatsApp/SMS messaging provider selection, idempotency keys, and delivery receipt webhooks (`DISPATCHED` currently means provider acceptance only).
- Tamil deterministic STOP detection is NOT implemented (fails closed as `AMBIGUOUS`).

## 4. Stable Interfaces Ready for Phase 3
- `NdrIngestionService.ingest_event()`
- `services/rules/` (`classify_stop_intent`, `validate_reattempt_policy`, `PincodePolicy`, `validate_address_with_serviceability`, `evaluate_contact_eligibility`, `evaluate_promise_guard`)
- `ActionRevisionCreator`, `ActionPreflightValidator`, `ActionExecutor`, `ActionReconciler`, `verify_single_evidence` / `verify_action_evidence`
- `SuppressionService`, `TransactionalOutboxService`, `MessageDispatcher`
- `acquire_suppression_advisory_locks` (`app/core/locks.py`)

**Phase 3 (Gemini, Orchestrator, Background Workers, Webhooks, Eval API, Frontend, Live Provider) is NOT started.**
