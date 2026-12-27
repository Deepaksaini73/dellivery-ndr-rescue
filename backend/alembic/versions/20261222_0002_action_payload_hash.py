"""Add payload_hash binding and reconciliation metadata to action tables.

Revision ID: 20261222_0002
Revises: 20261222_0001
Create Date: 2026-12-22

Safety strategy (Subphase 2.1):
    1. Preserves revision 20261222_0001 completely unchanged.
    2. Adds ``payload_hash`` as NULLABLE initially on both tables.
    3. Backfills existing rows in online mode using Python's exact canonical JSON
       SHA-256 algorithm (never assumes PostgreSQL ``jsonb::text`` matches Python).
    4. Validates zero NULL or malformed hashes before setting NOT NULL and CHECKs.
    5. Adds parent ``UNIQUE (tenant_id, id, payload_hash)`` and composite FK
       ``(tenant_id, action_request_id, payload_hash)`` with ``ON DELETE RESTRICT``
       while preserving the existing ``fk_action_attempts_tenant_request`` FK.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.core.hashing import compute_payload_hash, is_valid_sha256_hex

revision: str = "20261222_0002"
down_revision: Union[str, Sequence[str], None] = "20261222_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _backfill_and_validate_hashes() -> None:
    """Backfill payload hashes using Python canonical JSON and validate every row."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, payload_json FROM action_requests WHERE payload_hash IS NULL")
    ).fetchall()
    for row_id, payload_json in rows:
        if payload_json is None or not isinstance(payload_json, dict):
            raise RuntimeError(
                f"Cannot backfill payload_hash for action_requests.id={row_id}: "
                "payload_json must be a JSON object."
            )
        digest = compute_payload_hash(payload_json)
        bind.execute(
            sa.text("UPDATE action_requests SET payload_hash = :digest WHERE id = :id"),
            {"digest": digest, "id": row_id},
        )

    bind.execute(
        sa.text(
            "UPDATE action_attempts AS aa "
            "SET payload_hash = ar.payload_hash "
            "FROM action_requests AS ar "
            "WHERE aa.action_request_id = ar.id "
            "AND aa.tenant_id = ar.tenant_id "
            "AND aa.payload_hash IS NULL"
        )
    )

    bad_requests = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM action_requests "
            "WHERE payload_hash IS NULL OR payload_hash !~ '^[0-9a-f]{64}$'"
        )
    ).scalar_one()
    if bad_requests != 0:
        raise RuntimeError(
            f"Migration aborted: {bad_requests} action_requests rows have missing or invalid payload_hash."
        )

    bad_attempts = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM action_attempts "
            "WHERE payload_hash IS NULL OR payload_hash !~ '^[0-9a-f]{64}$'"
        )
    ).scalar_one()
    if bad_attempts != 0:
        raise RuntimeError(
            f"Migration aborted: {bad_attempts} action_attempts rows have missing or invalid payload_hash."
        )

    # Double-check in Python that every non-empty backfilled hash matches canonical JSON.
    check_rows = bind.execute(
        sa.text("SELECT id, payload_json, payload_hash FROM action_requests")
    ).fetchall()
    for row_id, payload_json, stored_hash in check_rows:
        if not is_valid_sha256_hex(stored_hash):
            raise RuntimeError(f"Invalid SHA-256 hex stored for action_requests.id={row_id}.")
        if isinstance(payload_json, dict) and compute_payload_hash(payload_json) != stored_hash:
            raise RuntimeError(
                f"Backfilled payload_hash mismatch for action_requests.id={row_id}."
            )


def upgrade() -> None:
    # 1. Add columns safely (payload_hash nullable initially for online backfill).
    op.add_column("action_requests", sa.Column("payload_hash", sa.Text(), nullable=True))
    op.add_column(
        "action_requests",
        sa.Column(
            "verification_status",
            sa.Text(),
            server_default="UNVERIFIED",
            nullable=False,
        ),
    )
    op.add_column(
        "action_requests",
        sa.Column(
            "reconciliation_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "action_requests",
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("action_requests", sa.Column("error_code", sa.Text(), nullable=True))
    op.add_column("action_attempts", sa.Column("payload_hash", sa.Text(), nullable=True))

    # 2. Online backfill & strict validation using Python canonical JSON SHA-256.
    if not op.get_context().as_sql:
        _backfill_and_validate_hashes()
    else:
        op.execute(
            sa.text(
                "-- NOTE: Run online migration to backfill action_requests.payload_hash and "
                "action_attempts.payload_hash with Python canonical JSON SHA-256 before NOT NULL."
            )
        )

    # 3. Tighten payload_hash to NOT NULL.
    op.alter_column("action_requests", "payload_hash", existing_type=sa.Text(), nullable=False)
    op.alter_column("action_attempts", "payload_hash", existing_type=sa.Text(), nullable=False)

    # 4. Add CHECK constraints (unprefixed names; NAMING_CONVENTION adds ck_<table>_).
    op.create_check_constraint(
        "payload_hash_sha256",
        "action_requests",
        "payload_hash ~ '^[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        "verification_status_valid",
        "action_requests",
        "verification_status IN ('UNVERIFIED', 'VERIFIED', 'MISMATCH', 'RECONCILED_FROM_READ')",
    )
    op.create_check_constraint(
        "reconciliation_attempts_non_negative",
        "action_requests",
        "reconciliation_attempts >= 0",
    )
    op.create_check_constraint(
        "payload_hash_sha256",
        "action_attempts",
        "payload_hash ~ '^[0-9a-f]{64}$'",
    )

    # 5. Add parent unique constraint and payload-hash-bound composite FK (ON DELETE RESTRICT).
    op.create_unique_constraint(
        "uq_action_requests_tenant_id_payload_hash",
        "action_requests",
        ["tenant_id", "id", "payload_hash"],
    )
    op.create_foreign_key(
        "fk_action_attempts_tenant_request_payload_hash",
        "action_attempts",
        "action_requests",
        ["tenant_id", "action_request_id", "payload_hash"],
        ["tenant_id", "id", "payload_hash"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_action_attempts_tenant_request_payload_hash",
        "action_attempts",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_action_requests_tenant_id_payload_hash",
        "action_requests",
        type_="unique",
    )
    op.drop_constraint(
        "payload_hash_sha256",
        "action_attempts",
        type_="check",
    )
    op.drop_constraint(
        "reconciliation_attempts_non_negative",
        "action_requests",
        type_="check",
    )
    op.drop_constraint(
        "verification_status_valid",
        "action_requests",
        type_="check",
    )
    op.drop_constraint(
        "payload_hash_sha256",
        "action_requests",
        type_="check",
    )
    op.drop_column("action_attempts", "payload_hash")
    op.drop_column("action_requests", "error_code")
    op.drop_column("action_requests", "last_reconciled_at")
    op.drop_column("action_requests", "reconciliation_attempts")
    op.drop_column("action_requests", "verification_status")
    op.drop_column("action_requests", "payload_hash")
