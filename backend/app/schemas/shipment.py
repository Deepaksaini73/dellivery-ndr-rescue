"""Shipment, NDR event, and timeline response contracts (PII-safe)."""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.models.enums import ActionStatus, ActionType, ActionVerificationStatus, NdrSource
from app.schemas.common import PaginationMeta, SafeResponseModel


class NdrEventSummary(SafeResponseModel):
    id: UUID
    ndr_id: str
    reason_code: str
    courier_remark: str | None = None
    attempt_no: int = Field(ge=1)
    attempted_at: datetime
    source: NdrSource


class ActionRequestSummary(SafeResponseModel):
    """Public-safe summary of a revisioned TMS action (no idempotency key, payload, or raw address)."""

    id: UUID
    action_type: ActionType
    revision_no: int = Field(ge=1)
    is_current: bool
    status: ActionStatus
    verification_status: ActionVerificationStatus | None = None
    error_code: str | None = None
    reconciliation_attempts: int | None = Field(default=None, ge=0)
    tms_ref: str | None = None
    updated_at: datetime


class ShipmentSummary(SafeResponseModel):
    """List view row — excludes raw phone, phone hash, and encrypted address."""

    id: UUID
    awb: str
    brand_name: str
    payment_mode: str
    cod_amount_inr: int = Field(ge=0)
    city: str | None = None
    pincode_masked: str | None = None
    preferred_language: str | None = None
    latest_ndr: NdrEventSummary | None = None


class ShipmentDetailResponse(SafeResponseModel):
    """Shipment detail contract — intentionally omits raw PII & DB secrets.

    ``latest_ndr_conversation_id`` resolves strictly to the live conversation
    belonging to the exact ``NdrEvent`` returned in ``latest_ndr`` (or ``None``).
    It never substitutes a conversation from an older NDR event.
    """

    id: UUID
    awb: str
    brand_name: str
    payment_mode: str
    cod_amount_inr: int = Field(ge=0)
    city: str | None = None
    pincode_masked: str | None = None
    preferred_language: str | None = None
    customer_phone_masked: str | None = None
    latest_ndr: NdrEventSummary | None = None
    latest_ndr_conversation_id: UUID | None = None
    latest_action: ActionRequestSummary | None = None
    updated_at: datetime


class ShipmentTimelineItem(SafeResponseModel):
    """Allowlisted, PII-free timeline event — omits raw summary and raw metadata_json."""

    id: UUID
    event_type: str
    description: str
    actor: str
    created_at: datetime


class ShipmentListResponse(SafeResponseModel):
    items: list[ShipmentSummary]
    pagination: PaginationMeta
