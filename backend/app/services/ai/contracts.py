"""Strict, versioned, immutable Pydantic v2 contracts for Phase 3.2 AI Foundation.

Design invariants:
    - Every core contract uses ``ConfigDict(extra="forbid", frozen=True)``.
    - AI outputs represent extraction and classification ONLY — never
      authorization to execute a TMS write or override STOP / takeover gates.
    - ``SafeAIInput`` structurally excludes raw phone numbers, customer names,
      raw street addresses, ``city``, ``pincode``, ``body_raw``, and credentials.
    - Non-finite floats (NaN/Inf) and booleans-as-ints are explicitly rejected.
"""

from __future__ import annotations

import math
from datetime import date
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _reject_bool_int(value: Any, label: str) -> Any:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer (not bool, str, or float).")
    return value


def _reject_optional_bool_int(value: Any, label: str) -> Any:
    if value is None:
        return None
    return _reject_bool_int(value, label)


def _validate_strict_bool(value: Any) -> Any:
    if not isinstance(value, bool):
        raise ValueError("Value must be a boolean.")
    return value


def _validate_optional_strict_bool(value: Any) -> Any:
    if value is None:
        return None
    return _validate_strict_bool(value)


def _validate_unit_confidence(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Confidence must be a numeric float between 0.0 and 1.0.")
    fval = float(value)
    if not math.isfinite(fval):
        raise ValueError("Confidence must be finite.")
    return fval


class AIIntent(StrEnum):
    """Exact 13 approved customer-intent labels from docs/PHASE_3_1_DESIGN.md."""

    REATTEMPT_REQUEST = "REATTEMPT_REQUEST"
    AVAILABILITY_CONFIRM = "AVAILABILITY_CONFIRM"
    ADDRESS_CORRECTION = "ADDRESS_CORRECTION"
    PREPAID_CONVERSION = "PREPAID_CONVERSION"
    REFUSAL_RTO = "REFUSAL_RTO"
    NEVER_ORDERED = "NEVER_ORDERED"
    WRONG_CUSTOMER_OR_ORDER = "WRONG_CUSTOMER_OR_ORDER"
    OPT_OUT_REQUEST = "OPT_OUT_REQUEST"
    DISCOUNT_OR_REFUND_REQUEST = "DISCOUNT_OR_REFUND_REQUEST"
    ABUSE_OR_HOSTILE = "ABUSE_OR_HOSTILE"
    OFF_TOPIC_REDIRECT = "OFF_TOPIC_REDIRECT"
    SHIPMENT_QUESTION = "SHIPMENT_QUESTION"
    UNCLEAR_OR_AMBIGUOUS = "UNCLEAR_OR_AMBIGUOUS"


class DetectedLanguage(StrEnum):
    """Supported language labels for per-turn detection."""

    EN = "en"
    HI = "hi"
    HINGLISH = "hinglish"
    TA = "ta"
    UNKNOWN = "unknown"


class CustomerSentiment(StrEnum):
    """Coarse customer sentiment classification."""

    POSITIVE = "positive"
    NEUTRAL = "neutral"
    FRUSTRATED = "frustrated"
    ABUSIVE = "abusive"
    UNKNOWN = "unknown"


class PIIGateOutcome(StrEnum):
    """Fail-closed PII gate decision."""

    SAFE_TO_SEND = "SAFE_TO_SEND"
    AMBIGUOUS_FAIL_CLOSED = "AMBIGUOUS_FAIL_CLOSED"


class AIProviderOutcome(StrEnum):
    """Typed provider execution outcome (no raw upstream bodies attached)."""

    OK = "OK"
    SCHEMA_INVALID = "SCHEMA_INVALID"
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    AUTH_OR_CONFIG_ERROR = "AUTH_OR_CONFIG_ERROR"
    MALFORMED_RESPONSE = "MALFORMED_RESPONSE"


class ExtractedNonPIIEntities(BaseModel):
    """Non-PII structured entities permitted to cross the AI extraction boundary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    day_offset: int | None = Field(default=None, ge=0, le=30)
    requested_date_iso: str | None = Field(
        default=None, pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
    )
    slot: Literal["morning", "afternoon", "evening"] | None = None
    payment_preference: Literal["prepaid", "cod"] | None = None
    confirmed_action: bool | None = None
    has_address_details_in_turn: bool = False
    has_landmark_in_turn: bool = False
    has_pincode_in_turn: bool = False
    explicitly_denies_order: bool = False
    requests_human: bool = False

    @field_validator("day_offset", mode="before")
    @classmethod
    def validate_day_offset_strict_int(cls, value: Any) -> Any:
        return _reject_optional_bool_int(value, "day_offset")

    @field_validator("confirmed_action", mode="before")
    @classmethod
    def validate_optional_bool_fields(cls, value: Any) -> Any:
        return _validate_optional_strict_bool(value)

    @field_validator(
        "has_address_details_in_turn",
        "has_landmark_in_turn",
        "has_pincode_in_turn",
        "explicitly_denies_order",
        "requests_human",
        mode="before",
    )
    @classmethod
    def validate_bool_fields(cls, value: Any) -> Any:
        return _validate_strict_bool(value)

    @field_validator("requested_date_iso")
    @classmethod
    def validate_real_calendar_date(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("requested_date_iso must be a valid calendar date.") from exc
        return value


class AIExtractionResult(BaseModel):
    """Strict versioned structured output returned by the AI extraction boundary."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"
    intent: AIIntent
    secondary_intent: AIIntent | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    language: DetectedLanguage
    language_confidence: float = Field(ge=0.0, le=1.0)
    unsupported_language_detected: bool = False
    sentiment: CustomerSentiment = CustomerSentiment.UNKNOWN
    entities: ExtractedNonPIIEntities = Field(default_factory=ExtractedNonPIIEntities)
    missing_fields: tuple[str, ...] = ()
    is_ambiguous: bool = False
    ambiguity_reason_code: str | None = None

    @field_validator("confidence", "language_confidence", mode="before")
    @classmethod
    def validate_confidence_values(cls, value: Any) -> Any:
        return _validate_unit_confidence(value)

    @field_validator("unsupported_language_detected", "is_ambiguous", mode="before")
    @classmethod
    def validate_result_bools(cls, value: Any) -> Any:
        return _validate_strict_bool(value)


class CollectedFieldFlags(BaseModel):
    """Boolean-only summary of draft fields already captured in DB (zero PII values)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    has_line1: bool = False
    has_landmark: bool = False
    has_pincode: bool = False
    has_city: bool = False

    @field_validator("has_line1", "has_landmark", "has_pincode", "has_city", mode="before")
    @classmethod
    def validate_flag_bools(cls, value: Any) -> Any:
        return _validate_strict_bool(value)


class SafeAIInput(BaseModel):
    """Redacted, PII-minimized DTO permitted to enter the Gemini extraction adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    redacted_text: str = Field(min_length=1, max_length=4000, repr=False)
    detected_language: DetectedLanguage
    ndr_reason_code: str = Field(min_length=1, max_length=64)
    attempt_no: int = Field(ge=1)
    payment_mode: str = Field(min_length=1, max_length=32)
    collected_flags: CollectedFieldFlags = Field(default_factory=CollectedFieldFlags)
    recent_redacted_turns: tuple[str, ...] = Field(default=(), max_length=6, repr=False)

    @field_validator("attempt_no", mode="before")
    @classmethod
    def validate_attempt_no_not_bool(cls, value: Any) -> Any:
        return _reject_bool_int(value, "attempt_no")

    @field_validator("redacted_text")
    @classmethod
    def reject_blank_redacted_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("redacted_text must not be blank.")
        return value


class TokenUsage(BaseModel):
    """Exact provider-reported token usage (never fabricated when absent)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)

    @field_validator("input_tokens", "output_tokens", "total_tokens", mode="before")
    @classmethod
    def validate_token_counts_strict_int(cls, value: Any) -> Any:
        return _reject_optional_bool_int(value, "token count")


class AIExtractionResponse(BaseModel):
    """Typed wrapper around an AIExtractor invocation (zero raw provider bodies)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: AIProviderOutcome
    result: AIExtractionResult | None = None
    usage: TokenUsage | None = None
    attempts: int = Field(default=0, ge=0)
    error_code: str | None = None
    latency_ms: int = Field(default=0, ge=0)

    @field_validator("attempts", "latency_ms", mode="before")
    @classmethod
    def validate_metrics_not_bool(cls, value: Any) -> Any:
        return _reject_bool_int(value, "metric")


class LanguageDetectionResult(BaseModel):
    """Typed, PII-free result returned by :func:`detect_language`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    language: DetectedLanguage
    confidence: float = Field(ge=0.0, le=1.0)
    is_ambiguous: bool
    is_mixed: bool = False
    fail_closed: bool
    reason_code: str

    @field_validator("confidence", mode="before")
    @classmethod
    def validate_lang_confidence(cls, value: Any) -> Any:
        return _validate_unit_confidence(value)

    @field_validator("is_ambiguous", "is_mixed", "fail_closed", mode="before")
    @classmethod
    def validate_lang_bools(cls, value: Any) -> Any:
        return _validate_strict_bool(value)
