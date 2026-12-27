"""Authenticated, tenant-isolated shipment read APIs (Phase 3.5 + Phase 4.5B hardening).

Hardening implemented:
    - G1: Deterministic latest-NDR ordering (attempted_at DESC, attempt_no DESC, id DESC)
      and explicit ``latest_ndr_conversation_id`` scoped strictly to ``latest_ndr.id``.
    - G2: Strict evaluation-data exclusion (eval tenants, eval NDR source, eval conversations)
      across list, detail, timeline, and nested records. (``Cache-Control: private, no-store``
      is enforced centrally by middleware in ``app.main`` across all status codes.)
    - G3: Single-query window-function CTE removing per-shipment N+1 NDR lookups.
    - G4: Safe ``verification_status``, sanitized ``error_code``, and ``reconciliation_attempts``
      on ``ActionRequestSummary`` without exposing payloads, keys, or raw provider responses.
    - G6: Allowlisted static timeline descriptions & safe actor mapping; never returns raw
      ``summary`` or raw ``metadata_json`` from ``shipment_timeline``.
"""

from __future__ import annotations

import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import OperatorPrincipal, Permission, require_permission
from app.models.action import ActionRequest
from app.models.conversation import Conversation
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    NdrSource,
    TimelineActor,
)
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import Tenant
from app.schemas.common import PaginationMeta
from app.schemas.shipment import (
    ActionRequestSummary,
    NdrEventSummary,
    ShipmentDetailResponse,
    ShipmentListResponse,
    ShipmentSummary,
    ShipmentTimelineItem,
)
from app.services.analytics.activity import TIMELINE_ALLOWLIST

router = APIRouter(prefix="/shipments", tags=["shipments"])

_SAFE_ERROR_CODE_RE = re.compile(r"^[a-z0-9_:-]{1,64}$")
_ALLOWED_ACTORS: frozenset[str] = frozenset(member.value for member in TimelineActor)
_GENERIC_TIMELINE_EVENT_TYPE = "OTHER"
_GENERIC_TIMELINE_DESCRIPTION = "Recorded shipment event."
_GENERIC_TIMELINE_ACTOR = "unknown"


def _mask_pincode(pincode: str | None) -> str | None:
    if not pincode or len(pincode) < 2:
        return None
    return f"****{pincode[-2:]}"


def _sanitize_error_code(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().lower()
    if _SAFE_ERROR_CODE_RE.fullmatch(cleaned):
        return cleaned
    return None


def _parse_verification_status(raw: str | None) -> ActionVerificationStatus | None:
    if not raw:
        return None
    try:
        return ActionVerificationStatus(raw)
    except ValueError:
        return None


def build_action_request_summary(action: ActionRequest) -> ActionRequestSummary:
    """Shared safe serializer for ``ActionRequestSummary`` (G4; zero internal secrets)."""
    return ActionRequestSummary(
        id=action.id,
        action_type=ActionType(action.action_type),
        revision_no=action.revision_no,
        is_current=action.is_current,
        status=ActionStatus(action.status),
        verification_status=_parse_verification_status(action.verification_status),
        error_code=_sanitize_error_code(action.error_code),
        reconciliation_attempts=action.reconciliation_attempts,
        tms_ref=action.tms_ref,
        updated_at=action.updated_at,
    )


def _ndr_is_eval_expr(tenant_id: UUID):
    """True when an NdrEvent is marked eval directly or linked to an eval Conversation."""
    return or_(
        NdrEvent.source == NdrSource.EVAL.value,
        exists(
            select(1).where(
                Conversation.tenant_id == tenant_id,
                Conversation.ndr_event_id == NdrEvent.id,
                Conversation.is_eval.is_(True),
            )
        ),
    )


def _live_tenant_expr(tenant_id: UUID):
    """True when the authenticated tenant is not an evaluation-only tenant."""
    return ~exists(
        select(1).where(
            Tenant.id == tenant_id,
            Tenant.is_eval_tenant.is_(True),
        )
    )


def _shipment_visible_live_expr(tenant_id: UUID):
    """Exclude shipments whose only NDR activity is evaluation traffic (preserve live & NDR-less)."""
    has_live_ndr = exists(
        select(1).where(
            NdrEvent.tenant_id == tenant_id,
            NdrEvent.shipment_id == Shipment.id,
            ~_ndr_is_eval_expr(tenant_id),
        )
    )
    has_any_eval_ndr = exists(
        select(1).where(
            NdrEvent.tenant_id == tenant_id,
            NdrEvent.shipment_id == Shipment.id,
            _ndr_is_eval_expr(tenant_id),
        )
    )
    return or_(has_live_ndr, ~has_any_eval_ndr)


def _map_safe_timeline_item(row: ShipmentTimeline) -> ShipmentTimelineItem:
    """Project a stored timeline row strictly onto allowlisted static descriptions (G6)."""
    entry = TIMELINE_ALLOWLIST.get(row.event_type)
    if entry is None:
        event_type = _GENERIC_TIMELINE_EVENT_TYPE
        description = _GENERIC_TIMELINE_DESCRIPTION
    else:
        event_type = row.event_type
        _cat, description = entry

    actor = row.actor if row.actor in _ALLOWED_ACTORS else _GENERIC_TIMELINE_ACTOR
    return ShipmentTimelineItem(
        id=row.id,
        event_type=event_type,
        description=description,
        actor=actor,
        created_at=row.created_at,
    )


@router.get("", response_model=ShipmentListResponse)
async def list_shipments(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None, max_length=64),
    reason_code: str | None = Query(default=None, max_length=64),
    payment_mode: str | None = Query(default=None, max_length=32),
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_SHIPMENTS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> ShipmentListResponse:
    tid = principal.tenant_id
    with session_factory() as session:
        base_q = select(Shipment).where(
            Shipment.tenant_id == tid,
            _live_tenant_expr(tid),
            _shipment_visible_live_expr(tid),
        )
        if search and search.strip():
            base_q = base_q.where(Shipment.awb.ilike(f"%{search.strip()}%"))
        if payment_mode and payment_mode.strip():
            base_q = base_q.where(func.upper(Shipment.payment_mode) == payment_mode.strip().upper())
        if reason_code and reason_code.strip():
            live_ndr_reason_sub = select(NdrEvent.shipment_id).where(
                NdrEvent.tenant_id == tid,
                NdrEvent.reason_code == reason_code.strip(),
                ~_ndr_is_eval_expr(tid),
            )
            base_q = base_q.where(Shipment.id.in_(live_ndr_reason_sub))

        total = int(
            session.execute(select(func.count()).select_from(base_q.subquery())).scalar() or 0
        )

        # G3: Bounded 2-query retrieval (COUNT + single paginated LEFT JOIN using ROW_NUMBER).
        paged_shipments = (
            base_q.order_by(Shipment.updated_at.desc(), Shipment.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .cte("paged_shipments")
        )

        # G1: Deterministic latest-NDR ordering shared identically with detail endpoint.
        ranked_live_ndrs = (
            select(
                NdrEvent.id.label("ndr_pk"),
                NdrEvent.tenant_id.label("tenant_id"),
                NdrEvent.shipment_id.label("shipment_id"),
                NdrEvent.ndr_id.label("ndr_id"),
                NdrEvent.reason_code.label("reason_code"),
                NdrEvent.courier_remark.label("courier_remark"),
                NdrEvent.attempt_no.label("attempt_no"),
                NdrEvent.attempted_at.label("attempted_at"),
                NdrEvent.source.label("source"),
                func.row_number()
                .over(
                    partition_by=NdrEvent.shipment_id,
                    order_by=[
                        NdrEvent.attempted_at.desc(),
                        NdrEvent.attempt_no.desc(),
                        NdrEvent.id.desc(),
                    ],
                )
                .label("rn"),
            )
            .select_from(NdrEvent)
            .join(
                paged_shipments,
                and_(
                    NdrEvent.tenant_id == paged_shipments.c.tenant_id,
                    NdrEvent.shipment_id == paged_shipments.c.id,
                ),
            )
            .where(
                NdrEvent.tenant_id == tid,
                ~_ndr_is_eval_expr(tid),
            )
            .cte("ranked_live_ndrs")
        )

        rows = list(
            session.execute(
                select(
                    paged_shipments.c.id,
                    paged_shipments.c.awb,
                    paged_shipments.c.brand_name,
                    paged_shipments.c.payment_mode,
                    paged_shipments.c.cod_amount_inr,
                    paged_shipments.c.city,
                    paged_shipments.c.pincode,
                    paged_shipments.c.preferred_language,
                    ranked_live_ndrs.c.ndr_pk,
                    ranked_live_ndrs.c.ndr_id,
                    ranked_live_ndrs.c.reason_code,
                    ranked_live_ndrs.c.courier_remark,
                    ranked_live_ndrs.c.attempt_no,
                    ranked_live_ndrs.c.attempted_at,
                    ranked_live_ndrs.c.source,
                )
                .select_from(paged_shipments)
                .outerjoin(
                    ranked_live_ndrs,
                    and_(
                        ranked_live_ndrs.c.tenant_id == paged_shipments.c.tenant_id,
                        ranked_live_ndrs.c.shipment_id == paged_shipments.c.id,
                        ranked_live_ndrs.c.rn == 1,
                    ),
                )
                .order_by(paged_shipments.c.updated_at.desc(), paged_shipments.c.id.desc())
            ).all()
        )

    items = [
        ShipmentSummary(
            id=r.id,
            awb=r.awb,
            brand_name=r.brand_name,
            payment_mode=r.payment_mode,
            cod_amount_inr=r.cod_amount_inr,
            city=r.city,
            pincode_masked=_mask_pincode(r.pincode),
            preferred_language=r.preferred_language,
            latest_ndr=(
                NdrEventSummary(
                    id=r.ndr_pk,
                    ndr_id=r.ndr_id,
                    reason_code=r.reason_code,
                    courier_remark=r.courier_remark,
                    attempt_no=r.attempt_no,
                    attempted_at=r.attempted_at,
                    source=NdrSource(r.source),
                )
                if r.ndr_pk is not None
                else None
            ),
        )
        for r in rows
    ]
    return ShipmentListResponse(
        items=items,
        pagination=PaginationMeta(
            page=page,
            per_page=per_page,
            total=total,
            has_next=(page * per_page) < total,
        ),
    )


@router.get("/{awb}", response_model=ShipmentDetailResponse)
async def get_shipment_detail(
    awb: str,
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_SHIPMENTS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> ShipmentDetailResponse:
    tid = principal.tenant_id
    with session_factory() as session:
        s = session.execute(
            select(Shipment).where(
                Shipment.tenant_id == tid,
                Shipment.awb == awb.strip(),
                _live_tenant_expr(tid),
                _shipment_visible_live_expr(tid),
            )
        ).scalar_one_or_none()
        if s is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

        # G1: Deterministic latest live NDR selection (never eval).
        latest_ndr = session.execute(
            select(NdrEvent)
            .where(
                NdrEvent.tenant_id == tid,
                NdrEvent.shipment_id == s.id,
                ~_ndr_is_eval_expr(tid),
            )
            .order_by(
                NdrEvent.attempted_at.desc(),
                NdrEvent.attempt_no.desc(),
                NdrEvent.id.desc(),
            )
            .limit(1)
        ).scalar_one_or_none()

        latest_ndr_conversation_id: UUID | None = None
        latest_action: ActionRequest | None = None
        if latest_ndr is not None:
            # G1: Resolve strictly the live conversation attached to this exact latest_ndr.id.
            latest_ndr_conversation_id = session.execute(
                select(Conversation.id).where(
                    Conversation.tenant_id == tid,
                    Conversation.ndr_event_id == latest_ndr.id,
                    Conversation.is_eval.is_(False),
                )
            ).scalar_one_or_none()

            # G2/G4: Latest current action strictly scoped to this live latest_ndr.
            action_q = select(ActionRequest).where(
                ActionRequest.tenant_id == tid,
                ActionRequest.ndr_event_id == latest_ndr.id,
                ActionRequest.is_current.is_(True),
            )
            if latest_ndr_conversation_id is not None:
                action_q = action_q.where(
                    ActionRequest.conversation_id == latest_ndr_conversation_id
                )
            else:
                action_q = action_q.join(
                    Conversation,
                    and_(
                        Conversation.tenant_id == ActionRequest.tenant_id,
                        Conversation.id == ActionRequest.conversation_id,
                        Conversation.is_eval.is_(False),
                    ),
                )
            latest_action = session.execute(
                action_q.order_by(ActionRequest.updated_at.desc(), ActionRequest.id.desc()).limit(1)
            ).scalar_one_or_none()

    return ShipmentDetailResponse(
        id=s.id,
        awb=s.awb,
        brand_name=s.brand_name,
        payment_mode=s.payment_mode,
        cod_amount_inr=s.cod_amount_inr,
        city=s.city,
        pincode_masked=_mask_pincode(s.pincode),
        preferred_language=s.preferred_language,
        customer_phone_masked="******" if s.customer_phone_enc else None,
        latest_ndr=(
            NdrEventSummary(
                id=latest_ndr.id,
                ndr_id=latest_ndr.ndr_id,
                reason_code=latest_ndr.reason_code,
                courier_remark=latest_ndr.courier_remark,
                attempt_no=latest_ndr.attempt_no,
                attempted_at=latest_ndr.attempted_at,
                source=NdrSource(latest_ndr.source),
            )
            if latest_ndr is not None
            else None
        ),
        latest_ndr_conversation_id=latest_ndr_conversation_id,
        latest_action=(
            build_action_request_summary(latest_action) if latest_action is not None else None
        ),
        updated_at=s.updated_at,
    )


@router.get("/{awb}/timeline", response_model=list[ShipmentTimelineItem])
async def get_shipment_timeline(
    awb: str,
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_SHIPMENTS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> list[ShipmentTimelineItem]:
    tid = principal.tenant_id
    with session_factory() as session:
        s = session.execute(
            select(Shipment.id).where(
                Shipment.tenant_id == tid,
                Shipment.awb == awb.strip(),
                _live_tenant_expr(tid),
                _shipment_visible_live_expr(tid),
            )
        ).scalar_one_or_none()
        if s is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

        # G2: Exclude timeline rows referencing an eval NDR/conversation (preserve NULL ndr_event_id rows on live shipments).
        eval_ndr_sub = select(NdrEvent.id).where(
            NdrEvent.tenant_id == tid,
            NdrEvent.shipment_id == s,
            _ndr_is_eval_expr(tid),
        )
        rows = list(
            session.execute(
                select(ShipmentTimeline)
                .where(
                    ShipmentTimeline.tenant_id == tid,
                    ShipmentTimeline.shipment_id == s,
                    or_(
                        ShipmentTimeline.ndr_event_id.is_(None),
                        ShipmentTimeline.ndr_event_id.notin_(eval_ndr_sub),
                    ),
                )
                .order_by(ShipmentTimeline.created_at.asc(), ShipmentTimeline.id.asc())
            ).scalars()
        )
    # G6: Return strictly allowlisted static descriptions; never raw summary or metadata_json.
    return [_map_safe_timeline_item(r) for r in rows]
