"""Unit and PostgreSQL 18 tests for Phase 2.5 STOP suppression & transactional outbox."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.locks import acquire_suppression_advisory_locks, derive_suppression_lock_keys
from app.core.logging import JsonLogFormatter
from sqlalchemy import text
from app.models.conversation import ConversationState, HumanAssignment, Message
from app.models.enums import (
    ActionType,
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    OptOutConfirmationStatus,
    TmsOptOutStatus,
)
from app.models.ops import BackgroundJob
from app.models.tenant import CustomerSuppression
from app.services.actions import ActionExecutor, ActionRevisionCreator, ExecutionOutcome
from app.services.outbox import (
    DispatchOutcomeKind,
    DispatchResult,
    FakeMessageDispatcher,
    TransactionalOutboxService,
)
from app.services.suppression import (
    StopProcessingOutcome,
    SuppressionService,
    build_opt_out_confirmation_text,
)
from app.services.tms.writes import TMSWriteService
from tests._phase2_helpers import (
    FIXED_NOW_UTC,
    VALID_REATTEMPT_DATE,
    cleanup_tenant,
    make_crypto,
    make_single_attempt_client,
    seed_chain,
)

TEST_DB_URL = os.getenv("TEST_DATABASE_URL")
pg_only = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL not set; Phase 2.5 tests require real PostgreSQL.",
)


# --- Pure unit tests ---
def test_advisory_lock_keys_are_sorted_deduplicated_and_tenant_scoped() -> None:
    t1, t2 = uuid.uuid4(), uuid.uuid4()
    keys_a = derive_suppression_lock_keys(t1, ["v2:aaa", "v1:bbb", "v2:aaa"])
    keys_b = derive_suppression_lock_keys(t1, ["v1:bbb", "v2:aaa"])
    assert keys_a == keys_b
    assert len(keys_a) == 2
    assert keys_a[0] < keys_a[1]
    assert derive_suppression_lock_keys(t2, ["v2:aaa", "v1:bbb"]) != keys_a


def test_opt_out_confirmation_wording_never_claims_tms_success_when_pending() -> None:
    pending_text = build_opt_out_confirmation_text(TmsOptOutStatus.PENDING, "en")
    unknown_text = build_opt_out_confirmation_text(TmsOptOutStatus.UNKNOWN, "en")
    failed_text = build_opt_out_confirmation_text(TmsOptOutStatus.FAILED_NEEDS_REVIEW, "en")
    succeeded_text = build_opt_out_confirmation_text(TmsOptOutStatus.SUCCEEDED, "en")
    assert pending_text == unknown_text == failed_text
    assert "still in progress" in pending_text
    assert "has also been recorded in the delivery system" not in pending_text
    assert "has also been recorded in the delivery system" in succeeded_text


# --- Real PostgreSQL 18 tests ---
@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)  # type: ignore[arg-type]
    yield engine
    engine.dispose()


@pg_only
def test_stop_processing_ambiguous_explicit_cross_conversation_and_tms_outage(
    pg_engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    caplog.set_level(logging.INFO, logger="app.services.suppression.service")
    formatter = JsonLogFormatter()

    # Same phone across two conversations in tenant 1, plus identical phone in tenant 2!
    ids_a = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876599991")
    tid1 = ids_a["tenant_id"]
    ids_b = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid1, phone="9876599991")
    ids_t2 = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876599991")
    tid2 = ids_t2["tenant_id"]

    sup_svc = SuppressionService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    outbox = TransactionalOutboxService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)

    try:
        # 1. Ambiguous (Tamil) STOP -> fails closed, NO LLM, NO outbound permission, NO suppression created.
        amb = sup_svc.process_inbound_message(
            tenant_id=tid1,
            conversation_id=ids_a["conversation_id"],
            raw_message_text="தயவுசெய்து நிறுத்துங்கள்",
        )
        assert amb.outcome == StopProcessingOutcome.AMBIGUOUS_FAIL_CLOSED
        assert amb.can_call_llm is False
        assert amb.can_send_outbound is False

        # Seed a pending reminder job, an unclaimed AI message, and one already-CLAIMED message in conv A.
        with Session(pg_engine) as s:
            with s.begin():
                job = BackgroundJob(
                    id=uuid.uuid4(),
                    tenant_id=tid1,
                    conversation_id=ids_a["conversation_id"],
                    job_type="REMINDER",
                    dedup_key="rem-1",
                    payload_json={},
                    status=BackgroundJobStatus.PENDING.value,
                )
                s.add(job)
                msg_ready_a = outbox.create_outbound_message(
                    s, tenant_id=tid1, conversation_id=ids_a["conversation_id"],
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello",
                )
                msg_claimed_a = outbox.create_outbound_message(
                    s, tenant_id=tid1, conversation_id=ids_a["conversation_id"],
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.REMINDER, body_raw="reminder",
                )
                msg_claimed_a.dispatch_status = DispatchStatus.DISPATCH_STARTED.value
                msg_claimed_a.dispatch_started_at = FIXED_NOW_UTC
                msg_b = outbox.create_outbound_message(
                    s, tenant_id=tid1, conversation_id=ids_b["conversation_id"],
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="conv b",
                )
                msg_t2 = outbox.create_outbound_message(
                    s, tenant_id=tid2, conversation_id=ids_t2["conversation_id"],
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="tenant 2",
                )
                job_id, msg_ready_a_id, msg_b_id, msg_t2_id = job.id, msg_ready_a.id, msg_b.id, msg_t2.id

        # 2. Explicit STOP in conv A suppresses (tid1, phone_hash) immediately!
        stop_res = sup_svc.process_inbound_message(
            tenant_id=tid1,
            conversation_id=ids_a["conversation_id"],
            raw_message_text="STOP",
        )
        assert stop_res.outcome == StopProcessingOutcome.SUPPRESSED_OPTED_OUT
        assert stop_res.tms_opt_out_status == TmsOptOutStatus.PENDING
        assert stop_res.cancelled_jobs == 1
        assert stop_res.cancelled_messages == 1
        assert stop_res.in_flight_message_warning is True
        assert stop_res.suppression_id is not None

        with Session(pg_engine) as s:
            assert s.get(BackgroundJob, job_id).status == BackgroundJobStatus.CANCELLED.value  # type: ignore[union-attr]
            assert s.get(Message, msg_ready_a_id).dispatch_status == DispatchStatus.CANCELLED_BY_OPT_OUT.value  # type: ignore[union-attr]
            assert s.get(ConversationState, ids_a["conversation_id"]).state == ConversationStateCode.OPTED_OUT.value  # type: ignore[union-attr]

        # 3. Cross-conversation suppression blocks conv B in SAME tenant, while tenant 2 stays unaffected!
        claim_b = outbox.claim_outbound_message(tenant_id=tid1, message_id=msg_b_id)
        assert claim_b.claimed is False
        assert claim_b.dispatch_status == DispatchStatus.CANCELLED_BY_OPT_OUT
        claim_t2 = outbox.claim_outbound_message(tenant_id=tid2, message_id=msg_t2_id)
        assert claim_t2.claimed is True

        # 4. TMS opt-out outage updates tms_opt_out_status=UNKNOWN WITHOUT removing local suppression!
        sup_svc.sync_tms_opt_out_status(
            tenant_id=tid1, suppression_id=stop_res.suppression_id, new_status=TmsOptOutStatus.UNKNOWN
        )
        with Session(pg_engine) as s:
            sup_row = s.get(CustomerSuppression, stop_res.suppression_id)
            assert sup_row is not None
            assert sup_row.tms_opt_out_status == TmsOptOutStatus.UNKNOWN.value

        # 5. Scoped OPT_OUT_CONFIRMATION allowed once with honest PENDING/UNKNOWN wording, never retried on ambiguous!
        conf_id = sup_svc.enqueue_opt_out_confirmation(
            tenant_id=tid1, conversation_id=ids_a["conversation_id"], suppression_id=stop_res.suppression_id, language="en"
        )
        assert conf_id is not None
        # Duplicate confirmation suppressed cleanly by partial unique index.
        assert sup_svc.enqueue_opt_out_confirmation(
            tenant_id=tid1, conversation_id=ids_a["conversation_id"], suppression_id=stop_res.suppression_id, language="en"
        ) is None

        conf_claim = outbox.claim_outbound_message(tenant_id=tid1, message_id=conf_id)
        assert conf_claim.claimed is True
        assert conf_claim.is_opt_out_confirmation is True
        assert conf_claim.dispatch_claim_token is not None
        with Session(pg_engine) as s:
            assert s.get(ConversationState, ids_a["conversation_id"]).opt_out_confirmation_status == OptOutConfirmationStatus.CLAIMED.value  # type: ignore[union-attr]

        fake_disp = FakeMessageDispatcher(
            result=DispatchResult(outcome=DispatchOutcomeKind.AMBIGUOUS_TIMEOUT, error_code="timeout")
        )
        d_res = asyncio.run(
            outbox.dispatch_claimed_message(
                tenant_id=tid1,
                message_id=conf_id,
                dispatcher=fake_disp,
                expected_claim_token=conf_claim.dispatch_claim_token,
            )
        )
        assert d_res.outcome == DispatchOutcomeKind.AMBIGUOUS_TIMEOUT
        with Session(pg_engine) as s:
            assert s.get(Message, conf_id).dispatch_status == DispatchStatus.UNKNOWN_DISPATCH.value  # type: ignore[union-attr]
            assert s.get(ConversationState, ids_a["conversation_id"]).opt_out_confirmation_status == OptOutConfirmationStatus.UNKNOWN_DISPATCH.value  # type: ignore[union-attr]

        # Ensure OPT_OUT TMS action STILL executes while locally suppressed!
        creator = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
        with Session(pg_engine) as s:
            opt_rev = asyncio.run(
                creator.create_revision(
                    s, tenant_id=tid1, ndr_event_id=ids_a["ndr_event_id"], conversation_id=ids_a["conversation_id"],
                    action_type=ActionType.OPT_OUT, raw_payload={}, business_intent_id="optout-during-sup",
                )
            )

        async def exec_opt_out():
            c = make_single_attempt_client(lambda r: httpx.Response(200, json={"awb": str(ids_a["awb"]), "opted_out": True}))
            try:
                ex = ActionExecutor(session_factory=factory, tms_client=c, write_service=TMSWriteService(c, utc_clock=lambda: FIXED_NOW_UTC), cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
                return await ex.execute_action(tenant_id=tid1, action_request_id=opt_rev.action_request_id)
            finally:
                await c.aclose()

        opt_exec_res = asyncio.run(exec_opt_out())
        assert opt_exec_res.outcome == ExecutionOutcome.SUCCEEDED

        # Confirm zero raw phone leakage in suppression logs!
        logs = "\n".join(formatter.format(r) for r in caplog.records)
        assert "9876599991" not in logs
    finally:
        cleanup_tenant(pg_engine, tid1)
        cleanup_tenant(pg_engine, tid2)


@pg_only
def test_hmac_rotation_suppression_blocks_new_pepper_outbox_claim(pg_engine) -> None:
    # Seed suppression under old pepper v1, then run services with active v2 + previous v1.
    old_pepper = b"o" * 32
    new_pepper = b"n" * 32
    cipher, old_hasher = make_crypto(pepper_version="v1", pepper_byte=old_pepper)
    _, rotated_hasher = make_crypto(pepper_version="v2", pepper_byte=new_pepper, previous_peppers={"v1": old_pepper})
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)

    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=rotated_hasher, phone="9876588881")
    tid = ids["tenant_id"]
    outbox = TransactionalOutboxService(session_factory=factory, cipher=cipher, phone_hasher=rotated_hasher, utc_clock=lambda: FIXED_NOW_UTC)
    try:
        with Session(pg_engine) as s:
            with s.begin():
                s.add(
                    CustomerSuppression(
                        id=uuid.uuid4(),
                        tenant_id=tid,
                        phone_hash=old_hasher.hash_phone("9876588881"),
                        source="stop_keyword",
                        tms_opt_out_status=TmsOptOutStatus.PENDING.value,
                    )
                )
                msg = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=ids["conversation_id"],
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hi",
                )
                msg_id = msg.id

        claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert claim.claimed is False
        assert claim.dispatch_status == DispatchStatus.CANCELLED_BY_OPT_OUT
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_takeover_release_owner_version_and_concurrent_outbox_claim_race(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    outbox = TransactionalOutboxService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg_unclaimed = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="ai-1",
                )
                msg_inflight = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.REMINDER, body_raw="ai-2",
                )
                msg_inflight.dispatch_status = DispatchStatus.DISPATCH_STARTED.value
                msg_inflight.dispatch_started_at = FIXED_NOW_UTC
                msg_unclaimed_id = msg_unclaimed.id

        tk = outbox.takeover_conversation(tenant_id=tid, conversation_id=cid, operator_id="op-fatima", reason="abuse")
        assert tk.owner_version == 2
        assert tk.cancelled_messages == 1
        assert tk.in_flight_ai_message_warning is True

        # Release HUMAN -> AI increments owner_version to 3 and NEVER revives cancelled messages!
        rel = outbox.release_conversation(tenant_id=tid, conversation_id=cid, operator_id="op-fatima")
        assert rel.owner_version == 3
        with Session(pg_engine) as s:
            assert s.get(Message, msg_unclaimed_id).dispatch_status == DispatchStatus.CANCELLED_BY_TAKEOVER.value  # type: ignore[union-attr]
            ha = s.get(HumanAssignment, rel.released_assignment_id)
            assert ha is not None and ha.released_at is not None

        # Stale owner_version message rejected cleanly!
        with Session(pg_engine) as s:
            with s.begin():
                msg_stale = Message(
                    id=uuid.uuid4(),
                    tenant_id=tid,
                    conversation_id=cid,
                    sender_type=MessageSenderType.AI.value,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                    body_raw="stale",
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH.value,
                    owner_version_at_claim=1,
                )
                s.add(msg_stale)
                msg_stale_id = msg_stale.id
        stale_claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_stale_id)
        assert stale_claim.claimed is False
        assert stale_claim.reason_code == "owner_version_stale"

        # Two concurrent workers racing to claim the SAME fresh message: EXACTLY ONE wins!
        with Session(pg_engine) as s:
            with s.begin():
                msg_race = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="race",
                )
                msg_race_id = msg_race.id

        barrier = threading.Barrier(2)

        def claim_worker(worker_name: str) -> bool:
            svc = TransactionalOutboxService(
                session_factory=factory, cipher=cipher, phone_hasher=hasher, worker_id=worker_name, utc_clock=lambda: FIXED_NOW_UTC
            )
            barrier.wait()
            return svc.claim_outbound_message(tenant_id=tid, message_id=msg_race_id).claimed

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = sorted(pool.map(claim_worker, ["w1", "w2"]))
        assert results == [False, True]
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_stop_racing_against_action_claim_and_outbox_claim_is_serialized(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids_a = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876577771")
    tid = ids_a["tenant_id"]
    ids_b = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876577771")
    try:
        creator = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
        with Session(pg_engine) as s:
            rev_b = asyncio.run(
                creator.create_revision(
                    s, tenant_id=tid, ndr_event_id=ids_b["ndr_event_id"], conversation_id=ids_b["conversation_id"],
                    action_type=ActionType.REATTEMPT, raw_payload={"date": VALID_REATTEMPT_DATE, "slot": "evening"}, business_intent_id="race-act",
                )
            )
        sup_svc = SuppressionService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
        barrier = threading.Barrier(2)

        def do_stop() -> str:
            barrier.wait()
            return sup_svc.process_inbound_message(
                tenant_id=tid, conversation_id=ids_a["conversation_id"], raw_message_text="STOP"
            ).outcome.value

        def do_action() -> str:
            async def _go() -> str:
                c = make_single_attempt_client(
                    lambda r: httpx.Response(200, json={"awb": str(ids_b["awb"]), "next_attempt": {"date": VALID_REATTEMPT_DATE, "slot": "evening"}})
                )
                try:
                    ex = ActionExecutor(session_factory=factory, tms_client=c, write_service=TMSWriteService(c, utc_clock=lambda: FIXED_NOW_UTC), cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
                    barrier.wait()
                    res = await ex.execute_action(tenant_id=tid, action_request_id=rev_b.action_request_id)
                    return res.outcome.value
                finally:
                    await c.aclose()

            return asyncio.run(_go())

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(do_stop)
            f2 = pool.submit(do_action)
            stop_out = f1.result()
            act_out = f2.result()

        assert stop_out == StopProcessingOutcome.SUPPRESSED_OPTED_OUT.value
        # Serialized cleanly: either STOP won first (PREFLIGHT_FAILED) or action committed Phase A before STOP (SUCCEEDED).
        # Zero deadlocks, zero split-brain, and local suppression is ALWAYS persisted!
        assert act_out in {ExecutionOutcome.PREFLIGHT_FAILED.value, ExecutionOutcome.SUCCEEDED.value}
        with Session(pg_engine) as s:
            assert s.scalar(
                select(func.count()).select_from(CustomerSuppression).where(CustomerSuppression.tenant_id == tid)
            ) == 1
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_stop_before_dispatch_start_sends_zero_calls(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540001")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    outbox = TransactionalOutboxService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    sup_svc = SuppressionService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello",
                )
                msg_id = msg.id

        claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert claim.claimed is True
        assert claim.dispatch_status == DispatchStatus.CLAIMED

        # Commit STOP AFTER claim but BEFORE dispatch-start!
        stop_res = sup_svc.process_inbound_message(tenant_id=tid, conversation_id=cid, raw_message_text="STOP")
        assert stop_res.outcome == StopProcessingOutcome.SUPPRESSED_OPTED_OUT
        assert stop_res.in_flight_message_warning is False
        assert stop_res.cancelled_messages == 1

        disp = FakeMessageDispatcher()
        assert claim.dispatch_claim_token is not None
        d_res = asyncio.run(
            outbox.dispatch_claimed_message(
                tenant_id=tid,
                message_id=msg_id,
                dispatcher=disp,
                expected_claim_token=claim.dispatch_claim_token,
            )
        )
        assert d_res.outcome == DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED
        assert len(disp.calls) == 0

        # Also prove direct suppression row insert right after claim cancels inside _begin_dispatch() with ZERO calls!
        ids2 = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876540002")
        with Session(pg_engine) as s:
            with s.begin():
                msg2 = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=ids2["conversation_id"],
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello2",
                )
                msg2_id = msg2.id
        claim2 = outbox.claim_outbound_message(tenant_id=tid, message_id=msg2_id)
        assert claim2.claimed is True
        assert claim2.dispatch_claim_token is not None
        with Session(pg_engine) as s:
            with s.begin():
                s.add(
                    CustomerSuppression(
                        id=uuid.uuid4(),
                        tenant_id=tid,
                        phone_hash=hasher.hash_phone("9876540002"),
                        source="stop_keyword",
                        tms_opt_out_status=TmsOptOutStatus.PENDING.value,
                    )
                )
        disp2 = FakeMessageDispatcher()
        d_res2 = asyncio.run(
            outbox.dispatch_claimed_message(
                tenant_id=tid,
                message_id=msg2_id,
                dispatcher=disp2,
                expected_claim_token=claim2.dispatch_claim_token,
            )
        )
        assert d_res2.outcome == DispatchOutcomeKind.CANCELLED_BEFORE_SEND
        assert len(disp2.calls) == 0
        with Session(pg_engine) as s:
            assert s.get(Message, msg2_id).dispatch_status == DispatchStatus.CANCELLED_BY_OPT_OUT.value  # type: ignore[union-attr]
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_concurrent_dispatch_starters_allow_exactly_one_provider_call(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540003")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    outbox = TransactionalOutboxService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="once",
                )
                msg_id = msg.id
        race_claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert race_claim.claimed is True
        assert race_claim.dispatch_claim_token is not None

        shared_disp = FakeMessageDispatcher(
            result=DispatchResult(outcome=DispatchOutcomeKind.ACCEPTED, external_dispatch_id="ext-1")
        )
        barrier = threading.Barrier(2)

        def send_worker(name: str) -> str:
            svc = TransactionalOutboxService(
                session_factory=factory, cipher=cipher, phone_hasher=hasher, worker_id=name, utc_clock=lambda: FIXED_NOW_UTC
            )
            barrier.wait()
            return asyncio.run(
                svc.dispatch_claimed_message(
                    tenant_id=tid,
                    message_id=msg_id,
                    dispatcher=shared_disp,
                    expected_claim_token=race_claim.dispatch_claim_token,
                )
            ).outcome.value

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(send_worker, ["d1", "d2"]))
        assert outcomes == [
            DispatchOutcomeKind.ACCEPTED.value,
            DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED.value,
        ]
        assert len(shared_disp.calls) == 1
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_crash_after_dispatch_start_and_ambiguous_timeout_never_resend(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540004")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    outbox = TransactionalOutboxService(session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    try:
        # 1. Crash after dispatch-start (expired DISPATCH_STARTED lease) -> UNKNOWN_DISPATCH, zero resend!
        with Session(pg_engine) as s:
            with s.begin():
                msg_crash = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="crash",
                )
                msg_crash.dispatch_status = DispatchStatus.DISPATCH_STARTED.value
                msg_crash.dispatch_started_at = FIXED_NOW_UTC - timedelta(seconds=120)
                msg_crash.dispatch_claim_token = 2
                msg_crash.dispatch_lease_expires_at = FIXED_NOW_UTC - timedelta(seconds=10)
                msg_crash_id = msg_crash.id

                # 2. Proven pre-start abandonment (CLAIMED w/ dispatch_started_at=NULL) -> READY_TO_DISPATCH.
                msg_pre = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.REMINDER, body_raw="pre",
                )
                msg_pre.dispatch_status = DispatchStatus.CLAIMED.value
                msg_pre.dispatch_started_at = None
                msg_pre.dispatch_claim_token = 1
                msg_pre.dispatch_lease_expires_at = FIXED_NOW_UTC - timedelta(seconds=5)
                msg_pre_id = msg_pre.id

        recovered = {r.message_id: r for r in outbox.recover_expired_dispatches(tenant_id=tid)}
        assert recovered[msg_crash_id].new_status == DispatchStatus.UNKNOWN_DISPATCH
        assert recovered[msg_pre_id].new_status == DispatchStatus.READY_TO_DISPATCH

        # 3. Ambiguous provider timeout -> UNKNOWN_DISPATCH, no automatic retry on repeat call!
        with Session(pg_engine) as s:
            with s.begin():
                msg_to = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="timeout",
                )
                msg_to_id = msg_to.id
        to_claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_to_id)
        assert to_claim.claimed is True
        assert to_claim.dispatch_claim_token is not None

        disp = FakeMessageDispatcher(
            result=DispatchResult(outcome=DispatchOutcomeKind.AMBIGUOUS_TIMEOUT, error_code="provider_timeout")
        )
        r1 = asyncio.run(
            outbox.dispatch_claimed_message(
                tenant_id=tid,
                message_id=msg_to_id,
                dispatcher=disp,
                expected_claim_token=to_claim.dispatch_claim_token,
            )
        )
        r2 = asyncio.run(
            outbox.dispatch_claimed_message(
                tenant_id=tid,
                message_id=msg_to_id,
                dispatcher=disp,
                expected_claim_token=to_claim.dispatch_claim_token,
            )
        )
        assert r1.outcome == DispatchOutcomeKind.AMBIGUOUS_TIMEOUT
        assert r2.outcome == DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED
        assert len(disp.calls) == 1
        with Session(pg_engine) as s:
            row = s.get(Message, msg_to_id)
            assert row is not None
            assert row.dispatch_status == DispatchStatus.UNKNOWN_DISPATCH.value
            assert row.dispatch_lease_expires_at is None
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_stale_worker_after_reclaim_cannot_dispatch(pg_engine) -> None:
    """Test A: Worker A is rejected with token A after reclaim; Worker B dispatches with token B."""
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540010")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    clock_now = [FIXED_NOW_UTC]
    worker_a = TransactionalOutboxService(
        session_factory=factory, cipher=cipher, phone_hasher=hasher, worker_id="worker-a",
        dispatch_lease_seconds=30.0, utc_clock=lambda: clock_now[0],
    )
    worker_b = TransactionalOutboxService(
        session_factory=factory, cipher=cipher, phone_hasher=hasher, worker_id="worker-b",
        dispatch_lease_seconds=30.0, utc_clock=lambda: clock_now[0],
    )
    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg = worker_a.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello",
                )
                msg_id = msg.id

        claim_a = worker_a.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert claim_a.claimed is True
        token_a = claim_a.dispatch_claim_token
        assert token_a is not None

        # Expire lease and run recovery.
        clock_now[0] = FIXED_NOW_UTC + timedelta(seconds=31)
        recovered = worker_b.recover_expired_dispatches(tenant_id=tid)
        assert len(recovered) == 1
        assert recovered[0].new_status == DispatchStatus.READY_TO_DISPATCH

        # Worker B reclaims and receives newer token B.
        claim_b = worker_b.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert claim_b.claimed is True
        token_b = claim_b.dispatch_claim_token
        assert token_b is not None and token_b > token_a

        # Worker A wakes up and attempts dispatch with stale token A -> zero provider calls!
        disp_a = FakeMessageDispatcher()
        res_a = asyncio.run(
            worker_a.dispatch_claimed_message(
                tenant_id=tid, message_id=msg_id, dispatcher=disp_a, expected_claim_token=token_a,
            )
        )
        assert res_a.outcome == DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED
        assert res_a.error_code == "dispatch_claim_token_mismatch"
        assert len(disp_a.calls) == 0

        # Worker B still succeeds with valid token B!
        disp_b = FakeMessageDispatcher(result=DispatchResult(outcome=DispatchOutcomeKind.ACCEPTED, external_dispatch_id="ext-b"))
        res_b = asyncio.run(
            worker_b.dispatch_claimed_message(
                tenant_id=tid, message_id=msg_id, dispatcher=disp_b, expected_claim_token=token_b,
            )
        )
        assert res_b.outcome == DispatchOutcomeKind.ACCEPTED
        assert len(disp_b.calls) == 1
        with Session(pg_engine) as s:
            row = s.get(Message, msg_id)
            assert row is not None and row.dispatch_status == DispatchStatus.DISPATCHED.value
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_missing_or_invalid_claim_token_rejected(pg_engine) -> None:
    """Test B: Missing or invalid claim tokens are rejected with zero provider calls."""
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540011")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    outbox = TransactionalOutboxService(
        session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC
    )
    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello",
                )
                msg_id = msg.id
        assert outbox.claim_outbound_message(tenant_id=tid, message_id=msg_id).claimed is True

        disp = FakeMessageDispatcher()
        # Omitting required keyword raises TypeError.
        with pytest.raises(TypeError):
            outbox.dispatch_claimed_message(tenant_id=tid, message_id=msg_id, dispatcher=disp)  # type: ignore[call-arg]

        for bad_token in (None, 0, -1, True):
            res = asyncio.run(
                outbox.dispatch_claimed_message(
                    tenant_id=tid, message_id=msg_id, dispatcher=disp, expected_claim_token=bad_token,  # type: ignore[arg-type]
                )
            )
            assert res.outcome == DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED
            assert res.error_code == "invalid_dispatch_claim_token"
        assert len(disp.calls) == 0
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_expired_claim_rejected_without_recovery_or_extension(pg_engine) -> None:
    """Test C: Expired claim is rejected without starting dispatch or extending its lease."""
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540012")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    clock_now = [FIXED_NOW_UTC]
    outbox = TransactionalOutboxService(
        session_factory=factory, cipher=cipher, phone_hasher=hasher,
        dispatch_lease_seconds=30.0, utc_clock=lambda: clock_now[0],
    )
    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello",
                )
                msg_id = msg.id
        claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert claim.claimed is True and claim.dispatch_claim_token is not None

        with Session(pg_engine) as s:
            orig_expiry = s.get(Message, msg_id).dispatch_lease_expires_at  # type: ignore[union-attr]

        # Advance clock past expiry WITHOUT running recovery.
        clock_now[0] = FIXED_NOW_UTC + timedelta(seconds=31)
        disp = FakeMessageDispatcher()
        res = asyncio.run(
            outbox.dispatch_claimed_message(
                tenant_id=tid, message_id=msg_id, dispatcher=disp,
                expected_claim_token=claim.dispatch_claim_token,
            )
        )
        assert res.outcome == DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED
        assert res.error_code == "dispatch_claim_expired"
        assert len(disp.calls) == 0

        with Session(pg_engine) as s:
            row = s.get(Message, msg_id)
            assert row is not None
            assert row.dispatch_status == DispatchStatus.CLAIMED.value
            assert row.dispatch_started_at is None
            assert row.dispatch_lease_expires_at == orig_expiry  # Not extended/revived!
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_normal_dispatch_with_valid_token(pg_engine) -> None:
    """Test D: Normal dispatch succeeds with exact claim token and records final state."""
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540013")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    outbox = TransactionalOutboxService(
        session_factory=factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC
    )
    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg = outbox.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello",
                )
                msg_id = msg.id
        claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert claim.claimed is True and claim.dispatch_claim_token == 1

        disp = FakeMessageDispatcher(
            result=DispatchResult(outcome=DispatchOutcomeKind.ACCEPTED, external_dispatch_id="ext-normal")
        )
        res = asyncio.run(
            outbox.dispatch_claimed_message(
                tenant_id=tid, message_id=msg_id, dispatcher=disp,
                expected_claim_token=claim.dispatch_claim_token,
            )
        )
        assert res.outcome == DispatchOutcomeKind.ACCEPTED
        assert len(disp.calls) == 1
        with Session(pg_engine) as s:
            row = s.get(Message, msg_id)
            assert row is not None
            assert row.dispatch_status == DispatchStatus.DISPATCHED.value
            assert row.dispatch_claim_token == 2
            assert row.dispatch_started_at == FIXED_NOW_UTC
            assert row.dispatch_lease_expires_at is None
            assert row.external_dispatch_id == "ext-normal"
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_outbox_lease_expiry_during_lock_wait_rejected(pg_engine) -> None:
    """Prove lease expiry occurring while waiting on advisory lock is rejected post-lock."""
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876540014")
    tid, cid = ids["tenant_id"], ids["conversation_id"]
    clock_now = [FIXED_NOW_UTC]
    worker = TransactionalOutboxService(
        session_factory=factory, cipher=cipher, phone_hasher=hasher, worker_id="worker-wait",
        dispatch_lease_seconds=30.0, utc_clock=lambda: clock_now[0],
    )
    candidate_hashes = hasher.hash_phone_candidates("+919876540014")

    lock_held = threading.Event()
    release_lock = threading.Event()
    worker_entering = threading.Event()
    disp = FakeMessageDispatcher()

    try:
        with Session(pg_engine) as s:
            with s.begin():
                msg = worker.create_outbound_message(
                    s, tenant_id=tid, conversation_id=cid,
                    sender_type=MessageSenderType.AI, message_purpose=MessagePurpose.NORMAL_RECOVERY, body_raw="hello",
                )
                msg_id = msg.id
        claim = worker.claim_outbound_message(tenant_id=tid, message_id=msg_id)
        assert claim.claimed is True and claim.dispatch_claim_token is not None
        token = claim.dispatch_claim_token
        with Session(pg_engine) as s:
            orig_expiry = s.get(Message, msg_id).dispatch_lease_expires_at  # type: ignore[union-attr]

        def hold_advisory_lock() -> None:
            with factory() as lock_s:
                with lock_s.begin():
                    acquire_suppression_advisory_locks(
                        lock_s, tenant_id=tid, candidate_hashes=candidate_hashes
                    )
                    lock_held.set()
                    assert release_lock.wait(timeout=10.0)

        def run_worker() -> object:
            assert lock_held.wait(timeout=10.0)
            worker_entering.set()
            return asyncio.run(
                worker.dispatch_claimed_message(
                    tenant_id=tid,
                    message_id=msg_id,
                    dispatcher=disp,
                    expected_claim_token=token,
                )
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            holder_future = pool.submit(hold_advisory_lock)
            worker_future = pool.submit(run_worker)
            assert worker_entering.wait(timeout=10.0)

            # Wait deterministically until PostgreSQL reports Worker A blocked on the advisory lock.
            waiting_confirmed = False
            with pg_engine.connect() as probe:
                for _ in range(200):
                    cnt = probe.execute(
                        text("SELECT COUNT(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
                    ).scalar_one()
                    if cnt >= 1:
                        waiting_confirmed = True
                        break
                    threading.Event().wait(0.01)
            assert waiting_confirmed is True, "Worker did not block on advisory lock as expected."

            # Advance clock past claim lease expiry while Worker A is still blocked on the lock.
            clock_now[0] = FIXED_NOW_UTC + timedelta(seconds=31)
            release_lock.set()

            holder_future.result()
            res = worker_future.result()

        assert res.outcome == DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED  # type: ignore[attr-defined]
        assert res.error_code == "dispatch_claim_expired"  # type: ignore[attr-defined]
        assert len(disp.calls) == 0

        with Session(pg_engine) as s:
            row = s.get(Message, msg_id)
            assert row is not None
            assert row.dispatch_status == DispatchStatus.CLAIMED.value
            assert row.dispatch_started_at is None
            assert row.dispatch_claim_token == token
            assert row.dispatch_lease_expires_at == orig_expiry  # Not extended/revived!
    finally:
        release_lock.set()
        cleanup_tenant(pg_engine, tid)
