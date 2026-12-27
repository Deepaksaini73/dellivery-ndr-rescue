"""Controlled operator account provisioning CLI (Phase 4.2).

Usage (from ``backend/`` with DATABASE_URL configured):
    python scripts/provision_operator.py \
        --tenant-name "dellivery-pilot" --create-tenant \
        --email "admin@example.com" --full-name "Pilot Admin" --role ADMIN

Security invariants:
    - No hardcoded default admin password.
    - Never accepts a plaintext ``--password`` CLI flag (uses getpass or --password-stdin).
    - Prevents duplicate emails and prints zero secrets or password hashes.
"""

from __future__ import annotations

import argparse
import getpass
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.auth import OperatorRole, normalize_email  # noqa: E402
from app.core.passwords import hash_password, validate_new_password  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.models.enums import TimelineActor  # noqa: E402
from app.models.operator import Operator  # noqa: E402
from app.models.ops import AuditLog  # noqa: E402
from app.models.tenant import Tenant  # noqa: E402


def provision_operator(
    session_factory: sessionmaker[Session],
    *,
    tenant_name: str,
    create_tenant: bool,
    email: str,
    full_name: str,
    role: OperatorRole,
    password: str,
) -> dict[str, str | bool]:
    """Create one operator account safely (rejects duplicates and weak passwords)."""
    clean_tenant = tenant_name.strip()
    clean_email = normalize_email(email)
    clean_name = full_name.strip()
    if not clean_tenant:
        raise ValueError("Tenant name must not be empty.")
    if not clean_email or "@" not in clean_email:
        raise ValueError("A valid email address is required.")
    if not clean_name:
        raise ValueError("Full name must not be empty.")
    validate_new_password(password)

    now = datetime.now(timezone.utc)
    pw_hash = hash_password(password)

    with session_factory() as db:
        with db.begin():
            tenant = db.execute(select(Tenant).where(Tenant.name == clean_tenant)).scalar_one_or_none()
            if tenant is None:
                if not create_tenant:
                    raise ValueError("Tenant not found (pass --create-tenant to create it).")
                tenant = Tenant(id=uuid.uuid4(), name=clean_tenant, is_eval_tenant=False)
                db.add(tenant)
                db.flush()

            existing = db.execute(select(Operator.id).where(Operator.email == clean_email)).scalar_one_or_none()
            if existing is not None:
                raise ValueError("An operator with that email already exists.")

            op = Operator(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                email=clean_email,
                full_name=clean_name,
                password_hash=pw_hash,
                role=role.value,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            db.add(op)
            db.flush()
            db.add(
                AuditLog(
                    id=uuid.uuid4(),
                    tenant_id=tenant.id,
                    actor_type=TimelineActor.SYSTEM.value,
                    actor_id="cli:provision_operator",
                    action="operator_provisioned",
                    entity_type="operator",
                    entity_id=str(op.id),
                    diff_summary={"role": op.role, "is_active": True},
                    created_at=now,
                )
            )
            return {
                "operator_id": str(op.id),
                "tenant_id": str(tenant.id),
                "role": op.role,
                "is_active": op.is_active,
            }


def _read_password(use_stdin: bool) -> str:
    if use_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Operator password (min 12 chars): ")
    second = getpass.getpass("Confirm password: ")
    if first != second:
        raise ValueError("Passwords do not match.")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision an operator account safely.")
    parser.add_argument("--tenant-name", required=True, help="Existing tenant name (or new with --create-tenant).")
    parser.add_argument("--create-tenant", action="store_true", help="Create tenant if missing.")
    parser.add_argument("--email", required=True, help="Normalized login email.")
    parser.add_argument("--full-name", required=True, help="Operator display name.")
    parser.add_argument("--role", required=True, choices=[r.value for r in OperatorRole])
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read password from stdin instead of interactive prompt.",
    )
    args = parser.parse_args(argv)

    try:
        password = _read_password(args.password_stdin)
        summary = provision_operator(
            get_session_factory(),
            tenant_name=args.tenant_name,
            create_tenant=args.create_tenant,
            email=args.email,
            full_name=args.full_name,
            role=OperatorRole(args.role),
            password=password,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"PROVISIONED operator_id={summary['operator_id']} "
        f"tenant_id={summary['tenant_id']} role={summary['role']} is_active={summary['is_active']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
