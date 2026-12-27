# Phase 3.2 — Checkpoint A: Contracts & Language Detection (Completed)

**Status:** **`CHECKPOINT A COMPLETE`** · **Checkpoints B–D NOT STARTED** *(overall Phase 3.2 is IN PROGRESS, not complete)*  
**Dependencies Added:** **None**  
**Phase 0–2 Modifications:** **None**  
**Migrations Added:** **None**

---

## 1. Files Created & Modified

**Created:**
- [backend/app/services/ai/__init__.py](../backend/app/services/ai/__init__.py) — exports 13 public symbols (`__all__`).
- [backend/app/services/ai/contracts.py](../backend/app/services/ai/contracts.py) — strict, versioned, immutable Pydantic v2 AI contracts.
- [backend/app/services/ai/language.py](../backend/app/services/ai/language.py) — conservative per-turn `detect_language(text: str | None) -> LanguageDetectionResult`.
- [backend/tests/test_ai_contracts_and_language.py](../backend/tests/test_ai_contracts_and_language.py) — 32 offline unit tests (incl. strict primitive & expanded Unicode-script regressions).
- [docs/PHASE_3_2A_COMPLETED.md](PHASE_3_2A_COMPLETED.md) (this document).

**Modified:**
- [PROJECT_STATUS.md](../PROJECT_STATUS.md) — updated Phase 3.2 status to `IN PROGRESS (Checkpoint A COMPLETE; Checkpoints B–D NOT STARTED)`.

---

## 2. Implemented Public Interfaces

### `contracts.py` (`ConfigDict(extra="forbid", frozen=True)`)
- **Enums:** `AIIntent` (exact 13 approved values), `DetectedLanguage` (`en`, `hi`, `hinglish`, `ta`, `unknown`), `CustomerSentiment` (`positive`, `neutral`, `frustrated`, `abusive`, `unknown`), `PIIGateOutcome` (`SAFE_TO_SEND`, `AMBIGUOUS_FAIL_CLOSED`), `AIProviderOutcome` (`OK`, `SCHEMA_INVALID`, `TIMEOUT`, `RATE_LIMITED`, `PROVIDER_ERROR`, `AUTH_OR_CONFIG_ERROR`, `MALFORMED_RESPONSE`).
- **Models:** `ExtractedNonPIIEntities`, `AIExtractionResult` (`schema_version="1.0"`), `CollectedFieldFlags`, `SafeAIInput` (`redacted_text` and `recent_redacted_turns` hidden from `repr()`), `TokenUsage`, `AIExtractionResponse`, `LanguageDetectionResult`.
- **Hardening:** Explicit strict `mode="before"` validators reject booleans, strings, and floats where strict primitives are expected (`int`, `float`, `bool`) while preserving valid JSON parsing (`model_validate_json` / `StrEnum` string values), reject `NaN`/`Inf`/`bool` confidences outside `[0.0, 1.0]`, and validate `requested_date_iso` via `date.fromisoformat()`.

### `language.py`
- `detect_language(text: str | None) -> LanguageDetectionResult`
- Infers strictly from the current turn text (never city, name, or shipment metadata). Zero logging of input text.
- **Unicode-script enforcement (`_classify_scripts()` via `unicodedata.category()`):** Inspects every letter/combining mark (`L`/`M`). Any character outside ASCII Latin (`A-Z`/`a-z`), Devanagari (`U+0900–U+097F`), and Tamil (`U+0B80–U+0BFF`) — including Greek, Hebrew, Thai, Myanmar, Bengali, Telugu, Arabic, Cyrillic, CJK, etc. — triggers `unsupported_script_detected` (`UNKNOWN`, `is_ambiguous=True`, `fail_closed=True`), even when mixed with English/Latin or Hinglish text.
- **Fail-closed safety (`is_ambiguous=True, fail_closed=True`):** Tamil Unicode (`U+0B80–U+0BFF`), Romanized Tamil curated markers, all unsupported Unicode scripts, empty/whitespace/punctuation/digit-only inputs, low-Devanagari mixed scripts (`<40%`), single-word inputs (e.g., `"ok"`, `"kal"`), and unrecognized Latin text.
- **Phase 2 preservation:** Does not modify or weaken `app.services.rules.policy.classify_stop_intent()`.

---

## 3. Source Inspection Checklist
- Contract consistency & immutability: **PASS** (`extra="forbid"`, `frozen=True`, `schema_version="1.0"`).
- Exact enum values matching `PHASE_3_1_DESIGN.md`: **PASS**.
- Confidence bounds (`[0.0, 1.0]`, finite, non-bool): **PASS**.
- Missing/extra field rejection (incl. forbidden PII keys on `SafeAIInput`): **PASS**.
- Language ambiguity & fail-closed behavior (Tamil, Romanized Tamil, unsupported scripts, short/mixed/empty): **PASS**.
- Import compatibility (`app.main`, `app.services.ai`, `app.services.rules.policy`): **PASS (`IMPORTS OK 13`)**.
- Note: `"main"` was intentionally excluded from `_HINGLISH_MARKERS` to avoid false-positive Hinglish classification on English addresses such as `"main gate"`.

---

## 4. Verification Results (Temporary Local PostgreSQL 18, `127.0.0.1:55432`)

- **Focused Checkpoint A (`pytest tests/test_ai_contracts_and_language.py -o addopts="" -v --tb=short`):** **`32 passed in 1.02s`** (`0 failed`, `0 skipped`; includes string-as-int/float/bool rejection, valid JSON `model_validate_json()`, and Greek, Hebrew, Thai, Myanmar + mixed-script fail-closed checks).
- **Full backend suite (`pytest -o addopts="" --tb=short` with `TEST_DATABASE_URL` set):** **`412 passed, 1 warning in 11.27s`** (`0 failed`, `0 skipped`; pre-existing non-blocking `StarletteDeprecationWarning`).
- **Import check:** **`IMPORTS OK 13`**.

---

## 5. Remaining for Phase 3.2 (NOT Started)
- **Checkpoint B:** `extractor.py`, `pii_gate.py` (incl. AES-256-GCM encrypted draft helper), security & encryption tests.
- **Checkpoint C:** `gemini_client.py` (`AIExtractor`, `FakeAIExtractor`, `GeminiStructuredExtractor`), `cost.py`, mocked provider & logging tests.
- **Checkpoint D:** Full backend regression suite on temp PG18, `alembic check`, `docs/PHASE_3_2_COMPLETED.md`.
