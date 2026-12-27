"""Conversation, state/locking, transactional-outbox message, and human assignment models."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import (
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    OptOutConfirmationStatus,
    sql_in_values,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Conversation(Base):
    """Logical chat thread spawned 1:1 from an NDR event."""

    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("ndr_event_id", name="uq_conversations_ndr_event_id"),
        # Supports tenant-scoped composite FKs from child tables.
        UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id"),
        # Supports NDR-consistent composite FK from action_requests.
        UniqueConstraint("tenant_id", "ndr_event_id", "id", name="uq_conversations_tenant_ndr_id"),
        ForeignKeyConstraint(
            ["tenant_id", "shipment_id", "ndr_event_id"],
            ["ndr_events.tenant_id", "ndr_events.shipment_id", "ndr_events.id"],
            ondelete="RESTRICT",
            name="fk_conversations_tenant_shipment_ndr",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            ondelete="RESTRICT",
            name="fk_conversations_tenant_shipment",
        ),
        Index("ix_conversations_tenant_eval_started", "tenant_id", "is_eval", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    ndr_event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    shipment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False, default="chat", server_default="chat")
    detected_language: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_eval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # Secret: encrypted evaluator-supplied TMS API key (eval threads only; never logged/returned).
    eval_tms_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ConversationState(Base):
    """Hot mutable state and atomic row-lock target for ownership & STOP gates."""

    __tablename__ = "conversation_state"
    __table_args__ = (
        CheckConstraint(
            f"state IN ({sql_in_values(ConversationStateCode)})",
            name="state_valid",
        ),
        CheckConstraint(
            f"owner IN ({sql_in_values(ConversationOwner)})",
            name="owner_valid",
        ),
        CheckConstraint("owner_version >= 1", name="owner_version_positive"),
        CheckConstraint("reminder_count >= 0 AND reminder_count <= 1", name="reminder_count_max_one"),
        CheckConstraint("low_conf_count >= 0", name="low_conf_count_non_negative"),
        CheckConstraint(
            f"opt_out_confirmation_status IN ({sql_in_values(OptOutConfirmationStatus)})",
            name="opt_out_conf_status_valid",
        ),
        Index("ix_conversation_state_state_owner", "state", "owner"),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    state: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=ConversationStateCode.NDR_CREATED.value,
        server_default=ConversationStateCode.NDR_CREATED.value,
    )
    owner: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=ConversationOwner.AI.value,
        server_default=ConversationOwner.AI.value,
    )
    owner_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    reminder_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    collected_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    low_conf_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    opt_out_confirmation_status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=OptOutConfirmationStatus.NONE.value,
        server_default=OptOutConfirmationStatus.NONE.value,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow, server_default=func.now()
    )


class Message(Base):
    """Ordered conversation transcript combined with transactional outbound outbox."""

    __tablename__ = "messages"
    __table_args__ = (
        # Enforce tenant equality between message, conversation, and suppression at DB level.
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_messages_tenant_conversation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "suppression_id"],
            ["customer_suppressions.tenant_id", "customer_suppressions.id"],
            ondelete="RESTRICT",
            name="fk_messages_tenant_suppression",
        ),
        CheckConstraint(
            f"sender_type IN ({sql_in_values(MessageSenderType)})",
            name="sender_type_valid",
        ),
        CheckConstraint(
            f"message_purpose IN ({sql_in_values(MessagePurpose)})",
            name="message_purpose_valid",
        ),
        CheckConstraint(
            f"dispatch_status IS NULL OR dispatch_status IN ({sql_in_values(DispatchStatus)})",
            name="dispatch_status_valid",
        ),
        # Inbound customer messages carry no outbox dispatch status; outbound rows must have one.
        CheckConstraint(
            "(message_purpose = 'INBOUND' AND dispatch_status IS NULL) "
            "OR (message_purpose <> 'INBOUND' AND dispatch_status IS NOT NULL)",
            name="dispatch_status_matches_purpose",
        ),
        # suppression_id must be set strictly on OPT_OUT_CONFIRMATION messages.
        CheckConstraint(
            "(message_purpose = 'OPT_OUT_CONFIRMATION' AND suppression_id IS NOT NULL) "
            "OR (message_purpose <> 'OPT_OUT_CONFIRMATION' AND suppression_id IS NULL)",
            name="suppression_id_scoped_to_opt_out_conf",
        ),
        CheckConstraint(
            "dispatch_claim_token >= 0",
            name="dispatch_claim_token_non_negative",
        ),
        CheckConstraint(
            "(idempotency_key IS NULL AND idempotency_operator_id IS NULL AND idempotency_payload_hash IS NULL) "
            "OR (idempotency_key IS NOT NULL AND idempotency_operator_id IS NOT NULL AND idempotency_payload_hash IS NOT NULL)",
            name="idempotency_tuple_complete",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR (length(btrim(idempotency_key)) >= 16 AND length(idempotency_key) <= 128)",
            name="idempotency_key_len",
        ),
        CheckConstraint(
            "idempotency_payload_hash IS NULL OR idempotency_payload_hash ~ '^[0-9a-f]{64}$'",
            name="idempotency_hash_hex",
        ),
        Index(
            "uq_messages_conv_external_msg_id",
            "conversation_id",
            "external_msg_id",
            unique=True,
            postgresql_where=text("external_msg_id IS NOT NULL"),
        ),
        Index(
            "uq_messages_single_opt_out_confirmation",
            "conversation_id",
            unique=True,
            postgresql_where=text("message_purpose = 'OPT_OUT_CONFIRMATION'"),
        ),
        Index(
            "uq_messages_operator_reply_idempotency",
            "tenant_id",
            "conversation_id",
            "idempotency_operator_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
        ),
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
        Index("ix_messages_conversation_dispatch", "conversation_id", "dispatch_status"),
        Index(
            "ix_messages_inflight_lease",
            "dispatch_lease_expires_at",
            postgresql_where=text("dispatch_status IN ('CLAIMED', 'DISPATCH_STARTED')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    sender_type: Mapped[str] = mapped_column(Text, nullable=False)
    message_purpose: Mapped[str] = mapped_column(Text, nullable=False)
    suppression_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # body_raw is access-restricted PII storage; never sent to LLMs or logs.
    body_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_redacted: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_meta_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    token_cost_inr: Mapped[Decimal | None] = mapped_column(Numeric(10, 4), nullable=True)
    external_msg_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Transactional outbox columns (outbound rows only; NULL for inbound customer messages).
    dispatch_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatch_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dispatch_claim_token: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    dispatch_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    owner_version_at_claim: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cancelled_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_dispatch_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Durable client idempotency metadata for operator replies (Phase 4.6D / G-4.6-2).
    idempotency_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_operator_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_payload_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class HumanAssignment(Base):
    """Operator takeover and release audit history."""

    __tablename__ = "human_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="RESTRICT",
            name="fk_human_assignments_tenant_conversation",
        ),
        Index(
            "uq_human_assignments_active_conversation",
            "conversation_id",
            unique=True,
            postgresql_where=text("released_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    operator_id: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    taken_over_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
