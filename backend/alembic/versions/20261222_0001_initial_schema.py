"""Initial approved 14-table schema for Dellivery NDR Rescue.

Revision ID: 20261222_0001
Revises: None
Create Date: 2026-12-22

Note: Written against ARCHITECTURE.md §8 and SQLAlchemy 2 metadata in Phase 0.4.
NOT applied to any live Supabase/PostgreSQL database during Phase 0.4.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261222_0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. tenants
    op.create_table(
        "tenants",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("tms_api_key_ref", sa.Text(), nullable=True),
        sa.Column("is_eval_tenant", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("rate_limit_rpm", sa.Integer(), server_default="25", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tenants"),
        sa.UniqueConstraint("name", name="uq_tenants_name"),
        sa.CheckConstraint("rate_limit_rpm > 0", name="rate_limit_rpm_positive"),
    )

    # 2. customer_suppressions
    op.create_table(
        "customer_suppressions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("phone_hash", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("awb", sa.Text(), nullable=True),
        sa.Column("tms_opt_out_status", sa.Text(), server_default="PENDING", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_customer_suppressions"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_customer_suppressions_tenant_id_tenants",
        ),
        sa.UniqueConstraint(
            "tenant_id", "phone_hash", name="uq_customer_suppressions_tenant_phone_hash"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_customer_suppressions_tenant_id"),
        sa.CheckConstraint(
            "tms_opt_out_status IN ('PENDING', 'SUCCEEDED', 'UNKNOWN', 'FAILED_NEEDS_REVIEW')",
            name="tms_opt_out_status_valid",
        ),
    )

    # 3. shipments
    op.create_table(
        "shipments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("awb", sa.Text(), nullable=False),
        sa.Column("brand_name", sa.Text(), nullable=False),
        sa.Column("payment_mode", sa.Text(), nullable=False),
        sa.Column("cod_amount_inr", sa.Integer(), nullable=False),
        sa.Column("customer_name", sa.Text(), nullable=True),
        sa.Column("customer_phone_hash", sa.Text(), nullable=False),
        sa.Column("customer_phone_enc", sa.Text(), nullable=True),
        sa.Column("city", sa.Text(), nullable=True),
        sa.Column("pincode", sa.Text(), nullable=True),
        sa.Column("address_line1_enc", sa.Text(), nullable=True),
        sa.Column("preferred_language", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_shipments"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_shipments_tenant_id_tenants",
        ),
        sa.UniqueConstraint("tenant_id", "awb", name="uq_shipments_tenant_awb"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_shipments_tenant_id"),
        sa.CheckConstraint("cod_amount_inr >= 0", name="cod_amount_non_negative"),
    )
    op.create_index("ix_shipments_tenant_brand", "shipments", ["tenant_id", "brand_name"])
    op.create_index(
        "ix_shipments_tenant_phone_hash", "shipments", ["tenant_id", "customer_phone_hash"]
    )

    # 4. ndr_events
    op.create_table(
        "ndr_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("shipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ndr_id", sa.Text(), nullable=False),
        sa.Column("reason_code", sa.Text(), nullable=False),
        sa.Column("courier_remark", sa.Text(), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("items_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ndr_events"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_ndr_events_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            ondelete="RESTRICT",
            name="fk_ndr_events_tenant_shipment",
        ),
        sa.UniqueConstraint("tenant_id", "ndr_id", name="uq_ndr_events_tenant_ndr_id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ndr_events_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "shipment_id", "id", name="uq_ndr_events_tenant_shipment_id"
        ),
        sa.CheckConstraint("attempt_no >= 1", name="attempt_no_positive"),
        sa.CheckConstraint(
            "source IN ('webhook', 'poll', 'sandbox', 'eval')",
            name="source_valid",
        ),
    )
    op.create_index("ix_ndr_events_tenant_reason", "ndr_events", ["tenant_id", "reason_code"])
    op.create_index("ix_ndr_events_attempted_at", "ndr_events", ["attempted_at"])

    # 5. conversations
    op.create_table(
        "conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ndr_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("shipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.Text(), server_default="chat", nullable=False),
        sa.Column("detected_language", sa.Text(), nullable=True),
        sa.Column("is_eval", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("eval_tms_key_enc", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_conversations_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shipment_id", "ndr_event_id"],
            ["ndr_events.tenant_id", "ndr_events.shipment_id", "ndr_events.id"],
            ondelete="RESTRICT",
            name="fk_conversations_tenant_shipment_ndr",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            ondelete="RESTRICT",
            name="fk_conversations_tenant_shipment",
        ),
        sa.UniqueConstraint("ndr_event_id", name="uq_conversations_ndr_event_id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "ndr_event_id", "id", name="uq_conversations_tenant_ndr_id"
        ),
    )
    op.create_index(
        "ix_conversations_tenant_eval_started",
        "conversations",
        ["tenant_id", "is_eval", "started_at"],
    )

    # 6. conversation_state
    op.create_table(
        "conversation_state",
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("state", sa.Text(), server_default="NDR_CREATED", nullable=False),
        sa.Column("owner", sa.Text(), server_default="AI", nullable=False),
        sa.Column("owner_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("reminder_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("collected_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("low_conf_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "opt_out_confirmation_status", sa.Text(), server_default="NONE", nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("conversation_id", name="pk_conversation_state"),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            ondelete="CASCADE",
            name="fk_conversation_state_conversation_id_conversations",
        ),
        sa.CheckConstraint(
            "state IN ('NDR_CREATED', 'CONTACT_PENDING', 'WAITING_FOR_CUSTOMER', "
            "'COLLECTING_INFORMATION', 'VALIDATING_INFORMATION', 'ACTION_PENDING', "
            "'ACTION_IN_PROGRESS', 'RESOLVED', 'NO_REPLY', 'HUMAN_HANDOFF', "
            "'OPTED_OUT', 'RTO_CONFIRMED', 'CLOSED')",
            name="state_valid",
        ),
        sa.CheckConstraint("owner IN ('AI', 'HUMAN')", name="owner_valid"),
        sa.CheckConstraint("owner_version >= 1", name="owner_version_positive"),
        sa.CheckConstraint(
            "reminder_count >= 0 AND reminder_count <= 1",
            name="reminder_count_max_one",
        ),
        sa.CheckConstraint(
            "low_conf_count >= 0", name="low_conf_count_non_negative"
        ),
        sa.CheckConstraint(
            "opt_out_confirmation_status IN ('NONE', 'CLAIMED', 'DISPATCHED', "
            "'DELIVERY_FAILED', 'UNKNOWN_DISPATCH')",
            name="opt_out_conf_status_valid",
        ),
    )
    op.create_index("ix_conversation_state_state_owner", "conversation_state", ["state", "owner"])

    # 7. messages
    op.create_table(
        "messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sender_type", sa.Text(), nullable=False),
        sa.Column("message_purpose", sa.Text(), nullable=False),
        sa.Column("suppression_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("body_raw", sa.Text(), nullable=True),
        sa.Column("body_redacted", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("ai_meta_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("token_cost_inr", sa.Numeric(precision=10, scale=4), nullable=True),
        sa.Column("external_msg_id", sa.Text(), nullable=True),
        sa.Column("dispatch_status", sa.Text(), nullable=True),
        sa.Column("claimed_by", sa.Text(), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("owner_version_at_claim", sa.Integer(), nullable=True),
        sa.Column("cancelled_reason", sa.Text(), nullable=True),
        sa.Column("external_dispatch_id", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_messages"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_messages_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_messages_tenant_conversation",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "suppression_id"],
            ["customer_suppressions.tenant_id", "customer_suppressions.id"],
            ondelete="RESTRICT",
            name="fk_messages_tenant_suppression",
        ),
        sa.CheckConstraint(
            "sender_type IN ('customer', 'ai', 'human', 'system')",
            name="sender_type_valid",
        ),
        sa.CheckConstraint(
            "message_purpose IN ('INBOUND', 'NORMAL_RECOVERY', 'REMINDER', "
            "'HUMAN_REPLY', 'OPT_OUT_CONFIRMATION', 'SYSTEM_NOTICE')",
            name="message_purpose_valid",
        ),
        sa.CheckConstraint(
            "dispatch_status IS NULL OR dispatch_status IN ('DRAFT', 'READY_TO_DISPATCH', "
            "'CLAIMED', 'DISPATCHED', 'DISPATCH_FAILED', 'CANCELLED_BY_TAKEOVER', "
            "'CANCELLED_BY_OPT_OUT', 'UNKNOWN_DISPATCH')",
            name="dispatch_status_valid",
        ),
        sa.CheckConstraint(
            "(message_purpose = 'INBOUND' AND dispatch_status IS NULL) "
            "OR (message_purpose <> 'INBOUND' AND dispatch_status IS NOT NULL)",
            name="dispatch_status_matches_purpose",
        ),
        sa.CheckConstraint(
            "(message_purpose = 'OPT_OUT_CONFIRMATION' AND suppression_id IS NOT NULL) "
            "OR (message_purpose <> 'OPT_OUT_CONFIRMATION' AND suppression_id IS NULL)",
            name="suppression_id_scoped_to_opt_out_conf",
        ),
    )
    op.create_index(
        "uq_messages_conv_external_msg_id",
        "messages",
        ["conversation_id", "external_msg_id"],
        unique=True,
        postgresql_where=sa.text("external_msg_id IS NOT NULL"),
    )
    op.create_index(
        "uq_messages_single_opt_out_confirmation",
        "messages",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("message_purpose = 'OPT_OUT_CONFIRMATION'"),
    )
    op.create_index("ix_messages_conversation_created", "messages", ["conversation_id", "created_at"])
    op.create_index(
        "ix_messages_conversation_dispatch", "messages", ["conversation_id", "dispatch_status"]
    )

    # 8. action_requests
    op.create_table(
        "action_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ndr_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action_type", sa.Text(), nullable=False),
        sa.Column("business_intent_id", sa.Text(), nullable=False),
        sa.Column("revision_no", sa.Integer(), server_default="1", nullable=False),
        sa.Column("supersedes_action_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("is_current", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="PENDING", nullable=False),
        sa.Column("tms_ref", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_action_requests"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ndr_event_id"],
            ["ndr_events.tenant_id", "ndr_events.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_ndr",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ndr_event_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.ndr_event_id", "conversations.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_ndr_conversation",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "supersedes_action_id"],
            ["action_requests.tenant_id", "action_requests.id"],
            ondelete="RESTRICT",
            name="fk_action_requests_tenant_supersedes",
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_action_requests_idempotency_key"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_action_requests_tenant_id"),
        sa.UniqueConstraint(
            "ndr_event_id",
            "action_type",
            "revision_no",
            name="uq_action_requests_ndr_type_revision",
        ),
        sa.UniqueConstraint(
            "ndr_event_id",
            "business_intent_id",
            name="uq_action_requests_ndr_business_intent",
        ),
        sa.CheckConstraint(
            "action_type IN ('reattempt', 'address_update', 'prepaid', 'rto', 'opt_out')",
            name="action_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'IN_PROGRESS', 'SUCCEEDED', 'FAILED', 'UNKNOWN', 'SUPERSEDED')",
            name="status_valid",
        ),
        sa.CheckConstraint("revision_no >= 1", name="revision_no_positive"),
    )
    op.create_index(
        "uq_action_requests_active_ndr_type",
        "action_requests",
        ["ndr_event_id", "action_type"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'IN_PROGRESS', 'UNKNOWN')"),
    )
    op.create_index(
        "uq_action_requests_current_ndr_type",
        "action_requests",
        ["ndr_event_id", "action_type"],
        unique=True,
        postgresql_where=sa.text("is_current = true"),
    )
    op.create_index(
        "ix_action_requests_status_updated", "action_requests", ["status", "updated_at"]
    )

    # 9. action_attempts
    op.create_table(
        "action_attempts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action_request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_action_attempts"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_action_attempts_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "action_request_id"],
            ["action_requests.tenant_id", "action_requests.id"],
            ondelete="RESTRICT",
            name="fk_action_attempts_tenant_request",
        ),
        sa.UniqueConstraint(
            "action_request_id", "attempt_no", name="uq_action_attempts_request_attempt"
        ),
        sa.CheckConstraint("attempt_no >= 1", name="attempt_no_positive"),
        sa.CheckConstraint(
            "http_status IS NULL OR (http_status >= 100 AND http_status <= 599)",
            name="http_status_range",
        ),
        sa.CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="latency_ms_non_negative",
        ),
        sa.CheckConstraint(
            "outcome IN ('SUCCEEDED', 'RETRYABLE', 'TERMINAL', 'UNKNOWN')",
            name="outcome_valid",
        ),
    )
    op.create_index(
        "ix_action_attempts_action_request_id", "action_attempts", ["action_request_id"]
    )

    # 10. shipment_timeline
    op.create_table(
        "shipment_timeline",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("shipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ndr_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_shipment_timeline"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_shipment_timeline_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shipment_id"],
            ["shipments.tenant_id", "shipments.id"],
            ondelete="RESTRICT",
            name="fk_shipment_timeline_tenant_shipment",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shipment_id", "ndr_event_id"],
            ["ndr_events.tenant_id", "ndr_events.shipment_id", "ndr_events.id"],
            ondelete="RESTRICT",
            name="fk_shipment_timeline_tenant_shipment_ndr",
        ),
        sa.CheckConstraint(
            "actor IN ('system', 'ai', 'human', 'tms', 'customer')",
            name="actor_valid",
        ),
    )
    op.create_index(
        "ix_shipment_timeline_shipment_created",
        "shipment_timeline",
        ["shipment_id", "created_at"],
    )

    # 11. human_assignments
    op.create_table(
        "human_assignments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operator_id", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "taken_over_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_human_assignments"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_human_assignments_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="RESTRICT",
            name="fk_human_assignments_tenant_conversation",
        ),
    )
    op.create_index(
        "uq_human_assignments_active_conversation",
        "human_assignments",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("released_at IS NULL"),
    )

    # 12. background_jobs
    op.create_table(
        "background_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("job_type", sa.Text(), nullable=False),
        sa.Column("dedup_key", sa.Text(), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.Text(), server_default="PENDING", nullable=False),
        sa.Column(
            "run_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="5", nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_background_jobs"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_background_jobs_tenant_id_tenants",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="RESTRICT",
            name="fk_background_jobs_tenant_conversation",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'DONE', 'CANCELLED', 'FAILED')",
            name="status_valid",
        ),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        sa.CheckConstraint("max_attempts >= 1", name="max_attempts_positive"),
        sa.CheckConstraint("attempts <= max_attempts", name="attempts_within_max"),
    )
    op.create_index(
        "uq_background_jobs_tenant_active_dedup_key",
        "background_jobs",
        ["tenant_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'RUNNING')"),
    )
    op.create_index("ix_background_jobs_status_run_at", "background_jobs", ["status", "run_at"])
    op.create_index(
        "ix_background_jobs_conversation_status",
        "background_jobs",
        ["conversation_id", "status"],
    )

    # 13. webhook_events
    op.create_table(
        "webhook_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("external_event_id", sa.Text(), nullable=True),
        sa.Column("ndr_id", sa.Text(), nullable=True),
        sa.Column("processed_status", sa.Text(), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_webhook_events"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_webhook_events_tenant_id_tenants",
        ),
    )
    op.create_index(
        "uq_webhook_events_tenant_external_id",
        "webhook_events",
        ["tenant_id", "external_event_id"],
        unique=True,
        postgresql_where=sa.text("external_event_id IS NOT NULL"),
    )
    op.create_index("ix_webhook_events_received_at", "webhook_events", ["received_at"])
    op.create_index("ix_webhook_events_ndr_id", "webhook_events", ["ndr_id"])

    # 14. audit_logs
    op.create_table(
        "audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Text(), nullable=False),
        sa.Column("diff_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_audit_logs_tenant_id_tenants",
        ),
    )
    op.create_index(
        "ix_audit_logs_tenant_entity_created",
        "audit_logs",
        ["tenant_id", "entity_type", "entity_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("webhook_events")
    op.drop_table("background_jobs")
    op.drop_table("human_assignments")
    op.drop_table("shipment_timeline")
    op.drop_table("action_attempts")
    op.drop_table("action_requests")
    op.drop_table("messages")
    op.drop_table("conversation_state")
    op.drop_table("conversations")
    op.drop_table("ndr_events")
    op.drop_table("shipments")
    op.drop_table("customer_suppressions")
    op.drop_table("tenants")
