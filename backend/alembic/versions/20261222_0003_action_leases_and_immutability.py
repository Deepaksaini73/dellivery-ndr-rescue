"""Add action lease/fencing columns, MANUALLY_VERIFIED status, and immutability trigger.

Revision ID: 20261222_0003
Revises: 20261222_0002
Create Date: 2026-12-22

Safety notes (Subphase 2.4B.1):
    - Preserves migrations 20261222_0001 and 20261222_0002 completely unchanged.
    - Preserves verification_status as TEXT + CHECK (not a native PostgreSQL ENUM).
    - Adds BEFORE UPDATE immutability trigger blocking mutation of all 12 action-defining
      columns while allowing legitimate lifecycle updates.
    - Safe downgrade aborts explicitly if any row uses verification_status='MANUALLY_VERIFIED'.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261222_0003"
down_revision: Union[str, Sequence[str], None] = "20261222_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TRIGGER_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION prevent_action_request_immutable_update()
RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
       OR NEW.ndr_event_id IS DISTINCT FROM OLD.ndr_event_id
       OR NEW.conversation_id IS DISTINCT FROM OLD.conversation_id
       OR NEW.action_type IS DISTINCT FROM OLD.action_type
       OR NEW.business_intent_id IS DISTINCT FROM OLD.business_intent_id
       OR NEW.revision_no IS DISTINCT FROM OLD.revision_no
       OR NEW.supersedes_action_id IS DISTINCT FROM OLD.supersedes_action_id
       OR NEW.payload_json IS DISTINCT FROM OLD.payload_json
       OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash
       OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
       OR NEW.created_at IS DISTINCT FROM OLD.created_at
    THEN
        RAISE EXCEPTION 'action_requests defining fields are immutable'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

_CREATE_TRIGGER_SQL = """
CREATE TRIGGER trg_action_requests_immutable_fields
BEFORE UPDATE ON action_requests
FOR EACH ROW
EXECUTE FUNCTION prevent_action_request_immutable_update();
"""

_OFFLINE_DOWNGRADE_GUARD_SQL = """
DO $$
DECLARE
    manual_count BIGINT;
BEGIN
    LOCK TABLE action_requests IN ACCESS EXCLUSIVE MODE;
    SELECT COUNT(*) INTO manual_count
    FROM action_requests
    WHERE verification_status = 'MANUALLY_VERIFIED';
    IF manual_count > 0 THEN
        RAISE EXCEPTION 'Downgrade aborted: % action_requests row(s) use verification_status=''MANUALLY_VERIFIED''.',
            manual_count
            USING ERRCODE = 'check_violation';
    END IF;
END;
$$;
"""


def upgrade() -> None:
    op.add_column("action_requests", sa.Column("claimed_by", sa.Text(), nullable=True))
    op.add_column(
        "action_requests",
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "action_requests",
        sa.Column("next_reconcile_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "action_requests",
        sa.Column("claim_token", sa.BigInteger(), server_default="0", nullable=False),
    )

    op.create_check_constraint(
        "claim_token_non_negative",
        "action_requests",
        "claim_token >= 0",
    )

    # Extend verification_status CHECK constraint (TEXT column, NOT native PG ENUM).
    op.drop_constraint(
        "verification_status_valid",
        "action_requests",
        type_="check",
    )
    op.create_check_constraint(
        "verification_status_valid",
        "action_requests",
        "verification_status IN ('UNVERIFIED', 'VERIFIED', 'MISMATCH', "
        "'RECONCILED_FROM_READ', 'MANUALLY_VERIFIED')",
    )

    # Partial indexes for bounded worker sweeps.
    op.create_index(
        "ix_action_requests_reconcile_due",
        "action_requests",
        ["next_reconcile_at"],
        postgresql_where=sa.text("status = 'UNKNOWN'"),
    )
    op.create_index(
        "ix_action_requests_expired_lease",
        "action_requests",
        ["claim_expires_at"],
        postgresql_where=sa.text("status = 'IN_PROGRESS'"),
    )

    # Database-enforced immutability trigger on action-defining columns.
    op.execute(sa.text(_TRIGGER_FUNCTION_SQL))
    op.execute(sa.text(_CREATE_TRIGGER_SQL))


def downgrade() -> None:
    # Refuse destructive downgrade if any manual verification history exists.
    # Acquire ACCESS EXCLUSIVE lock first so concurrent writers cannot race past the check.
    if not op.get_context().as_sql:
        bind = op.get_bind()
        bind.execute(sa.text("LOCK TABLE action_requests IN ACCESS EXCLUSIVE MODE"))
        manual_count = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM action_requests "
                "WHERE verification_status = 'MANUALLY_VERIFIED'"
            )
        ).scalar_one()
        if manual_count > 0:
            raise RuntimeError(
                f"Downgrade aborted: {manual_count} action_requests row(s) use "
                "verification_status='MANUALLY_VERIFIED'."
            )
    else:
        op.execute(sa.text(_OFFLINE_DOWNGRADE_GUARD_SQL))

    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_action_requests_immutable_fields ON action_requests"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS prevent_action_request_immutable_update()"))

    op.drop_index("ix_action_requests_expired_lease", table_name="action_requests")
    op.drop_index("ix_action_requests_reconcile_due", table_name="action_requests")

    op.drop_constraint(
        "verification_status_valid",
        "action_requests",
        type_="check",
    )
    op.create_check_constraint(
        "verification_status_valid",
        "action_requests",
        "verification_status IN ('UNVERIFIED', 'VERIFIED', 'MISMATCH', 'RECONCILED_FROM_READ')",
    )

    op.drop_constraint(
        "claim_token_non_negative",
        "action_requests",
        type_="check",
    )
    op.drop_column("action_requests", "claim_token")
    op.drop_column("action_requests", "next_reconcile_at")
    op.drop_column("action_requests", "claim_expires_at")
    op.drop_column("action_requests", "claimed_by")
