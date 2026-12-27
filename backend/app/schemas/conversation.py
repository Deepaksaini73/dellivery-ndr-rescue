"""Conversation, message, and human takeover/release API contracts (PII-safe)."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import Field

from app.models.enums import (
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    OptOutConfirmationStatus,
)
from app.schemas.common import PaginationMeta, SafeResponseModel, StrictRequestModel
from app.schemas.shipment import ActionRequestSummary


class ConversationStateSnapshot(SafeResponseModel):
    state: ConversationStateCode
    owner: ConversationOwner
    owner_version: int = Field(ge=1)
    reminder_count: int = Field(ge=0, le=1)
    opt_out_confirmation_status: OptOutConfirmationStatus
    updated_at: datetime


class ConversationMessageResponse(SafeResponseModel):
    """Safe message representation — omits body_raw and internal suppression IDs."""

    id: UUID
    sender_type: MessageSenderType
    message_purpose: MessagePurpose
    text: str | None = None
    language: str | None = None
    dispatch_status: DispatchStatus | None = None
    token_cost_inr: Decimal | None = None
    created_at: datetime


class ConversationSummary(SafeResponseModel):
    """Operator queue row — excludes eval_tms_key_enc and raw customer PII."""

    id: UUID
    awb: str
    brand_name: str
    reason_code: str
    detected_language: str | None = None
    state: ConversationStateCode
    owner: ConversationOwner
    owner_version: int = Field(ge=1)
    started_at: datetime
    resolved_at: datetime | None = None


class ConversationDetailResponse(SafeResponseModel):
    id: UUID
    awb: str
    ndr_id: str
    brand_name: str
    reason_code: str
    detected_language: str | None = None
    state_snapshot: ConversationStateSnapshot
    messages: list[ConversationMessageResponse] = Field(default_factory=list)
    latest_action: ActionRequestSummary | None = None
    started_at: datetime
    resolved_at: datetime | None = None


class ConversationListResponse(SafeResponseModel):
    items: list[ConversationSummary]
    pagination: PaginationMeta


class OperatorMessageRequest(StrictRequestModel):
    """Request body for POST /api/conversations/{id}/messages."""

    text: str = Field(min_length=1, max_length=4000)


class HumanTakeoverRequest(StrictRequestModel):
    """Request body for POST /api/conversations/{id}/takeover."""

    reason: str | None = Field(default=None, max_length=500)


class HumanTakeoverResponse(SafeResponseModel):
    """Response for atomic AI -> HUMAN takeover."""

    conversation_id: UUID
    owner: ConversationOwner
    owner_version: int = Field(ge=1)
    state: ConversationStateCode
    cancelled_job_count: int = Field(ge=0)
    cancelled_outbox_message_count: int = Field(ge=0)
    # True if a prior AI/reminder message was already CLAIMED (in flight) during takeover.
    in_flight_ai_message_warning: bool = False
    taken_over_at: datetime


class HumanReleaseRequest(StrictRequestModel):
    """Request body for POST /api/conversations/{id}/release."""

    reason: str | None = Field(default=None, max_length=500)


class HumanReleaseResponse(SafeResponseModel):
    """Response for atomic HUMAN -> AI release."""

    conversation_id: UUID
    owner: ConversationOwner
    owner_version: int = Field(ge=1)
    state: ConversationStateCode
    released_at: datetime
