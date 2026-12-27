# Subphase 2.4B.3 — Immutable Revision Creator & Preflight Validator (Completed)

**Status:** COMPLETE (verified offline + temporary local PostgreSQL 18)  
**Migrations modified:** None (`20261222_0001`–`20261222_0003` untouched)

## Files Created
- [backend/app/core/locks.py](../backend/app/core/locks.py) — shared `pg_advisory_xact_lock` helper reused by Executor (2.4B.4) & Suppression/Outbox (2.5).
- [backend/app/services/actions/exceptions.py](../backend/app/services/actions/exceptions.py) — safe, PII-free domain exceptions.
- [backend/app/services/actions/revisions.py](../backend/app/services/actions/revisions.py) — `ActionRevisionCreator`, `ActionPreflightValidator`, `validate_and_canonicalize_action_payload()`, `validate_business_intent_id()`, `generate_idempotency_key()`, `check_competing_active_action()`.
- [backend/tests/_phase2_helpers.py](../backend/tests/_phase2_helpers.py) — shared synthetic PG18 test helpers.
- [backend/tests/test_action_revisions.py](../backend/tests/test_action_revisions.py) — unit + PG18 tests.

## Main Behavior Implemented
- Supports all 5 action types (`reattempt`, `address_update`, `prepaid`, `rto`, `opt_out`), reusing existing TMS write models (`.to_payload()`), Phase 2.1 `compute_payload_hash()` / `is_valid_sha256_hex()`, AES-256-GCM phone decryption with tenant+column AAD, rotated HMAC candidates (`hash_phone_candidates()`), and Phase 2.3 deterministic rules (`validate_reattempt_policy()`, `validate_address_with_serviceability()`, `evaluate_contact_eligibility()`).
- Locks parent `ndr_events` (`FOR UPDATE`) and enforces DB constraints (`uq_action_requests_ndr_business_intent`, `uq_action_requests_active_ndr_type`, `uq_action_requests_current_ndr_type`, `uq_action_requests_ndr_type_revision`).
- Duplicate `business_intent_id` returns the existing row cleanly when payload/type match; rejects mismatches (`business_intent_payload_mismatch`).
- Previous `SUCCEEDED` row remains `SUCCEEDED` (`is_current=false`) until the new revision succeeds; `supersedes_action_id` points strictly to the most recent `SUCCEEDED` row (never a `FAILED` attempt).
- Competing active-action check excludes self (`id != :action_request_id`).
- External policy check (async TMS pincode check for `ADDRESS_UPDATE`) runs strictly before acquiring any DB lock.
- Non-`OPT_OUT` actions fail closed on suppression, `OPTED_OUT`, or missing/undecryptable phone; `OPT_OUT` remains allowed while locally suppressed.
- Preflight failure records safe generic `error_code` + zero-PII `audit_logs` + `ACTION_PREFLIGHT_FAILED` timeline entry with zero `ActionAttempt` rows created.

## Test Results
- `tests/test_action_revisions.py`: **6 passed** (3 unit + 3 PG18, incl. `Barrier(2)` concurrent revision race, suppression & missing-phone fail-closed, tenant isolation, and immutability trigger check).
- Full backend suite (PG18): **367 passed, 0 failed, 0 skipped, 1 warning**.
