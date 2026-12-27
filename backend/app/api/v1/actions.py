"""Authorized manual UNKNOWN resolution & suppression visibility APIs (Phase 3.5)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import OperatorPrincipal, Permission, require_permission
from app.models.action import ActionRequest
from app.models.conversation import Conversation
from app.models.enums import ActionStatus, ActionType, ActionVerificationStatus, TmsOptOutStatus
from app.models.shipment import NdrEvent, Shipment
from app.models.tenant import CustomerSuppression
from app.schemas.common import PaginationMeta, SafeResponseModel, StrictRequestModel
from app.services.actions.reconciler import (
    ActionReconciler,
    ManualResolutionCategory,
)

router = APIRouter(tags=["actions", "suppressions"])


class ResolveUnknownActionRequest(StrictRequestModel):
    category: ManualResolutionCategory
    evidence_type: str = Field(min_length=1, max_length=64)
    evidence_ref: str | None = Field(default=None, max_length=128)
    reason_code: str = Field(default="human_review", min_length=1, max_length=64)
    resolution_reason: str = Field(min_length=1, max_length=500)
    confirmed_not_applied: bool = False
    reschedule_reconcile_at: datetime | None = None


class ResolveUnknownActionResponse(SafeResponseModel):
    action_request_id: UUID
    category: ManualResolutionCategory
    action_status: ActionStatus
    verification_status: ActionVerificationStatus
    error_code: str | None = None
    superseded_action_id: UUID | None = None


class SuppressionItemResponse(SafeResponseModel):
    id: UUID
    source: str
    tms_opt_out_status: TmsOptOutStatus
    created_at: datetime


class ActionQueueItemResponse(SafeResponseModel):
    """PII-free action queue row (no idempotency key, payload, or customer PII)."""

    id: UUID
    awb: str
    conversation_id: UUID
    action_type: ActionType
    revision_no: int = Field(ge=1)
    is_current: bool
    status: ActionStatus
    verification_status: ActionVerificationStatus
    error_code: str | None = None
    reconciliation_attempts: int = Field(ge=0)
    updated_at: datetime


class ActionQueueListResponse(SafeResponseModel):
    items: list[ActionQueueItemResponse]
    counts: dict[str, int]
    pagination: PaginationMeta


@router.get("/actions", response_model=ActionQueueListResponse)
async def list_actions(
    response: Response,
    status: ActionStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=25, ge=1, le=100),
    principal: OperatorPrincipal = Depends(require_permission(Permission.RESOLVE_UNKNOWN)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> ActionQueueListResponse:
    """List tenant-scoped, non-eval current recovery actions for operator review."""
    response.headers["Cache-Control"] = "private, no-store"
    with session_factory() as session:
        base_join = (
            select(
                ActionRequest.id,
                Shipment.awb,
                ActionRequest.conversation_id,
                ActionRequest.action_type,
                ActionRequest.revision_no,
                ActionRequest.is_current,
                ActionRequest.status,
                ActionRequest.verification_status,
                ActionRequest.error_code,
                ActionRequest.reconciliation_attempts,
                ActionRequest.updated_at,
            )
            .join(
                Conversation,
                and_(
                    Conversation.tenant_id == ActionRequest.tenant_id,
                    Conversation.id == ActionRequest.conversation_id,
                    Conversation.is_eval.is_(False),
                ),
            )
            .join(
                NdrEvent,
                and_(
                    NdrEvent.tenant_id == ActionRequest.tenant_id,
                    NdrEvent.id == ActionRequest.ndr_event_id,
                ),
            )
            .join(
                Shipment,
                and_(
                    Shipment.tenant_id == ActionRequest.tenant_id,
                    Shipment.id == NdrEvent.shipment_id,
                ),
            )
            .where(
                ActionRequest.tenant_id == principal.tenant_id,
                ActionRequest.is_current.is_(True),
            )
        )

        # Status summary counts across all current live actions in this tenant.
        count_rows = session.execute(
            select(ActionRequest.status, func.count(ActionRequest.id))
            .join(
                Conversation,
                and_(
                    Conversation.tenant_id == ActionRequest.tenant_id,
                    Conversation.id == ActionRequest.conversation_id,
                    Conversation.is_eval.is_(False),
                ),
            )
            .where(
                ActionRequest.tenant_id == principal.tenant_id,
                ActionRequest.is_current.is_(True),
            )
            .group_by(ActionRequest.status)
        ).all()
        counts = {s.value: 0 for s in ActionStatus}
        for st, cnt in count_rows:
            counts[str(st)] = int(cnt)

        filtered = base_join.where(ActionRequest.status == status.value) if status is not None else base_join
        total = int(
            session.execute(select(func.count()).select_from(filtered.subquery())).scalar_one() or 0
        )
        rows = session.execute(
            filtered.order_by(ActionRequest.updated_at.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        ).all()

    return ActionQueueListResponse(
        items=[
            ActionQueueItemResponse(
                id=r.id,
                awb=r.awb,
                conversation_id=r.conversation_id,
                action_type=ActionType(r.action_type),
                revision_no=r.revision_no,
                is_current=r.is_current,
                status=ActionStatus(r.status),
                verification_status=ActionVerificationStatus(r.verification_status),
                error_code=r.error_code,
                reconciliation_attempts=r.reconciliation_attempts,
                updated_at=r.updated_at,
            )
            for r in rows
        ],
        counts=counts,
        pagination=PaginationMeta(
            page=page,
            per_page=per_page,
            total=total,
            total_pages=(total + per_page - 1) // per_page if total > 0 else 0,
            has_next=(page * per_page < total),
        ),
    )


@router.post("/actions/{action_request_id}/resolve-unknown", response_model=ResolveUnknownActionResponse)
async def resolve_unknown_action(
    action_request_id: UUID,
    body: ResolveUnknownActionRequest,
    principal: OperatorPrincipal = Depends(require_permission(Permission.RESOLVE_UNKNOWN)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> ResolveUnknownActionResponse:
    """Strictly authorized manual resolution of an UNKNOWN action (MANAGER/ADMIN only)."""
    # resolve_unknown_manually is DB-only (never calls TMS); pass a minimal read service placeholder safely.
    reconciler = ActionReconciler(
        session_factory=session_factory,
        read_service=None,  # type: ignore[arg-type]
        worker_id=f"manual-{principal.operator_id}",
    )
    # Let ActionServiceError (AppError subclass) propagate to handle_app_error so
    # safe structured codes and request IDs are preserved without leaking internals.
    res = reconciler.resolve_unknown_manually(
        tenant_id=principal.tenant_id,
        action_request_id=action_request_id,
        operator_id=principal.operator_id,
        category=body.category,
        evidence_type=body.evidence_type,
        evidence_ref=body.evidence_ref,
        reason_code=body.reason_code,
        resolution_reason=body.resolution_reason,
        confirmed_not_applied=body.confirmed_not_applied,
        reschedule_reconcile_at=body.reschedule_reconcile_at,
    )

    return ResolveUnknownActionResponse(
        action_request_id=res.action_request_id,
        category=res.category,
        action_status=res.action_status,
        verification_status=res.verification_status,
        error_code=res.error_code,
        superseded_action_id=res.superseded_action_id,
    )


@router.get("/suppressions", response_model=list[SuppressionItemResponse])
async def list_suppressions(
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_SUPPRESSIONS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> list[SuppressionItemResponse]:
    """List tenant-scoped opt-out records without exposing raw phones or phone hashes."""
    with session_factory() as session:
        rows = list(
            session.execute(
                select(CustomerSuppression)
                .where(CustomerSuppression.tenant_id == principal.tenant_id)
                .order_by(CustomerSuppression.created_at.desc())
                .limit(200)
            ).scalars()
        )
    return [
        SuppressionItemResponse(
            id=r.id,
            source=r.source,
            tms_opt_out_status=TmsOptOutStatus(r.tms_opt_out_status),
            created_at=r.created_at,
        )
        for r in rows
    ]
