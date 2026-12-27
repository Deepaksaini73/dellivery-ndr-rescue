"""Add durable operator-reply idempotency columns and unique index (Phase 4.6D / G-4.6-2).

Revision ID: 20261226_0006
Revises: 20261225_0005
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226_0006"
down_revision = "20261225_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("idempotency_key", sa.Text(), nullable=True))
    op.add_column("messages", sa.Column("idempotency_operator_id", sa.Text(), nullable=True))
    op.add_column("messages", sa.Column("idempotency_payload_hash", sa.Text(), nullable=True))

    op.create_check_constraint(
        op.f("ck_messages_idempotency_tuple_complete"),
        "messages",
        "(idempotency_key IS NULL AND idempotency_operator_id IS NULL AND idempotency_payload_hash IS NULL) "
        "OR (idempotency_key IS NOT NULL AND idempotency_operator_id IS NOT NULL AND idempotency_payload_hash IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_messages_idempotency_key_len"),
        "messages",
        "idempotency_key IS NULL OR (length(btrim(idempotency_key)) >= 16 AND length(idempotency_key) <= 128)",
    )
    op.create_check_constraint(
        op.f("ck_messages_idempotency_hash_hex"),
        "messages",
        "idempotency_payload_hash IS NULL OR idempotency_payload_hash ~ '^[0-9a-f]{64}$'",
    )
    op.create_index(
        "uq_messages_operator_reply_idempotency",
        "messages",
        ["tenant_id", "conversation_id", "idempotency_operator_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_messages_operator_reply_idempotency",
        table_name="messages",
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    op.drop_constraint(op.f("ck_messages_idempotency_hash_hex"), "messages", type_="check")
    op.drop_constraint(op.f("ck_messages_idempotency_key_len"), "messages", type_="check")
    op.drop_constraint(op.f("ck_messages_idempotency_tuple_complete"), "messages", type_="check")

    op.drop_column("messages", "idempotency_payload_hash")
    op.drop_column("messages", "idempotency_operator_id")
    op.drop_column("messages", "idempotency_key")
