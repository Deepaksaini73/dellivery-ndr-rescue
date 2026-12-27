"""Input validation helpers, request models, and response models for TMS writes.

Documentation honesty note:
    Per ARCHITECTURE.md §9.1, exact request endpoints, HTTP methods, and documented
    request fields for all five write operations are confirmed:
      - ``POST /v1/shipments/{awb}/reattempt``: ``{"date", "slot", "note"}``
      - ``POST /v1/shipments/{awb}/address``: ``{"line1", "landmark", "city", "pincode"}``
      - ``POST /v1/shipments/{awb}/payment-mode``: ``{"mode": "prepaid"}``
      - ``POST /v1/shipments/{awb}/rto``: ``{"reason"}``
      - ``POST /v1/shipments/{awb}/opt-out``: ``{}``

    Exact authenticated **response** JSON schemas (including whether ``payment-mode``
    returns a payment URL, ``200`` vs ``204`` codes, ``note``/``reason`` max lengths,
    and ``Idempotency-Key`` TTL/replay semantics) remain ``[VERIFY]``. Therefore,
    ``TMSWriteResponse`` preserves upstream payloads verbatim without inventing
    mandatory response fields or fabricating payment URLs.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.tms.read_models import validate_pincode

IST_TZ = timezone(timedelta(hours=5, minutes=30), name="IST")
MAX_REATTEMPT_DAYS_AHEAD = 3
MAX_IDEMPOTENCY_KEY_LENGTH = 128

ReattemptSlot = Literal["morning", "afternoon", "evening"]
PaymentMode = Literal["prepaid"]
WriteOperation = Literal["reattempt", "address_update", "payment_mode", "rto", "opt_out"]


def _reject_control_chars(value: str, field_label: str) -> None:
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field_label} must not contain control characters.")


def _validate_non_blank_text(value: Any, *, field_label: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_label} must be a non-empty string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_label} must not be blank.")
    _reject_control_chars(cleaned, field_label)
    if len(cleaned) > max_length:
        raise ValueError(f"{field_label} exceeds maximum length of {max_length}.")
    return cleaned


def validate_idempotency_key(idempotency_key: str) -> str:
    """Validate caller-supplied persistent Idempotency-Key without echoing it."""
    if not isinstance(idempotency_key, str):
        raise ValueError("Idempotency-Key must be a non-empty string.")
    cleaned = idempotency_key.strip()
    if not cleaned:
        raise ValueError("Idempotency-Key must not be blank.")
    _reject_control_chars(cleaned, "Idempotency-Key")
    if len(cleaned) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ValueError(
            f"Idempotency-Key exceeds maximum length of {MAX_IDEMPOTENCY_KEY_LENGTH}."
        )
    return cleaned


def validate_reattempt_date(
    target_date: date,
    *,
    now_utc: datetime | None = None,
) -> date:
    """Enforce the TMS IST scheduling rule: today to +3 days, excluding Sunday."""
    if isinstance(target_date, datetime) or not isinstance(target_date, date):
        raise ValueError("Reattempt date must be a calendar date (YYYY-MM-DD).")

    current_utc = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=timezone.utc)
    today_ist = current_utc.astimezone(IST_TZ).date()
    max_date = today_ist + timedelta(days=MAX_REATTEMPT_DAYS_AHEAD)

    if target_date < today_ist or target_date > max_date:
        raise ValueError(
            f"Reattempt date must be between today and +{MAX_REATTEMPT_DAYS_AHEAD} days (IST)."
        )
    if target_date.weekday() == 6:
        raise ValueError("Reattempt date cannot fall on a Sunday (IST).")
    return target_date


class TMSReattemptRequest(BaseModel):
    """Request payload for ``POST /v1/shipments/{awb}/reattempt``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    date: date
    slot: ReattemptSlot
    note: str | None = Field(default=None, repr=False)

    @field_validator("date", mode="before")
    @classmethod
    def reject_datetime_object(cls, value: Any) -> Any:
        if isinstance(value, datetime):
            raise ValueError("Reattempt date must be a calendar date (YYYY-MM-DD).")
        return value

    @field_validator("note", mode="before")
    @classmethod
    def validate_optional_note(cls, value: Any) -> str | None:
        if value is None:
            return None
        return _validate_non_blank_text(value, field_label="note", max_length=256)

    def to_payload(self) -> dict[str, str]:
        payload: dict[str, str] = {
            "date": self.date.isoformat(),
            "slot": self.slot,
        }
        if self.note is not None:
            payload["note"] = self.note
        return payload


class TMSAddressUpdateRequest(BaseModel):
    """Request payload for ``POST /v1/shipments/{awb}/address``.

    Note: Callers MUST verify pincode serviceability via ``TMSReadService.check_pincode()``
    before invoking ``TMSWriteService.update_address()``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    line1: str = Field(repr=False)
    landmark: str = Field(repr=False)
    city: str = Field(repr=False)
    pincode: str = Field(repr=False)

    @field_validator("line1", mode="before")
    @classmethod
    def validate_line1(cls, value: Any) -> str:
        return _validate_non_blank_text(value, field_label="line1", max_length=256)

    @field_validator("landmark", mode="before")
    @classmethod
    def validate_landmark(cls, value: Any) -> str:
        return _validate_non_blank_text(value, field_label="landmark", max_length=128)

    @field_validator("city", mode="before")
    @classmethod
    def validate_city(cls, value: Any) -> str:
        return _validate_non_blank_text(value, field_label="city", max_length=100)

    @field_validator("pincode", mode="before")
    @classmethod
    def validate_pincode_field(cls, value: Any) -> str:
        return validate_pincode(value)

    def to_payload(self) -> dict[str, str]:
        return {
            "line1": self.line1,
            "landmark": self.landmark,
            "city": self.city,
            "pincode": self.pincode,
        }


class TMSPaymentModeRequest(BaseModel):
    """Request payload for ``POST /v1/shipments/{awb}/payment-mode``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: PaymentMode = "prepaid"

    def to_payload(self) -> dict[str, str]:
        return {"mode": self.mode}


class TMSRtoRequest(BaseModel):
    """Request payload for ``POST /v1/shipments/{awb}/rto``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    reason: str = Field(repr=False)

    @field_validator("reason", mode="before")
    @classmethod
    def validate_reason(cls, value: Any) -> str:
        return _validate_non_blank_text(value, field_label="reason", max_length=256)

    def to_payload(self) -> dict[str, str]:
        return {"reason": self.reason}


class TMSOptOutRequest(BaseModel):
    """Empty JSON payload for ``POST /v1/shipments/{awb}/opt-out``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    def to_payload(self) -> dict[str, Any]:
        return {}


class TMSWriteResponse(BaseModel):
    """Validated write response preserving upstream payload verbatim.

    ``payment_link`` is extracted ONLY from a real ``http://``/``https://`` value
    returned by the live ``POST /v1/shipments/{awb}/payment-mode`` endpoint
    (verified in Phase 1.5); never fabricated and excluded from ``repr()``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: WriteOperation
    requested_awb: str = Field(repr=False)
    payload: dict[str, Any] | None = Field(default=None, repr=False)
    http_no_content: bool = False
    payment_link: str | None = Field(default=None, repr=False)
