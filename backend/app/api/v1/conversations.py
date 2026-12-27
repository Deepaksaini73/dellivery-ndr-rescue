"""Authenticated, tenant-isolated conversation, takeover, release & reply APIs (Phase 3.5)."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import and_, exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import RuntimeCrypto, get_runtime_crypto, get_runtime_session_factory
from app.api.v1.shipments import build_action_request_summary
from app.core.auth import OperatorPrincipal, Permission, require_permission
from app.core.exceptions import AppError
from app.core.hashing import compute_payload_hash
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
    OptOutConfirmationStatus,
    TimelineActor,
)
from app.models.ops import AuditLog
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import Tenant
from app.schemas.common import PaginationMeta
from app.schemas.conversation import (
    ConversationDetailResponse,
    ConversationListResponse,
    ConversationMessageResponse,
    ConversationStateSnapshot,
    ConversationSummary,
    HumanReleaseRequest,
    HumanReleaseResponse,
    HumanTakeoverRequest,
    HumanTakeoverResponse,
    OperatorMessageRequest,
)
from app.services.conversation import JOB_DISPATCH_OUTBOX
from app.services.outbox.redaction import (
    normalize_release_reason,
    redact_operator_message_for_transcript,
)
from app.services.outbox.service import TransactionalOutboxService
from app.workers.queue import PostgresJobQueue

router = APIRouter(prefix="/conversations", tags=["conversations"])

_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{16,128}$")


def _validate_idempotency_key(raw: str | None) -> str:
    """Require a valid client-owned Idempotency-Key (never auto-generate server-side)."""
    if raw is None:
        raise AppError(
            "Idempotency-Key header is required for operator replies.",
            code="missing_idempotency_key",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    cleaned = raw.strip()
    if not cleaned or not _IDEMPOTENCY_KEY_RE.fullmatch(cleaned):
        raise AppError(
            "Invalid Idempotency-Key header format.",
            code="invalid_idempotency_key",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return cleaned


def _message_to_response(msg: Message) -> ConversationMessageResponse:
    return ConversationMessageResponse(
        id=msg.id,
        sender_type=MessageSenderType(msg.sender_type),
        message_purpose=MessagePurpose(msg.message_purpose),
        text=msg.body_redacted,
        language=msg.language,
        dispatch_status=DispatchStatus(msg.dispatch_status) if msg.dispatch_status else None,
        token_cost_inr=msg.token_cost_inr,
        created_at=msg.created_at,
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@router.get("", response_model=ConversationListResponse)
async def list_conversations(
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    state: ConversationStateCode | None = Query(default=None),
    owner: ConversationOwner | None = Query(default=None),
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_CONVERSATIONS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> ConversationListResponse:
    tid = principal.tenant_id
    with session_factory() as session:
        q = (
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
                Conversation.tenant_id == tid,
                Conversation.is_eval.is_(False),
                NdrEvent.source != NdrSource.EVAL.value,
                ~exists(select(1).where(Tenant.id == tid, Tenant.is_eval_tenant.is_(True))),
            )
        )
        if state is not None:
            q = q.where(ConversationState.state == state.value)
        if owner is not None:
            q = q.where(ConversationState.owner == owner.value)

        total = int(session.execute(select(func.count()).select_from(q.subquery())).scalar() or 0)
        rows = list(
            session.execute(
                q.order_by(Conversation.started_at.desc(), Conversation.id.desc())
                .offset((page - 1) * per_page)
                .limit(per_page)
            ).all()
        )
    items = [
        ConversationSummary(
            id=conv.id,
            awb=ship.awb,
            brand_name=ship.brand_name,
            reason_code=ndr.reason_code,
            detected_language=conv.detected_language,
            state=ConversationStateCode(st.state),
            owner=ConversationOwner(st.owner),
            owner_version=st.owner_version,
            started_at=conv.started_at,
            resolved_at=conv.resolved_at,
        )
        for conv, st, ndr, ship in rows
    ]
    return ConversationListResponse(
        items=items,
        pagination=PaginationMeta(
            page=page,
            per_page=per_page,
            total=total,
            has_next=(page * per_page) < total,
        ),
    )


@router.get("/{conversation_id}", response_model=ConversationDetailResponse)
async def get_conversation_detail(
    conversation_id: UUID,
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_CONVERSATIONS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> ConversationDetailResponse:
    tid = principal.tenant_id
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
                Conversation.tenant_id == tid,
                Conversation.id == conversation_id,
                Conversation.is_eval.is_(False),
                NdrEvent.source != NdrSource.EVAL.value,
                ~exists(select(1).where(Tenant.id == tid, Tenant.is_eval_tenant.is_(True))),
            )
        ).one_or_none()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        conv, st, ndr, ship = row
        msg_rows = list(
            session.execute(
                select(Message)
                .where(Message.tenant_id == tid, Message.conversation_id == conv.id)
                .order_by(Message.created_at.asc(), Message.id.asc())
            ).scalars()
        )
        latest_action = session.execute(
            select(ActionRequest)
            .where(
                ActionRequest.tenant_id == tid,
                ActionRequest.ndr_event_id == conv.ndr_event_id,
                ActionRequest.conversation_id == conv.id,
                ActionRequest.is_current.is_(True),
            )
            .order_by(ActionRequest.updated_at.desc(), ActionRequest.id.desc())
            .limit(1)
        ).scalar_one_or_none()

    # Never expose messages.body_raw or internal suppression_id!
    return ConversationDetailResponse(
        id=conv.id,
        awb=ship.awb,
        ndr_id=ndr.ndr_id,
        brand_name=ship.brand_name,
        reason_code=ndr.reason_code,
        detected_language=conv.detected_language,
        state_snapshot=ConversationStateSnapshot(
            state=ConversationStateCode(st.state),
            owner=ConversationOwner(st.owner),
            owner_version=st.owner_version,
            reminder_count=st.reminder_count,
            opt_out_confirmation_status=OptOutConfirmationStatus(st.opt_out_confirmation_status),
            updated_at=st.updated_at,
        ),
        messages=[
            ConversationMessageResponse(
                id=m.id,
                sender_type=MessageSenderType(m.sender_type),
                message_purpose=MessagePurpose(m.message_purpose),
                text=m.body_redacted,
                language=m.language,
                dispatch_status=DispatchStatus(m.dispatch_status) if m.dispatch_status else None,
                token_cost_inr=m.token_cost_inr,
                created_at=m.created_at,
            )
            for m in msg_rows
        ],
        latest_action=(
            build_action_request_summary(latest_action) if latest_action is not None else None
        ),
        started_at=conv.started_at,
        resolved_at=conv.resolved_at,
    )


@router.post("/{conversation_id}/takeover", response_model=HumanTakeoverResponse)
async def takeover_conversation(
    conversation_id: UUID,
    body: HumanTakeoverRequest,
    principal: OperatorPrincipal = Depends(require_permission(Permission.TAKEOVER)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
) -> HumanTakeoverResponse:
    outbox = TransactionalOutboxService(
        session_factory=session_factory,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
    )
    try:
        res = outbox.takeover_conversation(
            tenant_id=principal.tenant_id,
            conversation_id=conversation_id,
            operator_id=principal.operator_id,
            reason=body.reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
    except ValueError as exc:
        raise AppError("Conversation cannot be taken over.", code="takeover_not_allowed", status_code=409) from exc

    return HumanTakeoverResponse(
        conversation_id=res.conversation_id,
        owner=ConversationOwner.HUMAN,
        owner_version=res.owner_version,
        state=ConversationStateCode.HUMAN_HANDOFF,
        cancelled_job_count=res.cancelled_jobs,
        cancelled_outbox_message_count=res.cancelled_messages,
        in_flight_ai_message_warning=res.in_flight_ai_message_warning,
        taken_over_at=_utcnow(),
    )


@router.post("/{conversation_id}/release", response_model=HumanReleaseResponse)
async def release_conversation(
    conversation_id: UUID,
    body: HumanReleaseRequest,
    principal: OperatorPrincipal = Depends(require_permission(Permission.RELEASE_TAKEOVER)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
) -> HumanReleaseResponse:
    try:
        clean_reason = normalize_release_reason(body.reason)
    except ValueError as exc:
        raise AppError(
            "Invalid release reason.",
            code="invalid_release_reason",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        ) from exc

    outbox = TransactionalOutboxService(
        session_factory=session_factory,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
    )
    try:
        res = outbox.release_conversation(
            tenant_id=principal.tenant_id,
            conversation_id=conversation_id,
            operator_id=principal.operator_id,
            reason=clean_reason,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
    except ValueError as exc:
        raise AppError("Conversation cannot be released.", code="release_not_allowed", status_code=409) from exc

    with session_factory() as session:
        st = session.execute(
            select(ConversationState.state).where(ConversationState.conversation_id == conversation_id)
        ).scalar_one()

    return HumanReleaseResponse(
        conversation_id=res.conversation_id,
        owner=ConversationOwner.AI,
        owner_version=res.owner_version,
        state=ConversationStateCode(st),
        released_at=_utcnow(),
    )


@router.post("/{conversation_id}/messages", response_model=ConversationMessageResponse)
async def send_operator_message(
    conversation_id: UUID,
    body: OperatorMessageRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    principal: OperatorPrincipal = Depends(require_permission(Permission.REPLY)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
) -> ConversationMessageResponse:
    idem_key = _validate_idempotency_key(idempotency_key)
    payload_hash = compute_payload_hash({"conversation_id": str(conversation_id), "text": body.text})

    outbox = TransactionalOutboxService(
        session_factory=session_factory,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
    )
    queue = PostgresJobQueue(session_factory=session_factory)
    replayed = False
    resp: ConversationMessageResponse | None = None

    def _lookup_existing_idem(session: Session) -> Message | None:
        return session.execute(
            select(Message).where(
                Message.tenant_id == principal.tenant_id,
                Message.conversation_id == conversation_id,
                Message.idempotency_operator_id == principal.operator_id,
                Message.idempotency_key == idem_key,
            )
        ).scalar_one_or_none()

    try:
        with session_factory() as session:
            with session.begin():
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == principal.tenant_id,
                        Conversation.id == conversation_id,
                        Conversation.is_eval.is_(False),
                    )
                ).scalar_one_or_none()
                if conv is None:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

                st = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one()

                # Replay check runs under conversation_state lock before mutable state checks
                # so retrying a timed-out request returns the original logical outcome instead
                # of falsely returning 409 after a later release or STOP.
                existing = _lookup_existing_idem(session)
                if existing is not None:
                    if existing.idempotency_payload_hash != payload_hash:
                        raise AppError(
                            "Idempotency key was already used with a different request payload.",
                            code="idempotency_key_payload_mismatch",
                            status_code=status.HTTP_409_CONFLICT,
                        )
                    replayed = True
                    resp = _message_to_response(existing)
                else:
                    if st.state == ConversationStateCode.OPTED_OUT.value:
                        raise AppError(
                            "Customer has opted out.",
                            code="customer_opted_out",
                            status_code=409,
                        )
                    if st.owner != ConversationOwner.HUMAN.value:
                        raise AppError(
                            "Take over conversation before replying.",
                            code="owner_not_human",
                            status_code=409,
                        )

                    body_redacted, was_redacted, redacted_categories = (
                        redact_operator_message_for_transcript(body.text)
                    )
                    msg = outbox.create_outbound_message(
                        session,
                        tenant_id=principal.tenant_id,
                        conversation_id=conversation_id,
                        sender_type=MessageSenderType.HUMAN,
                        message_purpose=MessagePurpose.HUMAN_REPLY,
                        body_raw=body.text,
                        body_redacted=body_redacted,
                        language=conv.detected_language or "en",
                        dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                        idempotency_key=idem_key,
                        idempotency_operator_id=principal.operator_id,
                        idempotency_payload_hash=payload_hash,
                    )
                    now = _utcnow()
                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=principal.tenant_id,
                            actor_type=TimelineActor.HUMAN.value,
                            actor_id=principal.operator_id,
                            action="operator_reply_queued",
                            entity_type="conversation",
                            entity_id=str(conversation_id),
                            diff_summary={
                                "message_id": str(msg.id),
                                "dispatch_status": DispatchStatus.READY_TO_DISPATCH.value,
                                "was_redacted": was_redacted,
                                "redacted_categories": list(redacted_categories),
                                "idempotency_used": True,
                            },
                            created_at=now,
                        )
                    )
                    session.add(
                        ShipmentTimeline(
                            id=uuid.uuid4(),
                            tenant_id=principal.tenant_id,
                            shipment_id=conv.shipment_id,
                            ndr_event_id=conv.ndr_event_id,
                            event_type="OPERATOR_REPLY_QUEUED",
                            actor=TimelineActor.HUMAN.value,
                            summary="Human operator reply queued for dispatch.",
                            metadata_json={
                                "conversation_id": str(conversation_id),
                                "message_id": str(msg.id),
                                "was_redacted": was_redacted,
                            },
                            created_at=now,
                        )
                    )
                    # Phase 4.6D-R1: enqueue dispatch job atomically in the SAME transaction
                    # as Message, AuditLog, and ShipmentTimeline (all four commit or roll back together).
                    queue.enqueue_in_session(
                        session,
                        tenant_id=principal.tenant_id,
                        conversation_id=conversation_id,
                        job_type=JOB_DISPATCH_OUTBOX,
                        dedup_key=f"dispatch_outbox:{msg.id}",
                        payload_json={
                            "conversation_id": str(conversation_id),
                            "message_id": str(msg.id),
                        },
                    )
                    session.flush()
                    resp = _message_to_response(msg)
    except IntegrityError as exc:
        with session_factory() as session:
            existing = _lookup_existing_idem(session)
            if existing is None:
                raise
            if existing.idempotency_payload_hash != payload_hash:
                raise AppError(
                    "Idempotency key was already used with a different request payload.",
                    code="idempotency_key_payload_mismatch",
                    status_code=status.HTTP_409_CONFLICT,
                ) from exc
            replayed = True
            resp = _message_to_response(existing)

    assert resp is not None
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return resp
