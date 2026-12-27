"""Explicit, versioned Decimal cost accounting for Phase 3.2 AI extraction.

Design invariants:
    - Pure Decimal arithmetic only (binary floats are rejected on pricing inputs).
    - Never fabricates missing token counts or unknown model pricing.
    - Separates actual provider-reported usage (``input_tokens``, ``output_tokens``,
      ``total_tokens``, ``usage_is_reported``) from estimated monetary cost.
    - Quantizes INR estimates to ``0.0001`` matching ``Message.token_cost_inr``
      (``Numeric(10, 4)``) without requiring any database migration.
    - ``DEFAULT_PRICING_ASSUMPTIONS`` is intentionally empty so unverified
      hardcoded rates are never silently treated as real production pricing.
    - Zero logging of prompts, raw customer text, PII, API keys, or response bodies.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.ai.contracts import AIExtractionResponse, TokenUsage

_ONE_MILLION = Decimal("1000000")
_COST_QUANTUM = Decimal("0.0001")


class CostStatus(StrEnum):
    """Outcome of attempting to compute an estimated turn cost."""

    COMPUTED = "COMPUTED"
    MISSING_USAGE = "MISSING_USAGE"
    UNKNOWN_PRICING = "UNKNOWN_PRICING"


def _parse_strict_decimal(value: Any, *, label: str, allow_zero: bool) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError(f"{label} must be a Decimal, int, or decimal string (not bool or float).")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, str)):
        try:
            dec = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"{label} must be a valid finite decimal value.") from exc
    else:
        raise ValueError(f"{label} must be a Decimal, int, or decimal string.")
    if not dec.is_finite():
        raise ValueError(f"{label} must be finite.")
    if allow_zero:
        if dec < 0:
            raise ValueError(f"{label} must be non-negative.")
    else:
        if dec <= 0:
            raise ValueError(f"{label} must be greater than zero.")
    return dec


class ModelPricing(BaseModel):
    """Configurable, versioned unit pricing for a single provider model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pricing_version: str = Field(min_length=1, max_length=64)
    model_pattern: str = Field(min_length=1, max_length=128)
    input_usd_per_1m_tokens: Decimal
    output_usd_per_1m_tokens: Decimal
    usd_to_inr: Decimal
    currency: Literal["INR"] = "INR"

    @field_validator("input_usd_per_1m_tokens", "output_usd_per_1m_tokens", mode="before")
    @classmethod
    def validate_token_rate(cls, value: Any) -> Decimal:
        return _parse_strict_decimal(value, label="token rate", allow_zero=True)

    @field_validator("usd_to_inr", mode="before")
    @classmethod
    def validate_fx_rate(cls, value: Any) -> Decimal:
        return _parse_strict_decimal(value, label="usd_to_inr", allow_zero=False)

    @field_validator("currency", mode="before")
    @classmethod
    def enforce_inr_currency(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("currency must be 'INR'.")
        cleaned = value.strip().upper()
        if cleaned != "INR":
            raise ValueError("Only 'INR' output currency is supported for ModelPricing.")
        return cleaned

    @field_validator("pricing_version", "model_pattern")
    @classmethod
    def reject_blank_strings(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Pricing metadata fields must not be blank.")
        return cleaned


# Intentionally empty by default: exact live Gemini Flash pricing is an unresolved
# deployment configuration decision and must NOT be silently hardcoded here.
DEFAULT_PRICING_ASSUMPTIONS: tuple[ModelPricing, ...] = ()


class TurnCostResult(BaseModel):
    """Typed attribution & cost record mapping to ``Message.token_cost_inr`` / ``ai_meta_json``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1, max_length=32)
    model: str = Field(min_length=1, max_length=128)
    conversation_id: str | None = Field(default=None, max_length=64)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    request_count: int = Field(default=0, ge=0)
    repair_attempt_count: int = Field(default=0, ge=0)
    estimated_cost: Decimal | None = None
    cost_inr: Decimal | None = None
    currency: Literal["INR"] = "INR"
    pricing_version: str | None = None
    status: CostStatus
    usage_is_reported: bool = False


def combine_token_usage(
    first: TokenUsage | None,
    second: TokenUsage | None,
) -> TokenUsage | None:
    """Combine reported token usage across initial + repair attempts honestly.

    Returns ``None`` if either attempt lacks reported usage so partial sums are
    never misrepresented as complete turn usage.
    """
    if first is None or second is None:
        return None
    input_tokens = (
        first.input_tokens + second.input_tokens
        if first.input_tokens is not None and second.input_tokens is not None
        else None
    )
    output_tokens = (
        first.output_tokens + second.output_tokens
        if first.output_tokens is not None and second.output_tokens is not None
        else None
    )
    total_tokens = (
        first.total_tokens + second.total_tokens
        if first.total_tokens is not None and second.total_tokens is not None
        else None
    )
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
    )


def _match_pricing(
    *,
    model: str,
    pricing: ModelPricing | None,
    pricing_catalog: Sequence[ModelPricing] | None,
) -> ModelPricing | None:
    if pricing is not None:
        return pricing if pricing.model_pattern == model else None
    catalog = DEFAULT_PRICING_ASSUMPTIONS if pricing_catalog is None else pricing_catalog
    for entry in catalog:
        if entry.model_pattern == model:
            return entry
    return None


def _normalize_conversation_id(conversation_id: UUID | str | None) -> str | None:
    if conversation_id is None:
        return None
    if isinstance(conversation_id, UUID):
        return str(conversation_id)
    if isinstance(conversation_id, str):
        cleaned = conversation_id.strip()
        if not cleaned or len(cleaned) > 64:
            raise ValueError("conversation_id must be a non-empty identifier (<= 64 chars).")
        return cleaned
    raise ValueError("conversation_id must be a UUID, string, or None.")


def compute_turn_cost_inr(
    *,
    usage: TokenUsage | None,
    model: str,
    provider: str = "gemini",
    request_count: int = 1,
    repair_attempt_count: int = 0,
    pricing: ModelPricing | None = None,
    pricing_catalog: Sequence[ModelPricing] | None = None,
    conversation_id: UUID | str | None = None,
) -> TurnCostResult:
    """Compute estimated Decimal cost for an AI extraction turn.

    Never fabricates missing token counts, never guesses pricing for unknown
    models, and never includes raw customer data in its output.
    """
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a non-empty string.")
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("provider must be a non-empty string.")
    if isinstance(request_count, bool) or not isinstance(request_count, int) or request_count < 0:
        raise ValueError("request_count must be a non-negative integer.")
    if (
        isinstance(repair_attempt_count, bool)
        or not isinstance(repair_attempt_count, int)
        or repair_attempt_count < 0
    ):
        raise ValueError("repair_attempt_count must be a non-negative integer.")
    if repair_attempt_count > request_count:
        raise ValueError("repair_attempt_count cannot exceed request_count.")

    clean_model = model.strip()
    clean_provider = provider.strip()
    clean_conv_id = _normalize_conversation_id(conversation_id)

    in_tokens = usage.input_tokens if usage is not None else None
    out_tokens = usage.output_tokens if usage is not None else None
    tot_tokens = usage.total_tokens if usage is not None else None
    usage_reported = usage is not None and (in_tokens is not None or out_tokens is not None)

    matched = _match_pricing(
        model=clean_model,
        pricing=pricing,
        pricing_catalog=pricing_catalog,
    )
    if matched is None:
        return TurnCostResult(
            provider=clean_provider,
            model=clean_model,
            conversation_id=clean_conv_id,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            total_tokens=tot_tokens,
            request_count=request_count,
            repair_attempt_count=repair_attempt_count,
            estimated_cost=None,
            cost_inr=None,
            currency="INR",
            pricing_version=None,
            status=CostStatus.UNKNOWN_PRICING,
            usage_is_reported=usage_reported,
        )

    if usage is None or in_tokens is None or out_tokens is None:
        return TurnCostResult(
            provider=clean_provider,
            model=clean_model,
            conversation_id=clean_conv_id,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            total_tokens=tot_tokens,
            request_count=request_count,
            repair_attempt_count=repair_attempt_count,
            estimated_cost=None,
            cost_inr=None,
            currency=matched.currency,
            pricing_version=matched.pricing_version,
            status=CostStatus.MISSING_USAGE,
            usage_is_reported=usage_reported,
        )

    usd_cost = (
        (Decimal(in_tokens) * matched.input_usd_per_1m_tokens / _ONE_MILLION)
        + (Decimal(out_tokens) * matched.output_usd_per_1m_tokens / _ONE_MILLION)
    )
    estimated = (usd_cost * matched.usd_to_inr).quantize(
        _COST_QUANTUM, rounding=ROUND_HALF_UP
    )

    return TurnCostResult(
        provider=clean_provider,
        model=clean_model,
        conversation_id=clean_conv_id,
        input_tokens=in_tokens,
        output_tokens=out_tokens,
        total_tokens=tot_tokens,
        request_count=request_count,
        repair_attempt_count=repair_attempt_count,
        estimated_cost=estimated,
        cost_inr=estimated,
        currency="INR",
        pricing_version=matched.pricing_version,
        status=CostStatus.COMPUTED,
        usage_is_reported=True,
    )


def compute_response_cost_inr(
    *,
    response: AIExtractionResponse,
    model: str,
    provider: str = "gemini",
    pricing: ModelPricing | None = None,
    pricing_catalog: Sequence[ModelPricing] | None = None,
    conversation_id: UUID | str | None = None,
) -> TurnCostResult:
    """Convenience helper attributing cost directly from an ``AIExtractionResponse``."""
    request_count = response.attempts
    repair_attempts = max(0, request_count - 1) if request_count >= 1 else 0
    return compute_turn_cost_inr(
        usage=response.usage,
        model=model,
        provider=provider,
        request_count=request_count,
        repair_attempt_count=repair_attempts,
        pricing=pricing,
        pricing_catalog=pricing_catalog,
        conversation_id=conversation_id,
    )
