"""Authorized, PII-free operational observability endpoint (GAP-14 foundation).

Security invariants:
    - Requires ``Permission.VIEW_METRICS`` (never public!).
    - Strictly scoped to ``principal.tenant_id`` (never accepts query/body tenant_id).
    - Emits ``Cache-Control: private, no-store`` (enforced both here and centrally in ``main.py``).
    - Exposes aggregate counts and worker heartbeat metadata only — zero PII, phones, AWBs, or API keys.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import Field
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import OperatorPrincipal, Permission, require_permission
from app.core.config import Settings, get_settings
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import ActionStatus, ActionType, ActionVerificationStatus
from app.models.shipment import NdrEvent, Shipment
from app.schemas.common import PaginationMeta, SafeResponseModel
from app.services.ai.extractor import extract_deterministic_fields
from app.services.ops.heartbeat import OpsObservabilitySnapshot, snapshot_observability
from app.services.outbox.redaction import redact_operator_message_for_transcript

router = APIRouter(prefix="/ops", tags=["ops"])

REDACTED_MESSAGE_PLACEHOLDER = "[Message redacted]"
_NAME_INTRO_MASK_RE = __import__("re").compile(
    r"(?i)\b(my\s+name\s+is|i\s+am|this\s+is|mera\s+naam|naam\s+hai|call\s+me)\s+([A-Za-z][A-Za-z' -]{1,40})"
)


def _redact_eval_message_for_display(
    *,
    body_redacted: str | None,
    body_raw: str | None,
    customer_name: str | None = None,
    known_city: str | None = None,
) -> str:
    """Return redacted text for eval viewer so harmless replies stay readable while PII is masked."""
    if body_redacted and body_redacted.strip():
        return body_redacted
    if not body_raw or not body_raw.strip():
        return REDACTED_MESSAGE_PLACEHOLDER

    # 1. Run deterministic operator-transcript redactor (phones, emails, OTPs, tokens, secrets).
    working, _changed, cats = redact_operator_message_for_transcript(body_raw)
    if "FAIL_CLOSED_SENSITIVE" in cats or "INVALID_INPUT" in cats:
        return REDACTED_MESSAGE_PLACEHOLDER

    # 2. Mask deterministic address fields (line1, landmark, city, pincode).
    from app.services.ai.extractor import DEFAULT_KNOWN_CITIES

    cities = DEFAULT_KNOWN_CITIES
    if known_city and known_city.strip():
        cities = cities | frozenset({known_city.strip().lower()})
    ext = extract_deterministic_fields(body_raw, known_cities=cities)
    for span, marker in (
        (ext.line1, "[ADDRESS]"),
        (ext.landmark, "[ADDRESS]"),
        (ext.city, "[CITY]"),
    ):
        if span and span.strip():
            working = __import__("re").sub(
                __import__("re").escape(span.strip()),
                marker,
                working,
                flags=__import__("re").IGNORECASE,
            )
    for pin in (*ext.pincode_candidates, *ext.invalid_pincode_candidates):
        working = __import__("re").sub(rf"(?<!\d){__import__('re').escape(pin)}(?!\d)", "[PINCODE]", working)

    # 3. Mask known customer name tokens and self-introduced names.
    if customer_name and customer_name.strip():
        working = __import__("re").sub(
            __import__("re").escape(customer_name.strip()),
            "[NAME]",
            working,
            flags=__import__("re").IGNORECASE,
        )
    working = _NAME_INTRO_MASK_RE.sub(lambda m: f"{m.group(1)} [NAME]", working)
    return working.strip() or REDACTED_MESSAGE_PLACEHOLDER


class EvalViewerActionSummary(SafeResponseModel):
    action_type: ActionType
    revision_no: int = Field(ge=1)
    status: ActionStatus
    verification_status: ActionVerificationStatus
    error_code: str | None = None
    updated_at: datetime


class EvalViewerConversationItem(SafeResponseModel):
    id: UUID
    awb: str
    brand_name: str | None = None
    ndr_reason_code: str
    attempt_no: int
    payment_mode: str
    state: str
    owner: str
    detected_language: str | None = None
    latest_action: EvalViewerActionSummary | None = None
    message_count: int
    started_at: datetime
    updated_at: datetime


class EvalViewerListResponse(SafeResponseModel):
    items: list[EvalViewerConversationItem]
    pagination: PaginationMeta


class EvalViewerMessageItem(SafeResponseModel):
    id: UUID
    sender_type: str
    text: str
    language: str | None = None
    created_at: datetime


class EvalViewerDetailResponse(SafeResponseModel):
    id: UUID
    awb: str
    brand_name: str | None = None
    ndr_reason_code: str
    attempt_no: int
    payment_mode: str
    city: str | None = None
    pincode_masked: str | None = None
    state: str
    owner: str
    detected_language: str | None = None
    started_at: datetime
    updated_at: datetime
    latest_action: EvalViewerActionSummary | None = None
    actions: list[EvalViewerActionSummary] = Field(default_factory=list)
    messages: list[EvalViewerMessageItem] = Field(default_factory=list)


@router.get("/eval-conversations", response_model=EvalViewerListResponse)
async def list_eval_conversations(
    response: Response,
    awb: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=50),
    principal: OperatorPrincipal = Depends(require_permission(Permission.MANAGE_OPERATORS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> EvalViewerListResponse:
    """ADMIN-only read-only list of isolated is_eval=true /chat sessions (redacted, zero PII/secrets)."""
    _ = principal
    response.headers["Cache-Control"] = "private, no-store"
    awb_filter = awb.strip() if awb else ""

    with session_factory() as session:
        msg_count_sub = (
            select(Message.conversation_id, func.count(Message.id).label("msg_count"))
            .group_by(Message.conversation_id)
            .subquery()
        )
        base = (
            select(
                Conversation.id,
                Shipment.awb,
                Shipment.brand_name,
                NdrEvent.reason_code,
                NdrEvent.attempt_no,
                Shipment.payment_mode,
                ConversationState.state,
                ConversationState.owner,
                Conversation.detected_language,
                func.coalesce(msg_count_sub.c.msg_count, 0).label("message_count"),
                Conversation.started_at,
                ConversationState.updated_at,
            )
            .join(ConversationState, ConversationState.conversation_id == Conversation.id)
            .join(
                NdrEvent,
                and_(
                    NdrEvent.tenant_id == Conversation.tenant_id,
                    NdrEvent.id == Conversation.ndr_event_id,
                ),
            )
            .join(
                Shipment,
                and_(
                    Shipment.tenant_id == Conversation.tenant_id,
                    Shipment.id == Conversation.shipment_id,
                ),
            )
            .outerjoin(msg_count_sub, msg_count_sub.c.conversation_id == Conversation.id)
            .where(Conversation.is_eval.is_(True))
        )
        if awb_filter:
            base = base.where(Shipment.awb.ilike(f"%{awb_filter}%"))

        total = int(
            session.execute(select(func.count()).select_from(base.subquery())).scalar_one() or 0
        )
        rows = session.execute(
            base.order_by(ConversationState.updated_at.desc(), Conversation.started_at.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        ).all()

        conv_ids = [r.id for r in rows]
        latest_actions: dict[UUID, EvalViewerActionSummary] = {}
        if conv_ids:
            action_rows = list(
                session.execute(
                    select(ActionRequest)
                    .where(
                        ActionRequest.conversation_id.in_(conv_ids),
                        ActionRequest.is_current.is_(True),
                    )
                    .order_by(ActionRequest.updated_at.desc())
                ).scalars()
            )
            for act in action_rows:
                if act.conversation_id not in latest_actions:
                    latest_actions[act.conversation_id] = EvalViewerActionSummary(
                        action_type=ActionType(act.action_type),
                        revision_no=act.revision_no,
                        status=ActionStatus(act.status),
                        verification_status=ActionVerificationStatus(act.verification_status),
                        error_code=act.error_code,
                        updated_at=act.updated_at,
                    )

    return EvalViewerListResponse(
        items=[
            EvalViewerConversationItem(
                id=r.id,
                awb=r.awb,
                brand_name=r.brand_name,
                ndr_reason_code=r.reason_code,
                attempt_no=r.attempt_no,
                payment_mode=r.payment_mode,
                state=r.state,
                owner=r.owner,
                detected_language=r.detected_language,
                latest_action=latest_actions.get(r.id),
                message_count=int(r.message_count or 0),
                started_at=r.started_at,
                updated_at=r.updated_at,
            )
            for r in rows
        ],
        pagination=PaginationMeta(
            page=page,
            per_page=per_page,
            total=total,
            total_pages=(total + per_page - 1) // per_page if total > 0 else 0,
            has_next=(page * per_page < total),
        ),
    )


@router.get("/eval-conversations/{conversation_id}", response_model=EvalViewerDetailResponse)
async def get_eval_conversation_detail(
    conversation_id: UUID,
    response: Response,
    principal: OperatorPrincipal = Depends(require_permission(Permission.MANAGE_OPERATORS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> EvalViewerDetailResponse:
    """ADMIN-only read-only redacted detail for one isolated is_eval=true session."""
    _ = principal
    response.headers["Cache-Control"] = "private, no-store"
    with session_factory() as session:
        row = session.execute(
            select(Conversation, ConversationState, NdrEvent, Shipment)
            .join(ConversationState, ConversationState.conversation_id == Conversation.id)
            .join(
                NdrEvent,
                and_(
                    NdrEvent.tenant_id == Conversation.tenant_id,
                    NdrEvent.id == Conversation.ndr_event_id,
                ),
            )
            .join(
                Shipment,
                and_(
                    Shipment.tenant_id == Conversation.tenant_id,
                    Shipment.id == Conversation.shipment_id,
                ),
            )
            .where(
                Conversation.id == conversation_id,
                Conversation.is_eval.is_(True),
            )
        ).one_or_none()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        conv, st, ndr, ship = row

        action_rows = list(
            session.execute(
                select(ActionRequest)
                .where(
                    ActionRequest.tenant_id == conv.tenant_id,
                    ActionRequest.conversation_id == conv.id,
                    ActionRequest.is_current.is_(True),
                )
                .order_by(ActionRequest.updated_at.desc())
            ).scalars()
        )
        msg_rows = list(
            session.execute(
                select(Message)
                .where(
                    Message.tenant_id == conv.tenant_id,
                    Message.conversation_id == conv.id,
                )
                .order_by(Message.created_at.asc(), Message.id.asc())
                .limit(100)
            ).scalars()
        )

    actions = [
        EvalViewerActionSummary(
            action_type=ActionType(a.action_type),
            revision_no=a.revision_no,
            status=ActionStatus(a.status),
            verification_status=ActionVerificationStatus(a.verification_status),
            error_code=a.error_code,
            updated_at=a.updated_at,
        )
        for a in action_rows
    ]
    safe_messages: list[EvalViewerMessageItem] = []
    for m in msg_rows:
        safe_text = _redact_eval_message_for_display(
            body_redacted=m.body_redacted,
            body_raw=m.body_raw,
            customer_name=ship.customer_name,
            known_city=ship.city,
        )
        safe_messages.append(
            EvalViewerMessageItem(
                id=m.id,
                sender_type=m.sender_type,
                text=safe_text,
                language=m.language,
                created_at=m.created_at,
            )
        )

    pincode_masked = (
        f"****{ship.pincode[-2:]}" if ship.pincode and len(ship.pincode) >= 2 else None
    )
    return EvalViewerDetailResponse(
        id=conv.id,
        awb=ship.awb,
        brand_name=ship.brand_name,
        ndr_reason_code=ndr.reason_code,
        attempt_no=ndr.attempt_no,
        payment_mode=ship.payment_mode,
        city=ship.city,
        pincode_masked=pincode_masked,
        state=st.state,
        owner=st.owner,
        detected_language=conv.detected_language,
        started_at=conv.started_at,
        updated_at=st.updated_at,
        latest_action=actions[0] if actions else None,
        actions=actions,
        messages=safe_messages,
    )


@router.get("/observability", response_model=OpsObservabilitySnapshot)
async def get_ops_observability(
    response: Response,
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_METRICS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    settings: Settings = Depends(get_settings),
) -> OpsObservabilitySnapshot:
    """Return tenant-scoped queue health, worker heartbeat, and low-cardinality error counters."""
    response.headers["Cache-Control"] = "private, no-store"
    return snapshot_observability(
        session_factory,
        tenant_id=principal.tenant_id,
        stale_after_seconds=settings.worker_heartbeat_stale_seconds,
    )
