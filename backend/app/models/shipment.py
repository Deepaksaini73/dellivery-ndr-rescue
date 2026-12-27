"""Shipment, NDR event, and append-only shipment timeline models."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import NdrSource, TimelineActor, sql_in_values


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Shipment(Base):
    """Current shipment snapshot per tenant + AWB."""

    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "awb", name="uq_shipments_tenant_awb"),
        # Supports tenant-scoped composite FKs from child tables.
        UniqueConstraint("tenant_id", "id", name="uq_shipments_tenant_id"),
        CheckConstraint("cod_amount_inr >= 0", name="cod_amount_non_negative"),
        Index("ix_shipments_tenant_brand", "tenant_id", "brand_name"),
        Index("ix_shipments_tenant_phone_hash", "tenant_id", "customer_phone_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    awb: Mapped[str] = mapped_column(Text, nullable=False)
    brand_name: Mapped[str] = mapped_column(Text, nullable=False)
    payment_mode: Mapped[str] = mapped_column(Text, nullable=False)
    cod_amount_inr: Mapped[int] = mapped_column(Integer, nullable=False)
    # PII-bearing fields: encrypted / access-restricted per ARCHITECTURE.md §10.
    customer_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_phone_hash: Mapped[str] = mapped_column(Text, nullable=False)
    customer_phone_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    city: Mapped[str | None] = mapped_column(Text, nullable=True)
    pincode: Mapped[str | None] = mapped_column(Text, nullable=True)
    address_line1_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow, server_default=func.now()
    )


class NdrEvent(Base):
    """Immutable ingested NDR record deduplicated per (tenant_id, ndr_id)."""

    __tablename__ = "ndr_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "ndr_id", name="uq_ndr_events_tenant_ndr_id"),
        # Supports tenant-scoped composite FKs from child tables.
        UniqueConstraint("tenant_id", "id", name="uq_ndr_events_tenant_id"),
        # Supports shipment-consistent composite FK from shipment_timeline.
        UniqueConstraint("tenant_id", "shipment_id", "id", name="uq_ndr_events_tenant_shipment_id"),
        ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            ondelete="RESTRICT",
            name="fk_ndr_events_tenant_shipment",
        ),
        CheckConstraint("attempt_no >= 1", name="attempt_no_positive"),
        CheckConstraint(
            f"source IN ({sql_in_values(NdrSource)})",
            name="source_valid",
        ),
        Index("ix_ndr_events_tenant_reason", "tenant_id", "reason_code"),
        Index("ix_ndr_events_attempted_at", "attempted_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    ndr_id: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str] = mapped_column(Text, nullable=False)
    courier_remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    items_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class ShipmentTimeline(Base):
    """Append-only, PII-safe chronological shipment event log."""

    __tablename__ = "shipment_timeline"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            ondelete="RESTRICT",
            name="fk_shipment_timeline_tenant_shipment",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "shipment_id", "ndr_event_id"],
            ["ndr_events.tenant_id", "ndr_events.shipment_id", "ndr_events.id"],
            ondelete="RESTRICT",
            name="fk_shipment_timeline_tenant_shipment_ndr",
        ),
        CheckConstraint(
            f"actor IN ({sql_in_values(TimelineActor)})",
            name="actor_valid",
        ),
        Index("ix_shipment_timeline_shipment_created", "shipment_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False
    )
    shipment_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    ndr_event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
