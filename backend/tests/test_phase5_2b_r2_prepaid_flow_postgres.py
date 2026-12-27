"""PostgreSQL 18 + unit regression tests for Phase 5.2B-R2 PREPAID_PENDING customer flow.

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
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationOwner,
    ConversationStateCode,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
)
from app.models.tenant import Tenant
from app.services.actions.executor import ActionExecutor
from app.services.actions.reconciler import ActionReconciler
from app.services.actions.revisions import ActionRevisionCreator
from app.services.actions.semantic_verifier import (
    EvidenceSource,
    verify_single_evidence,
)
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
from app.workers.handlers import LocalNoOpDispatcher, WorkerJobHandlers
from app.workers.queue import PostgresJobQueue

_NOW = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
_SYN_PAY_URL = "https://pay.example.test/checkout/syn-r2-001"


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


def _setup_cod_conv(session_factory, *, lang: str = "en"):
    cipher = PIIEnvelopeCipher(active_key=bytes([13]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"phase52b-r2-pepper-at-least-32-chars!!", key_version="v1")
    tid = uuid.uuid4()
    with session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tid, name=f"r2-{tid.hex[:8]}", is_eval_tenant=True))
    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    raw = {
        "ndr_id": f"NDR-{uuid.uuid4().hex[:8]}",
        "awb": f"AWB{uuid.uuid4().hex[:10].upper()}",
        "brand": "DemoBrand",
        "payment_mode": "COD",
        "cod_amount": 549,
        "reason_code": "COD_NOT_READY",
        "courier_remark": "Customer did not have cash",
        "attempt_no": 1,
        "attempted_at": _NOW.isoformat(),
        "customer": {"phone": "9876540001", "preferred_language": lang},
        "address": {"city": "Jaipur", "pincode": "302001", "line1": "Flat 1 Sample"},
    }
    with session_factory() as s:
        ir = ing.ingest_event(
            s,
            tenant=TenantContext(tenant_id=tid, is_eval=True),
            raw_event=raw,
            source=NdrSource.EVAL,
        )
    assert ir.conversation_id and ir.ndr_event_id and ir.shipment_id
    return tid, ir.conversation_id, ir.ndr_event_id, ir.shipment_id, raw["awb"], cipher, hasher


def _make_stack(session_factory, cipher, hasher, *, payment_mode: str = "PREPAID_PENDING", payment_link: str | None = _SYN_PAY_URL):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and "/payment-mode" in str(request.url):
            awb = str(request.url).split("/shipments/")[1].split("/")[0]
            body = {"awb": awb, "payment_mode": payment_mode}
            if payment_link is not None:
                body["payment_link"] = payment_link
            return httpx.Response(200, json=body)
        return httpx.Response(404, json={"detail": "not found"})

    client = TMSClient(
        TMSClientConfig(api_key="r2-test-key", retry_policy=RetryPolicy(max_attempts=1)),
        transport=httpx.MockTransport(handler),
    )
    reads = TMSReadService(client)
    writes = TMSWriteService(client, utc_clock=lambda: _NOW)
    pin_policy = PincodePolicy(reads)
    sup = SuppressionService(session_factory=session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _NOW)
    outbox = TransactionalOutboxService(session_factory=session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _NOW)
    revs = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, pincode_policy=pin_policy, utc_clock=lambda: _NOW)
    executor = ActionExecutor(
        session_factory=session_factory,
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
                    confidence=0.92,
                    language=DetectedLanguage.EN,
                    language_confidence=0.95,
                    entities=ExtractedNonPIIEntities(
                        payment_preference="prepaid",
                        confirmed_action=True,
                    ),
                ),
                attempts=1,
            )
        ]
    )
    orch = ConversationOrchestrator(
        session_factory=session_factory,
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
    return orch, outbox, revs, executor, sup, client


# --- Unit tests: malformed HTTPS ports & multilingual templates & safety guard ---


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://pay.example.test:99999/checkout/1",
        "https://pay.example.test:abc/checkout/1",
        "https://pay.example.test:0/checkout/1",
        "http://pay.example.test/checkout/1",
        "https://user:pass@pay.example.test/checkout/1",
        "https://pay.example.test/has space",
        "",
    ],
)
def test_r2_malformed_https_payment_urls_rejected(bad_url: str) -> None:
    res = verify_single_evidence(
        action_type=ActionType.PREPAID,
        requested_payload={"mode": "prepaid"},
        evidence={"awb": "SYNAWB1", "payment_mode": "PREPAID_PENDING", "payment_link": bad_url},
        evidence_source=EvidenceSource.WRITE_RESPONSE,
        http_status=200,
    )
    assert res.status == ActionVerificationStatus.UNVERIFIED
    assert res.verified is False
    assert res.payment_link is None


@pytest.mark.parametrize(
    ("lang", "pending_phrase"),
    [
        ("en", "still pending"),
        ("hi", "लंबित"),
        ("hinglish", "pending"),
        ("ta", "நிலுவையில்"),
    ],
)
def test_r2_multilingual_prepaid_pending_templates(lang: str, pending_phrase: str) -> None:
    txt = render_template("prepaid_link_pending", lang, params={"payment_link": _SYN_PAY_URL})
    assert _SYN_PAY_URL in txt
    assert pending_phrase.lower() in txt.lower()
    # Must pass outbound safety with verified link and payment_completed_verified=False.
    ok = validate_outbound_safety(
        txt,
        context=OutboundVerificationContext(
            state=ConversationStateCode.WAITING_FOR_CUSTOMER,
            owner=ConversationOwner.AI,
            payment_link_issued_verified=True,
            prepaid_mode_converted_verified=False,
            payment_completed_verified=False,
            verified_payment_link=_SYN_PAY_URL,
        ),
    )
    assert ok.allowed, ok.reason_code
    # Must NEVER pass when link is unverified / fabricated.
    bad_url = validate_outbound_safety(
        txt,
        context=OutboundVerificationContext(
            state=ConversationStateCode.WAITING_FOR_CUSTOMER,
            owner=ConversationOwner.AI,
            payment_link_issued_verified=True,
            prepaid_mode_converted_verified=False,
            payment_completed_verified=False,
            verified_payment_link="https://other.example.test/evil",
        ),
    )
    assert not bad_url.allowed and bad_url.reason_code == "unverified_or_fabricated_url"


@pytest.mark.parametrize(
    "claim",
    [
        "Your payment is completed and your shipment has been delivered.",
        "Your order is fully prepaid now.",
        "आपका भुगतान पूरा हो गया है।",
        "Aapka payment complete ho gaya hai.",
        "உங்கள் கட்டணம் முடிந்தது.",
    ],
)
def test_r2_safety_guard_blocks_unverified_payment_completed_claims(claim: str) -> None:
    res = validate_outbound_safety(
        claim,
        context=OutboundVerificationContext(
            state=ConversationStateCode.WAITING_FOR_CUSTOMER,
            owner=ConversationOwner.AI,
            payment_link_issued_verified=True,
            prepaid_mode_converted_verified=False,
            payment_completed_verified=False,
        ),
    )
    assert not res.allowed and res.reason_code == "unverified_payment_completed_claim"


# --- PostgreSQL 18 end-to-end orchestrator & worker finalizer tests ---


def test_r2_orchestrator_eval_prepaid_pending_not_resolved_and_redacted(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, _nid, _sid, _awb, cipher, hasher = _setup_cod_conv(pg_session_factory)
    orch, _outbox, _revs, _exec, _sup, client = _make_stack(pg_session_factory, cipher, hasher)

    async def _run():
        try:
            res = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="Please switch to prepaid and send the link now, I confirm",
                is_eval=True,
            )
            assert res.outbound_text is not None
            assert _SYN_PAY_URL in res.outbound_text
            assert "pending" in res.outbound_text.lower()
            assert "converted to prepaid" not in res.outbound_text.lower()
            assert res.state == ConversationStateCode.WAITING_FOR_CUSTOMER
            assert res.action_status == ActionStatus.SUCCEEDED
        finally:
            await client.aclose()

    asyncio.run(_run())

    with pg_session_factory() as s:
        conv = s.execute(select(Conversation).where(Conversation.id == cid)).scalar_one()
        st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
        act = s.execute(select(ActionRequest).where(ActionRequest.conversation_id == cid)).scalar_one()
        out_msg = s.execute(
            select(Message).where(
                Message.conversation_id == cid,
                Message.sender_type == MessageSenderType.AI.value,
            )
        ).scalar_one()
        assert st.state == ConversationStateCode.WAITING_FOR_CUSTOMER.value
        assert conv.resolved_at is None
        assert act.status == ActionStatus.SUCCEEDED.value
        assert act.verification_status == ActionVerificationStatus.VERIFIED.value
        assert out_msg.body_redacted is not None
        assert _SYN_PAY_URL not in out_msg.body_redacted
        assert "[PAYMENT_LINK]" in out_msg.body_redacted


def test_r2_worker_finalizer_prepaid_pending_leaves_resolved_at_null_and_respects_stop_takeover(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    # 1. Normal AI-owned finalizer keeps WAITING_FOR_CUSTOMER & resolved_at=None & redacts URL.
    tid1, cid1, nid1, sid1, _awb1, cipher1, hasher1 = _setup_cod_conv(pg_session_factory)
    orch1, outbox1, revs1, exec1, sup1, client1 = _make_stack(pg_session_factory, cipher1, hasher1)
    q = PostgresJobQueue(session_factory=pg_session_factory, utc_clock=lambda: _NOW)
    rec1 = ActionReconciler(
        session_factory=pg_session_factory,
        read_service=TMSReadService(client1),
        utc_clock=lambda: _NOW,
    )
    handlers1 = WorkerJobHandlers(
        session_factory=pg_session_factory,
        queue=q,
        cipher=cipher1,
        phone_hasher=hasher1,
        orchestrator=orch1,
        outbox_service=outbox1,
        action_executor=exec1,
        action_reconciler=rec1,
        dispatcher=LocalNoOpDispatcher(),
        utc_clock=lambda: _NOW,
    )

    # 2. STOP / HUMAN takeover blocks outbound message creation in finalizer.
    tid2, cid2, nid2, sid2, _awb2, cipher2, hasher2 = _setup_cod_conv(pg_session_factory)
    orch2, outbox2, revs2, exec2, sup2, client2 = _make_stack(pg_session_factory, cipher2, hasher2)
    rec2 = ActionReconciler(
        session_factory=pg_session_factory,
        read_service=TMSReadService(client2),
        utc_clock=lambda: _NOW,
    )
    handlers2 = WorkerJobHandlers(
        session_factory=pg_session_factory,
        queue=q,
        cipher=cipher2,
        phone_hasher=hasher2,
        orchestrator=orch2,
        outbox_service=outbox2,
        action_executor=exec2,
        action_reconciler=rec2,
        dispatcher=LocalNoOpDispatcher(),
        utc_clock=lambda: _NOW,
    )

    async def _run():
        try:
            with pg_session_factory() as s:
                rev1 = await revs1.create_revision(
                    s, tenant_id=tid1, ndr_event_id=nid1, conversation_id=cid1,
                    expected_shipment_id=sid1, action_type=ActionType.PREPAID,
                    raw_payload={"mode": "prepaid"}, business_intent_id="r2-w1",
                )
            handlers1._finalize_succeeded_action_reply(
                tenant_id=tid1, conversation_id=cid1,
                action_request_id=rev1.action_request_id, payment_link=_SYN_PAY_URL,
            )

            # Set HUMAN takeover before finalizing on conv 2
            with pg_session_factory() as s:
                with s.begin():
                    st2 = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid2)).scalar_one()
                    st2.owner = ConversationOwner.HUMAN.value
                rev2 = await revs2.create_revision(
                    s, tenant_id=tid2, ndr_event_id=nid2, conversation_id=cid2,
                    expected_shipment_id=sid2, action_type=ActionType.PREPAID,
                    raw_payload={"mode": "prepaid"}, business_intent_id="r2-w2",
                )
            handlers2._finalize_succeeded_action_reply(
                tenant_id=tid2, conversation_id=cid2,
                action_request_id=rev2.action_request_id, payment_link=_SYN_PAY_URL,
            )
        finally:
            await client1.aclose()
            await client2.aclose()

    asyncio.run(_run())

    with pg_session_factory() as s:
        conv1 = s.execute(select(Conversation).where(Conversation.id == cid1)).scalar_one()
        st1 = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid1)).scalar_one()
        msg1 = s.execute(
            select(Message).where(Message.conversation_id == cid1, Message.message_purpose == MessagePurpose.NORMAL_RECOVERY.value)
        ).scalar_one()
        assert st1.state == ConversationStateCode.WAITING_FOR_CUSTOMER.value
        assert conv1.resolved_at is None
        assert msg1.body_redacted is not None and _SYN_PAY_URL not in msg1.body_redacted
        assert "[PAYMENT_LINK]" in msg1.body_redacted

        msgs2 = list(
            s.execute(select(Message).where(Message.conversation_id == cid2, Message.sender_type == MessageSenderType.AI.value)).scalars()
        )
        assert len(msgs2) == 0


def test_r2_legacy_prepaid_without_link_stays_waiting_not_resolved(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, _nid, _sid, _awb, cipher, hasher = _setup_cod_conv(pg_session_factory)
    orch, _outbox, _revs, _exec, _sup, client = _make_stack(
        pg_session_factory, cipher, hasher, payment_mode="prepaid", payment_link=None
    )

    async def _run():
        try:
            res = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="Please switch to prepaid now, I confirm",
                is_eval=True,
            )
            assert res.state == ConversationStateCode.WAITING_FOR_CUSTOMER
            assert res.action_status == ActionStatus.SUCCEEDED
            assert res.outbound_text is not None
            assert "pending" in res.outbound_text.lower()
        finally:
            await client.aclose()

    asyncio.run(_run())

    with pg_session_factory() as s:
        conv = s.execute(select(Conversation).where(Conversation.id == cid)).scalar_one()
        assert conv.resolved_at is None
