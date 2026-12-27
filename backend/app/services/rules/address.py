"""Deterministic address field validation (Subphase 2.3).

Does NOT parse free-text addresses and does NOT claim an address is serviceable
merely because all fields are present and well-formatted.
"""

from __future__ import annotations

import re

from app.services.rules.models import (
    RuleDecision,
    RuleStatus,
    ValidatedAddress,
    allow,
    deny,
)
from app.services.rules.pincode import PincodePolicy
from app.services.tms.read_models import validate_pincode

RULE_NAME = "address_policy"

MAX_LINE1_LENGTH = 256
MAX_LANDMARK_LENGTH = 128
MAX_CITY_LENGTH = 100

_MULTI_SPACE_RE = re.compile(r" {2,}")


def _validate_text_field(
    raw_value: str | None,
    *,
    field_name: str,
    max_length: int,
) -> tuple[str | None, RuleDecision | None]:
    if not isinstance(raw_value, str):
        return None, deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=RULE_NAME,
            reason_code=f"missing_{field_name}",
            message=f"Address field '{field_name}' is required.",
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_value):
        return None, deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=RULE_NAME,
            reason_code=f"invalid_{field_name}_chars",
            message=f"Address field '{field_name}' contains unsafe control characters.",
        )
    normalized = _MULTI_SPACE_RE.sub(" ", raw_value.strip())
    if not normalized:
        return None, deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=RULE_NAME,
            reason_code=f"blank_{field_name}",
            message=f"Address field '{field_name}' must not be blank.",
        )
    if len(normalized) > max_length:
        return None, deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=RULE_NAME,
            reason_code=f"{field_name}_too_long",
            message=f"Address field '{field_name}' exceeds maximum length of {max_length}.",
        )
    return normalized, None


def validate_address_fields(
    *,
    line1: str | None,
    landmark: str | None,
    city: str | None,
    pincode: str | None,
) -> tuple[RuleDecision, ValidatedAddress | None]:
    """Validate completeness, safe characters, lengths, and 6-digit pincode format.

    Explicitly sets ``serviceability_verified=False`` because field completeness
    never implies pincode serviceability.
    """
    clean_line1, err = _validate_text_field(line1, field_name="line1", max_length=MAX_LINE1_LENGTH)
    if err is not None:
        return err, None
    clean_landmark, err = _validate_text_field(
        landmark, field_name="landmark", max_length=MAX_LANDMARK_LENGTH
    )
    if err is not None:
        return err, None
    clean_city, err = _validate_text_field(city, field_name="city", max_length=MAX_CITY_LENGTH)
    if err is not None:
        return err, None

    if not isinstance(pincode, str):
        return (
            deny(
                status=RuleStatus.VALIDATION_ERROR,
                rule_name=RULE_NAME,
                reason_code="invalid_pincode_format",
                message="Pincode must contain exactly 6 ASCII digits.",
            ),
            None,
        )
    try:
        clean_pincode = validate_pincode(pincode)
    except ValueError:
        return (
            deny(
                status=RuleStatus.VALIDATION_ERROR,
                rule_name=RULE_NAME,
                reason_code="invalid_pincode_format",
                message="Pincode must contain exactly 6 ASCII digits.",
            ),
            None,
        )

    assert clean_line1 is not None and clean_landmark is not None and clean_city is not None
    address = ValidatedAddress(
        line1=clean_line1,
        landmark=clean_landmark,
        city=clean_city,
        pincode=clean_pincode,
        serviceability_verified=False,
    )
    return (
        allow(
            rule_name=RULE_NAME,
            reason_code="address_fields_valid_pending_serviceability",
            message="Address fields are complete; pincode serviceability is not yet verified.",
            metadata={"serviceability_verified": False},
        ),
        address,
    )


async def validate_address_with_serviceability(
    pincode_policy: PincodePolicy,
    *,
    line1: str | None,
    landmark: str | None,
    city: str | None,
    pincode: str | None,
) -> tuple[RuleDecision, ValidatedAddress | None]:
    """Validate address fields locally first, then verify TMS pincode serviceability."""
    field_decision, address = validate_address_fields(
        line1=line1,
        landmark=landmark,
        city=city,
        pincode=pincode,
    )
    if not field_decision.allowed or address is None:
        return field_decision, None

    pin_decision = await pincode_policy.validate_pincode_serviceability(address.pincode)
    if not pin_decision.allowed:
        return pin_decision, None

    verified_address = ValidatedAddress(
        line1=address.line1,
        landmark=address.landmark,
        city=address.city,
        pincode=address.pincode,
        serviceability_verified=True,
    )
    return (
        allow(
            rule_name=RULE_NAME,
            reason_code="address_verified_serviceable",
            message="Address fields are valid and pincode is verified serviceable.",
            metadata={"serviceability_verified": True},
        ),
        verified_address,
    )
