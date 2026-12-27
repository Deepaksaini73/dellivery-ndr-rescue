"""Integration tests finalizing Phase 3.2D (AIExtractor DI & end-to-end safety boundary)."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from app.core.config import Settings
from app.services.ai import (
    AIExtractionResult,
    AIExtractor,
    AIIntent,
    AIProviderOutcome,
    CostStatus,
    CustomerSentiment,
    DetectedLanguage,
    FakeAIExtractor,
    GeminiConfigurationError,
    GeminiStructuredExtractor,
    ModelPricing,
    TokenUsage,
    build_safe_ai_input,
    compute_response_cost_inr,
    create_ai_extractor,
)


def _sample_result() -> AIExtractionResult:
    return AIExtractionResult(
        intent=AIIntent.REATTEMPT_REQUEST,
        confidence=0.9,
        language=DetectedLanguage.EN,
        language_confidence=0.95,
        sentiment=CustomerSentiment.NEUTRAL,
    )


def test_factory_builds_gemini_from_settings_and_supports_fake_injection() -> None:
    fake = FakeAIExtractor.valid(_sample_result(), usage=TokenUsage(input_tokens=100, output_tokens=50, total_tokens=150))
    injected = create_ai_extractor(Settings(gemini_api_key=None, gemini_model=None), override=fake)
    assert injected is fake
    assert isinstance(injected, AIExtractor)

    with pytest.raises(TypeError, match="AIExtractor"):
        create_ai_extractor(Settings(), override=object())  # type: ignore[arg-type]

    # Missing credentials fail safely without exposing secrets.
    with pytest.raises(GeminiConfigurationError, match="GEMINI_API_KEY"):
        create_ai_extractor(Settings(gemini_api_key=None, gemini_model="gemini-test-flash"))
    with pytest.raises(GeminiConfigurationError, match="GEMINI_MODEL"):
        create_ai_extractor(Settings(gemini_api_key="AIzaSyFAKE_KEY", gemini_model=None))

    # Production factory creates GeminiStructuredExtractor with locked temperature & <=10s deadline.
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="mocked")

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ext = create_ai_extractor(
                Settings(gemini_api_key="AIzaSyFAKE_KEY", gemini_model="gemini-test-flash"),
                http_client=client,
            )
            assert isinstance(ext, GeminiStructuredExtractor)
            assert isinstance(ext, AIExtractor)
            assert ext.model == "gemini-test-flash"

    asyncio.run(_run())


def test_end_to_end_ai_foundation_pipeline_blocks_pii_and_attributes_cost() -> None:
    pricing = ModelPricing(
        pricing_version="test-v1",
        model_pattern="gemini-test-flash",
        input_usd_per_1m_tokens=Decimal("0.30"),
        output_usd_per_1m_tokens=Decimal("2.50"),
        usd_to_inr=Decimal("84.00"),
    )
    fake = FakeAIExtractor.valid(
        _sample_result(),
        usage=TokenUsage(input_tokens=500, output_tokens=100, total_tokens=600),
    )

    async def _run() -> None:
        # 1. Raw PII is redacted through build_safe_ai_input() before entering AIExtractor.
        safe_input = build_safe_ai_input(
            text=(
                "Please deliver my parcel tomorrow evening, "
                "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, "
                "pincode 400001, call 9876543210, contact Rohan Mehta"
            ),
            ndr_reason_code="ADDRESS_ISSUE",
            attempt_no=1,
            payment_mode="COD",
            known_customer_name="Rohan Mehta",
        )
        resp = await fake.extract(safe_input)
        assert resp.outcome == AIProviderOutcome.OK
        assert resp.result is not None
        assert resp.result.intent == AIIntent.REATTEMPT_REQUEST

        sent_text = fake.seen_inputs[0].redacted_text
        for forbidden in ("9876543210", "Sample Tower", "Demo Park", "Mumbai", "400001", "Rohan", "Mehta"):
            assert forbidden not in sent_text
        assert "[PHONE]" in sent_text
        assert "[ADDRESS]" in sent_text
        assert "[CITY]" in sent_text
        assert "[PINCODE]" in sent_text
        assert "[NAME]" in sent_text

        # 2. Cost calculation works cleanly with Decimal arithmetic.
        cost = compute_response_cost_inr(
            response=resp,
            model="gemini-test-flash",
            pricing=pricing,
        )
        assert cost.status == CostStatus.COMPUTED
        assert cost.currency == "INR"
        assert cost.cost_inr == Decimal("0.0336")

        # 3. Unknown pricing stays honestly UNKNOWN_PRICING.
        unknown = compute_response_cost_inr(
            response=resp,
            model="gemini-unconfigured",
        )
        assert unknown.status == CostStatus.UNKNOWN_PRICING
        assert unknown.cost_inr is None

        # 4. Raw text cannot bypass SafeAIInput.
        with pytest.raises(TypeError, match="SafeAIInput"):
            await fake.extract("raw message 9876543210")  # type: ignore[arg-type]

        # 5. Ambiguous input fails closed before reaching AIExtractor.
        with pytest.raises(ValueError, match="input failed the PII gate"):
            build_safe_ai_input(
                text="House no 14B Green Lane please deliver tomorrow",
                ndr_reason_code="ADDRESS_ISSUE",
                attempt_no=1,
                payment_mode="COD",
            )
        assert fake.call_count == 1

    asyncio.run(_run())


def test_gemini_adapter_preserves_deadline_and_single_repair_via_factory() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": "{bad-json"}]}}],
                    "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 10, "totalTokenCount": 90},
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(_sample_result().model_dump(mode="json"))}]}}],
                "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 30, "totalTokenCount": 130},
            },
        )

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ext = create_ai_extractor(
                Settings(gemini_api_key="AIzaSyFAKE_KEY", gemini_model="gemini-test-flash"),
                http_client=client,
                timeout_seconds=10.0,
            )
            safe = build_safe_ai_input(
                text="Please deliver my parcel tomorrow evening",
                ndr_reason_code="FUTURE_DELIVERY_REQUESTED",
                attempt_no=1,
                payment_mode="COD",
            )
            resp = await ext.extract(safe)
            assert resp.outcome == AIProviderOutcome.OK
            assert resp.attempts == 2
            assert resp.usage == TokenUsage(input_tokens=180, output_tokens=40, total_tokens=220)
            assert calls == 2

    asyncio.run(_run())
