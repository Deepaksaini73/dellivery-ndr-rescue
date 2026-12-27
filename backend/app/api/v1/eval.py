"""Exact assessment evaluator endpoints (Phase 3.5).

Preserved verbatim contracts:
    POST /api/eval/conversations
        Request:  { "awb": str, "tms_api_key": str }
        Response: { "conversation_id": UUID, "messages": [{ "text": str }] }

    POST /api/eval/conversations/{id}/messages
        Request:  { "text": str }
        Response: { "messages": [{ "text": str }] }

Security & isolation invariants:
    - Uses the evaluator-supplied ``tms_api_key`` against the real TMS client
      for that exact evaluation conversation (never hardcoded pilot AWBs!).
    - NEVER stores the raw API key — encrypts with ``PIIEnvelopeCipher``
      (``aad=f"{tenant_id}:eval_tms_key_enc"``) and decrypts strictly in memory.
    - ``is_eval=True`` isolates dashboard/metrics ONLY — never skips TMS writes.
    - Completes synchronous TMS execution & verification before returning.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import (
    RuntimeCrypto,
    get_runtime_ai_extractor,
    get_runtime_crypto,
    get_runtime_model_name,
    get_runtime_session_factory,
    get_tms_client_builder,
)
from app.core.config import Settings, get_settings
from app.core.crypto import CryptoError
from app.core.exceptions import AppError
from app.services.ops.rate_limit import check_and_increment_rate_limit, hash_rate_limit_key
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
)
from app.models.shipment import NdrEvent, Shipment
from app.models.tenant import Tenant
from app.schemas.eval import (
    EvalConversationContextResponse,
    EvalConversationCreateRequest,
    EvalConversationCreateResponse,
    EvalHistoryMessageItem,
    EvalMessageItem,
    EvalMessageRequest,
    EvalMessageResponse,
    EvalShipmentItemContext,
    EvalWorkflowContext,
)
from app.services.actions.executor import ActionExecutor
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import AIExtractor
from app.services.conversation import ConversationOrchestrator, render_template
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService
from app.services.outbox.service import TransactionalOutboxService
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import SuppressionService
from app.services.tms.client import TMSClient
from app.services.tms.exceptions import (
    TMSAuthenticationError,
    TMSError,
    TMSNotFoundError,
    TMSPermissionError,
)
from app.services.tms.reads import TMSReadService
from app.services.tms.writes import TMSWriteService

router = APIRouter(prefix="/eval", tags=["eval"])


def _eval_tenant_name(api_key: str) -> str:
    # Opaque non-reversible key fingerprint for tenant isolation (never stores raw key!).
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:24]
    return f"eval-{digest}"


def _build_eval_orchestrator(
    *,
    session_factory: sessionmaker[Session],
    crypto: RuntimeCrypto,
    ai_extractor: AIExtractor,
    model_name: str,
    tms_client: TMSClient,
) -> ConversationOrchestrator:
    reads = TMSReadService(tms_client)
    writes = TMSWriteService(tms_client)
    pin_policy = PincodePolicy(reads)
    sup = SuppressionService(
        session_factory=session_factory,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
    )
    outbox = TransactionalOutboxService(
        session_factory=session_factory,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
    )
    revs = ActionRevisionCreator(
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
        pincode_policy=pin_policy,
    )
    executor = ActionExecutor(
        session_factory=session_factory,
        tms_client=tms_client,
        write_service=writes,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
        pincode_policy=pin_policy,
    )
    return ConversationOrchestrator(
        session_factory=session_factory,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
        ai_extractor=ai_extractor,
        model_name=model_name,
        suppression_service=sup,
        outbox_service=outbox,
        revision_creator=revs,
        action_executor=executor,
        pincode_policy=pin_policy,
    )


def _enforce_eval_rate_limit(
    request: Request,
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    namespace: str,
    limit: int,
) -> None:
    """Apply generous shared PG rate limit to /api/eval/* without breaking evaluator flows."""
    client_ip = request.client.host if request.client and request.client.host else "unknown"
    with session_factory() as rl_db:
        with rl_db.begin():
            decision = check_and_increment_rate_limit(
                rl_db,
                bucket_key=hash_rate_limit_key(namespace, client_ip),
                limit=limit,
                window_seconds=settings.eval_rate_limit_window_seconds,
            )
    if not decision.allowed:
        raise AppError(
            "Too many evaluation requests. Please retry shortly.",
            code="rate_limit_exceeded",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(max(1, decision.retry_after_seconds))},
        )


@router.post(
    "/conversations",
    response_model=EvalConversationCreateResponse,
    status_code=status.HTTP_200_OK,
)
async def create_eval_conversation(
    body: EvalConversationCreateRequest,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
    tms_builder: Callable[[str], TMSClient] = Depends(get_tms_client_builder),
    settings: Settings = Depends(get_settings),
) -> EvalConversationCreateResponse:
    """Resolve real NDR from TMS using caller's eval key and create isolated eval thread."""
    _enforce_eval_rate_limit(
        request,
        session_factory,
        settings,
        namespace="eval_create_ip",
        limit=settings.eval_create_rate_limit_ip_max,
    )
    raw_key = body.tms_api_key.get_secret_value().strip()
    awb = body.awb.strip()
    if not raw_key or not awb:
        raise AppError("Invalid evaluation request.", code="invalid_eval_request", status_code=422)

    client = tms_builder(raw_key)
    try:
        reads = TMSReadService(client)
        page = await reads.discover_ndrs(status="open", awb=awb, max_pages=1)
        if not page.items:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        ndr_item = page.items[0]
    except (TMSAuthenticationError, TMSPermissionError) as exc:
        raise AppError("TMS authentication failed.", code="tms_auth_failed", status_code=401) from exc
    except TMSNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
    except TMSError as exc:
        raise AppError("Unable to reach TMS right now.", code="tms_unavailable", status_code=502) from exc
    finally:
        await client.aclose()

    tenant_name = _eval_tenant_name(raw_key)
    with session_factory() as session:
        with session.begin():
            inserted_tid = session.execute(
                pg_insert(Tenant)
                .values(id=uuid.uuid4(), name=tenant_name, is_eval_tenant=True)
                .on_conflict_do_nothing(index_elements=["name"])
                .returning(Tenant.id)
            ).scalar_one_or_none()
            if inserted_tid is None:
                tenant_id = session.execute(
                    select(Tenant.id).where(Tenant.name == tenant_name)
                ).scalar_one()
            else:
                tenant_id = inserted_tid

    ing = NdrIngestionService(phone_hasher=crypto.phone_hasher, cipher=crypto.cipher)
    with session_factory() as session:
        ing_res = ing.ingest_event(
            session,
            tenant=TenantContext(tenant_id=tenant_id, is_eval=True, channel="eval"),
            raw_event=ndr_item,
            source=NdrSource.EVAL,
        )
    if ing_res.conversation_id is None:
        raise AppError("Unable to ingest NDR event.", code="eval_ingest_failed", status_code=422)

    conv_id = ing_res.conversation_id
    enc_key = crypto.cipher.encrypt(raw_key, aad=f"{tenant_id}:eval_tms_key_enc")
    raw_extra = getattr(ndr_item, "model_extra", None) or {}
    raw_cust = raw_extra.get("customer") if isinstance(raw_extra, dict) else None
    raw_pref_lang = (
        raw_cust.get("preferred_language")
        if isinstance(raw_cust, dict)
        else getattr(ndr_item, "preferred_language", None)
    )
    lang = raw_pref_lang if isinstance(raw_pref_lang, str) and raw_pref_lang.strip() else "en"
    greeting = render_template("greeting", lang)

    outbox = TransactionalOutboxService(
        session_factory=session_factory,
        cipher=crypto.cipher,
        phone_hasher=crypto.phone_hasher,
    )
    with session_factory() as session:
        with session.begin():
            conv = session.execute(
                select(Conversation)
                .where(Conversation.tenant_id == tenant_id, Conversation.id == conv_id)
                .with_for_update()
            ).scalar_one()
            conv.eval_tms_key_enc = enc_key
            if not ing_res.suppressed:
                greeting_msg = outbox.create_outbound_message(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conv_id,
                    sender_type=MessageSenderType.AI,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY,
                    body_raw=greeting,
                    body_redacted=greeting,
                    language=lang or "en",
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                )
                # Greeting is returned synchronously directly in the eval HTTP response.
                greeting_msg.dispatch_status = DispatchStatus.DISPATCHED.value
            session.flush()

    if ing_res.suppressed:
        return EvalConversationCreateResponse(
            conversation_id=conv_id,
            messages=[],
        )
    return EvalConversationCreateResponse(
        conversation_id=conv_id,
        messages=[EvalMessageItem(text=greeting)],
    )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=EvalMessageResponse,
    status_code=status.HTTP_200_OK,
)
async def post_eval_message(
    conversation_id: UUID,
    body: EvalMessageRequest,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
    ai_extractor: AIExtractor = Depends(get_runtime_ai_extractor),
    model_name: str = Depends(get_runtime_model_name),
    tms_builder: Callable[[str], TMSClient] = Depends(get_tms_client_builder),
    settings: Settings = Depends(get_settings),
) -> EvalMessageResponse:
    """Process one evaluation message synchronously, completing TMS writes before returning."""
    _enforce_eval_rate_limit(
        request,
        session_factory,
        settings,
        namespace="eval_msg_ip",
        limit=settings.eval_message_rate_limit_ip_max,
    )
    with session_factory() as session:
        conv = session.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.is_eval.is_(True),
            )
        ).scalar_one_or_none()
        if conv is None or not conv.eval_tms_key_enc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        tenant_id = conv.tenant_id
        enc_key = conv.eval_tms_key_enc

    try:
        raw_key = crypto.cipher.decrypt(enc_key, aad=f"{tenant_id}:eval_tms_key_enc")
    except CryptoError as exc:
        raise AppError("Evaluation credentials unavailable.", code="eval_key_error", status_code=500) from exc

    client = tms_builder(raw_key)
    try:
        orch = _build_eval_orchestrator(
            session_factory=session_factory,
            crypto=crypto,
            ai_extractor=ai_extractor,
            model_name=model_name,
            tms_client=client,
        )
        res = await orch.handle_inbound_turn(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            raw_text=body.text,
            is_eval=True,
        )
    except ValueError as exc:
        raise AppError("Invalid evaluation message.", code="invalid_eval_message", status_code=422) from exc
    finally:
        await client.aclose()

    msgs = [EvalMessageItem(text=res.outbound_text)] if res.outbound_text else []
    return EvalMessageResponse(messages=msgs)


@router.get(
    "/conversations/{conversation_id}/context",
    response_model=EvalConversationContextResponse,
    status_code=status.HTTP_200_OK,
)
async def get_eval_conversation_context(
    conversation_id: UUID,
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    settings: Settings = Depends(get_settings),
) -> EvalConversationContextResponse:
    """Return PII-minimized verified shipment context & redacted history for /chat.

    Strictly scoped to ``is_eval=True`` conversations. Never exposes
    ``tms_api_key``, ``eval_tms_key_enc``, full phone numbers, or raw street addresses.
    """
    _enforce_eval_rate_limit(
        request,
        session_factory,
        settings,
        namespace="eval_msg_ip",
        limit=settings.eval_message_rate_limit_ip_max,
    )
    with session_factory() as session:
        row = session.execute(
            select(Conversation, ConversationState, NdrEvent, Shipment)
            .join(ConversationState, ConversationState.conversation_id == Conversation.id)
            .join(NdrEvent, NdrEvent.id == Conversation.ndr_event_id)
            .join(Shipment, Shipment.id == Conversation.shipment_id)
            .where(
                Conversation.id == conversation_id,
                Conversation.is_eval.is_(True),
                NdrEvent.tenant_id == Conversation.tenant_id,
                Shipment.tenant_id == Conversation.tenant_id,
            )
        ).one_or_none()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        conv, st, ndr, ship = row

        msg_rows = list(
            session.execute(
                select(Message)
                .where(
                    Message.tenant_id == conv.tenant_id,
                    Message.conversation_id == conv.id,
                )
                .order_by(Message.created_at.asc(), Message.id.asc())
                .limit(50)
            ).scalars()
        )

    safe_items: list[EvalShipmentItemContext] = []
    if isinstance(ndr.items_json, list):
        for entry in ndr.items_json[:10]:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip():
                qty_val = entry.get("qty")
                safe_items.append(
                    EvalShipmentItemContext(
                        name=entry["name"].strip(),
                        qty=qty_val if isinstance(qty_val, int) and not isinstance(qty_val, bool) else None,
                    )
                )

    collected = dict(st.collected_data or {})
    raw_wf = collected.get("workflow") if isinstance(collected.get("workflow"), dict) else {}
    wf_col = raw_wf.get("collected") if isinstance(raw_wf.get("collected"), dict) else {}
    missing_raw = raw_wf.get("missing_fields")
    wf_ctx = EvalWorkflowContext(
        active_intent=raw_wf.get("active_intent") if isinstance(raw_wf.get("active_intent"), str) else None,
        workflow_state=raw_wf.get("workflow_state") if isinstance(raw_wf.get("workflow_state"), str) else None,
        collected_date=wf_col.get("date") if isinstance(wf_col.get("date"), str) else None,
        collected_slot=wf_col.get("slot") if isinstance(wf_col.get("slot"), str) else None,
        missing_fields=[str(x) for x in missing_raw] if isinstance(missing_raw, list) else [],
        last_successful_action=(
            raw_wf.get("last_successful_action")
            if isinstance(raw_wf.get("last_successful_action"), str)
            else None
        ),
    )

    history: list[EvalHistoryMessageItem] = []
    for m in msg_rows:
        if m.sender_type == MessageSenderType.CUSTOMER.value:
            role = "customer"
        elif m.sender_type == MessageSenderType.AI.value or m.sender_type == MessageSenderType.HUMAN.value:
            role = "agent"
        else:
            role = "system"
        text = m.body_redacted if m.body_redacted else (m.body_raw if role == "agent" else "[Message redacted]")
        history.append(
            EvalHistoryMessageItem(
                id=str(m.id),
                role=role,
                text=text,
                created_at=m.created_at.isoformat(),
            )
        )

    pincode_masked = f"****{ship.pincode[-2:]}" if ship.pincode and len(ship.pincode) >= 2 else None
    return EvalConversationContextResponse(
        conversation_id=conv.id,
        awb=ship.awb,
        brand_name=ship.brand_name,
        customer_name=ship.customer_name,
        customer_phone_masked="******" if ship.customer_phone_enc else None,
        city=ship.city,
        pincode_masked=pincode_masked,
        ndr_reason_code=ndr.reason_code,
        courier_remark=ndr.courier_remark,
        attempt_no=ndr.attempt_no,
        payment_mode=ship.payment_mode,
        cod_amount_inr=ship.cod_amount_inr,
        items=safe_items,
        detected_language=conv.detected_language,
        state=st.state,
        owner=st.owner,
        workflow=wf_ctx,
        messages=history,
    )
