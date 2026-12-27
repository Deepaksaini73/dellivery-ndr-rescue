# Phase 2.2 — NDR Ingestion & Deduplication (Completed)

**Status:** Implemented & verified on offline unit tests + temporary local PostgreSQL 18 · **Subphase 2.3 Not Started**  
**Scope:** Tenant-scoped, atomic, concurrency-safe NDR ingestion service reusing the approved 14-table schema (`20261222_0001` + `20261222_0002` **unchanged**). Zero business rules engine, pincode validation, action executor, TMS writes, Gemini/LLM, worker daemon, webhook HTTP route, evaluator APIs, outbound messaging, or frontend changes.

---

## 1. Ingestion Architecture & Files

| File | Purpose |
| --- | --- |
| [backend/app/services/ingestion/models.py](../backend/app/services/ingestion/models.py) | `IngestionOutcome` (`INGESTED`, `DUPLICATE`, `SUPPRESSED`, `REJECTED`), `IngestionValidationError`, `TenantContext`, `NormalizedNdrPayload`, `IngestionResult`, and strict PII-safe `parse_tms_ndr_event()` (accepts raw `dict` or `TMSNdrItem`) |
| [backend/app/services/ingestion/service.py](../backend/app/services/ingestion/service.py) | `NdrIngestionService(phone_hasher, cipher)` implementing atomic `ingest_event(session, tenant=..., raw_event=..., source=...)` using PostgreSQL `ON CONFLICT` deduplication |
| [backend/app/services/ingestion/\_\_init\_\_.py](../backend/app/services/ingestion/__init__.py) | Public exports (`NdrIngestionService`, `INITIATE_CONTACT_JOB_TYPE`, models, parser) |
| [backend/tests/test_ingestion_unit.py](../backend/tests/test_ingestion_unit.py) | 19 unit tests covering valid parsing, `TMSNdrItem`, fail-closed missing/invalid fields & phones, `items_json` allowlist, `repr()` hiding, and zero-PII rejection logging |
| [backend/tests/test_ingestion_postgres.py](../backend/tests/test_ingestion_postgres.py) | 6 real PostgreSQL 18 integration tests covering first insert, duplicate no-op, shipment reuse, concurrent duplicate race (`Barrier(2)`), multi-tenant isolation, `STOP` suppression preservation, eval mismatch, and atomic rollback |

---

## 2. Data Flow & Atomic Transaction Boundary

All writes execute inside **one** atomic transaction (`session.begin()`) — or a single savepoint (`session.begin_nested()`) when nested inside a caller transaction:

1. **Pre-DB strict validation (`parse_tms_ndr_event`):** Validates `ndr_id`, `awb` (via `validate_awb`), `brand`, `payment_mode`, `cod_amount >= 0` (rejects `bool`), `reason_code`, `attempt_no >= 1` (rejects `bool`), timezone-aware `attempted_at` (converted to UTC), required `customer.phone` (normalized via Phase 2.1 `normalize_phone()`), and allowlisted `items` (`sku`, `name`, `qty`). Invalid or unidentified events fail closed as `REJECTED` before touching the DB.
2. **Tenant validation:** Verifies `Tenant` exists in DB (`tenant_not_found`) and rejects eval-tenant records marked `is_eval=False` (`tenant_eval_mismatch`).
3. **Shipment upsert (`ON CONFLICT`):** Computes versioned HMAC-SHA256 `customer_phone_hash` and AES-256-GCM encrypted `customer_phone_enc` / `address_line1_enc` (bound with AAD `f"{tenant_id}:{column_name}"`). Inserts with `ON CONFLICT (tenant_id, awb) DO NOTHING RETURNING id` and falls back to `SELECT` on conflict — reusing the single shipment across multiple NDRs without overwriting newer snapshots.
4. **NDR insert (`ON CONFLICT`):** Inserts with `ON CONFLICT (tenant_id, ndr_id) DO NOTHING RETURNING id`. If conflict (duplicate webhook/poll or concurrent peer), returns stable `DUPLICATE` referencing existing IDs with **zero** new `conversations`, `conversation_state`, `shipment_timeline`, or `background_jobs` rows.
5. **Suppression check (`customer_suppressions`):** Looks up `(tenant_id, phone_hash)`. Never deletes, updates, or weakens suppression records.
6. **Conversation & state creation:** Creates 1:1 `conversations` (`detected_language = preferred_language`, never guessed from city) + `conversation_state`:
   - Suppressed → `state = OPTED_OUT`, `contact_eligible = False`
   - Unsuppressed → `state = CONTACT_PENDING`, `contact_eligible = True`
7. **Timeline event (`shipment_timeline`):** Inserts one strictly PII-free `NDR_INGESTED` event (`reason_code`, `attempt_no`, `source`, `suppressed`).
8. **Background job (`background_jobs`):** Enqueues `INITIATE_CONTACT` (`dedup_key = f"initiate_contact:{ndr_event_id}"`, partial `ON CONFLICT (tenant_id, dedup_key) WHERE status IN ('PENDING','RUNNING') DO NOTHING`, IDs-only payload) **only when `is_suppressed` is `False`**.

---

## 3. Deduplication, Tenant Isolation & Suppression Guarantees

- **Deduplication keys:** `shipments(tenant_id, awb)`, `ndr_events(tenant_id, ndr_id)`, `conversations(ndr_event_id)`, and active `background_jobs(tenant_id, dedup_key)`.
- **Concurrency safety:** Verified with `ThreadPoolExecutor` + `threading.Barrier(2)` on two separate PostgreSQL connections ingesting the exact same `(tenant_id, ndr_id)` simultaneously → **exact outcome pair `["DUPLICATE", "INGESTED"]`** and row count = `1` across all 6 tables.
- **Tenant isolation:** Two tenants can independently ingest identical `awb` and `ndr_id` values with completely distinct IDs, conversations, timelines, and jobs.
- **STOP / suppression safety:** Existing `customer_suppressions` entries remain untouched and prevent contact initiation even when the incoming phone uses a different format (e.g., `09876543210` matching stored `+91 98765-43210`). Does **not** trigger or claim any TMS opt-out call.

---

## 4. PII & Failure Handling

- **Plaintext minimization:** `shipments.customer_name` is intentionally left `None` (never persisted in plaintext). Plaintext phones and `address.line1` are never stored or logged.
- **Encryption & hashing:** `customer_phone_enc` and `address_line1_enc` use Phase 2.1 AES-256-GCM with tenant+column AAD; `customer_phone_hash` uses Phase 2.1 versioned HMAC-SHA256 with separate pepper.
- **Safe `repr()`, errors & logs:** Sensitive fields on `NormalizedNdrPayload` use `repr=False`. `IngestionValidationError` emits generic codes/messages only. Service logs contain operational metadata only (`operation`, `outcome`, `source`, `is_eval`, `suppressed`, `contact_eligible`, `reason_code`, `attempt_no`, `rejection_code`) — never raw names, phones, addresses, AWBs, NDR IDs, or pincodes.
- **Rollback safety:** Simulated mid-transaction `flush()` failure rolled back completely with **0** rows left in `shipments`, `ndr_events`, `conversations`, `conversation_state`, `shipment_timeline`, and `background_jobs`.

---

## 5. Exact Verification Results

Executed against a fresh temporary local **PostgreSQL 18** cluster *(stopped & deleted after completion; no live Supabase DB migrated)*:

- **Imports:** `import app.main, app.core.crypto, app.core.hashing, app.models, app.services.tms, app.services.ingestion` → **`IMPORTS OK`**
- **`alembic upgrade head`** → **PASS** (`20261222_0001` & `20261222_0002` unmodified)
- **`alembic check`** → **`No new upgrade operations detected.`**
- **Full pytest suite (`TEST_DATABASE_URL` set, `pytest -v`):** **`225 passed, 1 warning in 5.39s`** *(0 skipped!)*
  - `tests/test_crypto_and_hashing.py`: 6 passed
  - `tests/test_db_models.py`: 10 passed
  - `tests/test_db_postgres_constraints.py`: 9 passed
  - `tests/test_health.py`: 5 passed
  - `tests/test_ingestion_postgres.py`: **6 passed**
  - `tests/test_ingestion_unit.py`: **19 passed**
  - `tests/test_schemas.py`: 5 passed
  - `tests/test_security.py`: 10 passed
  - `tests/test_tms_client.py`: 56 passed
  - `tests/test_tms_reads.py`: 51 passed
  - `tests/test_tms_resilience.py`: 28 passed
  - `tests/test_tms_writes.py`: 20 passed
- **`alembic downgrade 20261222_0001` → `alembic upgrade head`** → **PASS**

### Honest Limitations & Gaps
- `ruff` and `mypy` are **not installed** in `backend/.venv` (not run).
- Pre-existing non-blocking warning: `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`
- `NdrIngestionService` is intentionally **PostgreSQL-only** (`sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_nothing`). It does not pretend SQLite proves `ON CONFLICT` or concurrency guarantees.
- `shipments.customer_name` is omitted (`None`) for PII minimization until/unless an encrypted `customer_name_enc` column is approved.
- `shipments.city` and `shipments.pincode` remain plaintext quasi-identifiers per the approved Phase 0.4 schema (excluded from logs, timelines, and jobs).
- Webhook event persistence (`webhook_events`), polling worker loops, and business rules remain in later phases.

---

## 6. Subphase 2.3 Boundary

Subphase 2.2 is complete and awaiting review. **Subphase 2.3 (Deterministic Business Rules & Pincode Policy)** has **NOT** been started.
