"""Phase 5.3C regression tests: persistent conversation engine, date parser,
verified info Q&A, /chat context endpoint, tenant isolation, and all 8 pincode scenarios.

Zero live TMS calls, zero real customer PII, synthetic data only.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import (
    RuntimeCrypto,
    get_runtime_ai_extractor,
    get_runtime_crypto,
    get_runtime_model_name,
    get_runtime_session_factory,
    get_tms_client_builder,
)
from app.core.auth import OperatorRole, get_auth_signing_secret, sign_operator_token
from app.core.config import Settings
from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.main import create_app
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ConversationOwner,
    ConversationStateCode,
    NdrSource,
)
from app.models.tenant import Tenant
from app.services.ai import (
    AIExtractionResponse,
    AIProviderOutcome,
    FakeAIExtractor,
)
from app.services.conversation import ConversationOrchestrator
from app.services.conversation.date_parser import parse_delivery_turn
from app.services.conversation.recovery_planner import (
    AddressDraftStatus,
    PlannerDecisionType,
    PlannerInput,
    RecoveryPolicyPlanner,
)
from app.services.actions.executor import ActionExecutor
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService
from app.services.outbox.service import TransactionalOutboxService
from app.services.rules.models import RuleStatus
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import SuppressionService
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.exceptions import TMSServerError, TMSTimeoutError
from app.services.tms.read_models import TMSPincodeResponse
from app.services.tms.reads import TMSReadService
from app.services.tms.retry import RetryPolicy
from app.services.tms.writes import TMSWriteService

# Saturday 2026-12-26 17:00 UTC = Saturday 2026-12-26 22:30 IST
_SAT_NIGHT_UTC = datetime(2026, 12, 26, 17, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 1. Deterministic EN / HI / Hinglish Date, Slot, Mismatch & Info Parser
# ---------------------------------------------------------------------------


def test_date_parser_relative_typos_and_weekday_mismatches() -> None:
    p1 = parse_delivery_turn("Deliver tomorrow evening", now_utc=_SAT_NIGHT_UTC)
    assert p1.date_iso == "2026-12-27" and p1.slot == "evening" and p1.has_reschedule_cue is True

    p2 = parse_delivery_turn("i want product tommro moring", now_utc=_SAT_NIGHT_UTC)
    assert p2.date_iso == "2026-12-27" and p2.slot == "morning" and p2.has_reschedule_cue is True

    p3 = parse_delivery_turn("mujhe mera parcel ki timing badlwani h", now_utc=_SAT_NIGHT_UTC)
    assert p3.has_reschedule_cue is True and p3.date_iso is None and p3.slot is None

    # Calendar mismatch: 2026-12-29 is Tuesday, NOT Monday!
    p4 = parse_delivery_turn("thik monday 29 december ko confirm kardo", now_utc=_SAT_NIGHT_UTC)
    assert p4.has_day_date_mismatch is True
    assert p4.stated_weekday == "Monday"
    assert p4.actual_weekday == "Tuesday"
    assert p4.mismatch_date_iso == "2026-12-29"
    assert p4.date_iso is None

    # Relative mismatch: Sat + 2 days = Mon 2026-12-28, NOT Tuesday!
    p5 = parse_delivery_turn("okk then after 2 days on tuesday", now_utc=_SAT_NIGHT_UTC)
    assert p5.has_day_date_mismatch is True
    assert p5.stated_weekday == "Tuesday"
    assert p5.actual_weekday == "Monday"
    assert p5.mismatch_date_iso == "2026-12-28"

    # Follow-up "usse agle din" relative to rejected Sunday 2026-12-27 -> Monday 2026-12-28!
    p6 = parse_delivery_turn(
        "usse agle din kardo phir",
        now_utc=_SAT_NIGHT_UTC,
        last_rejected_date_iso="2026-12-27",
    )
    assert p6.date_iso == "2026-12-28"

    p7 = parse_delivery_turn("28 ko evening", now_utc=_SAT_NIGHT_UTC)
    assert p7.date_iso == "2026-12-28" and p7.slot == "evening"

    p8 = parse_delivery_turn("parso evening", now_utc=_SAT_NIGHT_UTC)
    assert p8.date_iso == "2026-12-28" and p8.slot == "evening"

    assert parse_delivery_turn("what my name", now_utc=_SAT_NIGHT_UTC).info_question_kind == "name"
    assert parse_delivery_turn("tell me my language", now_utc=_SAT_NIGHT_UTC).info_question_kind == "language"
    assert parse_delivery_turn("tell me about my product what you know", now_utc=_SAT_NIGHT_UTC).info_question_kind == "product"
    assert parse_delivery_turn("what delivery details do you have", now_utc=_SAT_NIGHT_UTC).info_question_kind == "details"
    assert parse_delivery_turn("what thing you can do ?", now_utc=_SAT_NIGHT_UTC).info_question_kind == "capabilities"


# ---------------------------------------------------------------------------
# 2. All 8 Pincode & Address Validation Scenarios (Zero Network)
# ---------------------------------------------------------------------------


class _StubPincodeReads:
    def __init__(self, behavior):
        self._behavior = behavior

    async def check_pincode(self, pincode: str) -> TMSPincodeResponse:
        return self._behavior(pincode)


def test_all_eight_pincode_and_address_scenarios_offline() -> None:
    async def _run() -> None:
        # 1. Valid 6-digit & serviceable
        ok_p = PincodePolicy(_StubPincodeReads(lambda p: TMSPincodeResponse(requested_pincode=p, pincode=p, valid=True, serviceable=True, payload={})))  # type: ignore[arg-type]
        r1 = await ok_p.validate_pincode_serviceability("302001")
        assert r1.allowed is True and r1.status == RuleStatus.ALLOWED

        # 2. Invalid format (5 digits)
        r2 = await ok_p.validate_pincode_serviceability("40002")
        assert r2.allowed is False and r2.status == RuleStatus.VALIDATION_ERROR

        # 3. Valid format but unserviceable
        un_p = PincodePolicy(_StubPincodeReads(lambda p: TMSPincodeResponse(requested_pincode=p, pincode=p, valid=True, serviceable=False, payload={})))  # type: ignore[arg-type]
        r3 = await un_p.validate_pincode_serviceability("400001")
        assert r3.allowed is False and r3.status == RuleStatus.POLICY_REJECTED and r3.reason_code == "unserviceable_pincode"

        # 4. Timeout
        def _timeout(_p):
            raise TMSTimeoutError(ambiguous=True)
        to_p = PincodePolicy(_StubPincodeReads(_timeout))  # type: ignore[arg-type]
        r4 = await to_p.validate_pincode_serviceability("302001")
        assert r4.allowed is False and r4.status == RuleStatus.VERIFICATION_UNAVAILABLE

        # 5. HTTP 500
        def _srv500(_p):
            raise TMSServerError(upstream_status=500)
        s5_p = PincodePolicy(_StubPincodeReads(_srv500))  # type: ignore[arg-type]
        r5 = await s5_p.validate_pincode_serviceability("302001")
        assert r5.allowed is False and r5.status == RuleStatus.VERIFICATION_UNAVAILABLE

        # 6. Missing pincode
        r6 = await ok_p.validate_pincode_serviceability(None)
        assert r6.allowed is False and r6.status == RuleStatus.VALIDATION_ERROR

    asyncio.run(_run())

    # 7. Incomplete address (missing landmark)
    incomplete = AddressDraftStatus(has_line1=True, has_landmark=False, has_city=True, has_pincode=True, pincode_verified_serviceable=True)
    assert "landmark" in incomplete.missing_fields()

    # 8. Complete valid address with landmark
    complete = AddressDraftStatus(has_line1=True, has_landmark=True, has_city=True, has_pincode=True, pincode_verified_serviceable=True)
    assert complete.missing_fields() == ()


# ---------------------------------------------------------------------------
# 3. Real PostgreSQL 18 Multi-Turn Context, Context API & Tenant Isolation
# ---------------------------------------------------------------------------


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


def _make_orchestrator(session_factory, *, awb_holder: dict):
    cipher = PIIEnvelopeCipher(active_key=bytes([23]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"phase53c-pepper-at-least-32-chars-ok!", key_version="v1")
    tid = uuid.uuid4()
    with session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tid, name=f"p53c-{tid.hex[:8]}", is_eval_tenant=True))
    awb = f"AWB53C{uuid.uuid4().hex[:6].upper()}"
    awb_holder["awb"] = awb
    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    with session_factory() as s:
        ir = ing.ingest_event(
            s,
            tenant=TenantContext(tenant_id=tid, is_eval=True, channel="eval"),
            raw_event={
                "ndr_id": f"NDR-{uuid.uuid4().hex[:8]}",
                "awb": awb,
                "brand": "DemoBrand",
                "payment_mode": "COD",
                "cod_amount": 799,
                "reason_code": "FUTURE_DELIVERY_REQUESTED",
                "courier_remark": "Customer asked later",
                "attempt_no": 1,
                "attempted_at": _SAT_NIGHT_UTC.isoformat(),
                "customer": {"phone": "9876500111", "preferred_language": "en"},
                "address": {"city": "Jaipur", "pincode": "302001", "line1": "Flat 4 Demo"},
                "items": [{"name": "Running Shoes", "qty": 1, "sku": "SH-1"}],
            },
            source=NdrSource.EVAL,
        )
    assert ir.conversation_id

    tms_writes: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and "/reattempt" in str(request.url):
            import json
            body = json.loads(request.content.decode("utf-8"))
            tms_writes.append(body)
            return httpx.Response(
                200,
                json={"awb": awb, "status": "REATTEMPT_SCHEDULED", "next_attempt": {"date": body["date"], "slot": body["slot"]}},
            )
        return httpx.Response(404, json={"detail": "not found"})

    client = TMSClient(
        TMSClientConfig(api_key="syn-53c-key", retry_policy=RetryPolicy(max_attempts=1)),
        transport=httpx.MockTransport(handler),
    )
    reads = TMSReadService(client)
    writes = TMSWriteService(client, utc_clock=lambda: _SAT_NIGHT_UTC)
    pin_policy = PincodePolicy(reads)
    sup = SuppressionService(session_factory=session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _SAT_NIGHT_UTC)
    outbox = TransactionalOutboxService(session_factory=session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _SAT_NIGHT_UTC)
    revs = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, pincode_policy=pin_policy, utc_clock=lambda: _SAT_NIGHT_UTC)
    executor = ActionExecutor(
        session_factory=session_factory,
        tms_client=client,
        write_service=writes,
        cipher=cipher,
        phone_hasher=hasher,
        pincode_policy=pin_policy,
        utc_clock=lambda: _SAT_NIGHT_UTC,
    )
    # Force provider failure so we PROVE deterministic workflow works even without Gemini!
    no_ai = FakeAIExtractor(
        responses=[AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, result=None, attempts=1, error_code="disabled")],
        repeat_last=True,
    )
    orch = ConversationOrchestrator(
        session_factory=session_factory,
        cipher=cipher,
        phone_hasher=hasher,
        ai_extractor=no_ai,
        model_name="offline-test",
        suppression_service=sup,
        outbox_service=outbox,
        revision_creator=revs,
        action_executor=executor,
        pincode_policy=pin_policy,
        utc_clock=lambda: _SAT_NIGHT_UTC,
    )
    return tid, ir.conversation_id, orch, tms_writes, client, cipher, hasher


def test_p53c_multiturn_reschedule_preserves_intent_slot_and_language_pg18(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    holder: dict = {}
    tid, cid, orch, tms_writes, client, _c, _h = _make_orchestrator(pg_session_factory, awb_holder=holder)

    async def _run() -> None:
        try:
            # Turn 1: Hinglish timing change -> asks date & slot
            r1 = await orch.handle_inbound_turn(
                tenant_id=tid, conversation_id=cid,
                raw_text="Mujhe delivery ki timing change karwani hai.", is_eval=True,
            )
            assert r1.state == ConversationStateCode.COLLECTING_INFORMATION
            assert r1.detected_language == "hinglish"
            assert "date" in (r1.outbound_text or "").lower()

            # Turn 2: Date only -> remembers RESCHEDULE, asks ONLY slot, preserves Hinglish!
            r2 = await orch.handle_inbound_turn(
                tenant_id=tid, conversation_id=cid,
                raw_text="Monday 28 December.", is_eval=True,
            )
            assert r2.state == ConversationStateCode.COLLECTING_INFORMATION
            assert "2026-12-28" in (r2.outbound_text or "")
            assert "slot" in (r2.outbound_text or "").lower()
            assert r2.detected_language == "hinglish"

            # Side info question MUST answer from DB and MUST NOT wipe active date=2026-12-28!
            rq = await orch.handle_inbound_turn(
                tenant_id=tid, conversation_id=cid,
                raw_text="What is my product?", is_eval=True,
            )
            assert "Running Shoes" in (rq.outbound_text or "")

            # Turn 3: Slot only -> completes same workflow & writes TMS once!
            r3 = await orch.handle_inbound_turn(
                tenant_id=tid, conversation_id=cid,
                raw_text="Evening.", is_eval=True,
            )
            assert r3.action_status == ActionStatus.SUCCEEDED
            assert r3.state == ConversationStateCode.RESOLVED
            assert len(tms_writes) == 1
            assert tms_writes[0]["date"] == "2026-12-28"
            assert tms_writes[0]["slot"] == "evening"
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_p53c_sunday_keeps_slot_and_followup_usse_agle_din_works_pg18(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    holder: dict = {}
    tid, cid, orch, tms_writes, client, _c, _h = _make_orchestrator(pg_session_factory, awb_holder=holder)

    async def _run() -> None:
        try:
            # Sunday morning rejected, morning slot preserved!
            r1 = await orch.handle_inbound_turn(
                tenant_id=tid, conversation_id=cid,
                raw_text="mujhe mera product kal subh sunday ko cahaiye", is_eval=True,
            )
            assert r1.state == ConversationStateCode.COLLECTING_INFORMATION
            assert "sunday" in (r1.outbound_text or "").lower()
            assert "morning" in (r1.outbound_text or "").lower()
            assert len(tms_writes) == 0

            # Day/date mismatch asks clarification, never writes!
            rm = await orch.handle_inbound_turn(
                tenant_id=tid, conversation_id=cid,
                raw_text="monday 29 december", is_eval=True,
            )
            assert "tuesday" in (rm.outbound_text or "").lower()
            assert len(tms_writes) == 0

            # Follow-up "usse agle din" -> Monday 2026-12-28 morning!
            r2 = await orch.handle_inbound_turn(
                tenant_id=tid, conversation_id=cid,
                raw_text="usse agle din kardo phir", is_eval=True,
            )
            assert r2.action_status == ActionStatus.SUCCEEDED
            assert len(tms_writes) == 1
            assert tms_writes[0]["date"] == "2026-12-28"
            assert tms_writes[0]["slot"] == "morning"
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_p53c_context_api_and_tenant_isolation_pg18(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    holder: dict = {}
    eval_tid, eval_cid, _orch, _writes, client, cipher, hasher = _make_orchestrator(pg_session_factory, awb_holder=holder)
    live_tid = uuid.uuid4()
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=live_tid, name=f"live-{live_tid.hex[:8]}", is_eval_tenant=False))

    settings = Settings(_env_file=None, app_env="test", operator_auth_secret="test-secret-at-least-32-chars!!")
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(cipher=cipher, phone_hasher=hasher)
    app.dependency_overrides[get_runtime_ai_extractor] = lambda: FakeAIExtractor(
        responses=[AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, result=None, attempts=1, error_code="off")]
    )
    app.dependency_overrides[get_runtime_model_name] = lambda: "off"
    app.dependency_overrides[get_tms_client_builder] = lambda: (lambda _k: client)
    app.dependency_overrides[get_auth_signing_secret] = lambda: "test-secret-at-least-32-chars!!"

    live_token = sign_operator_token(
        secret="test-secret-at-least-32-chars!!",
        operator_id="op-live",
        tenant_id=live_tid,
        role=OperatorRole.ADMIN,
    )

    try:
        with TestClient(app) as tc:
            # 1. Context endpoint returns safe verified card info & ZERO secrets/raw phone!
            rc = tc.get(f"/api/eval/conversations/{eval_cid}/context")
            assert rc.status_code == 200
            body = rc.json()
            assert body["awb"] == holder["awb"]
            assert body["customer_phone_masked"] == "******"
            assert "9876500111" not in rc.text
            assert "eval_tms_key_enc" not in rc.text
            assert body["items"] == [{"name": "Running Shoes", "qty": 1}]
            assert body["customer_name"] is None

            # 2. Live operator tenant MUST NOT see the eval tenant's shipment or conversation!
            rs = tc.get("/api/v1/shipments", headers={"Authorization": f"Bearer {live_token}"})
            assert rs.status_code == 200 and rs.json()["items"] == []
            rv = tc.get("/api/v1/conversations", headers={"Authorization": f"Bearer {live_token}"})
            assert rv.status_code == 200 and rv.json()["items"] == []
    finally:
        asyncio.run(client.aclose())
