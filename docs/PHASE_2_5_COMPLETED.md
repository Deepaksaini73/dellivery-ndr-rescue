# Phase 2.5 — STOP Suppression & Transactional Outbox Safety (Completed)

**Status:** COMPLETE (hardened with migration `20261222_0004`; verified offline + temporary local PostgreSQL 18)  
**Migrations added:** [20261222_0004_outbox_dispatch_start.py](../backend/alembic/versions/20261222_0004_outbox_dispatch_start.py) — adds `DISPATCH_STARTED`, `dispatch_started_at`, `dispatch_claim_token` (`CHECK >= 0`), `dispatch_lease_expires_at`, and `ix_messages_inflight_lease` on `messages` (`0001`–`0003` untouched). See [docs/PHASE_2_CRITICAL_FIXES_COMPLETED.md](PHASE_2_CRITICAL_FIXES_COMPLETED.md).

## Files Created
- [backend/app/services/suppression/__init__.py](../backend/app/services/suppression/__init__.py)
- [backend/app/services/suppression/service.py](../backend/app/services/suppression/service.py) — `SuppressionService`, `StopProcessingOutcome`, `StopProcessingResult`, `build_opt_out_confirmation_text()`.
- [backend/app/services/outbox/__init__.py](../backend/app/services/outbox/__init__.py)
- [backend/app/services/outbox/service.py](../backend/app/services/outbox/service.py) — `TransactionalOutboxService`, `MessageDispatcher` protocol, `FakeMessageDispatcher`, `OutboundDispatchRequest`, `DispatchResult`, `DispatchOutcomeKind`, `ClaimResult`, `TakeoverResult`, `ReleaseResult`.
- [backend/tests/test_suppression_and_outbox.py](../backend/tests/test_suppression_and_outbox.py) — unit + PG18 concurrency & safety tests.

## Main Behavior Implemented
- **Shared advisory lock (`app/core/locks.py`):** Exact same `SHA256("ndr_suppression_lock:<tenant_id>:<phone_hash>")` signed big-endian int64 `pg_advisory_xact_lock` in sorted order used by both `SuppressionService`, `TransactionalOutboxService`, and `ActionExecutor`. Works even before any suppression row exists and covers all rotated HMAC candidates.
- **STOP processing (`SuppressionService`):**
  - Reuses Phase 2.3 `classify_stop_intent()`.
  - `EXPLICIT_OPT_OUT`: atomically persists local `customer_suppressions` (`tms_opt_out_status='PENDING'`), sets `state='OPTED_OUT'`, increments `owner_version`, cancels pending contact/reminder/no-reply `background_jobs`, cancels unclaimed `DRAFT`/`READY_TO_DISPATCH` non-confirmation `messages` (`CANCELLED_BY_OPT_OUT`), detects already-`CLAIMED` in-flight messages (`in_flight_message_warning=True`), writes zero-PII `audit_logs` + `shipment_timeline`.
  - `AMBIGUOUS` (including Tamil/unsupported scripts): fails closed (`can_call_llm=False`, `can_send_outbound=False`, routes to `deterministic_clarification_or_human_review`).
  - **Local suppression vs TMS opt-out:** `sync_tms_opt_out_status()` tracks `PENDING | SUCCEEDED | UNKNOWN | FAILED_NEEDS_REVIEW` independently without ever deleting local suppression; `OPT_OUT` TMS action remains executable while suppressed.
  - **Honest confirmation wording:** `enqueue_opt_out_confirmation()` inserts the single `OPT_OUT_CONFIRMATION` row as `READY_TO_DISPATCH` with wording matched to actual `tms_opt_out_status`.
- **Transactional outbox & takeover (`TransactionalOutboxService`):**
  - Reuses `messages` table (`owner_version_at_claim` captures version at creation time).
  - Standard send-claim enforces advisory locks, `state != OPTED_OUT`, zero suppression across rotated HMACs, owner match (`AI` vs `HUMAN`), `owner_version` equality, and `READY_TO_DISPATCH`.
  - Narrow `OPT_OUT_CONFIRMATION` exception enforces **all 5 exact `ARCHITECTURE.md` Flow I §3b conditions** atomically under `conversation_state FOR UPDATE`, transitioning both `messages.dispatch_status` and `conversation_state.opt_out_confirmation_status` to `CLAIMED`.
  - Provider dispatch runs strictly outside DB locks; `DISPATCHED` means provider-accepted (NOT confirmed device delivery); failed/ambiguous confirmation dispatches are never retried and never spawn a second confirmation.
  - `takeover_conversation()` atomically transfers `AI -> HUMAN`, increments `owner_version`, creates active `HumanAssignment`, cancels pending AI jobs & unclaimed AI messages (`CANCELLED_BY_TAKEOVER`), and surfaces `in_flight_ai_message_warning`.
  - `release_conversation()` atomically transfers `HUMAN -> AI`, increments `owner_version`, closes assignment, and never revives cancelled messages.

## Honest External Race Boundary
PostgreSQL cannot undo an HTTP dispatch already in flight after a claim transaction commits. Both `STOP` and `takeover_conversation()` guarantee zero *unclaimed* messages can be claimed afterwards and surface already-`CLAIMED` in-flight messages honestly via warnings.

## Test Results
- `tests/test_suppression_and_outbox.py`: **9 passed** (sorted/tenant-scoped lock keys, honest confirmation copy, ambiguous Tamil fail-closed + cross-conversation suppression + tenant isolation + TMS outage + single confirmation ambiguous no-retry + suppressed `OPT_OUT` execution + zero phone in logs, HMAC rotation, takeover/release/`owner_version` + concurrent double-claim prevention, `STOP` vs `ActionExecutor` `Barrier(2)` race, STOP before dispatch-start sending 0 calls, concurrent dispatch starters allowing exactly 1 provider call, expired `DISPATCH_STARTED` recovery + ambiguous timeout non-retry).
- Full backend suite (PG18, post-critical-fixes): **375 passed, 0 failed, 0 skipped, 1 warning**.
