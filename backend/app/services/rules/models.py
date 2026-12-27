"""Structured result types and value objects for deterministic business rules (Subphase 2.3)."""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class StopDetectionOutcome(StrEnum):
    """Structured outcome for the deterministic STOP fast-path detector."""

    EXPLICIT_OPT_OUT = "EXPLICIT_OPT_OUT"
    NO_OPT_OUT = "NO_OPT_OUT"
    AMBIGUOUS = "AMBIGUOUS"


class StopDetectionResult(BaseModel):
    """Structured, PII-free result distinguishing explicit, incidental, and ambiguous STOP.

    Safety contract:
        ``can_proceed_without_review`` is ``True`` ONLY for ``NO_OPT_OUT``.
        Both ``EXPLICIT_OPT_OUT`` and ``AMBIGUOUS`` (including unsupported scripts
        such as Tamil) return ``can_proceed_without_review=False`` so callers must
        fail closed or route for safe multilingual/human handling.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: StopDetectionOutcome
    is_explicit_opt_out: bool
    can_proceed_without_review: bool
    reason_code: str


class RuleStatus(StrEnum):
    """Uniform decision categories separating validation, policy, availability, and STOP."""

    ALLOWED = "ALLOWED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    POLICY_REJECTED = "POLICY_REJECTED"
    VERIFICATION_UNAVAILABLE = "VERIFICATION_UNAVAILABLE"
    SUPPRESSED = "SUPPRESSED"


class PromiseClaimType(StrEnum):
    """Claims checked by the deterministic no-promise guard."""

    DELIVERY_DATE = "DELIVERY_DATE"
    REFUND = "REFUND"
    COMPENSATION = "COMPENSATION"
    PAYMENT_LINK = "PAYMENT_LINK"
    COURIER_ARRIVAL_TIME = "COURIER_ARRIVAL_TIME"
    SERVICEABILITY = "SERVICEABILITY"


class RuleDecision(BaseModel):
    """Structured, PII-free outcome returned by every deterministic rule."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: RuleStatus
    allowed: bool
    rule_name: str
    reason_code: str
    message: str
    metadata: dict[str, Any] = Field(default_factory=dict, repr=False)


class ValidatedAddress(BaseModel):
    """Normalized, field-validated address value object (PII hidden from repr)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    line1: str = Field(repr=False)
    landmark: str = Field(repr=False)
    city: str = Field(repr=False)
    pincode: str = Field(repr=False)
    serviceability_verified: bool = False


class PromiseEvidence(BaseModel):
    """Verified backend/TMS evidence supplied to the no-promise guard."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reattempt_verified: bool = False
    verified_reattempt_date: date | None = None
    claimed_date: date | None = None
    payment_link_verified: bool = False
    tms_payment_link: str | None = Field(default=None, repr=False)
    pincode_valid: bool | None = None
    pincode_serviceable: bool | None = None


def allow(
    *,
    rule_name: str,
    reason_code: str,
    message: str,
    metadata: dict[str, Any] | None = None,
) -> RuleDecision:
    return RuleDecision(
        status=RuleStatus.ALLOWED,
        allowed=True,
        rule_name=rule_name,
        reason_code=reason_code,
        message=message,
        metadata=dict(metadata) if metadata else {},
    )


def deny(
    *,
    status: RuleStatus,
    rule_name: str,
    reason_code: str,
    message: str,
    metadata: dict[str, Any] | None = None,
) -> RuleDecision:
    if status == RuleStatus.ALLOWED:
        raise ValueError("deny() cannot be called with RuleStatus.ALLOWED.")
    return RuleDecision(
        status=status,
        allowed=False,
        rule_name=rule_name,
        reason_code=reason_code,
        message=message,
        metadata=dict(metadata) if metadata else {},
    )
