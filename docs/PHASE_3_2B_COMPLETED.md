# Phase 3.2 — Checkpoint B: Deterministic Extraction, PII Gate & Encrypted Drafts (Completed)

**Status:** **`CHECKPOINT B COMPLETE (SECURITY-HARDENED, PENDING INDEPENDENT APPROVAL)`** · **Checkpoints C–D NOT STARTED** *(overall Phase 3.2 is IN PROGRESS, not complete)*  
**Dependencies Added:** **None**  
**Phase 0–2 & Checkpoint A Modifications:** **None**  
**Migrations Added:** **None**

---

## 1. Files Created & Modified

**Created:**
- [backend/app/services/ai/extractor.py](../backend/app/services/ai/extractor.py) — `DeterministicExtractionResult`, `DEFAULT_KNOWN_CITIES`, `extract_deterministic_fields()`.
- [backend/app/services/ai/pii_gate.py](../backend/app/services/ai/pii_gate.py) — `PIIGateResult`, `evaluate_pii_gate()`, `build_safe_ai_input()`, `ALLOWED_ENCRYPTED_DRAFT_FIELDS`, `encrypt_draft_field()`, `decrypt_draft_field()`, `build_encrypted_draft_updates()`.
- [backend/tests/test_ai_extractor_and_pii_gate.py](../backend/tests/test_ai_extractor_and_pii_gate.py) — 31 offline unit, security, boundary, and encryption tests.
- [docs/PHASE_3_2B_COMPLETED.md](PHASE_3_2B_COMPLETED.md) (this document).

**Modified:**
- [backend/app/services/ai/__init__.py](../backend/app/services/ai/__init__.py) — exports new Checkpoint B symbols.
- [PROJECT_STATUS.md](../PROJECT_STATUS.md) — updated Phase 3.2 status to `Checkpoints A & B COMPLETE (pending independent approval); Checkpoints C–D NOT STARTED`.

---

## 2. Important Implementation Decisions

1. **Reuse of Phase 1/2 helpers (zero duplication):**
   - `validate_pincode()` from `app.services.tms.read_models` for 6-digit ASCII pincodes.
   - `MAX_LINE1_LENGTH`, `MAX_LANDMARK_LENGTH`, `MAX_CITY_LENGTH` from `app.services.rules.address`.
   - `PIIEnvelopeCipher` & `CryptoError` from `app.core.crypto` for encrypted drafts (exact AAD: `f"{tenant_id}:collected_data.{field_name}"` strictly restricted to `line1_enc` and `landmark_enc`).
   - `detect_language()` from Checkpoint A unchanged; `classify_stop_intent()` from Phase 2 untouched.
2. **Noise-free pincode extraction (`extractor.py`):** Masks 10-digit phones, order/AWB IDs, and currency amounts (`Rs`, `INR`, `₹`) before scanning for pincodes so they are never misclassified as pincode candidates. Distinguishes 5-digit traps (`invalid_pincode_candidates`), rejects conflicting/multiple candidates (`has_conflicting_values=True`), flags incomplete addresses, and always sets `serviceability_verified=False`.
3. **Strict fail-closed PII gate (`pii_gate.py`):**
   - `evaluate_pii_gate()` returns `SAFE_TO_SEND` or `AMBIGUOUS_FAIL_CLOSED`.
   - Checks Tamil/unsupported scripts first (preserving exact reason codes), then non-ASCII numerals (`unicodedata.category == "Nd"` outside ASCII `0–9`) and spelled-out digit runs (English/Hindi/Hinglish), then remaining language fail-closed flags.
   - Always masks phones, emails, known customer names (full & tokens), extracted addresses/landmarks, all allowlist/extracted cities (`[CITY]`), and valid/invalid pincodes (`[PINCODE]`).
   - Post-redaction remainder check catches separated/obfuscated digit sequences (e.g., `9 8 7 6 5 4 3 2 1 0`, `98-76-54-32-10`, `400 001` via total digit count `>= 5`), residual 5+ digit sequences, and unextracted/incomplete address cues.
   - Label words directly adjacent to `[ADDRESS]`/`[CITY]`/`[PINCODE]` are ignored during residual scanning **only** when extraction is complete, unambiguous, and has a certain boundary (`not ext.has_incomplete_address and not ext.is_ambiguous and not ext.has_uncertain_address_boundary`).
   - Final trust boundary: `build_safe_ai_input()` accepts original inbound `text` and internally invokes `evaluate_pii_gate()` (it does **not** accept caller-supplied `PIIGateResult` objects). It constructs `SafeAIInput` strictly only when the internal gate returns `SAFE_TO_SEND` and every `recent_redacted_turns` entry also passes internal re-validation.
4. **Encrypted drafts:** `build_encrypted_draft_updates()` outputs boolean flags (`has_line1`, `has_landmark`, `has_pincode`, `has_city`) plus `line1_enc`/`landmark_enc` AES-256-GCM envelopes only — zero plaintext address, landmark, city, or pincode keys persisted.

### Security Review Corrections Applied
1. **`recent_redacted_turns` re-validation (`pii_gate.py`):**
   - `build_safe_ai_input()` now accepts optional `known_customer_name` and `known_cities` and re-validates every entry in `recent_redacted_turns` through `evaluate_pii_gate()` using the same customer/city context.
   - Only `redacted_text` from a `SAFE_TO_SEND` result is placed in `SafeAIInput.recent_redacted_turns`.
   - Any failing/ambiguous/control-char/blank turn raises a static, PII-free `ValueError` (never silently dropped, never echoed).
   - Placeholder-only segments (`[ADDRESS]`, `[CITY]`, `[PINCODE]`, `[PHONE]`, `[EMAIL]`, `[NAME]`) are ignored during re-extraction in `extractor.py` so genuinely redacted prior turns pass cleanly without triggering false `incomplete_address_details`.
2. **Fail-closed on ambiguous/incomplete extraction (`pii_gate.py`):**
   - Step 9 now fails closed on `ext.has_conflicting_values`, `ext.is_ambiguous`, `ext.has_incomplete_address`, `ext.has_uncertain_address_boundary`, and `ext.invalid_pincode_candidates`, preserving static reason codes without PII.
   - Placeholder replacement can no longer turn an incomplete extraction (including partial city+pincode like `"in Pune pincode 411001"`) into `SAFE_TO_SEND`.
   - Ordinary non-address messages (`"Please deliver my parcel tomorrow evening"`, `"I want to pay online via prepaid link"`, `"Kal subah bhejo please, order confirm hai"`, `"Please call me on 9876543210 tomorrow morning"`) continue to pass safely.
   - Also tightened `_NAME_INTRO_RE` so `"call me on <phone>"` does not falsely trigger `uncertain_name_span`, while `"call me Vikram Singh"` still fails closed.
3. **Bounded address extraction (`extractor.py`):**
   - Split stop rules into `_ADDRESS_LABEL_STOP_RE` (address-component labels), `_ADDRESS_SENTENCE_BREAK_RE` (fixed-width lookbehinds preserving `H.`, `No.`, `Rd.`, `Apt.`, `Opp.`, `St.`, `Dr.`, `Mr.`, `Ms.`), and `_ADDRESS_PROSE_STOP_RE` (delivery instructions, scheduling, dates, greetings, contact cues, Hinglish markers).
   - Truncating before non-address prose without a punctuation delimiter, exceeding `MAX_LINE1_LENGTH`, control characters, or overlong unlabelled spans without commas (> 8 words) sets `has_uncertain_address_boundary=True` and `is_ambiguous=True` (failing closed).
   - Tightened `_LABELED_ADDRESS_RE` keyword boundaries so `h` no longer falsely matches ordinary words like `"hai"` (requiring `h. `, `h no`, or word/delimiter boundaries for keywords like `house`, `flat`, `road`, etc.).
4. **Removed untrusted `extraction` override (`pii_gate.py`):**
   - Removed the optional `extraction` parameter from `evaluate_pii_gate()` (final public signature: `(text, *, known_customer_name=None, known_cities=None)`).
   - `evaluate_pii_gate()` now always invokes `extract_deterministic_fields(text, known_cities=known_cities)` internally; no caller-supplied extraction parameter remains.
   - Repository-wide search confirmed zero existing call sites passed `extraction=`.
   - Added `test_pii_gate_rejects_caller_supplied_extraction_override` verifying `TypeError` on `extraction=...`, fail-closed handling on conflicting pincodes, passing ordinary safe messages, and zero PII in errors, logs, or `repr()`.
5. **Removed caller-supplied `gate_result` from `build_safe_ai_input()` (`pii_gate.py`):**
   - `build_safe_ai_input()` now accepts original `text` instead of `gate_result` (final signature: `(*, text, ndr_reason_code, attempt_no, payment_mode, collected_flags=None, recent_redacted_turns=(), known_customer_name=None, known_cities=None)`).
   - Evaluates `text` and every `recent_redacted_turns` entry internally via `evaluate_pii_gate()` using the same `known_customer_name` and `known_cities`, using the internally detected language and raising static PII-free `ValueError` on any fail-closed turn.
   - Added `test_build_safe_ai_input_rejects_fabricated_gate_result` proving a fabricated `PIIGateResult` raises `TypeError` without leaking PII into errors, logs, or `repr()`.

---

## 3. PII Gate Limitations (Honest Disclosure)

- Regex and heuristic rules are **helpers, NOT a guarantee** of complete PII detection.
- Unlabelled personal names (without self-intro patterns like `"my name is ..."` and absent from `known_customer_name`), creative transliterations, rare street names lacking standard cues, and novel obfuscation patterns may evade automated detection.
- Consequently, `AMBIGUOUS_FAIL_CLOSED` errs conservatively toward skipping Gemini (causing extra deterministic clarification turns or `HUMAN_HANDOFF`), and Phase 3.3 must keep prompts completely out of application logs.

---

## 4. Verification Results (Temporary Local PostgreSQL 18, `127.0.0.1:55432`)

Cluster was stopped and deleted after the run.
- **Signature & import check:**
  - `evaluate_pii_gate`: `['text', 'known_customer_name', 'known_cities']`
  - `build_safe_ai_input`: `['text', 'ndr_reason_code', 'attempt_no', 'payment_mode', 'collected_flags', 'recent_redacted_turns', 'known_customer_name', 'known_cities']` (`SIGNATURE_OK`; Checkpoint A unchanged).
- **`alembic upgrade head` (`0001 → 0002 → 0003 → 0004`) & `alembic check`:** **`No new upgrade operations detected.`**
- **Focused Checkpoint B (`pytest tests/test_ai_extractor_and_pii_gate.py -o addopts="" -v --tb=short`):** **`31 passed in 1.16s`** (`0 failed`, `0 skipped`).
- **Phase 2 regression subset w/ PG18 (`test_rules.py`, `test_crypto_and_hashing.py`, `test_suppression_and_outbox.py`):** **`90 passed in 3.37s`** (`0 failed`, `0 skipped`).
- **Full backend suite w/ PG18 (`pytest -o addopts="" --tb=short`):** **`443 passed, 1 warning in 13.48s`** (`0 failed`, `0 skipped`; pre-existing non-blocking `StarletteDeprecationWarning`).
- **Not installed:** `ruff` and `mypy` are not installed in `backend/.venv`.

---

## 5. Remaining for Phase 3.2 (NOT Started)
- **Checkpoint C:** `gemini_client.py` (`AIExtractor`, `FakeAIExtractor`, `GeminiStructuredExtractor`), `cost.py`, mocked provider & logging tests.
- **Checkpoint D:** Final Phase 3.2 verification & `docs/PHASE_3_2_COMPLETED.md`.
