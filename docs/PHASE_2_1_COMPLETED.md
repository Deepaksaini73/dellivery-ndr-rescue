# Phase 2.1 — Schema Migration 0002, Canonical Hashing & PII Crypto (Completed)

**Status:** Implemented & verified on offline unit tests + temporary local PostgreSQL 18 · **Subphase 2.2 Not Started**  
**Scope:** Additive Alembic migration `20261222_0002`, SQLAlchemy `ActionRequest` / `ActionAttempt` model updates, canonical JSON SHA-256 hashing, AES-256-GCM envelope encryption, HMAC-SHA256 phone hashing, and an isolated 5-request live synthetic RTO status verification probe. Zero ingestion, business rules, action execution, reconciliation, conversation transitions, outbox, Gemini, workers, webhooks, evaluator endpoints, or frontend changes.

---

## 1. Deliverables Implemented

| File | Purpose |
| --- | --- |
| [backend/app/core/hashing.py](../backend/app/core/hashing.py) | `canonical_payload_json()`, `compute_payload_hash()`, `is_valid_sha256_hex()` — deterministic UTF-8 JSON (`sort_keys=True`, `separators=(",",":")`, `ensure_ascii=False`, `allow_nan=False`) + lowercase 64-hex SHA-256 |
| [backend/app/core/crypto.py](../backend/app/core/crypto.py) | `PIIEnvelopeCipher` (AES-256-GCM via `cryptography 46.0.7`, 32-byte key, fresh 12-byte CSPRNG nonce, versioned `<ver>:<b64url(nonce\|\|ct\|\|tag)>`, optional AAD, rotation via `previous_keys`), `normalize_phone()` (documented Indian + E.164 rules), `PhoneHasher` (versioned HMAC-SHA256 w/ separate pepper) |
| [backend/app/core/config.py](../backend/app/core/config.py) | Optional `SecretStr` settings: `pii_encryption_key`, `pii_encryption_key_version`, `pii_encryption_previous_keys`, `phone_hmac_pepper`, `phone_hmac_pepper_version` |
| [backend/app/core/logging.py](../backend/app/core/logging.py) | Added `pii_encryption_key`, `pii_encryption_previous_keys`, `phone_hmac_pepper`, `pepper`, `encryption_key`, `customer_phone_enc`, `address_line1_enc`, `eval_tms_key_enc` to `REDACTED_KEYS` |
| [backend/app/models/enums.py](../backend/app/models/enums.py) | Added `ActionVerificationStatus` (`UNVERIFIED`, `VERIFIED`, `MISMATCH`, `RECONCILED_FROM_READ`) |
| [backend/app/models/action.py](../backend/app/models/action.py) | Added `payload_hash`, `verification_status`, `reconciliation_attempts`, `last_reconciled_at`, `error_code`, parent `UNIQUE (tenant_id, id, payload_hash)`, CHECKs, and composite FK `(tenant_id, action_request_id, payload_hash)` (`ON DELETE RESTRICT`) while keeping existing `fk_action_attempts_tenant_request` intact |
| [backend/alembic/versions/20261222_0002_action_payload_hash.py](../backend/alembic/versions/20261222_0002_action_payload_hash.py) | Additive migration (`down_revision = "20261222_0001"`; **`0001` untouched**): adds nullable `payload_hash`, online Python canonical JSON backfill + validation, tightens `NOT NULL` + CHECKs, adds parent unique & composite FK, fully reversible `downgrade()` |
| [backend/requirements.txt](../backend/requirements.txt) & [.env.example](../.env.example) | Added `cryptography>=43.0.0,<47.0.0` (installed `46.0.7`) and documented secret env placeholders |
| [backend/tests/test_crypto_and_hashing.py](../backend/tests/test_crypto_and_hashing.py) | 6 unit tests covering canonical JSON/SHA-256, non-finite rejection, phone normalization, versioned HMAC w/ separate pepper, AES-256-GCM roundtrip/nonce/AAD/tamper/rotation, and missing config |
| [backend/tests/test_db_models.py](../backend/tests/test_db_models.py) & [backend/tests/test_db_postgres_constraints.py](../backend/tests/test_db_postgres_constraints.py) | Updated migration chain (`0002`, `0001`), metadata constraint tests, and added `test_action_attempts_payload_hash_bound_and_checks` on real PostgreSQL |

---

## 2. Documented Phone Normalization Rule

1. Strip leading/trailing whitespace and remove formatting separators (` `, `-`, `(`, `)`, `.`).
2. Require optional leading `+` followed by ASCII digits only (`[0-9]`).
3. Normalize Indian local formats to E.164 (`+91XXXXXXXXXX`):
   - `10` digits → `+91<10 digits>`
   - `11` digits starting with `0` → `+91<last 10 digits>`
   - `12` digits starting with `91` → `+<12 digits>`
   - `+91` + `10` digits → `+91<10 digits>`
4. Accept strict international E.164 `+[1-9][0-9]{7,14}`.
5. Reject blank, non-ASCII, or ambiguous inputs with `CryptoError` **without echoing raw input**.

---

## 3. Isolated Synthetic RTO Sandbox Probe (5 Live Requests)

Performed on a fresh disposable synthetic tenant (`POST /v1/sandbox/tenants` + `CUSTOMER_REFUSED` synthetic NDR + `GET` baseline + `POST /rto` + `GET` follow-up; zero PII/keys/AWBs printed):

- Baseline `status`: **`"NDR"`**
- `POST /v1/shipments/{awb}/rto`: `HTTP 200`, `status`: **`"RTO_CONFIRMED"`**, `next_attempt`: **`null`**
- Follow-up `GET /v1/shipments/{awb}`: `status`: **`"RTO_CONFIRMED"`**, `timeline` events: **`["DELIVERY_FAILED", "RTO_CONFIRMED"]`**
- Recorded in [docs/TMS_LIVE_CONTRACT.md](TMS_LIVE_CONTRACT.md) for Subphase 2.4's strict semantic verifier.

---

## 4. Exact Verification Results

### 4.1 Imports & Offline Alembic SQL
- `import app.main, app.core.crypto, app.core.hashing, app.models, app.services.tms` → **`IMPORTS OK`**
- `alembic upgrade 20261222_0001:20261222_0002 --sql` → clean DDL, zero double-prefixed constraint names
- `alembic downgrade 20261222_0002:20261222_0001 --sql` → clean reverse DDL

### 4.2 Temporary Local PostgreSQL 18 Verification *(cluster stopped & deleted afterwards)*
- `alembic upgrade 20261222_0001` → **PASS**
- Seeded unsorted-key/nested/Unicode (`नमस्ते`) `action_requests.payload_json` + matching `action_attempts` row → `SEED_OK 1ae288a366f9116d660bed9142ad22b8e34c28935af1cb57c35a5395fdf4048f`
- `alembic upgrade head` (real online Python canonical JSON backfill + validation) → **`BACKFILL_VERIFIED 1ae288a366f9116d660bed9142ad22b8e34c28935af1cb57c35a5395fdf4048f UNVERIFIED`**
- **Full backend test suite with `TEST_DATABASE_URL` set (`pytest -v`):** **`200 passed, 1 warning in 2.76s`** *(0 skipped!)*
  - `tests/test_crypto_and_hashing.py`: 6 passed
  - `tests/test_db_models.py`: 10 passed
  - `tests/test_db_postgres_constraints.py`: **9 passed** *(incl. mismatched `payload_hash` composite FK rejection & CHECK constraints)*
  - `tests/test_health.py`: 5 passed
  - `tests/test_schemas.py`: 5 passed
  - `tests/test_security.py`: 10 passed
  - `tests/test_tms_client.py`: 56 passed
  - `tests/test_tms_reads.py`: 51 passed
  - `tests/test_tms_resilience.py`: 28 passed
  - `tests/test_tms_writes.py`: 20 passed
- `alembic downgrade 20261222_0001` → **PASS**
- `alembic downgrade base` → **PASS**
- `alembic upgrade head` → **PASS**
- `alembic check` → **`No new upgrade operations detected.`**

### 4.3 Lint / Type Check / Warnings
- `ruff` and `mypy` are **not installed** in `backend/.venv` (reported honestly; not claimed as run).
- Pre-existing non-blocking warning: `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`
- **No live Supabase/production database has been migrated.**

---

## 5. Subphase 2.2 Boundary

Subphase 2.1 is complete and awaiting review. **Subphase 2.2 (NDR Ingestion & Deduplication Service)** has **NOT** been started.
