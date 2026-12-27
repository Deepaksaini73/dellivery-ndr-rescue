"""Phase 5.2B-R3 regression tests: separated payment-link / conversion / completion evidence + STOP finalizer.

Zero live TMS POST calls, zero real customer messages, synthetic URLs only.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionType,
    ConversationOwner,
    ConversationStateCode,
    MessageSenderType,
    NdrSource,
)
from app.models.ops import BackgroundJob
from app.models.tenant import CustomerSuppression, Tenant
from app.services.actions.executor import ActionExecutor, ExecutionOutcome
from app.services.actions.reconciler import ActionReconciler
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import (
    AIExtractionResponse,
    AIExtractionResult,
    AIIntent,
    AIProviderOutcome,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    FakeAIExtractor,
)
from app.services.conversation import ConversationOrchestrator
from app.services.conversation.safety_guard import (
    OutboundVerificationContext,
    validate_outbound_safety,
)
from app.services.conversation.templates import render_template
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService
from app.services.outbox.service import TransactionalOutboxService
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import SuppressionService
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.reads import TMSReadService
from app.services.tms.retry import RetryPolicy
from app.services.tms.writes import TMSWriteService
from app.workers.handlers import JOB_DISPATCH_OUTBOX, LocalNoOpDispatcher, WorkerJobHandlers
from app.workers.queue import PostgresJobQueue

_NOW = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
_SYN_PAY_URL = "https://pay.example.test/checkout/syn-r3-001"
_SUPPORTED_LANGS = ("en", "hi", "hinglish", "ta")


def _pending_link_ctx(*, verified_link: str | None = _SYN_PAY_URL) -> OutboundVerificationContext:
    """Context produced ONLY by PREPAID_PENDING with a valid HTTPS payment link."""
    return OutboundVerificationContext(
        state=ConversationStateCode.WAITING_FOR_CUSTOMER,
        owner=ConversationOwner.AI,
        payment_link_issued_verified=True,
        prepaid_mode_converted_verified=False,
        payment_completed_verified=False,
        verified_payment_link=verified_link,
    )


def test_r3_pending_link_allows_link_issued_and_blocks_conversion_and_completion() -> None:
    ctx = _pending_link_ctx()

    # Payment-link issuance claim IS allowed.
    ok_link = validate_outbound_safety(
        f"Your payment link has been generated. Payment is still pending: {_SYN_PAY_URL}",
        context=ctx,
    )
    assert ok_link.allowed is True, ok_link.reason_code

    # Conversion claim MUST be blocked under PREPAID_PENDING.
    conv_res = validate_outbound_safety(
        "Your order has been converted to prepaid.",
        context=ctx,
    )
    assert conv_res.allowed is False
    assert conv_res.reason_code == "unverified_prepaid_conversion_claim"

    # Completion / fully-prepaid / recovered / delivered claims MUST be blocked.
    for text in (
        "Your payment has been completed.",
        "Your order is fully prepaid.",
        "Your shipment has been delivered.",
        "Your delivery has been recovered.",
    ):
        res = validate_outbound_safety(text, context=ctx)
        assert res.allowed is False, f"Expected block for: {text}"
        assert res.reason_code == "unverified_payment_completed_claim", f"{text} -> {res.reason_code}"


@pytest.mark.parametrize("lang", _SUPPORTED_LANGS)
def test_r3_multilingual_pending_templates_allowed_and_conversion_blocked(lang: str) -> None:
    ctx = _pending_link_ctx()

    pending_text = render_template("prepaid_link_pending", lang, params={"payment_link": _SYN_PAY_URL})
    pending_res = validate_outbound_safety(pending_text, context=ctx)
    assert pending_res.allowed is True, f"{lang}: {pending_res.reason_code}"

    # Old conversion template MUST be blocked in all 4 languages under PREPAID_PENDING.
    conversion_no_link = render_template("prepaid_verified_no_link", lang)
    conv_res = validate_outbound_safety(conversion_no_link, context=ctx)
    assert conv_res.allowed is False, f"{lang} conversion allowed under PREPAID_PENDING"
    assert conv_res.reason_code == "unverified_prepaid_conversion_claim"

    conversion_with_link = render_template("prepaid_verified", lang, params={"payment_link": _SYN_PAY_URL})
    conv_link_res = validate_outbound_safety(conversion_with_link, context=ctx)
    assert conv_link_res.allowed is False, f"{lang} conversion+link allowed under PREPAID_PENDING"
    assert conv_link_res.reason_code == "unverified_prepaid_conversion_claim"


@pytest.mark.parametrize(
    "claim",
    [
        # Hindi
        "आपका ऑर्डर प्रीपेड में बदल दिया गया है।",
        "आपका भुगतान पूरा हो गया है।",
        "आपका ऑर्डर पूरी तरह प्रीपेड है।",
        "आपका शिपमेंट डिलीवर हो गया है।",
        # Hinglish
        "Aapka order prepaid mein convert ho gaya hai.",
        "Aapka payment complete ho gaya hai.",
        "Aapka order fully prepaid hai.",
        "Aapka shipment deliver ho gaya hai.",
        # Tamil
        "உங்கள் ஆர்டர் prepaid ஆக மாற்றப்பட்டது.",
        "உங்கள் கட்டணம் முடிந்தது.",
        "உங்கள் கட்டணம் செலுத்தப்பட்டது.",
        "உங்கள் ஆர்டர் முழுமையாக prepaid.",
        "உங்கள் டெலிவரி முடிந்தது.",
    ],
)
def test_r3_blocks_hi_hinglish_ta_conversion_and_completion_under_pending(claim: str) -> None:
    res = validate_outbound_safety(claim, context=_pending_link_ctx())
    assert res.allowed is False, f"Unexpectedly allowed under PREPAID_PENDING: {claim}"
    assert res.reason_code in ("unverified_prepaid_conversion_claim", "unverified_payment_completed_claim")


def test_r3_url_and_link_claim_require_payment_link_issuance_evidence() -> None:
    # Mode conversion alone (without payment-link issuance) MUST NOT authorize URLs or link claims.
    mode_only = OutboundVerificationContext(
        state=ConversationStateCode.WAITING_FOR_CUSTOMER,
        owner=ConversationOwner.AI,
        payment_link_issued_verified=False,
        prepaid_mode_converted_verified=True,
        payment_completed_verified=False,
        verified_payment_link=_SYN_PAY_URL,
    )
    url_res = validate_outbound_safety(f"Pay here: {_SYN_PAY_URL}", context=mode_only)
    assert url_res.allowed is False and url_res.reason_code == "unverified_or_fabricated_url"

    link_claim_res = validate_outbound_safety("Your payment link has been generated.", context=mode_only)
    assert link_claim_res.allowed is False and link_claim_res.reason_code == "unverified_payment_link_claim"

    # Legacy exact prepaid-mode conversion claim IS allowed when prepaid_mode_converted_verified=True.
    for lang in _SUPPORTED_LANGS:
        conv_txt = render_template("prepaid_verified_no_link", lang)
        assert validate_outbound_safety(conv_txt, context=mode_only).allowed is True

    # Payment completion claim remains blocked even when prepaid_mode_converted_verified=True.
    comp_res = validate_outbound_safety("Your payment has been completed.", context=mode_only)
    assert comp_res.allowed is False and comp_res.reason_code == "unverified_payment_completed_claim"

    # Mismatched / fabricated URL remains blocked even when payment_link_issued_verified=True.
    mismatch_res = validate_outbound_safety(
        "Your payment link has been generated: https://evil.example.test/pay",
        context=_pending_link_ctx(verified_link=_SYN_PAY_URL),
    )
    assert mismatch_res.allowed is False and mismatch_res.reason_code == "unverified_or_fabricated_url"


def test_r3_build_post_execution_reply_separates_reason_codes() -> None:
    # PREPAID_PENDING -> link issuance ONLY (conversion & completion False)
    _txt1, st1, ctx1 = ConversationOrchestrator._build_post_execution_reply(
        action_type=ActionType.PREPAID,
        action_payload={"mode": "prepaid"},
        exec_outcome=ExecutionOutcome.SUCCEEDED,
        payment_link=_SYN_PAY_URL,
        language="en",
        owner=ConversationOwner.AI,
        pin_valid=None,
        pin_serviceable=None,
        exec_reason_code="prepaid_pending_link_issued",
    )
    assert st1 == ConversationStateCode.WAITING_FOR_CUSTOMER
    assert ctx1.payment_link_issued_verified is True
    assert ctx1.prepaid_mode_converted_verified is False
    assert ctx1.payment_completed_verified is False
    assert ctx1.verified_payment_link == _SYN_PAY_URL

    # Legacy exact prepaid_mode_confirmed without link -> conversion True, link & completion False
    _txt2, st2, ctx2 = ConversationOrchestrator._build_post_execution_reply(
        action_type=ActionType.PREPAID,
        action_payload={"mode": "prepaid"},
        exec_outcome=ExecutionOutcome.SUCCEEDED,
        payment_link=None,
        language="en",
        owner=ConversationOwner.AI,
        pin_valid=None,
        pin_serviceable=None,
        exec_reason_code="prepaid_mode_confirmed",
    )
    assert st2 == ConversationStateCode.WAITING_FOR_CUSTOMER
    assert ctx2.payment_link_issued_verified is False
    assert ctx2.prepaid_mode_converted_verified is True
    assert ctx2.payment_completed_verified is False

    # Missing reason code -> fails closed on conversion & completion
    _txt3, st3, ctx3 = ConversationOrchestrator._build_post_execution_reply(
        action_type=ActionType.PREPAID,
        action_payload={"mode": "prepaid"},
        exec_outcome=ExecutionOutcome.SUCCEEDED,
        payment_link=_SYN_PAY_URL,
        language="en",
        owner=ConversationOwner.AI,
        pin_valid=None,
        pin_serviceable=None,
        exec_reason_code=None,
    )
    assert st3 == ConversationStateCode.WAITING_FOR_CUSTOMER
    assert ctx3.payment_link_issued_verified is True
    assert ctx3.prepaid_mode_converted_verified is False
    assert ctx3.payment_completed_verified is False


def test_r3_other_action_safety_behavior_unchanged() -> None:
    assert validate_outbound_safety(
        "Your delivery reattempt has been scheduled for 2026-12-27 (morning).",
        context=OutboundVerificationContext(reattempt_verified=False),
    ).reason_code == "unverified_reattempt_claim"
    assert validate_outbound_safety(
        "Your updated delivery address has been verified and saved.",
        context=OutboundVerificationContext(address_verified=False),
    ).reason_code == "unverified_address_claim"
    assert validate_outbound_safety(
        "Your shipment has been marked for Return to Origin (RTO).",
        context=OutboundVerificationContext(rto_verified=False),
    ).reason_code == "unverified_rto_claim"
    assert validate_outbound_safety(
        "Your opt-out has also been recorded in the delivery system.",
        context=OutboundVerificationContext(
            state=ConversationStateCode.OPTED_OUT,
            suppressed=True,
            tms_opt_out_succeeded=False,
        ),
    ).reason_code == "blocked_after_opt_out"


@pytest.fixture()
def pg_session_factory():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        yield None
        return
    engine = create_engine(url, future=True)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_r3_worker_finalizer_opted_out_blocks_ai_message_and_outbox_dispatch(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    cipher = PIIEnvelopeCipher(active_key=bytes([17]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"phase52b-r3-pepper-at-least-32-chars!!", key_version="v1")
    tid = uuid.uuid4()
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tid, name=f"r3-{tid.hex[:8]}", is_eval_tenant=True))

    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    raw_phone = "9876540099"
    raw = {
        "ndr_id": f"NDR-{uuid.uuid4().hex[:8]}",
        "awb": f"AWB{uuid.uuid4().hex[:10].upper()}",
        "brand": "DemoBrand",
        "payment_mode": "COD",
        "cod_amount": 649,
        "reason_code": "COD_NOT_READY",
        "courier_remark": "Customer did not have cash",
        "attempt_no": 1,
        "attempted_at": _NOW.isoformat(),
        "customer": {"phone": raw_phone, "preferred_language": "en"},
        "address": {"city": "Jaipur", "pincode": "302001", "line1": "Flat 9 Sample"},
    }
    with pg_session_factory() as s:
        ir = ing.ingest_event(
            s,
            tenant=TenantContext(tenant_id=tid, is_eval=True),
            raw_event=raw,
            source=NdrSource.EVAL,
        )
    assert ir.conversation_id and ir.ndr_event_id and ir.shipment_id
    cid = ir.conversation_id
    nid = ir.ndr_event_id
    sid = ir.shipment_id

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "unused"})

    client = TMSClient(
        TMSClientConfig(api_key="r3-test-key", retry_policy=RetryPolicy(max_attempts=1)),
        transport=httpx.MockTransport(handler),
    )
    reads = TMSReadService(client)
    writes = TMSWriteService(client, utc_clock=lambda: _NOW)
    pin_policy = PincodePolicy(reads)
    sup = SuppressionService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _NOW)
    outbox = TransactionalOutboxService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _NOW)
    revs = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, pincode_policy=pin_policy, utc_clock=lambda: _NOW)
    executor = ActionExecutor(
        session_factory=pg_session_factory,
        tms_client=client,
        write_service=writes,
        cipher=cipher,
        phone_hasher=hasher,
        pincode_policy=pin_policy,
        utc_clock=lambda: _NOW,
    )
    fake_ai = FakeAIExtractor(
        responses=[
            AIExtractionResponse(
                outcome=AIProviderOutcome.OK,
                result=AIExtractionResult(
                    schema_version="1.0",
                    intent=AIIntent.PREPAID_CONVERSION,
                    confidence=0.95,
                    language=DetectedLanguage.EN,
                    language_confidence=0.95,
                    entities=ExtractedNonPIIEntities(payment_preference="prepaid", confirmed_action=True),
                ),
                attempts=1,
            )
        ]
    )
    orch = ConversationOrchestrator(
        session_factory=pg_session_factory,
        cipher=cipher,
        phone_hasher=hasher,
        ai_extractor=fake_ai,
        model_name="gemini-test-flash",
        suppression_service=sup,
        outbox_service=outbox,
        revision_creator=revs,
        action_executor=executor,
        pincode_policy=pin_policy,
        utc_clock=lambda: _NOW,
    )
    q = PostgresJobQueue(session_factory=pg_session_factory, utc_clock=lambda: _NOW)
    rec = ActionReconciler(session_factory=pg_session_factory, read_service=reads, utc_clock=lambda: _NOW)
    handlers = WorkerJobHandlers(
        session_factory=pg_session_factory,
        queue=q,
        cipher=cipher,
        phone_hasher=hasher,
        orchestrator=orch,
        outbox_service=outbox,
        action_executor=executor,
        action_reconciler=rec,
        dispatcher=LocalNoOpDispatcher(),
        utc_clock=lambda: _NOW,
    )

    async def _run() -> None:
        try:
            # Create the PREPAID action revision first (while eligible), then record real OPTED_OUT + suppression.
            with pg_session_factory() as s:
                rev = await revs.create_revision(
                    s,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    expected_shipment_id=sid,
                    action_type=ActionType.PREPAID,
                    raw_payload={"mode": "prepaid"},
                    business_intent_id="r3-stop-finalizer",
                )
            with pg_session_factory() as s:
                with s.begin():
                    s.add(
                        CustomerSuppression(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            phone_hash=hasher.hash_phone(raw_phone),
                            source="inbound_stop",
                            tms_opt_out_status="PENDING",
                            created_at=_NOW,
                        )
                    )
                    st = s.execute(
                        select(ConversationState).where(ConversationState.conversation_id == cid)
                    ).scalar_one()
                    st.state = ConversationStateCode.OPTED_OUT.value
                    st.updated_at = _NOW

            # Invoke worker finalizer AFTER OPTED_OUT has taken effect.
            handlers._finalize_succeeded_action_reply(
                tenant_id=tid,
                conversation_id=cid,
                action_request_id=rev.action_request_id,
                payment_link=_SYN_PAY_URL,
                exec_reason_code="prepaid_pending_link_issued",
            )
        finally:
            await client.aclose()

    asyncio.run(_run())

    with pg_session_factory() as s:
        conv = s.execute(select(Conversation).where(Conversation.id == cid)).scalar_one()
        st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
        ai_msgs = list(
            s.execute(
                select(Message).where(
                    Message.conversation_id == cid,
                    Message.sender_type == MessageSenderType.AI.value,
                )
            ).scalars()
        )
        dispatch_jobs = list(
            s.execute(
                select(BackgroundJob).where(
                    BackgroundJob.tenant_id == tid,
                    BackgroundJob.conversation_id == cid,
                    BackgroundJob.job_type == JOB_DISPATCH_OUTBOX,
                )
            ).scalars()
        )
        assert len(ai_msgs) == 0
        assert len(dispatch_jobs) == 0
        assert st.state == ConversationStateCode.OPTED_OUT.value
        assert conv.resolved_at is None
