"""Input/output contracts and strict PII-safe parser for NDR ingestion (Subphase 2.2)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.crypto import CryptoError, normalize_phone
from app.models.enums import ConversationStateCode, NdrSource
from app.services.tms.read_models import TMSNdrItem, validate_awb

_ALLOWED_ITEM_KEYS: frozenset[str] = frozenset({"sku", "name", "qty"})


class IngestionOutcome(StrEnum):
    INGESTED = "INGESTED"
    DUPLICATE = "DUPLICATE"
    SUPPRESSED = "SUPPRESSED"
    REJECTED = "REJECTED"


class IngestionValidationError(ValueError):
    """Safe validation error carrying a generic code without echoing raw PII."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


class TenantContext(BaseModel):
    """Explicit tenant scope for an ingestion operation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: UUID
    is_eval: bool = False
    channel: str = Field(default="chat", min_length=1, max_length=32)


class NormalizedNdrPayload(BaseModel):
    """Validated, PII-minimized representation of an incoming TMS NDR record.

    Sensitive fields use ``repr=False`` so tracebacks/debug prints never expose PII.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    ndr_id: str = Field(repr=False)
    awb: str = Field(repr=False)
    brand_name: str
    payment_mode: str
    cod_amount_inr: int = Field(ge=0)
    reason_code: str
    courier_remark: str | None = Field(default=None, repr=False)
    attempt_no: int = Field(ge=1)
    attempted_at: datetime
    customer_phone_normalized: str = Field(repr=False)
    city: str | None = Field(default=None, repr=False)
    pincode: str | None = Field(default=None, repr=False)
    address_line1: str | None = Field(default=None, repr=False)
    preferred_language: str | None = None
    items_json: list[dict[str, Any]] | None = Field(default=None, repr=False)


class IngestionResult(BaseModel):
    """Structured outcome returned by :class:`NdrIngestionService`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: IngestionOutcome
    tenant_id: UUID
    source: NdrSource
    shipment_id: UUID | None = None
    ndr_event_id: UUID | None = None
    conversation_id: UUID | None = None
    conversation_state: ConversationStateCode | None = None
    background_job_id: UUID | None = None
    suppressed: bool = False
    contact_eligible: bool = False
    rejection_code: str | None = None
    rejection_reason: str | None = None


def _require_non_blank_str(data: Mapping[str, Any], key: str, *, code: str, max_len: int = 256) -> str:
    val = data.get(key)
    if not isinstance(val, str):
        raise IngestionValidationError(code, f"Required field '{key}' is missing or invalid.")
    cleaned = val.strip()
    if not cleaned:
        raise IngestionValidationError(code, f"Required field '{key}' must not be blank.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise IngestionValidationError(code, f"Field '{key}' contains unsafe control characters.")
    if len(cleaned) > max_len:
        raise IngestionValidationError(code, f"Field '{key}' exceeds maximum length.")
    return cleaned


def _optional_str(data: Mapping[str, Any], key: str, *, max_len: int = 512) -> str | None:
    val = data.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        return None
    cleaned = val.strip()
    if not cleaned or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        return None
    return cleaned[:max_len]


def _require_non_bool_int(data: Mapping[str, Any], key: str, *, code: str, min_value: int) -> int:
    val = data.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or val < min_value:
        raise IngestionValidationError(code, f"Required integer field '{key}' is missing or invalid.")
    return val


def _parse_attempted_at(raw_value: Any) -> datetime:
    if isinstance(raw_value, datetime):
        if raw_value.tzinfo is None:
            raise IngestionValidationError(
                "invalid_attempted_at",
                "Timestamp 'attempted_at' must be timezone-aware.",
            )
        return raw_value.astimezone(timezone.utc)
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise IngestionValidationError(
            "invalid_attempted_at",
            "Required field 'attempted_at' is missing or invalid.",
        )
    text = raw_value.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise IngestionValidationError(
            "invalid_attempted_at",
            "Timestamp 'attempted_at' is not valid ISO-8601.",
        ) from exc
    if parsed.tzinfo is None:
        raise IngestionValidationError(
            "invalid_attempted_at",
            "Timestamp 'attempted_at' must include timezone offset.",
        )
    return parsed.astimezone(timezone.utc)


def _sanitize_items(raw_items: Any) -> list[dict[str, Any]] | None:
    if raw_items is None:
        return None
    if not isinstance(raw_items, list):
        raise IngestionValidationError("invalid_items", "Field 'items' must be a list.")
    sanitized: list[dict[str, Any]] = []
    for entry in raw_items:
        if not isinstance(entry, Mapping):
            raise IngestionValidationError("invalid_items", "Each entry in 'items' must be an object.")
        item: dict[str, Any] = {}
        for key in _ALLOWED_ITEM_KEYS:
            if key in entry and entry[key] is not None:
                val = entry[key]
                if key == "qty" and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
                    raise IngestionValidationError("invalid_items", "Item quantity must be non-negative int.")
                if key in {"sku", "name"} and not isinstance(val, str):
                    raise IngestionValidationError("invalid_items", f"Item '{key}' must be a string.")
                item[key] = val.strip()[:128] if isinstance(val, str) else val
        if item:
            sanitized.append(item)
    return sanitized


def parse_tms_ndr_event(raw_event: Mapping[str, Any] | TMSNdrItem) -> NormalizedNdrPayload:
    """Parse and strictly validate a live-contract TMS NDR payload.

    Fails closed when identity fields or customer phone are missing/invalid so
    an unidentified customer can never enter the contact-initiation path.
    """
    data: Mapping[str, Any] = (
        raw_event.model_dump() if isinstance(raw_event, TMSNdrItem) else raw_event
    )
    if not isinstance(data, Mapping):
        raise IngestionValidationError("invalid_event_shape", "NDR event must be a JSON object.")

    ndr_id = _require_non_blank_str(data, "ndr_id", code="invalid_ndr_id", max_len=128)
    raw_awb = _require_non_blank_str(data, "awb", code="invalid_awb", max_len=64)
    try:
        awb = validate_awb(raw_awb)
    except ValueError as exc:
        raise IngestionValidationError("invalid_awb", "AWB format is invalid.") from exc

    brand_name = _require_non_blank_str(data, "brand", code="invalid_brand", max_len=128)
    payment_mode = _require_non_blank_str(data, "payment_mode", code="invalid_payment_mode", max_len=32)
    cod_amount_inr = _require_non_bool_int(data, "cod_amount", code="invalid_cod_amount", min_value=0)
    reason_code = _require_non_blank_str(data, "reason_code", code="invalid_reason_code", max_len=64)
    attempt_no = _require_non_bool_int(data, "attempt_no", code="invalid_attempt_no", min_value=1)
    attempted_at = _parse_attempted_at(data.get("attempted_at"))

    customer = data.get("customer")
    if not isinstance(customer, Mapping):
        raise IngestionValidationError("missing_customer", "Customer object is required.")
    raw_phone = customer.get("phone")
    if not isinstance(raw_phone, str) or not raw_phone.strip():
        raise IngestionValidationError("missing_customer_phone", "Customer phone is required.")
    try:
        normalized_phone = normalize_phone(raw_phone)
    except CryptoError as exc:
        raise IngestionValidationError("invalid_customer_phone", "Customer phone format is invalid.") from exc

    preferred_language = _optional_str(customer, "preferred_language", max_len=32)
    address = data.get("address")
    city: str | None = None
    pincode: str | None = None
    address_line1: str | None = None
    if isinstance(address, Mapping):
        city = _optional_str(address, "city", max_len=100)
        pincode = _optional_str(address, "pincode", max_len=16)
        address_line1 = _optional_str(address, "line1", max_len=512)

    courier_remark = _optional_str(data, "courier_remark", max_len=512)
    items_json = _sanitize_items(data.get("items"))

    # Note: customer.name is intentionally NOT persisted into plaintext shipments.customer_name
    # as a PII minimization measure (Phase 2.2).
    return NormalizedNdrPayload(
        ndr_id=ndr_id,
        awb=awb,
        brand_name=brand_name,
        payment_mode=payment_mode,
        cod_amount_inr=cod_amount_inr,
        reason_code=reason_code,
        courier_remark=courier_remark,
        attempt_no=attempt_no,
        attempted_at=attempted_at,
        customer_phone_normalized=normalized_phone,
        city=city,
        pincode=pincode,
        address_line1=address_line1,
        preferred_language=preferred_language,
        items_json=items_json,
    )
