# Phase 3.2D — AI Foundation Finalization (Completed)

**Status:** **`COMPLETE`** (Phase 3.2 overall `COMPLETE`) · **Migrations Added:** **None** · **Live Gemini Calls:** **None**

## 1. Delivered Scope
- [backend/app/services/ai/factory.py](../backend/app/services/ai/factory.py) — `create_ai_extractor(settings, *, override=None, http_client=None, timeout_seconds=10.0, max_repair_retries=1) -> AIExtractor`
- [backend/app/services/ai/__init__.py](../backend/app/services/ai/__init__.py) — exports `create_ai_extractor` alongside all Checkpoint A/B/C symbols.
- [backend/tests/test_ai_foundation_integration.py](../backend/tests/test_ai_foundation_integration.py) — 3 integration tests verifying DI factory, `FakeAIExtractor` injection, fail-closed `build_safe_ai_input()` boundary, 10s total deadline, single repair attempt, and Decimal cost attribution (incl. `UNKNOWN_PRICING`).

## 2. Preserved Invariants
- Consumers depend strictly on the `AIExtractor` protocol, never directly on `GeminiStructuredExtractor`.
- Checkpoints A, B, and C implementations remain unchanged (including the module-level 10-second total extraction deadline docstring invariant in `gemini_client.py`).
- No raw customer message or caller-supplied `PIIGateResult`/`DeterministicExtractionResult` can bypass `build_safe_ai_input()`.
- Live production `GEMINI_MODEL` and pricing remain unhardcoded (`DEFAULT_PRICING_ASSUMPTIONS == ()`).

## 3. Verification
- `tests/test_ai_foundation_integration.py`: **3 passed** (included in full suite: **497 passed, 1 warning, 0 skipped** on temp PG18).
