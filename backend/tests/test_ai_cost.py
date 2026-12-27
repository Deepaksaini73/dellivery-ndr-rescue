"""Deterministic offline tests for Phase 3.2 Checkpoint C (Decimal AI cost accounting)."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from app.services.ai import (
    AIExtractionResponse,
    AIProviderOutcome,
    CostStatus,
    DEFAULT_PRICING_ASSUMPTIONS,
    ModelPricing,
    TokenUsage,
    combine_token_usage,
    compute_response_cost_inr,
    compute_turn_cost_inr,
)


def _sample_pricing(model: str = "gemini-test-flash") -> ModelPricing:
    # Illustrative test pricing ONLY — not a live production rate claim.
    return ModelPricing(
        pricing_version="test-pricing-v1",
        model_pattern=model,
        input_usd_per_1m_tokens=Decimal("0.30"),
        output_usd_per_1m_tokens=Decimal("2.50"),
        usd_to_inr=Decimal("84.00"),
        currency="INR",
    )


def test_default_pricing_assumptions_empty_so_unknown_model_never_fabricates_cost() -> None:
    assert DEFAULT_PRICING_ASSUMPTIONS == ()
    usage = TokenUsage(input_tokens=500, output_tokens=150, total_tokens=650)
    res = compute_turn_cost_inr(
        usage=usage,
        model="gemini-unknown-model",
    )
    assert res.status == CostStatus.UNKNOWN_PRICING
    assert res.estimated_cost is None
    assert res.cost_inr is None
    assert res.pricing_version is None
    assert res.input_tokens == 500
    assert res.output_tokens == 150
    assert res.total_tokens == 650
    assert res.usage_is_reported is True


def test_decimal_cost_calculation_and_conversation_attribution() -> None:
    conv_id = uuid.uuid4()
    pricing = _sample_pricing()
    # (1000 * 0.30 / 1_000_000 + 200 * 2.50 / 1_000_000) * 84.00
    # = (0.0003 + 0.0005) * 84.00 = 0.0672 INR
    res = compute_turn_cost_inr(
        usage=TokenUsage(input_tokens=1000, output_tokens=200, total_tokens=1200),
        model="gemini-test-flash",
        pricing=pricing,
        conversation_id=conv_id,
    )
    assert res.status == CostStatus.COMPUTED
    assert res.provider == "gemini"
    assert res.model == "gemini-test-flash"
    assert res.conversation_id == str(conv_id)
    assert res.request_count == 1
    assert res.repair_attempt_count == 0
    assert res.currency == "INR"
    assert res.pricing_version == "test-pricing-v1"
    assert res.estimated_cost == Decimal("0.0672")
    assert res.cost_inr == Decimal("0.0672")
    assert res.usage_is_reported is True


def test_missing_token_usage_handled_honestly_without_fabrication() -> None:
    pricing = _sample_pricing()
    r_none = compute_turn_cost_inr(
        usage=None,
        model="gemini-test-flash",
        pricing=pricing,
    )
    assert r_none.status == CostStatus.MISSING_USAGE
    assert r_none.cost_inr is None
    assert r_none.estimated_cost is None
    assert r_none.input_tokens is None
    assert r_none.output_tokens is None
    assert r_none.total_tokens is None
    assert r_none.usage_is_reported is False

    # Missing output_tokens cannot fabricate total or cost.
    r_partial = compute_turn_cost_inr(
        usage=TokenUsage(input_tokens=250, output_tokens=None, total_tokens=None),
        model="gemini-test-flash",
        pricing=pricing,
    )
    assert r_partial.status == CostStatus.MISSING_USAGE
    assert r_partial.cost_inr is None
    assert r_partial.input_tokens == 250
    assert r_partial.output_tokens is None
    assert r_partial.total_tokens is None
    assert r_partial.usage_is_reported is True

    # Missing total_tokens is NOT fabricated even when input/output are present.
    r_no_tot = compute_turn_cost_inr(
        usage=TokenUsage(input_tokens=100, output_tokens=100, total_tokens=None),
        model="gemini-test-flash",
        pricing=pricing,
    )
    assert r_no_tot.status == CostStatus.COMPUTED
    assert r_no_tot.total_tokens is None
    assert r_no_tot.cost_inr == Decimal("0.0235")


def test_repair_usage_included_in_total_accounting_and_partial_repair_honest() -> None:
    pricing = _sample_pricing()
    combined = combine_token_usage(
        TokenUsage(input_tokens=500, output_tokens=100, total_tokens=600),
        TokenUsage(input_tokens=500, output_tokens=100, total_tokens=600),
    )
    assert combined == TokenUsage(input_tokens=1000, output_tokens=200, total_tokens=1200)
    resp = AIExtractionResponse(
        outcome=AIProviderOutcome.OK,
        usage=combined,
        attempts=2,
        latency_ms=42,
    )
    cost = compute_response_cost_inr(
        response=resp,
        model="gemini-test-flash",
        pricing=pricing,
    )
    assert cost.status == CostStatus.COMPUTED
    assert cost.request_count == 2
    assert cost.repair_attempt_count == 1
    assert cost.input_tokens == 1000
    assert cost.output_tokens == 200
    assert cost.total_tokens == 1200
    assert cost.cost_inr == Decimal("0.0672")

    # Partial missing usage across attempts returns None (never silently under-reports!).
    assert combine_token_usage(
        TokenUsage(input_tokens=100, output_tokens=20, total_tokens=120),
        None,
    ) is None


def test_pricing_rejects_float_bool_negative_and_non_finite() -> None:
    for bad_rate in (0.30, True, False, Decimal("-0.01"), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(ValueError):
            ModelPricing(
                pricing_version="v1",
                model_pattern="gemini-test-flash",
                input_usd_per_1m_tokens=bad_rate,  # type: ignore[arg-type]
                output_usd_per_1m_tokens=Decimal("1.0"),
                usd_to_inr=Decimal("84.0"),
            )

    with pytest.raises(ValueError):
        ModelPricing(
            pricing_version="v1",
            model_pattern="gemini-test-flash",
            input_usd_per_1m_tokens=Decimal("1.0"),
            output_usd_per_1m_tokens=Decimal("1.0"),
            usd_to_inr=Decimal("0"),
        )

    with pytest.raises(ValueError, match="exceed"):
        compute_turn_cost_inr(
            usage=None,
            model="gemini-test-flash",
            request_count=1,
            repair_attempt_count=2,
        )


def test_only_inr_currency_is_supported_and_consistent() -> None:
    from app.services.ai import TurnCostResult

    # Lowercase "inr" normalizes cleanly to "INR".
    ok_pricing = ModelPricing(
        pricing_version="v1",
        model_pattern="gemini-test-flash",
        input_usd_per_1m_tokens=Decimal("0.30"),
        output_usd_per_1m_tokens=Decimal("2.50"),
        usd_to_inr=Decimal("84.00"),
        currency="inr",  # type: ignore[arg-type]
    )
    assert ok_pricing.currency == "INR"
    res = compute_turn_cost_inr(
        usage=TokenUsage(input_tokens=1000, output_tokens=200, total_tokens=1200),
        model="gemini-test-flash",
        pricing=ok_pricing,
    )
    assert res.status == CostStatus.COMPUTED
    assert res.currency == "INR"
    assert res.estimated_cost == res.cost_inr == Decimal("0.0672")

    # Unsupported output currencies rejected on both ModelPricing and TurnCostResult.
    for bad_currency in ("USD", "EUR", "GBP", "JPY"):
        with pytest.raises(ValueError, match="INR"):
            ModelPricing(
                pricing_version="v1",
                model_pattern="gemini-test-flash",
                input_usd_per_1m_tokens=Decimal("0.30"),
                output_usd_per_1m_tokens=Decimal("2.50"),
                usd_to_inr=Decimal("84.00"),
                currency=bad_currency,  # type: ignore[arg-type]
            )
        with pytest.raises(ValueError):
            TurnCostResult(
                provider="gemini",
                model="gemini-test-flash",
                currency=bad_currency,  # type: ignore[arg-type]
                status=CostStatus.COMPUTED,
                estimated_cost=Decimal("0.0672"),
                cost_inr=Decimal("0.0672"),
                usage_is_reported=True,
            )
