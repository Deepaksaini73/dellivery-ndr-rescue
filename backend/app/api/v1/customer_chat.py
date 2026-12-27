"""Tenant-scoped customer chat API (Phase 5.3C-R1 Stage B).

Distinct from the verbatim evaluator endpoints in ``app.api.v1.eval``:
    - Uses ``Tenant.tms_api_key_ref`` resolved strictly from an allowlisted
      ``TENANT_TMS_KEY_*`` server environment variable (never accepts or stores
      raw TMS API keys from the customer browser or in plaintext DB columns).
    - Persists conversations with ``is_eval=False`` inside that real tenant so
      the EXACT same ``conversation_id`` and transcript appear in the operator
      console (``/conversations``, ``/shipments``) for authorized operators of
      the same tenant.
    - Uses expiring, domain-separated HMAC-SHA256 ``X-Customer-Session`` tokens
      scoped strictly to ``(tenant_id, conversation_id, ver)``, completely
      separate from operator cookies, Bearer tokens, and RBAC.
    - Knowledge of an AWB is NEVER treated as proof of customer identity. No
      production customer identity/OTP delivery provider exists yet (GAP-04);
      therefore ``POST /conversations`` fails closed with HTTP ``503`` in
      ``staging``/``production`` (and by default in ``development``/``test``)
      unless a real ``CustomerIdentityVerificationProvider`` is supplied or
      explicit development-only demo mode (``allow_unverified_dev_customer_chat``)
      is enabled in ``development``/``test``.
    - Runs ``execute_sync=True`` as a bounded synchronous execution mode while
      preserving ALL safety checks, STOP suppression, PII gate, revisioned
      idempotency, fencing, UNKNOWN handling, and human-takeover suppression.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import select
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
from app.core.customer_session import (
    CUSTOMER_CHAT_MODE_HEADER,
    CUSTOMER_IDENTITY_PROOF_HEADER,
    CUSTOMER_SESSION_HEADER,
    CustomerIdentityVerificationProvider,
    CustomerVerificationMode,
    issue_customer_session_token,
    resolve_customer_session_secret,
    verify_customer_session_token,
)
from app.core.exceptions import AppError
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ConversationOwner,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
)
from app.models.shipment import NdrEvent, Shipment
from app.models.tenant import Tenant
from app.schemas.customer_chat import (
    CustomerChatCreateRequest,
    CustomerChatCreateResponse,
    CustomerChatMessageRequest,
    CustomerChatMessageResponse,
)
from app.schemas.eval import (
    EvalConversationContextResponse,
    EvalHistoryMessageItem,
    EvalMessageItem,
    EvalShipmentItemContext,
    EvalWorkflowContext,
)
from app.services.actions.executor import ActionExecutor
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import AIExtractor
from app.services.conversation import ConversationOrchestrator, render_template
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService
from app.services.ops.rate_limit import check_and_increment_rate_limit, hash_rate_limit_key
from app.services.outbox.service import TransactionalOutboxService
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import SuppressionService
from app.services.tms.client import TMSClient
from app.services.tms.credentials import resolve_tenant_tms_api_key
from app.services.tms.exceptions import (
    TMSAuthenticationError,
    TMSError,
    TMSNotFoundError,
    TMSPermissionError,
)
from app.services.tms.reads import TMSReadService
from app.services.tms.writes import TMSWriteService

router = APIRouter(prefix="/customer-chat", tags=["customer-chat"])


def get_customer_identity_verifier() -> CustomerIdentityVerificationProvider | None:
    """Default customer identity verifier dependency.

    Returns ``None`` intentionally because no real verified customer delivery
    channel (WhatsApp/SMS/email OTP provider) is integrated yet (GAP-04).
    """
    return None


def _is_unverified_demo_allowed(settings: Settings) -> bool:
    """Defense-in-depth runtime gate for development-only unverified demo mode."""
    return (
        settings.app_env in ("development", "test")
        and settings.allow_unverified_dev_customer_chat is True
    )


def _enforce_rate_limit(
    request: Request,
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    namespace: str,
    limit: int,
) -> None:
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
            "Too many customer chat requests. Please retry shortly.",
            code="rate_limit_exceeded",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(max(1, decision.retry_after_seconds))},
        )


def _build_orchestrator(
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


def _build_context_response(
    session: Session,
    *,
    tenant_id: UUID,
    conversation_id: UUID,
) -> EvalConversationContextResponse:
    row = session.execute(
        select(Conversation, ConversationState, NdrEvent, Shipment)
        .join(Tenant, Tenant.id == Conversation.tenant_id)
        .join(ConversationState, ConversationState.conversation_id == Conversation.id)
        .join(NdrEvent, NdrEvent.id == Conversation.ndr_event_id)
        .join(Shipment, Shipment.id == Conversation.shipment_id)
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.id == conversation_id,
            Conversation.is_eval.is_(False),
            Tenant.is_eval_tenant.is_(False),
            NdrEvent.tenant_id == tenant_id,
            Shipment.tenant_id == tenant_id,
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    conv, st, ndr, ship = row

    msg_rows = list(
        session.execute(
            select(Message)
            .where(Message.tenant_id == tenant_id, Message.conversation_id == conv.id)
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
        elif m.sender_type in (MessageSenderType.AI.value, MessageSenderType.HUMAN.value):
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


@router.post(
    "/conversations",
    response_model=CustomerChatCreateResponse,
    status_code=status.HTTP_200_OK,
)
async def create_customer_chat_conversation(
    body: CustomerChatCreateRequest,
    request: Request,
    response: Response,
    x_customer_identity_proof: str | None = Header(
        default=None, alias=CUSTOMER_IDENTITY_PROOF_HEADER
    ),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
    tms_builder: Callable[[str], TMSClient] = Depends(get_tms_client_builder),
    identity_verifier: CustomerIdentityVerificationProvider | None = Depends(
        get_customer_identity_verifier
    ),
    settings: Settings = Depends(get_settings),
) -> CustomerChatCreateResponse:
    """Start a real tenant-scoped customer conversation (identity-verified or explicit dev-only demo)."""
    _enforce_rate_limit(
        request,
        session_factory,
        settings,
        namespace="cust_chat_create_ip",
        limit=settings.customer_chat_create_rate_limit_ip_max,
    )
    tenant_name = body.tenant_name.strip()
    awb = body.awb.strip()
    if not tenant_name or not awb:
        raise AppError("Invalid customer chat request.", code="invalid_request", status_code=422)

    demo_allowed = _is_unverified_demo_allowed(settings)
    # Fail closed BEFORE tenant lookup, TMS calls, or session minting when neither a real
    # identity verifier nor explicit development-only demo mode is active (GAP-04).
    if identity_verifier is None and not demo_allowed:
        raise AppError(
            "Customer identity verification is required before starting a tenant-scoped chat session.",
            code="customer_identity_verification_required",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    session_secret = resolve_customer_session_secret(settings)

    with session_factory() as session:
        tenant = session.execute(
            select(Tenant).where(Tenant.name == tenant_name)
        ).scalar_one_or_none()
        if tenant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        tenant_key = resolve_tenant_tms_api_key(tenant, settings)
        tenant_id = tenant.id

    if identity_verifier is not None:
        verified = identity_verifier.verify_shipment_access(
            tenant_id=tenant_id,
            awb=awb,
            proof=x_customer_identity_proof,
        )
        if verified.tenant_id != tenant_id or verified.awb != awb:
            raise AppError(
                "Customer identity verification does not match the requested shipment.",
                code="customer_identity_mismatch",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        verification_mode: CustomerVerificationMode = "verified"
    else:
        # Reachable strictly in development/test when allow_unverified_dev_customer_chat=True.
        verification_mode = "dev_unverified_demo"
        response.headers[CUSTOMER_CHAT_MODE_HEADER] = "dev-unverified-demo"

    client = tms_builder(tenant_key.get_secret_value())
    try:
        reads = TMSReadService(client)
        page = await reads.discover_ndrs(status="open", awb=awb, max_pages=1)
        if not page.items:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        ndr_item = page.items[0]
        if ndr_item.awb != awb:
            raise AppError(
                "Returned shipment does not match requested AWB.",
                code="tms_awb_mismatch",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )
    except (TMSAuthenticationError, TMSPermissionError) as exc:
        raise AppError("Tenant TMS authentication failed.", code="tms_auth_failed", status_code=503) from exc
    except TMSNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
    except TMSError as exc:
        raise AppError("Unable to reach TMS right now.", code="tms_unavailable", status_code=502) from exc
    finally:
        await client.aclose()

    ing = NdrIngestionService(phone_hasher=crypto.phone_hasher, cipher=crypto.cipher)
    with session_factory() as session:
        ing_res = ing.ingest_event(
            session,
            tenant=TenantContext(tenant_id=tenant_id, is_eval=False, channel="web_chat"),
            raw_event=ndr_item,
            source=NdrSource.POLL,
        )
    if ing_res.conversation_id is None:
        raise AppError("Unable to ingest NDR event.", code="ingest_failed", status_code=422)

    conv_id = ing_res.conversation_id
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
    initial_messages: list[EvalMessageItem] = []
    with session_factory() as session:
        with session.begin():
            existing_greeting = session.execute(
                select(Message.body_redacted)
                .where(
                    Message.tenant_id == tenant_id,
                    Message.conversation_id == conv_id,
                    Message.sender_type == MessageSenderType.AI.value,
                )
                .order_by(Message.created_at.asc())
                .limit(1)
            ).scalar_one_or_none()
            if existing_greeting:
                initial_messages.append(EvalMessageItem(text=existing_greeting))
            elif not ing_res.suppressed:
                greeting_msg = outbox.create_outbound_message(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conv_id,
                    sender_type=MessageSenderType.AI,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY,
                    body_raw=greeting,
                    body_redacted=greeting,
                    language=lang,
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                )
                greeting_msg.dispatch_status = DispatchStatus.DISPATCHED.value
                initial_messages.append(EvalMessageItem(text=greeting))

    token = issue_customer_session_token(
        secret=session_secret,
        tenant_id=tenant_id,
        conversation_id=conv_id,
        verification_mode=verification_mode,
        ttl_seconds=settings.customer_chat_session_ttl_seconds,
    )
    return CustomerChatCreateResponse(
        conversation_id=conv_id,
        customer_session_token=token,
        expires_in_seconds=settings.customer_chat_session_ttl_seconds,
        verification_mode=verification_mode,
        messages=initial_messages,
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=EvalConversationContextResponse,
    status_code=status.HTTP_200_OK,
)
async def get_customer_chat_conversation(
    conversation_id: UUID,
    request: Request,
    response: Response,
    x_customer_session: str | None = Header(default=None, alias=CUSTOMER_SESSION_HEADER),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    settings: Settings = Depends(get_settings),
) -> EvalConversationContextResponse:
    """Return PII-minimized context and redacted transcript for the bound customer session."""
    _enforce_rate_limit(
        request,
        session_factory,
        settings,
        namespace="cust_chat_msg_ip",
        limit=settings.customer_chat_message_rate_limit_ip_max,
    )
    session_secret = resolve_customer_session_secret(settings)
    principal = verify_customer_session_token(
        x_customer_session,
        secret=session_secret,
        expected_conversation_id=conversation_id,
        allow_unverified_demo=_is_unverified_demo_allowed(settings),
    )
    if principal.verification_mode == "dev_unverified_demo":
        response.headers[CUSTOMER_CHAT_MODE_HEADER] = "dev-unverified-demo"
    with session_factory() as session:
        return _build_context_response(
            session,
            tenant_id=principal.tenant_id,
            conversation_id=principal.conversation_id,
        )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=CustomerChatMessageResponse,
    status_code=status.HTTP_200_OK,
)
async def post_customer_chat_message(
    conversation_id: UUID,
    body: CustomerChatMessageRequest,
    request: Request,
    response: Response,
    x_customer_session: str | None = Header(default=None, alias=CUSTOMER_SESSION_HEADER),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
    ai_extractor: AIExtractor = Depends(get_runtime_ai_extractor),
    model_name: str = Depends(get_runtime_model_name),
    tms_builder: Callable[[str], TMSClient] = Depends(get_tms_client_builder),
    settings: Settings = Depends(get_settings),
) -> CustomerChatMessageResponse:
    """Process a customer message inside the real tenant using the same DB record & safety gates."""
    _enforce_rate_limit(
        request,
        session_factory,
        settings,
        namespace="cust_chat_msg_ip",
        limit=settings.customer_chat_message_rate_limit_ip_max,
    )
    session_secret = resolve_customer_session_secret(settings)
    principal = verify_customer_session_token(
        x_customer_session,
        secret=session_secret,
        expected_conversation_id=conversation_id,
        allow_unverified_demo=_is_unverified_demo_allowed(settings),
    )
    if principal.verification_mode == "dev_unverified_demo":
        response.headers[CUSTOMER_CHAT_MODE_HEADER] = "dev-unverified-demo"

    with session_factory() as session:
        row = session.execute(
            select(Conversation, Tenant)
            .join(Tenant, Tenant.id == Conversation.tenant_id)
            .where(
                Conversation.id == principal.conversation_id,
                Conversation.tenant_id == principal.tenant_id,
                Conversation.is_eval.is_(False),
                Tenant.is_eval_tenant.is_(False),
            )
        ).one_or_none()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        _conv, tenant = row
        tenant_key = resolve_tenant_tms_api_key(tenant, settings)

    client = tms_builder(tenant_key.get_secret_value())
    try:
        orch = _build_orchestrator(
            session_factory=session_factory,
            crypto=crypto,
            ai_extractor=ai_extractor,
            model_name=model_name,
            tms_client=client,
        )
        res = await orch.handle_inbound_turn(
            tenant_id=principal.tenant_id,
            conversation_id=principal.conversation_id,
            raw_text=body.text,
            is_eval=False,
            execute_sync=True,
        )
    except ValueError as exc:
        raise AppError("Invalid customer message.", code="invalid_message", status_code=422) from exc
    finally:
        await client.aclose()

    with session_factory() as session:
        st = session.execute(
            select(ConversationState).where(
                ConversationState.conversation_id == principal.conversation_id
            )
        ).scalar_one()
        owner_val = st.owner
        state_val = st.state

    msgs = (
        [EvalMessageItem(text=res.outbound_text)]
        if res.outbound_text and owner_val == ConversationOwner.AI.value
        else []
    )
    return CustomerChatMessageResponse(messages=msgs, owner=owner_val, state=state_val)
