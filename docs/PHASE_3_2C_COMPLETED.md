# Phase 3.2 — Checkpoint C: Gemini Structured Extractor & Cost Tracking (Completed)

**Status:** **`CHECKPOINT C COMPLETE (HARDENED, PENDING INDEPENDENT APPROVAL)`** · **Checkpoint D NOT STARTED** *(overall Phase 3.2 is IN PROGRESS, not complete)*  
**Dependencies Added:** **None** *(uses existing `httpx>=0.27.0`, installed `0.29.0`, and `pydantic 2.14.4`)*  
**Phase 0–2 & Checkpoints A–B Modifications:** **None**  
**Migrations Added:** **None** *(reuses existing `Message.token_cost_inr` `Numeric(10, 4)` and `Message.ai_meta_json` `JSONB`)*

---

## 1. Files Created & Modified

**Created:**
- [backend/app/services/ai/gemini_client.py](../backend/app/services/ai/gemini_client.py) — `GeminiConfigurationError`, `GeminiConfig`, `build_extraction_json_schema()`, `AIExtractor` protocol, `FakeAIExtractor`, `GeminiStructuredExtractor`.
- [backend/app/services/ai/cost.py](../backend/app/services/ai/cost.py) — `CostStatus`, `ModelPricing`, `DEFAULT_PRICING_ASSUMPTIONS`, `TurnCostResult`, `combine_token_usage()`, `compute_turn_cost_inr()`, `compute_response_cost_inr()`.
- [backend/tests/test_gemini_client.py](../backend/tests/test_gemini_client.py) — 31 deterministic mocked provider tests.
- [backend/tests/test_ai_cost.py](../backend/tests/test_ai_cost.py) — 6 deterministic Decimal cost-accounting tests.
- [docs/PHASE_3_2C_COMPLETED.md](PHASE_3_2C_COMPLETED.md) (this document).

**Modified:**
- [backend/app/services/ai/__init__.py](../backend/app/services/ai/__init__.py) — exports 36 public symbols (`__all__`).
- [.env.example](../.env.example) & [backend/.env.example](../backend/.env.example) — clarified Gemini configuration comments (placeholders only; no secrets or hardcoded production model ID).
- [PROJECT_STATUS.md](../PROJECT_STATUS.md) — marks Checkpoints A, B & C complete (pending independent approval) and Checkpoint D `NOT STARTED`.

---

## 2. Provider Architecture & Structured-Output Contract

- **`AIExtractor` (`@runtime_checkable` `Protocol`):** accepts **only** `SafeAIInput` (enforced both statically and via runtime `TypeError` guard) and returns `AIExtractionResponse`. Accepts no raw customer messages, TMS keys, DB sessions, write tools, or caller-supplied system instructions.
- **`FakeAIExtractor`:** zero-network, deterministic test double supporting queued `AIExtractionResult`, `(AIExtractionResult, TokenUsage | None)`, or typed error `AIExtractionResponse` instances (`FakeAIExtractor.valid()`, `FakeAIExtractor.error()`).
- **`GeminiStructuredExtractor`:**
  - Uses `httpx.AsyncClient` directly against Gemini REST `POST /v1beta/models/{model}:generateContent` (zero `google-genai` SDK dependency, zero hidden retries).
  - Sends API key strictly via **`x-goog-api-key`** header (never URL query string); disables redirects (`follow_redirects=False`).
  - `GeminiConfig` coerces `Settings.gemini_api_key` (`str | None`) into `SecretStr` (`repr=False`) without modifying `backend/app/core/config.py`.
  - Validates `model` (`^[A-Za-z0-9._-]+$`, no `..`) and restricts `base_url` strictly to `https://generativelanguage.googleapis.com` (default HTTPS port `443` only; rejects arbitrary hostnames, subdomains, IP literals, non-443 ports, URL credentials, query strings, fragments, paths, backslashes, and control characters).
  - **Does NOT hardcode a production model ID** — `model` must be supplied explicitly.
  - Stateless single-turn requests (`len(contents) == 1`) with built-in non-overridable system instruction treating customer text strictly as untrusted data.
  - `generationConfig`: `temperature: 0.0` (locked), `responseMimeType: "application/json"`, `responseJsonSchema: build_extraction_json_schema()` (from `AIExtractionResult.model_json_schema()`).
  - **Zero** `tools`, `toolConfig`, browsing, or function calling.
  - **Shared total deadline (`<= 10.0s`):** `GeminiConfig.timeout_seconds` is capped at `10.0`. `extract()` computes a single monotonic deadline and passes only the remaining time into each HTTP request; if remaining time expires before repair, no second network call is started and `attempts` stays `1`.
  - **Streaming bounded response reading:** reads via `client.stream("POST", ...)` + `aiter_bytes()` (plus fast `Content-Length` check when present). Stops immediately and closes the response if `max_response_bytes` (`65_536` default; exact boundary accepted, `max_response_bytes + 1` rejected) is exceeded — never buffers or parses an oversized response and never triggers repair. Response resources are closed on success, oversized response, parse failure, timeout, and cancellation.
  - Validates every candidate JSON string strictly with `json.loads` (must be JSON object) + `AIExtractionResult.model_validate_json()`.

### Targeted Review Corrections Applied
1. **10-second total extraction deadline (`gemini_client.py`):** capped `timeout_seconds` to `(0, 10]`, enforced one shared monotonic deadline across initial + optional repair request, skipped repair when remaining time `<= 0` without incrementing `attempts`, preserved cancellation propagation, and kept zero retries for timeout/connection/auth/rate-limit/provider errors.
2. **Restricted Gemini destination (`gemini_client.py`):** pinned `base_url` strictly to `https://generativelanguage.googleapis.com` (rejecting arbitrary hosts, subdomains, IPs, non-443 ports, credentials, queries, fragments, paths, backslashes, and control characters); `MockTransport` tests operate against the official origin with zero production bypass.
3. **Incremental streaming size limit (`gemini_client.py`):** replaced buffered `client.post()` with `client.stream()` + incremental `aiter_bytes()` limit check (`== max_response_bytes` accepted; `> max_response_bytes` aborted immediately without reading remaining chunks or repairing) with guaranteed response close on all paths.
4. **Unambiguous INR currency (`cost.py`):** enforced `currency: Literal["INR"] = "INR"` on both `ModelPricing` (normalizing lowercase `"inr"`) and `TurnCostResult`, rejecting `"USD"` and all other non-`"INR"` currencies so no `COMPUTED` result can carry a mismatched currency label.

---

## 3. Bounded Retry & Repair Policy

- **Valid response:** `attempts=1`, zero repair.
- **Invalid JSON / non-object JSON / schema validation failure in candidate text:** **at most 1 repair attempt** (`max_repair_retries` hard-capped `<= 1`), using the exact same `temperature=0.0`, JSON schema, zero-tools, stateless request contract.
  - Repair sends **only** the redacted `SafeAIInput` plus static, allowlisted schema field/type error codes (`unexpected_field` for any extra key name) — **never** raw text and **never** unvalidated prior model output.
- **Zero retries** on: `401`/`403` (`AUTH_OR_CONFIG_ERROR`), `429` (`RATE_LIMITED`), `408`/`504`/timeout (`TIMEOUT`), `5xx` and other `4xx` (`PROVIDER_ERROR`), `httpx.RequestError`/connection errors (`PROVIDER_ERROR`), oversized bodies, or invalid outer HTTP envelopes (`MALFORMED_RESPONSE`).
- **Repair failure:** returns sanitized typed error with `attempts=2` and never makes a 3rd attempt.
- **`asyncio.CancelledError`:** propagated cleanly.

---

## 4. Cost Accounting Methodology (`cost.py`)

- Pure **`Decimal`** arithmetic (rejects `float`, `bool`, negative, `NaN`, `Infinity`); quantized to **`0.0001`** (`ROUND_HALF_UP`) matching `Message.token_cost_inr` (`Numeric(10, 4)`).
- Tracks: `provider`, `model`, `conversation_id` (opaque ID/UUID only — zero PII), `input_tokens`, `output_tokens`, `total_tokens`, `request_count`, `repair_attempt_count`, `estimated_cost`, `cost_inr`, `currency`, `pricing_version`, `status`, and `usage_is_reported`.
- **`DEFAULT_PRICING_ASSUMPTIONS` is intentionally empty (`()`)**: unknown/unconfigured models return `status=UNKNOWN_PRICING` with `estimated_cost=None`, `cost_inr=None`, `pricing_version=None` — never fabricated costs.
- **Missing token usage:** returns `status=MISSING_USAGE` with `cost_inr=None`; never invents `total_tokens` from `input + output` when omitted.
- **Repair usage:** `combine_token_usage()` sums both attempts strictly when both report that field; if either attempt omits usage, returns `None` (`MISSING_USAGE`) rather than silently under-reporting partial turn cost.
- **Illustrative formula (test rates ONLY — not live production pricing):**
  - Example: `input_tokens=1000`, `output_tokens=200`, `input_usd_per_1m=0.30`, `output_usd_per_1m=2.50`, `usd_to_inr=84.00`
  - `((1000 × 0.30 / 1,000,000) + (200 × 2.50 / 1,000,000)) × 84.00 = ₹0.0672` per turn.
  - **Comparison vs ₹10 per-rescued-shipment target:** Once live Gemini pricing and real pilot turn counts are verified, Phase 3.3+ will sum `Message.token_cost_inr` across all turns per rescued shipment (alongside messaging and infra costs) and compare the actual end-to-end total against **₹10/rescue**.

---

## 5. Security Boundaries

- `GeminiStructuredExtractor` never logs prompts, `redacted_text`, `recent_redacted_turns`, API keys, raw provider response bodies, or raw exception messages. Logs contain strictly static metadata (`provider`, `model`, `outcome`, `attempts`, `repair_attempts`, `error_code`, `latency_ms`, token counts).
- `_summarize_validation_error()` maps any unknown/extra JSON key name to `unexpected_field` and validates error types against `^[a-z0-9_]{1,48}$`, preventing model-generated PII in extra keys from reaching `error_code`, logs, or repair prompts.
- `GeminiConfig` stores `api_key` as `SecretStr(repr=False)` and fails safely in `from_settings()` without echoing secret values.

---

## 6. Verification Results (Temporary Local PostgreSQL 18, `127.0.0.1:55432`)

Cluster was stopped and deleted after the run. Zero live Gemini, TMS, or Supabase calls were made.

- **Import & dependency check:** `EXPORTS: 36`, `HTTPX: 0.29.0`, `PYDANTIC: 2.14.4`, `IMPORTS_OK`
- **Focused Gemini tests (`tests/test_gemini_client.py`):** **`31 passed in 1.85s`** (`0 failed`, `0 skipped`)
- **Focused cost tests (`tests/test_ai_cost.py`):** **`6 passed in 1.05s`** (`0 failed`, `0 skipped`)
- **Checkpoint A & B regressions (`test_ai_contracts_and_language.py`, `test_ai_extractor_and_pii_gate.py`):** **`63 passed in 1.48s`** (`0 failed`, `0 skipped`)
- **`alembic upgrade head` (`0001 → 0002 → 0003 → 0004`) & `alembic check`:** **`No new upgrade operations detected.`**
- **Phase 2 regression tests w/ PG18 (`test_rules.py`, `test_crypto_and_hashing.py`, `test_suppression_and_outbox.py`):** **`90 passed in 3.79s`** (`0 failed`, `0 skipped`)
- **Full backend suite w/ PG18 (`pytest -o addopts="" --tb=short`):** **`480 passed, 1 warning in 13.48s`** (`0 failed`, `0 skipped`; pre-existing non-blocking `StarletteDeprecationWarning`)
- **Not installed:** `ruff` and `mypy` are not installed in `backend/.venv`.

---

## 7. Known Limitations & Unresolved Decisions

1. **Unresolved production `GEMINI_MODEL` ID:** Must be selected and configured via `GEMINI_MODEL` before any live calls.
2. **Unresolved live pricing:** `DEFAULT_PRICING_ASSUMPTIONS` is intentionally empty until official live Flash-tier pricing and USD/INR rate policy are confirmed.
3. **Unresolved provider privacy/retention terms:** Confirm zero-training / paid-tier privacy terms and verify Gemini REST `responseJsonSchema` compatibility against the selected live model ID before enabling live traffic.
4. **In-memory metrics only in Checkpoint C:** Persistence to `Message.token_cost_inr` / `ai_meta_json` happens in Phase 3.3 (`ConversationOrchestrator`), not here.
5. **No live Gemini smoke test executed:** All tests use deterministic `httpx.MockTransport` and `FakeAIExtractor`.
6. **Checkpoints not yet approved:** Checkpoints A, B, and C await independent approval; **Checkpoint D has NOT started**.
