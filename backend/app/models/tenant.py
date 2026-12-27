"""Tenant and STOP suppression models."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import TmsOptOutStatus, sql_in_values


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Tenant(Base):
    """Sandbox/org isolation unit and TMS API key secret reference."""

    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("rate_limit_rpm > 0", name="rate_limit_rpm_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    tms_api_key_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_eval_tenant: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    automation_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, nullable=False, default=25, server_default="25")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class CustomerSuppression(Base):
    """Tenant-scoped permanent STOP / opt-out blocklist (hashed phone only)."""

    __tablename__ = "customer_suppressions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "phone_hash", name="uq_customer_suppressions_tenant_phone_hash"),
        # Supports tenant-scoped composite FK from messages.suppression_id.
        UniqueConstraint("tenant_id", "id", name="uq_customer_suppressions_tenant_id"),
        CheckConstraint(
            f"tms_opt_out_status IN ({sql_in_values(TmsOptOutStatus)})",
            name="tms_opt_out_status_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    phone_hash: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    awb: Mapped[str | None] = mapped_column(Text, nullable=True)
    tms_opt_out_status: Mapped[str] = mapped_column(
        Text, nullable=False, default=TmsOptOutStatus.PENDING.value, server_default=TmsOptOutStatus.PENDING.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
