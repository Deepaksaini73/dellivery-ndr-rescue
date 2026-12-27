# Phase 3.2 — AI Foundation Implementation Plan

**Status:** **PLAN ONLY — Awaiting Review & Approval (Zero Application Code Written)**  
**Design Basis:** [docs/PHASE_3_1_DESIGN.md](PHASE_3_1_DESIGN.md) (Section 11, consolidated `3.2 — AI Foundation`)  
**Scope:** Strictly `backend/app/services/ai/` (`__init__.py`, `contracts.py`, `language.py`, `extractor.py`, `pii_gate.py`, `gemini_client.py`, `cost.py`) + focused offline unit tests. Zero `ConversationOrchestrator`, `RecoveryPolicyPlanner`, response templates, workers, API routes, dashboard changes, migrations, TMS calls, or live Gemini calls.

---

## 1. Repository Inspection Findings & Compatibility Notes

Inspected existing repository modules directly before planning:

### 1.1 Existing Interfaces to Reuse Verbatim
| Module | Exact Verified Interface | Reuse in Phase 3.2 |
| --- | --- | --- |
| [crypto.py](../backend/app/core/crypto.py) | `PIIEnvelopeCipher.encrypt(plaintext: str, *, aad: str | bytes | None = None) -> str`, `.decrypt(envelope: str, *, aad: str | bytes | None = None) -> str`, `CryptoError` | Encrypted address draft helper in `pii_gate.py` using exact AAD `f"{tenant_id}:collected_data.<field>"` (zero second cipher!) |
| [hashing.py](../backend/app/core/hashing.py) | `canonical_payload_json()`, `compute_payload_hash()`, `is_valid_sha256_hex()` | Reused unchanged (available for safe hash references without logging plaintext) |
| [read_models.py](../backend/app/services/tms/read_models.py) | `validate_pincode(pincode: str) -> str` (ASCII 6-digit regex `^[0-9]{6}$`) | Local 6-digit format check in `extractor.py` (never calls TMS!) |
| [address.py](../backend/app/services/rules/address.py) | `MAX_LINE1_LENGTH=256`, `MAX_LANDMARK_LENGTH=128`, `MAX_CITY_LENGTH=100`, `validate_address_fields(...)` | Length/control-character bounds reused in `extractor.py` (without duplicating serviceability rules) |
| [policy.py](../backend/app/services/rules/policy.py) | `classify_stop_intent(text: str | None) -> StopDetectionResult` | Reused unchanged; Phase 3.2 **never** weakens or replaces Phase 2 STOP classification |
| [conversation.py](../backend/app/models/conversation.py) | `ConversationState.collected_data` (`JSONB | None`), `Message.body_raw`, `body_redacted`, `language`, `ai_meta_json`, `token_cost_inr` | Target storage shapes for Phase 3.3 (zero schema changes/migrations needed!) |
| [config.py](../backend/app/core/config.py) | `Settings.gemini_api_key: str | None = None`, `Settings.gemini_model: str | None = None` | Configuration convention for `GeminiStructuredExtractor` |
| [logging.py](../backend/app/core/logging.py) | `JsonLogFormatter`, `scrub_text()`, `REDACTED_KEYS` (includes `gemini_api_key`, `api_key`, `phone`, `customer_name`, `name`, `address`, `landmark`, `body_raw`) | Structured zero-PII operational logging |
| [requirements.txt](../backend/requirements.txt) | `fastapi`, `pydantic>=2.9.0`, `pydantic-settings`, `httpx>=0.27.0`, `cryptography>=43.0.0` | **No `google-genai` SDK installed** |

### 1.2 Compatibility Differences Found (Zero Silent Changes to Phase 0–2)
1. **`Settings.gemini_api_key` is `str | None` (not `SecretStr | None`):** Unlike `pii_encryption_key` / `phone_hmac_pepper`, `config.py` currently types `gemini_api_key: str | None = None`. **Plan:** Do **not** modify `config.py` without approval. Inside `GeminiConfig`, accept `SecretStr | str` and coerce internally to `SecretStr` (`repr=False`) so the API key is never exposed in `repr()`, logs, or exceptions.
2. **No `google-genai` dependency in `requirements.txt`:** `httpx>=0.27.0,<1.0.0` is already a core dependency. **Plan:** Implement `GeminiStructuredExtractor` directly over Gemini's official REST `generateContent` endpoint using `httpx.AsyncClient` and the **`x-goog-api-key` header** (never putting the key in the URL query string!). This adds **zero** new dependencies and supports deterministic `httpx.MockTransport` unit tests.
3. **Existing `PHASE_3_1_DESIGN.md` note on `extractor.py`:** `PHASE_3_1_DESIGN.md` lists `extractor.py` for deterministic local field extraction and `gemini_client.py` for `AIExtractor` protocol + `GeminiStructuredExtractor` + `FakeAIExtractor`. Keeping `AIExtractor` and `FakeAIExtractor` in `gemini_client.py` (re-exported from `services/ai/__init__.py`) keeps deterministic extraction cleanly isolated from async AI client logic.
4. **No `config.py` pricing variables:** Pricing constants (`GEMINI_MODEL_PRICING_INR_PER_1M`) will live as explicit, versioned, injectable configuration objects in `cost.py` (no undocumented magic numbers, zero `config.py` edits).
5. **No `pytest-asyncio` plugin in `pyproject.toml`:** Existing tests execute async functions with `asyncio.run(...)` (`anyio-4.16.0` is installed). New tests will follow the exact repository convention (`asyncio.run(...)`).

---

## 2. Proposed Module Layout & Responsibilities

```text
backend/app/services/ai/
├── __init__.py        # Clean public exports only
├── contracts.py       # Strict, versioned, immutable Pydantic v2 AI contracts
├── language.py        # Per-turn language detector (en|hi|hinglish|ta|unknown)
├── extractor.py       # Deterministic local field extractor (pincode, line1, landmark, city, abuse)
├── pii_gate.py        # Fail-closed PII gate, redactor & AES-256-GCM encrypted draft helper
├── gemini_client.py   # AIExtractor protocol, FakeAIExtractor, GeminiStructuredExtractor (REST via httpx)
└── cost.py            # Explicit versioned INR turn-cost calculator (no fabricated token counts)
```

### 2.1 `contracts.py`
Strict `ConfigDict(extra="forbid", frozen=True)` models matching `docs/PHASE_3_1_DESIGN.md` verbatim:
- **`AIIntent(StrEnum)`:** Exact 13 approved values (`REATTEMPT_REQUEST`, `AVAILABILITY_CONFIRM`, `ADDRESS_CORRECTION`, `PREPAID_CONVERSION`, `REFUSAL_RTO`, `NEVER_ORDERED`, `WRONG_CUSTOMER_OR_ORDER`, `OPT_OUT_REQUEST`, `DISCOUNT_OR_REFUND_REQUEST`, `ABUSE_OR_HOSTILE`, `OFF_TOPIC_REDIRECT`, `SHIPMENT_QUESTION`, `UNCLEAR_OR_AMBIGUOUS`). Zero invented intents.
- **`DetectedLanguage(StrEnum)`:** `en`, `hi`, `hinglish`, `ta`, `unknown`.
- **`CustomerSentiment(StrEnum)`:** `positive`, `neutral`, `frustrated`, `abusive`, `unknown`.
- **`ExtractedNonPIIEntities(BaseModel)`:** `day_offset` (`0..30`), `requested_date_iso` (`YYYY-MM-DD`), `slot` (`morning|afternoon|evening`), `payment_preference` (`prepaid|cod`), `confirmed_action`, `has_address_details_in_turn`, `has_landmark_in_turn`, `has_pincode_in_turn`, `explicitly_denies_order`, `requests_human`.
- **`AIExtractionResult(BaseModel)`:** `schema_version: Literal["1.0"] = "1.0"`, `intent`, `secondary_intent`, `confidence: float [0.0, 1.0]`, `language`, `language_confidence: float [0.0, 1.0]`, `unsupported_language_detected: bool`, `sentiment`, `entities`, `missing_fields: tuple[str, ...]`, `is_ambiguous: bool`, `ambiguity_reason_code: str | None`.
- **`SafeAIInput(BaseModel)`:** Redacted turn text (`redacted_text`, `repr=False`), `detected_language`, `ndr_reason_code`, `attempt_no`, `payment_mode`, boolean `collected_flags` (`has_line1`, `has_landmark`, `has_pincode`, `has_city`), `recent_redacted_turns: tuple[str, ...]` (max 6, `repr=False`). **Structurally excludes** raw phone, customer name, raw address, `city`, `pincode`, `body_raw`, and `tms_api_key`.
- **`AIProviderOutcome(StrEnum)`** & **`AIExtractionResponse(BaseModel)`:** Typed wrapper returned by `AIExtractor` distinguishing `OK`, `SCHEMA_INVALID`, `TIMEOUT`, `RATE_LIMITED`, `PROVIDER_ERROR`, `AUTH_OR_CONFIG_ERROR`, and `MALFORMED_RESPONSE`, carrying `result: AIExtractionResult | None`, `usage: TokenUsage | None`, `attempts: int`, `error_code: str | None`, `latency_ms: int` (zero raw provider bodies!).
- **`TokenUsage(BaseModel)`:** `input_tokens: int | None`, `output_tokens: int | None`, `total_tokens: int | None` (never invented when absent!).
- **`LanguageDetectionResult`**, **`DeterministicExtractionResult`**, **`PIIGateOutcome`** (`SAFE_TO_SEND` | `AMBIGUOUS_FAIL_CLOSED`), **`PIIGateResult`**.

### 2.2 `language.py`
- `detect_language(text: str | None) -> LanguageDetectionResult`
- Rules:
  1. Empty / whitespace / punctuation-only / digits-only → `unknown`, `confidence=0.0`, `is_ambiguous=True`, `fail_closed=True`.
  2. Tamil Unicode (`U+0B80–U+0BFF`) → `ta`, `fail_closed=True`, `reason_code="tamil_script_detected"` *(never claims reliable Tamil understanding without eval data!)*.
  3. Other unsupported non-Latin scripts (Bengali, Telugu, Kannada, Malayalam, Arabic, Cyrillic, CJK, etc.) → `unknown`, `fail_closed=True`, `reason_code="unsupported_script"`.
  4. Devanagari (`U+0900–U+097F`) → `hi` (mixed Devanagari + Latin flagged with lower confidence / `is_mixed=True`).
  5. Romanized Tamil curated markers (e.g., `vanakkam`, `vendaam`, `vendam`, `anuppunga`, `kudunga`, `naalaiku`, `seri`, `illa`) → `ta`, `is_ambiguous=True`, `fail_closed=True`, `reason_code="romanized_tamil_detected"` *(conservative fail-closed!)*.
  6. Hinglish curated lexical markers (e.g., `kal`, `aaj`, `subah`, `shaam`, `dopahar`, `bhejo`, `karo`, `nahi`, `mera`, `mere`, `ghare`, `gali`, `paas`, `paisa`, `cash`, `abhi`, `baad`, `mat`, `chahiye`) → `hinglish`.
  7. Conservative English heuristics (ASCII Latin + common English words) → `en`.
  8. Very short (1–2 non-marker tokens) or ambiguous mixed Latin text → `unknown`, `is_ambiguous=True`, `fail_closed=True`.
- Never accepts city, customer name, or shipment metadata.

### 2.3 `extractor.py`
- `extract_deterministic_fields(text: str | None, *, known_cities: frozenset[str] | None = None) -> DeterministicExtractionResult`
- Extracts locally (zero TMS calls, zero Gemini calls, zero DB writes):
  - **Pincode:** Distinguishes valid 6-digit ASCII candidates (using `validate_pincode()`) from 5-digit traps (`must_reject_five_digit_pincode=True`, stored separately as `invalid_pincode_candidates`). Avoids treating 10-digit phone numbers, order IDs, or currency amounts as pincodes; marks `serviceability_verified=False` always.
  - **Address line (`line1`):** Extracts strictly labeled patterns (`house no`, `flat`, `apt`, `plot`, `door`, `block`, `sector`, `road`, `street`, `lane`, `colony`, `nagar`, `society`, etc.) bounded by `MAX_LINE1_LENGTH`; marks ambiguous address-like strings without claiming certainty.
  - **Landmark:** Extracts strictly labeled patterns (`landmark`, `near`, `opp`, `opposite`, `behind`, `beside`, `next to`, `ke paas`, `ke samne`, `ke piche`) bounded by `MAX_LANDMARK_LENGTH`.
  - **City:** Matches only against an explicit curated allowlist of Indian pilot/common city names (injectable `known_cities`) or labeled `city: <val>` patterns — avoids misclassifying random capitalized words.
  - **Abuse indicators:** Conservative curated profanity/hostility cues returning `abuse_detected: bool` + static `reason_code` (never echoes matched text).
  - Marks `is_ambiguous=True` when extraction is partial, conflicting, or multiple competing pincodes/addresses appear.
  - All extracted sensitive string fields use `Field(repr=False)`.

### 2.4 `pii_gate.py`
- `evaluate_pii_gate(text: str | None, *, extraction: DeterministicExtractionResult | None = None, known_customer_name: str | None = None) -> PIIGateResult`
- **Fail-closed security boundary** (regex is a helper, **not** a guarantee!):
  1. Empty/non-string/control-char text → `AMBIGUOUS_FAIL_CLOSED`.
  2. Runs local `extract_deterministic_fields()` (if not supplied).
  3. Redacts in deterministic order using explicit placeholders: `[PHONE]`, `[NAME]`, `[ADDRESS]`, `[PINCODE]`, `[CITY]`.
  4. **Default exclusion:** Any detected `city` or `pincode` (and 5-digit pincode candidate) is **replaced with `[CITY]` / `[PINCODE]`** — excluded from `SafeAIInput` by default!
  5. **Fail-closed triggers (`AMBIGUOUS_FAIL_CLOSED`, `safe_ai_input_allowed=False`):**
     - Residual digits pattern resembling unredacted phone/pincode/house number after masking (e.g., spaced/obfuscated digits, Devanagari/Tamil numerals, spelled-out digits).
     - Unclassifiable address-like text (e.g., comma-separated multi-segment location phrase where labeled extraction missed part of it).
     - Self-introduction name patterns (`my name is ...`, `mera naam ...`, `i am ...`) where full span isn't confidently masked.
     - Tamil / unsupported script or Romanized-Tamil text (aligned with Phase 2.3/3.1 fail-closed policy!).
     - Ambiguous extraction flagged by `extractor.py`.
  6. Only when zero fail-closed triggers fire does it return `SAFE_TO_SEND` with redacted text (`repr=False`) and zero raw PII.
- **Encrypted draft helper (reusing `PIIEnvelopeCipher`):**
  - `build_encrypted_draft_updates(*, cipher: PIIEnvelopeCipher, tenant_id: UUID, extraction: DeterministicExtractionResult) -> dict[str, Any]`
  - `decrypt_draft_field(*, cipher: PIIEnvelopeCipher, tenant_id: UUID, field_name: str, envelope: str) -> str`
  - Uses exact AAD **`f"{tenant_id}:collected_data.{field_name}"`** for `line1_enc` / `landmark_enc` (never plaintext address lines/landmarks in `collected_data`, zero second crypto implementation, raises/returns safe `CryptoError` without echoing ciphertext or plaintext!).

### 2.5 `gemini_client.py`
- **`AIExtractor(Protocol)`:** `async def extract(self, safe_input: SafeAIInput) -> AIExtractionResponse: ...`
- **`FakeAIExtractor`:** Deterministic in-memory test adapter (zero network!) supporting queued valid `AIExtractionResult`s, invalid JSON/schema simulation, `TIMEOUT`, `RATE_LIMITED`, `PROVIDER_ERROR`, `AUTH_OR_CONFIG_ERROR`, and `TokenUsage` simulation.
- **`GeminiConfig(BaseModel)`:** `api_key: SecretStr`, `model: str`, `base_url: str = "https://generativelanguage.googleapis.com"`, `timeout_seconds: float = 10.0`, `max_repair_retries: int = 1` (hard-capped `le=1`), `temperature: float = 0.0`. `from_settings(settings)` fails safely (`GeminiConfigurationError`) if `gemini_api_key` or `gemini_model` is missing/blank.
- **`GeminiStructuredExtractor`:**
  - Uses `httpx.AsyncClient` with `follow_redirects=False`, `timeout=10.0s`, and **`x-goog-api-key`** header (never in URL query string!).
  - Sends `generationConfig: {"temperature": 0.0, "responseMimeType": "application/json", "responseJsonSchema": ...}` with **zero tools / function calling**.
  - Parses provider JSON → validates output strictly via `AIExtractionResult.model_validate(...)`.
  - **At most 1 bounded repair retry** strictly for invalid JSON / schema validation failures (`attempts <= 2`).
  - **Zero automatic retries** on HTTP `401`/`403` (`AUTH_OR_CONFIG_ERROR`), `429` (`RATE_LIMITED`), `5xx` (`PROVIDER_ERROR`), or timeout (`TIMEOUT`) — returns typed safe `AIExtractionResponse` for Phase 3.3 fallback handling!
  - **Zero prompt text, zero redacted customer text, zero API keys, and zero raw upstream response bodies** in logs, exceptions, or returned error codes.

### 2.6 `cost.py`
- **`ModelPricing(BaseModel)`:** `pricing_version: str`, `model_pattern: str`, `input_usd_per_1m_tokens: Decimal`, `output_usd_per_1m_tokens: Decimal`, `usd_to_inr: Decimal` (all validated finite `>= 0`; `usd_to_inr > 0`).
- **`DEFAULT_PRICING_ASSUMPTIONS`:** Explicitly marked **placeholder / unverified assumptions** (documented with `pricing_version="2026-12-placeholder-v1"` — never claiming ₹10/rescue benchmark is met without measured production data!).
- **`TurnCostResult(BaseModel)`:** `cost_inr: Decimal | None` (quantized to `0.0001` matching `Message.token_cost_inr: Numeric(10, 4)`), `status` (`COMPUTED` | `MISSING_USAGE` | `UNKNOWN_PRICING`), `pricing_version`, `input_tokens`, `output_tokens`.
- `compute_turn_cost_inr(*, usage: TokenUsage | None, model: str, pricing: ModelPricing | None = None) -> TurnCostResult` — never invents missing token counts; handles zero tokens cleanly; rejects invalid negative/non-finite pricing.

---

## 3. Data Flow & Security Boundaries

```text
raw customer text (never logged / never passed to Gemini)
  ├── detect_language(text)            -> LanguageDetectionResult (Tamil/unknown fail closed)
  ├── extract_deterministic_fields()   -> DeterministicExtractionResult (local only; no TMS/LLM)
  │     └── build_encrypted_draft_updates(PIIEnvelopeCipher, aad="{tenant_id}:collected_data.<field>")
  └── evaluate_pii_gate(text, ext)     -> PIIGateResult
        ├── AMBIGUOUS_FAIL_CLOSED      -> Gemini SKIPPED completely (zero external call)
        └── SAFE_TO_SEND               -> SafeAIInput (placeholders only; no city/pincode/phone/name/addr)
                                            └── AIExtractor.extract() (GeminiStructuredExtractor | FakeAIExtractor)
                                                  └── AIExtractionResponse (strict AIExtractionResult + TokenUsage)
                                                        └── compute_turn_cost_inr() -> TurnCostResult
```

---

## 4. Checkpoints & Test Strategy

- **Checkpoint A:** `contracts.py`, `language.py`, `tests/test_ai_contracts_and_language.py`
  - Strict validation (valid, missing, extra fields, wrong types, confidence bounds, frozen mutation, `schema_version`), EN/HI/Hinglish/TA/Romanized-Tamil/mixed/short/empty/unsupported-script/ambiguous language cases.
- **Checkpoint B:** `extractor.py`, `pii_gate.py` (+ encrypted draft helper), `tests/test_ai_extractor_and_pii_gate.py`
  - 6-digit vs 5-digit pincode trap, labeled house/landmark/city extraction, abuse flags, ambiguous address-like text, Unicode/mixed language, phone/name/address/landmark redaction, `city`/`pincode` exclusion, transliteration uncertainty fail-closed, `SafeAIInput` PII-absence assertions, AES-256-GCM round-trip/wrong-AAD/corrupt-ciphertext tests, log-capture leak checks.
- **Checkpoint C:** `gemini_client.py` (`AIExtractor`, `FakeAIExtractor`, `GeminiStructuredExtractor`), `cost.py`, `tests/test_ai_gemini_and_cost.py`
  - Valid structured response, invalid JSON, schema mismatch, max-1 repair retry enforced, timeout, `429`, `5xx`, auth/config error, malformed provider response, missing credentials fail safely, zero prompt/body/API-key leakage in logs via `caplog` + `JsonLogFormatter`, cost calc (exact, missing usage, zero tokens, invalid pricing, `0.0001` rounding).
- **Checkpoint D:** Full verification — run targeted Phase 3.2 suites + full existing backend suite (380+ tests on temporary PostgreSQL 18 via `TEST_DATABASE_URL`, confirming 0 skipped), `alembic check` unchanged, import checks, create `docs/PHASE_3_2_COMPLETED.md`, update `PROJECT_STATUS.md`, and **STOP before Phase 3.3**.

---

## 5. Unresolved Items (To Confirm or Carry Forward)
- Confirm exact `GEMINI_MODEL` ID, live pricing table, and paid-tier/zero-training privacy terms before any live Gemini testing.
- Confirm whether `Settings.gemini_api_key` in `config.py` should later be changed from `str | None` to `SecretStr | None` (left untouched here to respect Phase 0–2 preservation).
- Tamil & Romanized Tamil understanding remain conservatively fail-closed until empirical evaluation data validates coverage.
