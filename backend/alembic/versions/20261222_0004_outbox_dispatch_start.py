"""Add atomic outbox dispatch-start marker, claim fencing token, and lease expiry.

Revision ID: 20261222_0004
Revises: 20261222_0003
Create Date: 2026-12-23

Safety notes (Phase 2 critical correctness fix):
    - Preserves migrations 20261222_0001, 20261222_0002, and 20261222_0003 unchanged.
    - Preserves messages.dispatch_status as TEXT + CHECK (not a native PostgreSQL ENUM).
    - Adds DISPATCH_STARTED status to prevent duplicate provider dispatch and close the
      claim-to-send STOP/takeover race.
    - Adds dispatch_started_at, dispatch_claim_token (BIGINT >= 0), and
      dispatch_lease_expires_at plus partial sweep index ix_messages_inflight_lease.
    - Safe downgrade acquires ACCESS EXCLUSIVE lock and aborts explicitly if any row
      uses dispatch_status='DISPATCH_STARTED'.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261222_0004"
down_revision: Union[str, Sequence[str], None] = "20261222_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OLD_DISPATCH_STATUS_CHECK = (
    "dispatch_status IS NULL OR dispatch_status IN ("
    "'DRAFT', 'READY_TO_DISPATCH', 'CLAIMED', 'DISPATCHED', 'DISPATCH_FAILED', "
    "'CANCELLED_BY_TAKEOVER', 'CANCELLED_BY_OPT_OUT', 'UNKNOWN_DISPATCH')"
)
_NEW_DISPATCH_STATUS_CHECK = (
    "dispatch_status IS NULL OR dispatch_status IN ("
    "'DRAFT', 'READY_TO_DISPATCH', 'CLAIMED', 'DISPATCH_STARTED', 'DISPATCHED', "
    "'DISPATCH_FAILED', 'CANCELLED_BY_TAKEOVER', 'CANCELLED_BY_OPT_OUT', 'UNKNOWN_DISPATCH')"
)

_OFFLINE_DOWNGRADE_GUARD_SQL = """
DO $$
DECLARE
    started_count BIGINT;
BEGIN
    LOCK TABLE messages IN ACCESS EXCLUSIVE MODE;
    SELECT COUNT(*) INTO started_count
    FROM messages
    WHERE dispatch_status = 'DISPATCH_STARTED';
    IF started_count > 0 THEN
        RAISE EXCEPTION 'Downgrade aborted: % messages row(s) use dispatch_status=''DISPATCH_STARTED''.',
            started_count
            USING ERRCODE = 'check_violation';
    END IF;
END;
$$;
"""


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column("dispatch_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "messages",
        sa.Column("dispatch_claim_token", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column(
        "messages",
        sa.Column("dispatch_lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "dispatch_claim_token_non_negative",
        "messages",
        "dispatch_claim_token >= 0",
    )

    op.drop_constraint("dispatch_status_valid", "messages", type_="check")
    op.create_check_constraint(
        "dispatch_status_valid",
        "messages",
        _NEW_DISPATCH_STATUS_CHECK,
    )

    op.create_index(
        "ix_messages_inflight_lease",
        "messages",
        ["dispatch_lease_expires_at"],
        postgresql_where=sa.text("dispatch_status IN ('CLAIMED', 'DISPATCH_STARTED')"),
    )


def downgrade() -> None:
    if not op.get_context().as_sql:
        bind = op.get_bind()
        bind.execute(sa.text("LOCK TABLE messages IN ACCESS EXCLUSIVE MODE"))
        started_count = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM messages "
                "WHERE dispatch_status = 'DISPATCH_STARTED'"
            )
        ).scalar_one()
        if started_count > 0:
            raise RuntimeError(
                f"Downgrade aborted: {started_count} messages row(s) use "
                "dispatch_status='DISPATCH_STARTED'."
            )
    else:
        op.execute(sa.text(_OFFLINE_DOWNGRADE_GUARD_SQL))

    op.drop_index("ix_messages_inflight_lease", table_name="messages")
    op.drop_constraint("dispatch_status_valid", "messages", type_="check")
    op.create_check_constraint(
        "dispatch_status_valid",
        "messages",
        _OLD_DISPATCH_STATUS_CHECK,
    )
    op.drop_constraint("dispatch_claim_token_non_negative", "messages", type_="check")
    op.drop_column("messages", "dispatch_lease_expires_at")
    op.drop_column("messages", "dispatch_claim_token")
    op.drop_column("messages", "dispatch_started_at")
