# Phase 2.3 — Deterministic Business Rules & Pincode Policy (Completed)

**Status:** Implemented & verified on offline unit tests + temporary local PostgreSQL 18 · **Subphase 2.4 Not Started**  
**Scope:** Independent deterministic rules layer (`reattempt`, `pincode`, `address`, `suppression` w/ rotated HMAC support, `no_promise_guard`) returning structured `RuleDecision` objects. Zero Action Executor, revision creation, TMS writes, Gemini/LLM, worker daemon, webhooks, evaluator APIs, WhatsApp adapter, frontend, or migration changes (`20261222_0001` & `20261222_0002` **unchanged**).

---

## 1. Architecture & Files

| File | Purpose |
| --- | --- |
| [backend/app/services/rules/models.py](../backend/app/services/rules/models.py) | `RuleStatus` (`ALLOWED`, `VALIDATION_ERROR`, `POLICY_REJECTED`, `VERIFICATION_UNAVAILABLE`, `SUPPRESSED`), `StopDetectionOutcome` (`EXPLICIT_OPT_OUT`, `NO_OPT_OUT`, `AMBIGUOUS`), `StopDetectionResult`, `PromiseClaimType`, `RuleDecision` (PII-free uniform envelope), `ValidatedAddress` (`repr=False` on PII), `PromiseEvidence` |
| [backend/app/services/rules/policy.py](../backend/app/services/rules/policy.py) | `validate_reattempt_policy()`, `classify_stop_intent()`, `detect_stop_keyword()` (thin wrapper), `evaluate_contact_eligibility()`, `evaluate_promise_guard()` |
| [backend/app/services/rules/pincode.py](../backend/app/services/rules/pincode.py) | `PincodePolicy(read_service)` enforcing local 6-digit ASCII check + live `TMSReadService.check_pincode()` requiring **both `valid is True` AND `serviceable is True`** |
| [backend/app/services/rules/address.py](../backend/app/services/rules/address.py) | `validate_address_fields()` (`serviceability_verified=False`) and `validate_address_with_serviceability()` (local fields → live pincode policy) |
| [backend/app/services/rules/\_\_init\_\_.py](../backend/app/services/rules/__init__.py) | Public exports |
| [backend/app/core/crypto.py](../backend/app/core/crypto.py) | Added backwards-compatible `previous_peppers` + `hash_phone_candidates()` on `PhoneHasher` and `from_settings()` parsing for rotated HMAC suppression lookups |
| [backend/app/core/config.py](../backend/app/core/config.py), [logging.py](../backend/app/core/logging.py), [.env.example](../.env.example) | Added optional `phone_hmac_previous_peppers` placeholder and added it to `REDACTED_KEYS` |
| [backend/tests/test_rules.py](../backend/tests/test_rules.py) | 17 unit tests covering full reattempt, pincode truth table, address, STOP fast-path, suppression fail-closed, and no-promise matrices |
| [backend/tests/test_rules_suppression_postgres.py](../backend/tests/test_rules_suppression_postgres.py) | Real PostgreSQL 18 integration test proving rotated HMAC (`v2` matching stored `v1` suppression) and strict cross-tenant isolation |

---

## 2. Rule Semantics & Error Classification

Every rule returns `RuleDecision(status, allowed, rule_name, reason_code, message, metadata)`:
- `ALLOWED` (`allowed=True`) — rule passed all checks.
- `VALIDATION_ERROR` (`allowed=False`) — malformed/missing input (never calls TMS or DB).
- `POLICY_REJECTED` (`allowed=False`) — valid input rejected by business policy (past/Sunday/>+3d date, `invalid_pincode`, `unserviceable_pincode`, `pincode_not_found`, unsupported promise).
- `VERIFICATION_UNAVAILABLE` (`allowed=False`) — fail-closed when TMS or DB verification cannot complete (missing/null pincode flags, TMS outage/timeout, DB exception).
- `SUPPRESSED` (`allowed=False`) — active tenant-scoped `customer_suppressions` match (`STOP` opt-out).

### Policy Highlights
- **Reattempt (`validate_reattempt_policy`):** Explicit `Asia/Kolkata` (`IST_TZ`, never server local timezone), injectable `now_utc`, `today..today+3 days`, Sundays rejected, slots `morning|afternoon|evening`, strict `YYYY-MM-DD` / `date` parsing (rejects `datetime` objects, `bool`, invalid calendar dates).
- **Pincode (`PincodePolicy`):** Reuses Phase 1.3 `validate_pincode()` + `TMSReadService.check_pincode()`. Accepts **only** `valid is True and serviceable is True`. Missing/null flags fail closed as `VERIFICATION_UNAVAILABLE`. **HTTP 200 alone never proves serviceability.** Stateless (no cache) in Subphase 2.3 to avoid stale/cross-tenant cache risk.
- **Address (`validate_address_fields` / `validate_address_with_serviceability`):** Requires non-blank `line1` (`<=256`), `landmark` (`<=128`), `city` (`<=100`), and 6-digit ASCII `pincode`. Safely collapses repeated horizontal spaces and rejects control characters. Sets `serviceability_verified=False` until paired with verified pincode check. No free-text parser.
- **STOP & suppression (`classify_stop_intent`, `detect_stop_keyword`, `evaluate_contact_eligibility`):**
  - `classify_stop_intent()` returns a structured `StopDetectionResult(outcome, is_explicit_opt_out, can_proceed_without_review, reason_code)` distinguishing:
    - `EXPLICIT_OPT_OUT` (`is_explicit_opt_out=True`, `can_proceed_without_review=False`): standalone `STOP` (with whitespace/outer punctuation normalization), English opt-out commands (`stop messages`, `unsubscribe`, `opt-out`, `do not contact me`, `don't message me`, `remove me from list`), and explicit Hindi (Devanagari, avoiding ASCII `\b` around Indic combining marks) / Hinglish phrases (`message mat bhejo`, `call mat karo`, `messages band karo`, `मैसेज मत भेजो`, `कॉल मत करो`, `संपर्क मत करो`).
    - `NO_OPT_OUT` (`is_explicit_opt_out=False`, `can_proceed_without_review=True` — still requires `evaluate_contact_eligibility()`!): ordinary delivery phrasing (`"Please stop at the gate."`, `"Stop near my house"`, `"bus stop"`), negated phrases (`"Don't stop delivering my parcel."`, `"Do not stop sending me updates"`), and empty/unrelated English/Hinglish/Hindi text.
    - `AMBIGUOUS` (`is_explicit_opt_out=False`, **`can_proceed_without_review=False`** — fail-closed!): bare/contextual `"stop"` (`"Please stop"`, `"stop it"`, `"band karo"`, `"mat bhejo"`, `"बंद करो"`), **contradictory** mixed commands (`"STOP! Deliver tomorrow instead"`, `"Stop messages and reschedule for tomorrow morning"`), **Tamil script** (`U+0B80–U+0BFF`, `unsupported_language_tamil`), and other unsupported non-Latin scripts (`unsupported_script`).
  - `detect_stop_keyword()` is a boolean compatibility wrapper returning `True` **only** for `EXPLICIT_OPT_OUT`.
  - **Language scope:** English and Hindi/Hinglish explicit commands **only** — Tamil opt-out detection is **not** claimed or implemented in this deterministic fast-path helper (deferred to multilingual intent handling).
  - Fast-path helper only — **never** replaces persistent `customer_suppressions` lookup (`evaluate_contact_eligibility()`, using `PhoneHasher.hash_phone_candidates()` with active + rotated `previous_peppers` and fail-closed on missing identity or DB error) or the atomic 7-step opt-out flow (Subphase 2.5).
- **No-promise guard (`evaluate_promise_guard`):** Always rejects `REFUND`, `COMPENSATION` (incl. discounts/free delivery), and `COURIER_ARRIVAL_TIME`. Allows `DELIVERY_DATE` only with verified matching date, `PAYMENT_LINK` only with verified `http://`/`https://` TMS URL, and `SERVICEABILITY` only with `pincode_valid is True and pincode_serviceable is True`.

---

## 3. Exact Verification Results

### Initial Subphase 2.3 Run (Temporary Local PostgreSQL 18 — *stopped & deleted*)
- **Imports:** `IMPORTS OK` · **`alembic upgrade head`:** PASS · **`alembic check`:** `No new upgrade operations detected.`
- **Full pytest suite (`TEST_DATABASE_URL` set):** **`243 passed, 1 warning in 4.77s`** *(0 skipped; `test_db_postgres_constraints.py`: 9 passed, `test_ingestion_postgres.py`: 6 passed, `test_rules_suppression_postgres.py`: 1 passed)*

### STOP Detection Review Correction Run (Offline — no DB/migration changes)
- **Imports:** `import app.main, app.services.rules` → **`IMPORTS OK 19`**
- **Full backend suite (`pytest -v`, `TEST_DATABASE_URL` unset):** **`280 passed, 16 skipped, 1 warning in 2.24s`**
  - `tests/test_rules.py`: **70 passed** *(28 explicit English/Hindi/Hinglish opt-out, 13 incidental/negated/empty non-match, 13 ambiguous/contradictory/Tamil/unsupported-script fail-closed, plus 16 existing reattempt/pincode/address/suppression/no-promise tests)*
  - `16 skipped` = PostgreSQL-only suites (`test_db_postgres_constraints.py`: 9, `test_ingestion_postgres.py`: 6, `test_rules_suppression_postgres.py`: 1) — unchanged since the PG18 run above.

---

## 4. Known Limitations & Gaps

- `ruff` and `mypy` are **not installed** in `backend/.venv` (not executed; reported honestly).
- Pre-existing non-blocking warning: `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.`
- Pincode caching is intentionally omitted in Subphase 2.3 (stateless live check only; revisit when optimizing 30 rpm budget).
- `classify_stop_intent()` / `detect_stop_keyword()` covers **English and Hindi/Hinglish explicit commands only** — **Tamil** (`U+0B80–U+0BFF`) and other unsupported non-Latin scripts fail closed as **`AMBIGUOUS` (`can_proceed_without_review=False`)** rather than `NO_OPT_OUT`.
- Romanized Tamil or unsupported Latin-script languages cannot be distinguished reliably by script range alone; full multilingual intent detection remains in Phase 3.
- Pattern-based detection cannot cover all paraphrases, typos, or transliterations; it must be paired with `evaluate_contact_eligibility()`, multilingual intent detection, and Subphase 2.5's atomic opt-out workflow.
- No free-text address parser exists yet (belongs in Phase 3 PII-safe extraction).

---

## 5. Subphase 2.4 Boundary

Subphase 2.3 is complete and awaiting review. **Subphase 2.4 (Revisioned Action Executor & `UNKNOWN` Reconciliation)** has **NOT** been started.
