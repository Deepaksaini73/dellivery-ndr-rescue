"""Tenant-scoped ADMIN-only operator management endpoints (Phase 4.2)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import (
    OperatorPrincipal,
    OperatorRole,
    Permission,
    normalize_email,
    require_permission,
    revoke_all_operator_sessions,
)
from app.core.exceptions import AppError
from app.core.passwords import hash_password
from app.models.enums import TimelineActor
from app.models.operator import Operator
from app.models.ops import AuditLog
from app.schemas.auth import (
    CreateOperatorRequest,
    OperatorListResponse,
    OperatorSummaryResponse,
    UpdateOperatorRequest,
)

router = APIRouter(prefix="/operators", tags=["operators"])


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_summary(op: Operator) -> OperatorSummaryResponse:
    return OperatorSummaryResponse(
        id=op.id,
        tenant_id=op.tenant_id,
        email=op.email,
        full_name=op.full_name,
        role=OperatorRole(op.role),
        is_active=op.is_active,
        last_login_at=op.last_login_at,
        created_at=op.created_at,
        updated_at=op.updated_at,
    )


@router.get("", response_model=OperatorListResponse)
async def list_operators(
    principal: OperatorPrincipal = Depends(require_permission(Permission.MANAGE_OPERATORS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> OperatorListResponse:
    with session_factory() as db:
        rows = list(
            db.execute(
                select(Operator)
                .where(Operator.tenant_id == principal.tenant_id)
                .order_by(Operator.created_at.asc())
            ).scalars()
        )
    return OperatorListResponse(items=[_to_summary(row) for row in rows])


@router.post("", response_model=OperatorSummaryResponse, status_code=status.HTTP_201_CREATED)
async def create_operator(
    body: CreateOperatorRequest,
    principal: OperatorPrincipal = Depends(require_permission(Permission.MANAGE_OPERATORS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> OperatorSummaryResponse:
    """Create a new operator strictly inside ``principal.tenant_id`` (ADMIN only)."""
    email = normalize_email(body.email)
    full_name = body.full_name.strip()
    if not full_name:
        raise AppError("Full name must not be blank.", code="validation_error", status_code=422)
    try:
        pw_hash = hash_password(body.password)
    except ValueError as exc:
        raise AppError(str(exc), code="weak_password", status_code=422) from exc

    now = _utcnow()
    op = Operator(
        id=uuid.uuid4(),
        tenant_id=principal.tenant_id,
        email=email,
        full_name=full_name,
        password_hash=pw_hash,
        role=body.role.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    try:
        with session_factory() as db:
            with db.begin():
                db.add(op)
                db.flush()
                db.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=principal.tenant_id,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id=principal.operator_id,
                        action="operator_created",
                        entity_type="operator",
                        entity_id=str(op.id),
                        diff_summary={"role": op.role, "is_active": True},
                        created_at=now,
                    )
                )
    except IntegrityError as exc:
        raise AppError(
            "An operator with that email already exists.",
            code="operator_already_exists",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc

    return _to_summary(op)


@router.patch("/{operator_id}", response_model=OperatorSummaryResponse)
async def update_operator(
    operator_id: UUID,
    body: UpdateOperatorRequest,
    principal: OperatorPrincipal = Depends(require_permission(Permission.MANAGE_OPERATORS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> OperatorSummaryResponse:
    """Update role, active flag, or name; revokes active sessions on role/active changes."""
    now = _utcnow()
    with session_factory() as db:
        with db.begin():
            op = db.execute(
                select(Operator)
                .where(
                    Operator.tenant_id == principal.tenant_id,
                    Operator.id == operator_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if op is None:
                raise AppError("Operator not found.", code="operator_not_found", status_code=404)

            is_self = str(op.id) == principal.operator_id
            if is_self and body.is_active is False:
                raise AppError(
                    "Administrators cannot deactivate their own account.",
                    code="cannot_deactivate_self",
                    status_code=409,
                )
            if is_self and body.role is not None and body.role != OperatorRole.ADMIN:
                raise AppError(
                    "Administrators cannot remove their own ADMIN role.",
                    code="cannot_demote_self",
                    status_code=409,
                )

            revoked_sessions = 0
            changes: dict[str, object] = {}
            if body.role is not None and body.role.value != op.role:
                changes["old_role"] = op.role
                changes["new_role"] = body.role.value
                op.role = body.role.value
                revoked_sessions = revoke_all_operator_sessions(
                    db, tenant_id=principal.tenant_id, operator_id=op.id, now=now
                )
            if body.is_active is not None and body.is_active != op.is_active:
                changes["old_is_active"] = op.is_active
                changes["new_is_active"] = body.is_active
                op.is_active = body.is_active
                if not body.is_active:
                    revoked_sessions = revoke_all_operator_sessions(
                        db, tenant_id=principal.tenant_id, operator_id=op.id, now=now
                    )
            if body.full_name is not None:
                trimmed = body.full_name.strip()
                if not trimmed:
                    raise AppError("Full name must not be blank.", code="validation_error", status_code=422)
                op.full_name = trimmed
                changes["full_name_updated"] = True

            op.updated_at = now
            if changes:
                changes["revoked_sessions"] = revoked_sessions
                db.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=principal.tenant_id,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id=principal.operator_id,
                        action="operator_updated",
                        entity_type="operator",
                        entity_id=str(op.id),
                        diff_summary=changes,
                        created_at=now,
                    )
                )
            dto = _to_summary(op)
    return dto
