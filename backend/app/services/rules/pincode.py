"""Deterministic pincode format & live TMS serviceability policy (Subphase 2.3).

Rules:
    1. Validate exact 6 ASCII digits locally before any HTTP call.
    2. Call the existing ``TMSReadService.check_pincode()``.
    3. Accept ONLY when ``response.valid is True`` AND ``response.serviceable is True``.
    4. Missing/null flags fail closed as ``VERIFICATION_UNAVAILABLE``.
    5. Never interpret HTTP 200 alone as proof of serviceability.
    6. Stateless (no cache) in Subphase 2.3 to avoid stale/cross-tenant cache risk.
"""

from __future__ import annotations

import logging

from app.services.rules.models import RuleDecision, RuleStatus, allow, deny
from app.services.tms.exceptions import TMSError, TMSNotFoundError
from app.services.tms.read_models import validate_pincode
from app.services.tms.reads import TMSReadService

logger = logging.getLogger(__name__)

RULE_NAME = "pincode_policy"


class PincodePolicy:
    """Validates Indian pincodes locally and against TMS serviceability flags."""

    def __init__(self, read_service: TMSReadService) -> None:
        self._read_service = read_service

    async def validate_pincode_serviceability(self, raw_pincode: str | None) -> RuleDecision:
        if not isinstance(raw_pincode, str):
            return deny(
                status=RuleStatus.VALIDATION_ERROR,
                rule_name=RULE_NAME,
                reason_code="invalid_pincode_format",
                message="Pincode must contain exactly 6 ASCII digits.",
                metadata={"valid": False, "serviceable": None},
            )
        try:
            clean_pincode = validate_pincode(raw_pincode)
        except ValueError:
            return deny(
                status=RuleStatus.VALIDATION_ERROR,
                rule_name=RULE_NAME,
                reason_code="invalid_pincode_format",
                message="Pincode must contain exactly 6 ASCII digits.",
                metadata={"valid": False, "serviceable": None},
            )

        try:
            response = await self._read_service.check_pincode(clean_pincode)
        except TMSNotFoundError:
            return deny(
                status=RuleStatus.POLICY_REJECTED,
                rule_name=RULE_NAME,
                reason_code="pincode_not_found",
                message="Pincode could not be found in the delivery serviceability registry.",
                metadata={"valid": None, "serviceable": None},
            )
        except TMSError as exc:
            logger.warning(
                "Pincode serviceability check unavailable",
                extra={
                    "context": {
                        "rule": RULE_NAME,
                        "outcome": RuleStatus.VERIFICATION_UNAVAILABLE.value,
                        "error_code": exc.code,
                    }
                },
            )
            return deny(
                status=RuleStatus.VERIFICATION_UNAVAILABLE,
                rule_name=RULE_NAME,
                reason_code="pincode_verification_unavailable",
                message="Unable to verify pincode serviceability right now.",
                metadata={"error_code": exc.code, "valid": None, "serviceable": None},
            )

        # Fail closed when either flag is absent or null — HTTP 200 alone proves nothing.
        if response.valid is None or response.serviceable is None:
            return deny(
                status=RuleStatus.VERIFICATION_UNAVAILABLE,
                rule_name=RULE_NAME,
                reason_code="pincode_flags_missing",
                message="Pincode verification response was incomplete.",
                metadata={"valid": response.valid, "serviceable": response.serviceable},
            )
        if response.valid is False:
            return deny(
                status=RuleStatus.POLICY_REJECTED,
                rule_name=RULE_NAME,
                reason_code="invalid_pincode",
                message="The provided pincode is invalid.",
                metadata={"valid": False, "serviceable": response.serviceable},
            )
        if response.serviceable is False:
            return deny(
                status=RuleStatus.POLICY_REJECTED,
                rule_name=RULE_NAME,
                reason_code="unserviceable_pincode",
                message="The provided pincode is currently not serviceable.",
                metadata={"valid": True, "serviceable": False},
            )

        return allow(
            rule_name=RULE_NAME,
            reason_code="pincode_serviceable",
            message="Pincode is valid and serviceable.",
            metadata={"valid": True, "serviceable": True},
        )
