# Subphase 2.4B.2 — Semantic Verification Engine (Completed)

**Status:** Implemented & verified on offline tests + temporary local PostgreSQL 18 · **Subphase 2.4B.3 Not Started**  
**Scope:** Pure, deterministic semantic verification module for all five TMS write actions (`reattempt`, `address_update`, `prepaid`, `rto`, `opt_out`), offline truth-table tests, and documentation. Zero Action Executor integration, lease claiming, reconciler, `UNKNOWN` replay, human resolution, API routes, frontend, background jobs, migrations, TMS transport changes, or live TMS calls.

---

## 1. Files Created & Modified

**Created:**
- [backend/app/services/actions/semantic_verifier.py](../backend/app/services/actions/semantic_verifier.py)
- [backend/app/services/actions/__init__.py](../backend/app/services/actions/__init__.py)
- [backend/tests/test_semantic_verifier.py](../backend/tests/test_semantic_verifier.py)
- [docs/PHASE_2_4B_2_COMPLETED.md](PHASE_2_4B_2_COMPLETED.md) (this document)

**Modified:**
- [PROJECT_STATUS.md](../PROJECT_STATUS.md)

**Unmodified (verified unchanged scope):**
- Alembic migrations `20261222_0001`, `20261222_0002`, and `20261222_0003`
- TMS client, resilience, read, and write services

---

## 2. Architecture & Design Invariants

- **Exports:** `EvidenceSource`, `SemanticVerificationResult`, `verify_single_evidence()`, `verify_action_evidence()`.
- **Pure & side-effect-free:** No database access, no HTTP requests, no logging of customer PII or raw TMS payloads, and no mutation of `ActionRequest` or `ActionAttempt`.
- **Reuses canonical enums:** `ActionType` and `ActionVerificationStatus` from `app.models.enums` (no duplicate status definitions).
- **Safe output contract (`SemanticVerificationResult`):**
  - `ConfigDict(extra="forbid", frozen=True)`
  - Fields: `action_type`, `status`, `verified`, `requires_reconciliation`, `evidence_source`, `reason_code`, and `payment_link: str | None = Field(default=None, repr=False)`.
  - Every `reason_code` is a static, generic, PII-free identifier.
  - `payment_link` is excluded from `repr()` to avoid accidental token leakage.
- **HTTP status alone never establishes success:** `204`, non-2xx, `None`, `{}`, or non-mapping payloads always return `UNVERIFIED` with `requires_reconciliation=True`.
- **Cross-shipment AWB guard (`_check_awb_if_present()`):** When `expected_awb` is provided, missing or `null` `awb` yields `UNVERIFIED` (`missing_awb_field`), blank/whitespace-only or non-string `awb` yields `UNVERIFIED` (`invalid_awb_field`), mismatched valid `awb` yields `MISMATCH` (`awb_mismatch`), and matching valid `awb` continues semantic verification. When `expected_awb` is not provided (`None`), the AWB check is skipped. Raw AWB values are never included in results, exceptions, or logs.

---

## 3. Exact Semantic Rules Implemented

All rules are derived solely from verified sandbox evidence in [docs/TMS_LIVE_CONTRACT.md](TMS_LIVE_CONTRACT.md) and the Phase 2.1 RTO probe.

| Action (`ActionType`) | Verified Condition | Mismatch Condition | Insufficient Evidence (`UNVERIFIED`) |
| --- | --- | --- | --- |
| `REATTEMPT` | `next_attempt.date` and `next_attempt.slot` both match requested values (exact `.strip()` equality) | Either `date` or `slot` is a non-empty string differing from requested *(takes priority over a missing sibling field)* | Invalid requested payload, missing/null/non-mapping `next_attempt`, or missing/blank/non-string `date`/`slot` with no active mismatch |
| `ADDRESS_UPDATE` | `address.{line1, landmark, city, pincode}` all match requested values (exact `.strip()` equality) | Any of the four fields is a non-empty string differing from requested *(takes priority over missing sibling fields)* | Invalid requested payload, missing/null/non-mapping `address`, or any missing/blank/non-string field with no active mismatch |
| `PREPAID` | Requested `mode == "prepaid"` and evidence `payment_mode == "prepaid"`; extracts `payment_link` transiently only if it is a valid `http://` or `https://` URL | `payment_mode` is a non-empty string other than `"prepaid"` | Requested `mode != "prepaid"`, missing/null/blank/non-string `payment_mode` |
| `RTO` | `status == "RTO_CONFIRMED"` (exact `.strip()` equality) **and** `next_attempt` key explicitly present with value `None` | `status` is a non-empty string other than `"RTO_CONFIRMED"` (e.g. `"NDR"`, `"RTO"`), **or** `status == "RTO_CONFIRMED"` with non-null `next_attempt` (`rto_next_attempt_not_null`) | Missing/null/blank/non-string `status`, **or** `status == "RTO_CONFIRMED"` with `next_attempt` key absent (`missing_rto_next_attempt`) |
| `OPT_OUT` | `opted_out is True` (strict `bool` check; rejects `1` and `"true"`) | `opted_out is False` | Missing/null/non-`bool` `opted_out` |

### Evidence Sources & Outcome Mapping

- **`WRITE_RESPONSE`:** Verified → `VERIFIED` (`requires_reconciliation=False`).
- **`SHIPMENT_SNAPSHOT`:** Verified → `RECONCILED_FROM_READ` (`requires_reconciliation=False`).
- **`WRITE_AND_SNAPSHOT` (combined evaluation via `verify_action_evidence()`):**
  - Either side `MISMATCH` → `MISMATCH` (`contradictory_write_and_snapshot` when one verified and the other mismatched; otherwise propagates mismatch `reason_code`), `requires_reconciliation=True`.
  - Both verified → `RECONCILED_FROM_READ` (`verified_by_response_and_snapshot`), `payment_link` prefers snapshot over write response, `requires_reconciliation=False`.
  - Write unverified/204 + snapshot verified → `RECONCILED_FROM_READ` (with snapshot `reason_code` and `payment_link`), `requires_reconciliation=False`.
  - Write verified + snapshot unverified/incomplete → `UNVERIFIED` (`snapshot_inconclusive_after_write`), `requires_reconciliation=True` *(fail closed)*.
  - Both unverified → `UNVERIFIED` (with snapshot `reason_code`), `requires_reconciliation=True`.
  - Neither provided → `UNVERIFIED` (`no_evidence_provided`, `evidence_source=None`), `requires_reconciliation=True`.

---

## 4. Unsupported / Insufficiently Evidenced Details & Contract Limitations

The following fields and behaviors are **not** established by verified contract evidence, so the verifier intentionally does **not** guess them:

- **`reattempt.note`:** Not verified because `docs/TMS_LIVE_CONTRACT.md` only guarantees `next_attempt: {"date", "slot"}`.
- **`rto.reason`:** Not verified because the live sandbox contract only confirms `status == "RTO_CONFIRMED"` and explicit `next_attempt: null`.
- **`payment_link` semantics & expiry:** URL validity beyond checking `http://` / `https://` prefix and link expiry/TTL remain `[UNVERIFIED]`; missing, null, or non-URL values result in `payment_link=None` (never fabricated) while still verifying `payment_mode == "prepaid"`.
- **Address normalization:** Verification checks exact `.strip()` equality on `line1`, `landmark`, `city`, and `pincode`; case-folding or courier address normalization is not assumed.
- **Unverified TMS contract items carried forward:** Long-term `Idempotency-Key` TTL, concurrent duplicate requests, read-after-write consistency lag, live `429 Retry-After` format, `5xx` error body shape, and post-RTO/opt-out write ordering remain `[UNVERIFIED]`.
- **Integration deferred:** The verifier is standalone and not yet called by an Action Executor, reconciler, or worker (Subphases `2.4B.3–2.4B.5`).

---

## 5. Verification & Test Results

Executed offline and against a fresh temporary local PostgreSQL 18 cluster (`127.0.0.1:55432`, stopped and deleted after run; port `55437` was blocked by Windows TCP excluded port range `55437–55536`):

- **Import check (`app.main`, `app.services.actions`):** **PASS** (`['EvidenceSource', 'SemanticVerificationResult', 'verify_action_evidence', 'verify_single_evidence']`)
- **`alembic upgrade head` (`0001 → 0002 → 0003`):** **PASS**
- **`alembic check`:** **`No new upgrade operations detected.`**
- **Semantic verifier suite (`pytest tests/test_semantic_verifier.py -v`):** **`46 passed in 1.15s`** *(+10 regression cases after the targeted review corrections)*
  - Covers truth tables for all 5 actions, silent cached HTTP 200 idempotency mismatch (`reattempt`), active mismatch taking priority over missing sibling field, `payment_link` extraction / non-fabrication / `repr()` exclusion, strict boolean `opted_out` check, HTTP `200`/`201`/`204`/`500` empty/null handling, combined write+snapshot scenarios (204 reconciled from read, contradictory mismatch, both OK, snapshot inconclusive fail-closed, no evidence), and PII-free `reason_code` checks.
  - **AWB identity regressions (when `expected_awb` is provided):** missing `awb` (`missing_awb_field`), `null` `awb` (`missing_awb_field`), blank/whitespace-only `awb` (`invalid_awb_field`), non-string `awb` (`invalid_awb_field`), mismatched valid `awb` (`awb_mismatch`), matching valid `awb` (continues verification → `RECONCILED_FROM_READ` on `SHIPMENT_SNAPSHOT`), plus `expected_awb=None` preserving prior behavior.
  - **RTO regressions:** `RTO_CONFIRMED` + explicit `next_attempt: None` (`VERIFIED`, `rto_confirmed`), `RTO_CONFIRMED` + missing `next_attempt` (`UNVERIFIED`, `missing_rto_next_attempt`), `RTO_CONFIRMED` + non-null `next_attempt` (`MISMATCH`, `rto_next_attempt_not_null`), incorrect status (`NDR`) + `next_attempt: None` (`MISMATCH`, `rto_status_mismatch`), and missing status (`UNVERIFIED`, `missing_rto_status`).
- **Full backend suite (`pytest -o addopts="" --tb=short` with `TEST_DATABASE_URL` set, temp PG18):** **`346 passed, 1 warning in 13.50s`** *(0 failed, 0 skipped; pre-existing non-blocking `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`)*.
- **Linters / type-checkers:** `ruff` and `mypy` are **not installed** in `backend/.venv` (not executed; reported honestly).

---

## 6. Targeted Review Corrections Applied

1. **AWB identity hardening (`_check_awb_if_present()`):** When `expected_awb` is supplied, missing/null, blank, or non-string `awb` values now fail closed as `UNVERIFIED` (`missing_awb_field` / `invalid_awb_field`), mismatched valid AWBs return `MISMATCH` (`awb_mismatch`), and matching valid AWBs proceed to action verification. Omitted `expected_awb` (`None`) preserves previous behavior.
2. **RTO semantic hardening (`_verify_rto()`):** Requires both `status == "RTO_CONFIRMED"` **and** an explicitly present `next_attempt: null` field. Missing `next_attempt` returns `UNVERIFIED` (`missing_rto_next_attempt`); non-null `next_attempt` returns `MISMATCH` (`rto_next_attempt_not_null`).

---

## 7. Scope Confirmations

- **No database migrations created or modified** (`0001`, `0002`, and `0003` unchanged).
- **No live Supabase / production database migrated.**
- **No live TMS API calls made.**
- **No TMS transport, rate limiter, or retry behavior modified.**
- **Subphase 2.4B.3 has NOT started.** Waiting for review approval before proceeding.
