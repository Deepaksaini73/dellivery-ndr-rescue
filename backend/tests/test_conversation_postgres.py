"""PostgreSQL 18 integration tests for ConversationOrchestrator (Phase 3.3)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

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
    ConversationOwner,
    ConversationStateCode,
    NdrSource,
)
from app.models.ops import BackgroundJob
from app.models.tenant import CustomerSuppression, Tenant
from app.services.actions.executor import ActionExecutor
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import (
    AIExtractionResult,
    AIIntent,
    AIProviderOutcome,
    CustomerSentiment,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    FakeAIExtractor,
    TokenUsage,
)
from app.services.conversation import (
    JOB_EXECUTE_ACTION,
    JOB_PROCESS_INBOUND,
    ConversationOrchestrator,
    PlannerDecisionType,
    TurnModeOutcome,
)
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService
from app.services.outbox.service import TransactionalOutboxService
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import SuppressionService
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.reads import TMSReadService
from app.services.tms.retry import RetryPolicy
from app.services.tms.write_models import IST_TZ
from app.services.tms.writes import TMSWriteService

_NOW = datetime.now(timezone.utc)
_NEXT_OFFSET = 2 if (_NOW.astimezone(IST_TZ).date() + timedelta(days=1)).weekday() == 6 else 1
_NEXT_DATE_ISO = (_NOW.astimezone(IST_TZ).date() + timedelta(days=_NEXT_OFFSET)).isoformat()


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


def _setup_tenant_and_conv(session_factory, *, is_eval: bool = False):
    cipher = PIIEnvelopeCipher(active_key=bytes([7]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"test-pepper-secret-at-least-32-chars", key_version="v1")
    tenant_id = uuid.uuid4()
    with session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tenant_id, name=f"t-{tenant_id.hex[:8]}", is_eval_tenant=is_eval))
    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    raw_ndr = {
        "ndr_id": f"NDR-{uuid.uuid4().hex[:8]}",
        "awb": f"AWB{uuid.uuid4().hex[:10].upper()}",
        "brand": "DemoBrand",
        "payment_mode": "COD",
        "cod_amount": 999,
        "reason_code": "FUTURE_DELIVERY_REQUESTED",
        "courier_remark": "Customer asked tomorrow",
        "attempt_no": 1,
        "attempted_at": _NOW.isoformat(),
        "customer": {"phone": "9876543210", "preferred_language": "en"},
        "address": {"city": "Mumbai", "pincode": "400001", "line1": "Flat 1 Sample"},
    }
    with session_factory() as s:
        res = ing.ingest_event(
            s,
            tenant=TenantContext(tenant_id=tenant_id, is_eval=is_eval),
            raw_event=raw_ndr,
            source=NdrSource.EVAL if is_eval else NdrSource.WEBHOOK,
        )
    assert res.conversation_id is not None
    return tenant_id, res.conversation_id, raw_ndr["awb"], cipher, hasher


def _make_orchestrator(session_factory, cipher, hasher, *, fake_ai, tms_handler):
    cfg = TMSClientConfig(
        api_key="test-tms-key",
        retry_policy=RetryPolicy(max_attempts=1),
    )
    client = TMSClient(cfg, transport=httpx.MockTransport(tms_handler))
    reads = TMSReadService(client)
    writes = TMSWriteService(client)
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
    return orch, outbox, client


def test_eval_mode_executes_reattempt_sync_and_live_mode_enqueues(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    # 1. EVAL mode: sync TMS write & verified confirmation text!
    tid, cid, awb, cipher, hasher = _setup_tenant_and_conv(pg_session_factory, is_eval=True)
    reattempt_posts = 0

    def tms_handler(request: httpx.Request) -> httpx.Response:
        nonlocal reattempt_posts
        if request.method == "POST" and "/reattempt" in str(request.url):
            reattempt_posts += 1
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "awb": awb,
                    "status": "RESCHEDULED",
                    "next_attempt": {"date": body["date"], "slot": body["slot"]},
                    "opted_out": False,
                    "payment_mode": "COD",
                    "payment_link": None,
                },
            )
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "not found"}})

    ai_ok = FakeAIExtractor.valid(
        AIExtractionResult(
            intent=AIIntent.REATTEMPT_REQUEST,
            confidence=0.95,
            language=DetectedLanguage.EN,
            language_confidence=0.95,
            entities=ExtractedNonPIIEntities(day_offset=_NEXT_OFFSET, slot="morning"),
        ),
        usage=TokenUsage(input_tokens=100, output_tokens=30, total_tokens=130),
    )

    async def _run() -> None:
        orch, _outbox, client = _make_orchestrator(
            pg_session_factory, cipher, hasher, fake_ai=ai_ok, tms_handler=tms_handler
        )
        try:
            res = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text=f"Please deliver my parcel on {_NEXT_DATE_ISO} morning",
                external_msg_id="eval-msg-1",
                is_eval=True,
            )
            assert res.outcome == TurnModeOutcome.PROCESSED
            assert res.action_status == ActionStatus.SUCCEEDED
            assert res.state == ConversationStateCode.RESOLVED
            assert res.outbound_text is not None
            assert _NEXT_DATE_ISO in res.outbound_text
            assert "morning" in res.outbound_text
            assert reattempt_posts == 1

            # Duplicate external_msg_id returns DUPLICATE without extra TMS write or LLM call.
            dup = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text=f"Please deliver my parcel on {_NEXT_DATE_ISO} morning",
                external_msg_id="eval-msg-1",
                is_eval=True,
            )
            assert dup.outcome == TurnModeOutcome.DUPLICATE
            assert dup.duplicate is True
            assert reattempt_posts == 1
        finally:
            await client.aclose()

    asyncio.run(_run())

    # 2. LIVE mode: enqueue_inbound_message enqueues PROCESS_INBOUND without executing TMS write.
    tid2, cid2, awb2, cipher2, hasher2 = _setup_tenant_and_conv(pg_session_factory, is_eval=False)
    live_posts = 0

    def live_tms_handler(request: httpx.Request) -> httpx.Response:
        nonlocal live_posts
        live_posts += 1
        return httpx.Response(500)

    async def _run_live() -> None:
        orch, _outbox, client = _make_orchestrator(
            pg_session_factory, cipher2, hasher2, fake_ai=ai_ok, tms_handler=live_tms_handler
        )
        try:
            enq = orch.enqueue_inbound_message(
                tenant_id=tid2,
                conversation_id=cid2,
                raw_text="Please deliver my parcel tomorrow morning",
                external_msg_id="live-msg-1",
            )
            assert enq.outcome == TurnModeOutcome.ENQUEUED
            assert enq.job_id is not None
            assert live_posts == 0

            with pg_session_factory() as s:
                job = s.execute(select(BackgroundJob).where(BackgroundJob.id == enq.job_id)).scalar_one()
                assert job.job_type == JOB_PROCESS_INBOUND
                assert "9876543210" not in json.dumps(job.payload_json)

            # Worker executes handle_inbound_turn(is_eval=False) -> enqueues EXECUTE_ACTION instead of POSTing!
            turn = await orch.handle_inbound_turn(
                tenant_id=tid2,
                conversation_id=cid2,
                raw_text=f"Please deliver my parcel on {_NEXT_DATE_ISO} morning",
                existing_inbound_message_id=enq.inbound_message_id,
                is_eval=False,
            )
            assert turn.outcome == TurnModeOutcome.PROCESSED
            assert turn.enqueued_action_job_id is not None
            assert live_posts == 0
            assert "has been scheduled" not in (turn.outbound_text or "").lower()
            with pg_session_factory() as s:
                act_job = s.execute(
                    select(BackgroundJob).where(BackgroundJob.id == turn.enqueued_action_job_id)
                ).scalar_one()
                assert act_job.job_type == JOB_EXECUTE_ACTION
        finally:
            await client.aclose()

    asyncio.run(_run_live())


def test_stop_takeover_and_gemini_failure_in_orchestrator(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, awb, cipher, hasher = _setup_tenant_and_conv(pg_session_factory, is_eval=True)
    calls = 0

    def tms_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.method == "POST" and "/opt-out" in str(request.url):
            return httpx.Response(200, json={"awb": awb, "status": "NDR", "opted_out": True, "next_attempt": None})
        return httpx.Response(500)

    ai_fail = FakeAIExtractor.error(AIProviderOutcome.TIMEOUT, error_code="request_timeout")

    async def _run() -> None:
        orch, outbox, client = _make_orchestrator(
            pg_session_factory, cipher, hasher, fake_ai=ai_fail, tms_handler=tms_handler
        )
        try:
            # 1. Gemini failure on an explicit reschedule request without date/slot
            # falls back safely to clarification (zero TMS writes, no invented date/slot).
            t1 = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="Please reschedule my parcel.",
                is_eval=True,
            )
            assert t1.outcome == TurnModeOutcome.PROCESSED
            assert t1.decision == PlannerDecisionType.ASK_MISSING_FIELD
            assert calls == 0
            with pg_session_factory() as s:
                assert (
                    s.execute(
                        select(ActionRequest).where(ActionRequest.conversation_id == cid)
                    ).scalars().all()
                    == []
                )
                st1 = s.execute(
                    select(ConversationState).where(ConversationState.conversation_id == cid)
                ).scalar_one()
                wf_collected = (
                    (st1.collected_data or {}).get("workflow", {}).get("collected", {})
                )
                assert wf_collected.get("date") is None
                assert wf_collected.get("slot") is None

            # 2. Explicit STOP suppresses immediately, executes OPT_OUT on eval, sends honest confirmation!
            t_stop = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="STOP",
                is_eval=True,
            )
            assert t_stop.outcome == TurnModeOutcome.SUPPRESSED_OPTED_OUT
            assert t_stop.state == ConversationStateCode.OPTED_OUT
            assert calls == 1
            with pg_session_factory() as s:
                assert s.execute(select(CustomerSuppression).where(CustomerSuppression.tenant_id == tid)).scalar_one_or_none() is not None

            # 3. Subsequent message stays suppressed (zero LLM/TMS calls).
            t_after = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="Please deliver tomorrow morning",
                is_eval=True,
            )
            assert t_after.outcome == TurnModeOutcome.SUPPRESSED_OPTED_OUT
            assert calls == 1

            # 4. Separate conversation: human takeover skips AI completely.
            tid2, cid2, _awb2, c2, h2 = _setup_tenant_and_conv(pg_session_factory, is_eval=False)
            orch2, outbox2, client2 = _make_orchestrator(
                pg_session_factory, c2, h2, fake_ai=ai_fail, tms_handler=tms_handler
            )
            try:
                outbox2.takeover_conversation(tenant_id=tid2, conversation_id=cid2, operator_id="op-1", reason="vip")
                t_hum = await orch2.handle_inbound_turn(
                    tenant_id=tid2,
                    conversation_id=cid2,
                    raw_text="Please deliver my parcel tomorrow evening",
                    is_eval=False,
                )
                assert t_hum.outcome == TurnModeOutcome.SKIPPED_HUMAN_OWNER
            finally:
                await client2.aclose()
        finally:
            await client.aclose()

    asyncio.run(_run())
