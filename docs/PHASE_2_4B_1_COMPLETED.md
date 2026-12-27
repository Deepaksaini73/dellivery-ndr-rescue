# Subphase 2.4B.1 — Action Leases, Fencing & Database Immutability (Completed)

**Status:** Implemented & verified on offline tests + temporary local PostgreSQL 18 · **Subphase 2.4B.2 Not Started**  
**Scope:** Additive Alembic migration `20261222_0003`, `BEFORE UPDATE` immutability trigger, `MANUALLY_VERIFIED` status (`TEXT + CHECK`, not native PG `ENUM`), model/enum sync, and read-only `TMSClient.retry_max_attempts` property. Zero revision creation, semantic verifier, executor, reconciler, STOP writer, background worker, or live TMS calls.

---

## 1. Files Created & Modified

**Created:**
- [backend/alembic/versions/20261222_0003_action_leases_and_immutability.py](../backend/alembic/versions/20261222_0003_action_leases_and_immutability.py) (`down_revision = "20261222_0002"`; **`0001` & `0002` unmodified**)
- [backend/tests/test_migration_0003_downgrade_guard.py](../backend/tests/test_migration_0003_downgrade_guard.py) (offline SQL guard ordering & online `ACCESS EXCLUSIVE` lock-order tests)
- [docs/PHASE_2_4B_1_COMPLETED.md](PHASE_2_4B_1_COMPLETED.md) (this document)

**Modified:**
- [backend/app/models/enums.py](../backend/app/models/enums.py) — Added `ActionVerificationStatus.MANUALLY_VERIFIED = "MANUALLY_VERIFIED"`
- [backend/app/models/action.py](../backend/app/models/action.py) — Added `claimed_by`, `claim_expires_at`, `next_reconcile_at`, `claim_token` (`BigInteger`, `server_default="0"`, `CHECK >= 0`), and partial sweep indexes `ix_action_requests_reconcile_due` (`WHERE status = 'UNKNOWN'`) and `ix_action_requests_expired_lease` (`WHERE status = 'IN_PROGRESS'`)
- [backend/app/services/tms/client.py](../backend/app/services/tms/client.py) — Added non-breaking read-only property `TMSClient.retry_max_attempts`
- [backend/tests/test_tms_client.py](../backend/tests/test_tms_client.py) — Added `test_client_retry_max_attempts_property` (`1` and default `4`)
- [backend/tests/test_db_models.py](../backend/tests/test_db_models.py) — Updated migration chain (`0003`, `0002`, `0001`) and metadata assertions for `claim_token`, `MANUALLY_VERIFIED`, and both partial indexes
- [backend/tests/test_db_postgres_constraints.py](../backend/tests/test_db_postgres_constraints.py) — Added `test_action_leases_manually_verified_and_immutable_trigger`

---

## 2. Migration Details (`20261222_0003`)

- **Added columns on `action_requests`:**
  - `claimed_by TEXT NULL`
  - `claim_expires_at TIMESTAMPTZ NULL`
  - `next_reconcile_at TIMESTAMPTZ NULL`
  - `claim_token BIGINT NOT NULL DEFAULT 0` + `ck_action_requests_claim_token_non_negative` (`claim_token >= 0`)
- **Extended `ck_action_requests_verification_status_valid`** (preserved `TEXT` column, **no** native PG `ENUM`):
  `('UNVERIFIED', 'VERIFIED', 'MISMATCH', 'RECONCILED_FROM_READ', 'MANUALLY_VERIFIED')`
- **Partial indexes:**
  - `ix_action_requests_reconcile_due` on `(next_reconcile_at) WHERE status = 'UNKNOWN'`
  - `ix_action_requests_expired_lease` on `(claim_expires_at) WHERE status = 'IN_PROGRESS'`
- **Offline SQL checked cleanly** (`upgrade 20261222_0002:20261222_0003 --sql` and `downgrade 20261222_0003:20261222_0002 --sql`) with zero double-prefixed constraint names.

---

## 3. Immutability Trigger & Downgrade Safety

- **`prevent_action_request_immutable_update()` + `trg_action_requests_immutable_fields` (`BEFORE UPDATE`):**
  - Checks all **12** defining fields explicitly via `IS DISTINCT FROM`: `id`, `tenant_id`, `ndr_event_id`, `conversation_id`, `action_type`, `business_intent_id`, `revision_no`, `supersedes_action_id`, `payload_json`, `payload_hash`, `idempotency_key`, `created_at`.
  - Raises generic PII-free `check_violation` (`'action_requests defining fields are immutable'`).
  - Allows all **12** lifecycle fields: `status`, `verification_status`, `is_current`, `reconciliation_attempts`, `last_reconciled_at`, `next_reconcile_at`, `claimed_by`, `claim_expires_at`, `claim_token`, `error_code`, `tms_ref`, `updated_at`.
- **Safe `downgrade()` (final safety hardening applied):**
  - **Online mode:** Acquires `LOCK TABLE action_requests IN ACCESS EXCLUSIVE MODE` **before** executing `SELECT COUNT(*) FROM action_requests WHERE verification_status = 'MANUALLY_VERIFIED'`, closing any concurrent-writer race for the duration of the migration transaction. If `> 0`, aborts with `RuntimeError` leaving the schema at `20261222_0003` and all rows intact.
  - **Offline `--sql` mode:** Emits an executable PostgreSQL `DO $$ ... $$` guard block (acquiring `ACCESS EXCLUSIVE`, counting `'MANUALLY_VERIFIED'`, and calling `RAISE EXCEPTION ... USING ERRCODE = 'check_violation'`) **before** any destructive DDL (`DROP TRIGGER`, `DROP FUNCTION`, `DROP INDEX`, `DROP CONSTRAINT`, `DROP COLUMN`). *(Verified by generated SQL text and ordering only; not claimed as executed directly against a live database.)*
  - Drops trigger, function, partial indexes, updated CHECK (restoring original 4 values), `claim_token` CHECK, and added columns in strict dependency order.

---

## 4. Exact Verification Results (Temporary Local PostgreSQL 18 — Post-Hardening)

*(Cluster stopped & deleted after run; no live Supabase DB migrated; zero live TMS calls made.)*

- **Offline downgrade SQL (`alembic downgrade 20261222_0003:20261222_0002 --sql`):** Verified executable `DO $$ ... LOCK TABLE action_requests IN ACCESS EXCLUSIVE MODE; ... RAISE EXCEPTION ... END; $$;` appears strictly before all destructive statements.
- **Upgrade `head` (`0001 → 0002 → 0003`):** **PASS**
- **Full backend test suite (`TEST_DATABASE_URL` set, `pytest -v`):** **`300 passed, 1 warning in 13.45s`** *(0 skipped!)*
  - `tests/test_crypto_and_hashing.py`: 6 passed
  - `tests/test_db_models.py`: 10 passed
  - `tests/test_db_postgres_constraints.py`: **10 passed** *(incl. all 12 immutable cols rejected, all 12 lifecycle cols updated, `MANUALLY_VERIFIED` accepted, negative `claim_token` rejected, both partial indexes verified in `pg_indexes`)*
  - `tests/test_health.py`: 5 passed
  - `tests/test_ingestion_postgres.py`: 6 passed
  - `tests/test_ingestion_unit.py`: 19 passed
  - `tests/test_migration_0003_downgrade_guard.py`: **2 passed** *(subprocess offline SQL guard ordering + online `ACCESS EXCLUSIVE` lock-before-count verification)*
  - `tests/test_rules.py`: 70 passed
  - `tests/test_rules_suppression_postgres.py`: 1 passed
  - `tests/test_schemas.py`: 5 passed
  - `tests/test_security.py`: 10 passed
  - `tests/test_tms_client.py`: **57 passed** *(incl. `retry_max_attempts == 1` & default `4`)*
  - `tests/test_tms_reads.py`: 51 passed
  - `tests/test_tms_resilience.py`: 28 passed
  - `tests/test_tms_writes.py`: 20 passed
- **Online downgrade refusal test:** Seeded `MANUALLY_VERIFIED` row → `alembic downgrade 20261222_0002` exited `1` (`RuntimeError: Downgrade aborted: 1 action_requests row(s) use verification_status='MANUALLY_VERIFIED'.`) → confirmed version stayed `20261222_0003` and row remained intact (`INTACT_AFTER_REFUSAL 20261222_0003 1`).
- **Clean downgrade `0003 → 0002` → re-upgrade `0002 → 0003`:** **PASS**
- **`alembic check`:** **`No new upgrade operations detected.`**

---

## 5. Warnings, Limitations & Confirmation

- `ruff` and `mypy` are **not installed** in `backend/.venv` (not executed; reported honestly).
- Pre-existing non-blocking warning: `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`
- **No live Supabase database migrated.**
- **No live TMS calls made.**
- **Subphase 2.4B.2–2.4B.5, STOP writing, and workers have NOT started.** `PHASE_2_4_COMPLETED.md` has intentionally NOT been created yet.
