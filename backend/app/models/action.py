"""Revisioned TMS action requests and individual HTTP attempt records."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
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
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import (
    ActionAttemptOutcome,
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    sql_in_values,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ActionRequest(Base):
    """Logical TMS write action supporting customer-authorized revisions and idempotency."""

    __tablename__ = "action_requests"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_action_requests_idempotency_key"),
        # Supports tenant-scoped composite FKs (action_attempts + self-reference).
        UniqueConstraint("tenant_id", "id", name="uq_action_requests_tenant_id"),
        # Supports payload-hash-bound composite FK from action_attempts.
        UniqueConstraint(
            "tenant_id",
            "id",
            "payload_hash",
            name="uq_action_requests_tenant_id_payload_hash",
        ),
        UniqueConstraint(
            "ndr_event_id",
            "action_type",
            "revision_no",
            name="uq_action_requests_ndr_type_revision",
        ),
        UniqueConstraint(
            "ndr_event_id",
            "business_intent_id",
            name="uq_action_requests_ndr_business_intent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "ndr_event_id"],
            ["ndr_events.tenant_id", "ndr_events.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_ndr",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "ndr_event_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.ndr_event_id", "conversations.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_ndr_conversation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "supersedes_action_id"],
            ["action_requests.tenant_id", "action_requests.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_supersedes",
        ),
        CheckConstraint(
            f"action_type IN ({sql_in_values(ActionType)})",
            name="action_type_valid",
        ),
        CheckConstraint(
            f"status IN ({sql_in_values(ActionStatus)})",
            name="status_valid",
        ),
        CheckConstraint("revision_no >= 1", name="revision_no_positive"),
        CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'",
            name="payload_hash_sha256",
        ),
        CheckConstraint(
            f"verification_status IN ({sql_in_values(ActionVerificationStatus)})",
            name="verification_status_valid",
        ),
        CheckConstraint(
            "reconciliation_attempts >= 0",
            name="reconciliation_attempts_non_negative",
        ),
        CheckConstraint(
            "claim_token >= 0",
            name="claim_token_non_negative",
        ),
        # At most one active/ambiguous action per (ndr_event_id, action_type).
        Index(
            "uq_action_requests_active_ndr_type",
            "ndr_event_id",
            "action_type",
            unique=True,
            postgresql_where=text("status IN ('PENDING', 'IN_PROGRESS', 'UNKNOWN')"),
        ),
        # At most one current revision per (ndr_event_id, action_type); historical rows have is_current=false.
        Index(
            "uq_action_requests_current_ndr_type",
            "ndr_event_id",
            "action_type",
            unique=True,
            postgresql_where=text("is_current = true"),
        ),
        Index("ix_action_requests_status_updated", "status", "updated_at"),
        Index(
            "ix_action_requests_reconcile_due",
            "next_reconcile_at",
            postgresql_where=text("status = 'UNKNOWN'"),
        ),
        Index(
            "ix_action_requests_expired_lease",
            "claim_expires_at",
            postgresql_where=text("status = 'IN_PROGRESS'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    ndr_event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    action_type: Mapped[str] = mapped_column(Text, nullable=False)
    business_intent_id: Mapped[str] = mapped_column(Text, nullable=False)
    revision_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    supersedes_action_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default=ActionStatus.PENDING.value, server_default=ActionStatus.PENDING.value
    )
    verification_status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=ActionVerificationStatus.UNVERIFIED.value,
        server_default=ActionVerificationStatus.UNVERIFIED.value,
    )
    reconciliation_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_reconciled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_reconcile_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    claimed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    claim_token: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    tms_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow, server_default=func.now()
    )


class ActionAttempt(Base):
    """Per-attempt HTTP execution log for a logical ActionRequest (no raw PII/headers)."""

    __tablename__ = "action_attempts"
    __table_args__ = (
        UniqueConstraint("action_request_id", "attempt_no", name="uq_action_attempts_request_attempt"),
        ForeignKeyConstraint(
            ["tenant_id", "action_request_id"],
            ["action_requests.tenant_id", "action_requests.id"],
            ondelete="RESTRICT",
            name="fk_action_attempts_tenant_request",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "action_request_id", "payload_hash"],
            ["action_requests.tenant_id", "action_requests.id", "action_requests.payload_hash"],
            ondelete="RESTRICT",
            name="fk_action_attempts_tenant_request_payload_hash",
        ),
        CheckConstraint("attempt_no >= 1", name="attempt_no_positive"),
        CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'",
            name="payload_hash_sha256",
        ),
        CheckConstraint(
            "http_status IS NULL OR (http_status >= 100 AND http_status <= 599)",
            name="http_status_range",
        ),
        CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="latency_ms_non_negative",
        ),
        CheckConstraint(
            f"outcome IN ({sql_in_values(ActionAttemptOutcome)})",
            name="outcome_valid",
        ),
        Index("ix_action_attempts_action_request_id", "action_request_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    action_request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_hash: Mapped[str] = mapped_column(Text, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
