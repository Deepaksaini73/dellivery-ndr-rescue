"""Multi-turn PostgreSQL integration tests for Phase 5.1B-R1 persistent pincode conflict handling.

Tests scenarios A–H end-to-end through ConversationOrchestrator + real PostgreSQL
conversation_state.collected_data persistence + httpx.MockTransport (zero live TMS/network).
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.models.action import ActionRequest
from app.models.conversation import ConversationState
from app.models.enums import (
    ActionType,
    ConversationOwner,
    ConversationStateCode,
    NdrSource,
)
from app.models.tenant import Tenant
from app.services.actions.executor import ActionExecutor
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import (
    AIExtractionResult,
    AIIntent,
    AIProviderOutcome,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    FakeAIExtractor,
)
from app.services.ai.contracts import AIExtractionResponse
from app.services.conversation import ConversationOrchestrator, TurnModeOutcome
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

_NOW = datetime(2026, 12, 21, 5, 30, 0, tzinfo=timezone.utc)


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


def _setup_conv(session_factory, *, city: str = "Pune"):
    cipher = PIIEnvelopeCipher(active_key=bytes([9]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"test-pepper-r1-secret-at-least-32-chars", key_version="v1")
    tid = uuid.uuid4()
    with session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tid, name=f"r1-{tid.hex[:8]}", is_eval_tenant=True))
    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    raw = {
        "ndr_id": f"NDR-{uuid.uuid4().hex[:8]}",
        "awb": f"AWB{uuid.uuid4().hex[:10].upper()}",
        "brand": "DemoBrand",
        "payment_mode": "COD",
        "cod_amount": 799,
        "reason_code": "ADDRESS_ISSUE",
        "courier_remark": "Pincode mismatch",
        "attempt_no": 1,
        "attempted_at": _NOW.isoformat(),
        "customer": {"phone": "9876501234", "preferred_language": "en"},
        "address": {"city": city, "pincode": "411001", "line1": "Flat 1 Sample"},
    }
    with session_factory() as s:
        res = ing.ingest_event(
            s,
            tenant=TenantContext(tenant_id=tid, is_eval=True),
            raw_event=raw,
            source=NdrSource.EVAL,
        )
    assert res.conversation_id is not None
    return tid, res.conversation_id, raw["awb"], cipher, hasher


def _make_orch(
    session_factory,
    cipher,
    hasher,
    *,
    ai_responses: list[AIExtractionResponse] | None = None,
    unserviceable: frozenset[str] = frozenset(),
):
    address_posts: list[dict] = []
    pincode_gets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and "/v1/pincodes/" in url:
            pin = url.rsplit("/v1/pincodes/", 1)[-1].split("?")[0]
            pincode_gets.append(pin)
            if pin in unserviceable:
                return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": False})
            return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": True})
        if request.method == "POST" and "/address" in url:
            body = json.loads(request.content.decode("utf-8"))
            address_posts.append(body)
            return httpx.Response(200, json={"awb": url.split("/shipments/")[1].split("/")[0], "address": body})
        if request.method == "POST" and "/opt-out" in url:
            return httpx.Response(200, json={"awb": url.split("/shipments/")[1].split("/")[0], "opted_out": True})
        return httpx.Response(404, json={"detail": "not found"})

    cfg = TMSClientConfig(api_key="r1-test-key", retry_policy=RetryPolicy(max_attempts=1))
    client = TMSClient(cfg, transport=httpx.MockTransport(handler))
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
    fake_ai = FakeAIExtractor(
        responses=ai_responses
        or [
            AIExtractionResponse(
                outcome=AIProviderOutcome.OK,
                result=AIExtractionResult(
                    schema_version="1.0",
                    intent=AIIntent.SHIPMENT_QUESTION,
                    confidence=0.85,
                    language=DetectedLanguage.EN,
                    language_confidence=0.9,
                    entities=ExtractedNonPIIEntities(),
                ),
                attempts=1,
            )
            for _ in range(10)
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
    return orch, client, address_posts, pincode_gets


def _read_state(session_factory, cid):
    with session_factory() as s:
        st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
        return st.state, st.owner, dict(st.collected_data or {})


def _count_addr_actions(session_factory, tid, cid):
    with session_factory() as s:
        rows = list(
            s.execute(
                select(ActionRequest).where(
                    ActionRequest.tenant_id == tid,
                    ActionRequest.conversation_id == cid,
                    ActionRequest.action_type == ActionType.ADDRESS_UPDATE.value,
                )
            ).scalars()
        )
        return rows


def test_r1_scenarios_a_b_c_d_persistent_conflict_lifecycle(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, _awb, cipher, hasher = _setup_conv(pg_session_factory)
    orch, client, address_posts, pincode_gets = _make_orch(pg_session_factory, cipher, hasher)

    async def _run():
        try:
            # A: Initial turn has verified serviceable pincode 411001, missing landmark -> draft saved, no write yet.
            r1 = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="My address is Flat 12, Tower B, Pune, 411001",
                is_eval=True,
            )
            assert r1.action_request_id is None
            _st1, _ow1, d1 = _read_state(pg_session_factory, cid)
            assert d1["pincode"] == "411001"
            assert d1["pincode_verified_valid"] is True
            assert d1["pincode_verified_serviceable"] is True
            assert not d1.get("pincode_conflict")

            # B: Turn 2 supplies conflicting valid pincode 400001 + landmark -> conflict persisted, NO write!
            r2 = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="landmark Metro Station, pincode 400001",
                is_eval=True,
            )
            assert r2.action_request_id is None
            assert r2.reason_code == "conflicting_address_details"
            assert len(address_posts) == 0
            _st2, _ow2, d2 = _read_state(pg_session_factory, cid)
            assert d2["pincode_conflict"] is True
            assert "pincode" not in d2
            assert d2["has_pincode"] is False
            assert d2.get("pincode_verified_serviceable") is None

            # C: Turn 3 sends unrelated message without pincode -> conflict REMAINS, NO write!
            r3 = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="Please check when my delivery will come",
                is_eval=True,
            )
            assert r3.action_request_id is None
            assert len(address_posts) == 0
            _st3, _ow3, d3 = _read_state(pg_session_factory, cid)
            assert d3["pincode_conflict"] is True
            assert "pincode" not in d3

            # D: Turn 4 explicitly provides intended pincode 400001 -> re-validated, conflict cleared, write executes!
            before_gets = len(pincode_gets)
            r4 = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="pincode 400001",
                is_eval=True,
            )
            assert len(pincode_gets) > before_gets
            assert all(p == "400001" for p in pincode_gets[before_gets:])
            assert r4.action_request_id is not None
            assert len(address_posts) == 1
            assert address_posts[0]["pincode"] == "400001"
            _st4, _ow4, d4 = _read_state(pg_session_factory, cid)
            assert not d4.get("pincode_conflict")
            assert d4["pincode"] == "400001"
        finally:
            await client.aclose()

    asyncio.run(_run())
    assert len(_count_addr_actions(pg_session_factory, tid, cid)) == 1


def test_r1_scenarios_e_f_invalid_unserviceable_and_yes_keep_conflict(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, _awb, cipher, hasher = _setup_conv(pg_session_factory)
    orch, client, address_posts, _gets = _make_orch(
        pg_session_factory,
        cipher,
        hasher,
        unserviceable=frozenset({"411099"}),
    )

    async def _run():
        try:
            await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="My address is Flat 12, Tower B, Pune, 411001",
                is_eval=True,
            )
            await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="landmark Metro Station, pincode 400001",
                is_eval=True,
            )

            # F: Plain "Yes" must NOT resolve the pincode conflict.
            r_yes = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="Yes",
                is_eval=True,
            )
            assert r_yes.action_request_id is None
            _sy, _oy, dy = _read_state(pg_session_factory, cid)
            assert dy["pincode_conflict"] is True

            # E1: Invalid 5-digit pincode keeps conflict unresolved.
            r_5 = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="pincode 41100",
                is_eval=True,
            )
            assert r_5.action_request_id is None
            _s5, _o5, d5 = _read_state(pg_session_factory, cid)
            assert d5["pincode_conflict"] is True

            # E2: Valid but unserviceable 6-digit pincode keeps conflict unresolved.
            r_unserv = await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="pincode 411099",
                is_eval=True,
            )
            assert r_unserv.action_request_id is None
            _su, _ou, du = _read_state(pg_session_factory, cid)
            assert du["pincode_conflict"] is True
            assert len(address_posts) == 0
        finally:
            await client.aclose()

    asyncio.run(_run())


def test_r1_scenarios_g_h_normal_address_and_stop_takeover_override(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    # G: Normal complete address update without conflict succeeds.
    tid1, cid1, _awb1, cipher1, hasher1 = _setup_conv(pg_session_factory)
    orch1, client1, posts1, _ = _make_orch(
        pg_session_factory,
        cipher1,
        hasher1,
        ai_responses=[
            AIExtractionResponse(
                outcome=AIProviderOutcome.OK,
                result=AIExtractionResult(
                    schema_version="1.0",
                    intent=AIIntent.ADDRESS_CORRECTION,
                    confidence=0.92,
                    language=DetectedLanguage.EN,
                    language_confidence=0.95,
                    entities=ExtractedNonPIIEntities(
                        has_address_details_in_turn=True,
                        has_landmark_in_turn=True,
                        has_pincode_in_turn=True,
                    ),
                ),
                attempts=1,
            )
        ],
    )

    # H1: STOP overrides persistent pincode conflict.
    tid2, cid2, _awb2, cipher2, hasher2 = _setup_conv(pg_session_factory)
    orch2, client2, posts2, _ = _make_orch(pg_session_factory, cipher2, hasher2)

    # H2: Human takeover overrides persistent pincode conflict.
    tid3, cid3, _awb3, cipher3, hasher3 = _setup_conv(pg_session_factory)
    orch3, client3, posts3, _ = _make_orch(pg_session_factory, cipher3, hasher3)

    async def _run():
        try:
            # G
            await orch1.handle_inbound_turn(
                tenant_id=tid1,
                conversation_id=cid1,
                raw_text="My address is Flat 12, Tower B, landmark Metro Station, Pune, 411001",
                is_eval=True,
            )
            assert len(posts1) == 1
            assert posts1[0]["pincode"] == "411001"

            # H1: Conflict -> STOP
            await orch2.handle_inbound_turn(
                tenant_id=tid2,
                conversation_id=cid2,
                raw_text="My address is Flat 12, Tower B, Pune, 411001",
                is_eval=True,
            )
            await orch2.handle_inbound_turn(
                tenant_id=tid2,
                conversation_id=cid2,
                raw_text="landmark Metro Station, pincode 400001",
                is_eval=True,
            )
            r_stop = await orch2.handle_inbound_turn(
                tenant_id=tid2,
                conversation_id=cid2,
                raw_text="STOP",
                is_eval=True,
            )
            assert r_stop.outcome == TurnModeOutcome.SUPPRESSED_OPTED_OUT
            assert r_stop.state == ConversationStateCode.OPTED_OUT
            assert len(posts2) == 0

            # H2: Conflict -> Human takeover -> next turn skipped
            await orch3.handle_inbound_turn(
                tenant_id=tid3,
                conversation_id=cid3,
                raw_text="My address is Flat 12, Tower B, Pune, 411001",
                is_eval=True,
            )
            await orch3.handle_inbound_turn(
                tenant_id=tid3,
                conversation_id=cid3,
                raw_text="landmark Metro Station, pincode 400001",
                is_eval=True,
            )
            with pg_session_factory() as s:
                with s.begin():
                    st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid3)).scalar_one()
                    st.owner = ConversationOwner.HUMAN.value
            r_ho = await orch3.handle_inbound_turn(
                tenant_id=tid3,
                conversation_id=cid3,
                raw_text="pincode 400001",
                is_eval=True,
            )
            assert r_ho.outcome == TurnModeOutcome.SKIPPED_HUMAN_OWNER
            assert len(posts3) == 0
        finally:
            await client1.aclose()
            await client2.aclose()
            await client3.aclose()

    asyncio.run(_run())
