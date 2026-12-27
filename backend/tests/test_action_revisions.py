"""Unit and PostgreSQL 18 tests for Subphase 2.4B.3 revisions & preflight."""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.hashing import compute_payload_hash, is_valid_sha256_hex
from app.models.action import ActionAttempt, ActionRequest
from app.models.conversation import ConversationState
from app.models.enums import (
    ActionStatus,
    ActionType,
    ConversationStateCode,
    TmsOptOutStatus,
)
from app.models.ops import AuditLog
from app.models.shipment import ShipmentTimeline
from app.models.tenant import CustomerSuppression
from app.services.actions import (
    ActionConflictError,
    ActionHashMismatchError,
    ActionNotFoundError,
    ActionPreflightError,
    ActionPreflightValidator,
    ActionRevisionCreator,
    ActionSuppressedError,
    ActionValidationError,
    check_competing_active_action,
    generate_idempotency_key,
    validate_and_canonicalize_action_payload,
    validate_business_intent_id,
)
from app.services.rules.pincode import PincodePolicy
from app.services.tms.reads import TMSReadService
from tests._phase2_helpers import (
    FIXED_NOW_UTC,
    VALID_ADDRESS,
    VALID_REATTEMPT_DATE,
    VALID_REATTEMPT_DATE_2,
    cleanup_tenant,
    make_crypto,
    make_single_attempt_client,
    seed_chain,
)

TEST_DB_URL = os.getenv("TEST_DATABASE_URL")
pg_only = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL not set; PostgreSQL concurrency/trigger tests require real PostgreSQL.",
)


# --- Pure unit tests (no DB required) ---
def test_canonical_payload_validation_all_action_types() -> None:
    assert validate_and_canonicalize_action_payload(
        ActionType.REATTEMPT, {"date": VALID_REATTEMPT_DATE, "slot": "evening"}
    ) == {"date": VALID_REATTEMPT_DATE, "slot": "evening"}
    assert (
        validate_and_canonicalize_action_payload(ActionType.ADDRESS_UPDATE, VALID_ADDRESS)
        == VALID_ADDRESS
    )
    assert validate_and_canonicalize_action_payload(
        ActionType.PREPAID, {"mode": "prepaid"}
    ) == {"mode": "prepaid"}
    assert validate_and_canonicalize_action_payload(
        ActionType.RTO, {"reason": "Customer refused"}
    ) == {"reason": "Customer refused"}
    assert validate_and_canonicalize_action_payload(ActionType.OPT_OUT, {}) == {}

    # Invalid payloads rejected.
    with pytest.raises(ActionValidationError):
        validate_and_canonicalize_action_payload(ActionType.REATTEMPT, {"date": "bad", "slot": "evening"})
    with pytest.raises(ActionValidationError):
        validate_and_canonicalize_action_payload(ActionType.PREPAID, {"mode": "COD"})
    with pytest.raises(ActionValidationError):
        validate_and_canonicalize_action_payload(ActionType.OPT_OUT, {"extra": True})
    with pytest.raises(ActionValidationError):
        validate_and_canonicalize_action_payload(ActionType.RTO, {"reason": "   "})


def test_identity_and_idempotency_key_guards() -> None:
    tid, aid = uuid.uuid4(), uuid.uuid4()
    key = generate_idempotency_key(tid, aid)
    assert key.startswith(f"act-{tid.hex[:8]}-")
    assert aid.hex in key
    assert validate_business_intent_id("  intent-1  ") == "intent-1"
    with pytest.raises(ActionValidationError):
        validate_business_intent_id("   ")
    with pytest.raises(ActionValidationError):
        validate_business_intent_id("bad\nintent")
    with pytest.raises(ActionValidationError):
        validate_business_intent_id("x" * 200)


def test_address_pincode_policy_blocks_valid_unserviceable_and_serviceable_invalid() -> None:
    async def run() -> None:
        cipher, hasher = make_crypto()

        def handler_unserviceable(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"pincode": "400001", "valid": True, "serviceable": False})

        def handler_invalid(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"pincode": "400001", "valid": False, "serviceable": True})

        for fn, expected_code in [
            (handler_unserviceable, "unserviceable_pincode"),
            (handler_invalid, "invalid_pincode"),
        ]:
            client = make_single_attempt_client(fn)
            try:
                validator = ActionPreflightValidator(
                    cipher=cipher,
                    phone_hasher=hasher,
                    pincode_policy=PincodePolicy(TMSReadService(client)),
                    utc_clock=lambda: FIXED_NOW_UTC,
                )
                with pytest.raises(ActionValidationError) as exc_info:
                    await validator.validate_external_policy(
                        action_type=ActionType.ADDRESS_UPDATE,
                        payload_json=VALID_ADDRESS,
                    )
                assert exc_info.value.code == expected_code
            finally:
                await client.aclose()

    asyncio.run(run())


# --- Real PostgreSQL 18 tests ---
@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)  # type: ignore[arg-type]
    yield engine
    engine.dispose()


@pg_only
def test_revision_lifecycle_success_fail_new_revision_and_supersede_timing(pg_engine) -> None:
    cipher, hasher = make_crypto()
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid, nid, cid, sid = ids["tenant_id"], ids["ndr_event_id"], ids["conversation_id"], ids["shipment_id"]
    creator = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    validator = ActionPreflightValidator(cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)

    try:
        with Session(pg_engine) as session:
            # First revision (rev 1).
            p1 = {"date": VALID_REATTEMPT_DATE, "slot": "morning"}
            r1 = asyncio.run(
                creator.create_revision(
                    session,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    expected_shipment_id=sid,
                    action_type=ActionType.REATTEMPT,
                    raw_payload=p1,
                    business_intent_id="intent-r1",
                )
            )
            assert r1.created is True
            assert r1.revision_no == 1
            assert r1.is_current is True
            assert r1.supersedes_action_id is None
            assert is_valid_sha256_hex(r1.payload_hash)
            assert r1.payload_hash == compute_payload_hash(p1)

            # Duplicate business_intent_id returns existing row (zero duplicate).
            r1_dup = asyncio.run(
                creator.create_revision(
                    session,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    action_type=ActionType.REATTEMPT,
                    raw_payload=p1,
                    business_intent_id="intent-r1",
                )
            )
            assert r1_dup.created is False
            assert r1_dup.action_request_id == r1.action_request_id
            assert r1_dup.idempotency_key == r1.idempotency_key

            # Same business_intent_id with different payload rejected!
            with pytest.raises(ActionConflictError) as exc_info:
                asyncio.run(
                    creator.create_revision(
                        session,
                        tenant_id=tid,
                        ndr_event_id=nid,
                        conversation_id=cid,
                        action_type=ActionType.REATTEMPT,
                        raw_payload={"date": VALID_REATTEMPT_DATE, "slot": "evening"},
                        business_intent_id="intent-r1",
                    )
                )
            assert exc_info.value.code == "business_intent_payload_mismatch"

            # Preflight on rev 1 MUST NOT self-conflict!
            row1 = session.get(ActionRequest, r1.action_request_id)
            assert row1 is not None
            assert check_competing_active_action(
                session, tenant_id=tid, ndr_event_id=nid, action_type=ActionType.REATTEMPT, exclude_action_id=row1.id
            ) is False
            pf = validator.validate_row_sync(session, tenant_id=tid, action_request=row1)
            assert pf.ok is True

            # Competing rev 2 blocked while rev 1 is PENDING.
            with pytest.raises(ActionConflictError) as exc_info:
                asyncio.run(
                    creator.create_revision(
                        session,
                        tenant_id=tid,
                        ndr_event_id=nid,
                        conversation_id=cid,
                        action_type=ActionType.REATTEMPT,
                        raw_payload={"date": VALID_REATTEMPT_DATE_2, "slot": "evening"},
                        business_intent_id="intent-r2",
                    )
                )
            assert exc_info.value.code == "action_already_active"

            # Mark rev 1 SUCCEEDED, then create rev 2 -> rev 1 stays SUCCEEDED (is_current=false)!
            session.commit()
            with Session(pg_engine) as upd_s:
                with upd_s.begin():
                    upd_s.execute(
                        update(ActionRequest)
                        .where(ActionRequest.id == r1.action_request_id)
                        .values(status=ActionStatus.SUCCEEDED.value)
                    )

            r2 = asyncio.run(
                creator.create_revision(
                    session,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    action_type=ActionType.REATTEMPT,
                    raw_payload={"date": VALID_REATTEMPT_DATE_2, "slot": "evening"},
                    business_intent_id="intent-r2",
                )
            )
            assert r2.revision_no == 2
            assert r2.supersedes_action_id == r1.action_request_id
            assert r2.idempotency_key != r1.idempotency_key
            session.expire_all()
            row1_after_r2 = session.get(ActionRequest, r1.action_request_id)
            assert row1_after_r2 is not None
            assert row1_after_r2.status == ActionStatus.SUCCEEDED.value
            assert row1_after_r2.is_current is False

            # Simulate rev 2 FAILED -> rev 1 STILL SUCCEEDED! Rev 3 supersedes rev 1 (NOT rev 2!).
            session.commit()
            with Session(pg_engine) as pf_s:
                validator.record_preflight_failure(
                    pf_s, tenant_id=tid, action_request_id=r2.action_request_id, error_code="policy_failed"
                )
            attempts_cnt = session.scalar(
                select(func.count()).select_from(ActionAttempt).where(ActionAttempt.tenant_id == tid)
            )
            assert attempts_cnt == 0
            assert session.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.tenant_id == tid)
            ) == 1
            assert session.scalar(
                select(func.count()).select_from(ShipmentTimeline).where(
                    ShipmentTimeline.tenant_id == tid, ShipmentTimeline.event_type == "ACTION_PREFLIGHT_FAILED"
                )
            ) == 1

            r3 = asyncio.run(
                creator.create_revision(
                    session,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    action_type=ActionType.REATTEMPT,
                    raw_payload={"date": VALID_REATTEMPT_DATE_2, "slot": "afternoon"},
                    business_intent_id="intent-r3",
                )
            )
            assert r3.revision_no == 3
            assert r3.supersedes_action_id == r1.action_request_id
            assert r3.idempotency_key not in {r1.idempotency_key, r2.idempotency_key}
            session.expire_all()
            assert session.get(ActionRequest, r1.action_request_id).status == ActionStatus.SUCCEEDED.value  # type: ignore[union-attr]
            assert session.get(ActionRequest, r2.action_request_id).is_current is False  # type: ignore[union-attr]

            # UNKNOWN blocks competing rev 4!
            session.commit()
            with Session(pg_engine) as unk_s:
                with unk_s.begin():
                    unk_s.execute(
                        update(ActionRequest)
                        .where(ActionRequest.id == r3.action_request_id)
                        .values(status=ActionStatus.UNKNOWN.value)
                    )
            with pytest.raises(ActionConflictError) as exc_info:
                asyncio.run(
                    creator.create_revision(
                        session,
                        tenant_id=tid,
                        ndr_event_id=nid,
                        conversation_id=cid,
                        action_type=ActionType.REATTEMPT,
                        raw_payload={"date": VALID_REATTEMPT_DATE, "slot": "afternoon"},
                        business_intent_id="intent-r4",
                    )
                )
            assert exc_info.value.code == "action_already_active"
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_concurrent_revision_creation_race_allows_only_one(pg_engine) -> None:
    cipher, hasher = make_crypto()
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid, nid, cid = ids["tenant_id"], ids["ndr_event_id"], ids["conversation_id"]
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    barrier = threading.Barrier(2)

    def worker(idx: int) -> str:
        creator = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
        with factory() as session:
            barrier.wait()
            try:
                res = asyncio.run(
                    creator.create_revision(
                        session,
                        tenant_id=tid,
                        ndr_event_id=nid,
                        conversation_id=cid,
                        action_type=ActionType.REATTEMPT,
                        raw_payload={"date": VALID_REATTEMPT_DATE, "slot": "morning" if idx == 0 else "evening"},
                        business_intent_id=f"race-intent-{idx}",
                    )
                )
                return f"CREATED:{res.revision_no}"
            except ActionConflictError:
                return "CONFLICT"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(worker, [0, 1]))
        assert outcomes == ["CONFLICT", "CREATED:1"]
    finally:
        cleanup_tenant(pg_engine, tid)


@pg_only
def test_suppression_blocks_non_opt_out_allows_opt_out_and_missing_phone_fails_closed(pg_engine) -> None:
    cipher, hasher = make_crypto()
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876500001")
    tid, nid, cid = ids["tenant_id"], ids["ndr_event_id"], ids["conversation_id"]
    ids_nophone = seed_chain(
        pg_engine,
        cipher=cipher,
        phone_hasher=hasher,
        tenant_id=tid,
        phone="9876500002",
        use_null_phone_enc=True,
    )
    other_tid = uuid.uuid4()
    creator = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)

    try:
        with Session(pg_engine) as session:
            with session.begin():
                session.add(
                    CustomerSuppression(
                        id=uuid.uuid4(),
                        tenant_id=tid,
                        phone_hash=hasher.hash_phone("9876500001"),
                        source="stop_keyword",
                        tms_opt_out_status=TmsOptOutStatus.PENDING.value,
                    )
                )
                session.execute(
                    update(ConversationState)
                    .where(ConversationState.conversation_id == cid)
                    .values(state=ConversationStateCode.OPTED_OUT.value)
                )

            # Non-OPT_OUT blocked while suppressed.
            with pytest.raises(ActionSuppressedError):
                asyncio.run(
                    creator.create_revision(
                        session,
                        tenant_id=tid,
                        ndr_event_id=nid,
                        conversation_id=cid,
                        action_type=ActionType.REATTEMPT,
                        raw_payload={"date": VALID_REATTEMPT_DATE, "slot": "morning"},
                        business_intent_id="sup-reattempt",
                    )
                )

            # OPT_OUT remains ALLOWED even while locally suppressed!
            opt_res = asyncio.run(
                creator.create_revision(
                    session,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    action_type=ActionType.OPT_OUT,
                    raw_payload={},
                    business_intent_id="sup-optout",
                )
            )
            assert opt_res.created is True
            assert opt_res.action_type == ActionType.OPT_OUT

            # Tenant isolation: wrong tenant rejected cleanly.
            with pytest.raises(ActionNotFoundError):
                asyncio.run(
                    creator.create_revision(
                        session,
                        tenant_id=other_tid,
                        ndr_event_id=nid,
                        conversation_id=cid,
                        action_type=ActionType.OPT_OUT,
                        raw_payload={},
                        business_intent_id="wrong-tenant",
                    )
                )

            # Missing encrypted phone fails closed for non-OPT_OUT!
            with pytest.raises(ActionSuppressedError) as exc_info:
                asyncio.run(
                    creator.create_revision(
                        session,
                        tenant_id=tid,
                        ndr_event_id=ids_nophone["ndr_event_id"],
                        conversation_id=ids_nophone["conversation_id"],
                        action_type=ActionType.RTO,
                        raw_payload={"reason": "Customer refused"},
                        business_intent_id="nophone-rto",
                    )
                )
            assert exc_info.value.code == "missing_encrypted_phone"

            # DB immutability trigger remains active on created rows.
            session.commit()
            with Session(pg_engine) as tamper_s:
                with pytest.raises(IntegrityError):
                    with tamper_s.begin():
                        tamper_s.execute(
                            update(ActionRequest)
                            .where(ActionRequest.id == opt_res.action_request_id)
                            .values(idempotency_key="tampered-key")
                        )
    finally:
        cleanup_tenant(pg_engine, tid)
