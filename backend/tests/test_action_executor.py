"""PostgreSQL 18 tests for Subphase 2.4B.4 fenced single-attempt ActionExecutor."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.hashing import compute_payload_hash
from app.models.action import ActionAttempt, ActionRequest
from app.models.enums import (
    ActionAttemptOutcome,
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
)
from app.models.ops import AuditLog
from app.services.actions import (
    ActionExecutor,
    ActionPreflightValidator,
    ActionRevisionCreator,
    ExecutionOutcome,
    compute_lease_duration_seconds,
)
from app.services.rules.pincode import PincodePolicy
from app.services.tms.exceptions import TMSConfigurationError
from app.services.tms.reads import TMSReadService
from app.services.tms.writes import TMSWriteService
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
pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL not set; ActionExecutor tests require real PostgreSQL.",
)


@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)  # type: ignore[arg-type]
    yield engine
    engine.dispose()


async def _create_action_async(engine, cipher, hasher, ids, action_type, payload, intent_id, pincode_policy=None):
    creator = ActionRevisionCreator(
        cipher=cipher, phone_hasher=hasher, pincode_policy=pincode_policy, utc_clock=lambda: FIXED_NOW_UTC
    )
    with Session(engine) as session:
        return await creator.create_revision(
            session,
            tenant_id=ids["tenant_id"],
            ndr_event_id=ids["ndr_event_id"],
            conversation_id=ids["conversation_id"],
            action_type=action_type,
            raw_payload=payload,
            business_intent_id=intent_id,
        )


def _create_action(engine, cipher, hasher, ids, action_type, payload, intent_id, pincode_policy=None):
    return asyncio.run(
        _create_action_async(engine, cipher, hasher, ids, action_type, payload, intent_id, pincode_policy=pincode_policy)
    )


def test_executor_rejects_multi_attempt_tms_client_and_derives_lease(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)

    async def run() -> None:
        bad_client = make_single_attempt_client(lambda r: httpx.Response(200, json={}), max_attempts=4)
        try:
            with pytest.raises(TMSConfigurationError):
                ActionExecutor(
                    session_factory=factory,
                    tms_client=bad_client,
                    write_service=TMSWriteService(bad_client, utc_clock=lambda: FIXED_NOW_UTC),
                    cipher=cipher,
                    phone_hasher=hasher,
                )
        finally:
            await bad_client.aclose()

        good_client = make_single_attempt_client(lambda r: httpx.Response(200, json={}), max_attempts=1, total_deadline_seconds=45.0)
        try:
            ex = ActionExecutor(
                session_factory=factory,
                tms_client=good_client,
                write_service=TMSWriteService(good_client, utc_clock=lambda: FIXED_NOW_UTC),
                cipher=cipher,
                phone_hasher=hasher,
            )
            assert ex.lease_duration_seconds == compute_lease_duration_seconds(45.0) == 90.0
        finally:
            await good_client.aclose()

    asyncio.run(run())


def test_executor_all_five_actions_verified_with_exact_key_and_no_fabricated_link(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid = ids["tenant_id"]
    awb = str(ids["awb"])
    seen_calls: list[tuple[str, str, dict]] = []

    def tms_handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if req.method == "GET" and path.startswith("/v1/pincodes/"):
            return httpx.Response(200, json={"pincode": "400001", "valid": True, "serviceable": True})
        body = json.loads(req.content.decode("utf-8"))
        seen_calls.append((path, req.headers.get("Idempotency-Key", ""), body))
        if path.endswith("/reattempt"):
            return httpx.Response(200, json={"awb": awb, "status": "RESCHEDULED", "next_attempt": {"date": body["date"], "slot": body["slot"]}})
        if path.endswith("/address"):
            return httpx.Response(200, json={"awb": awb, "status": "ADDRESS_UPDATED", "address": body})
        if path.endswith("/payment-mode"):
            return httpx.Response(200, json={"awb": awb, "payment_mode": "prepaid", "payment_link": "https://pay.example/real-link"})
        if path.endswith("/rto"):
            return httpx.Response(200, json={"awb": awb, "status": "RTO_CONFIRMED", "next_attempt": None})
        if path.endswith("/opt-out"):
            return httpx.Response(200, json={"awb": awb, "opted_out": True})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "x"}})

    try:
        async def run() -> None:
            client = make_single_attempt_client(tms_handler)
            try:
                pincode_policy = PincodePolicy(TMSReadService(client))
                ex = ActionExecutor(
                    session_factory=factory,
                    tms_client=client,
                    write_service=TMSWriteService(client, utc_clock=lambda: FIXED_NOW_UTC),
                    cipher=cipher,
                    phone_hasher=hasher,
                    pincode_policy=pincode_policy,
                    utc_clock=lambda: FIXED_NOW_UTC,
                )
                cases = [
                    (ActionType.REATTEMPT, {"date": VALID_REATTEMPT_DATE, "slot": "evening"}, "/reattempt"),
                    (ActionType.ADDRESS_UPDATE, VALID_ADDRESS, "/address"),
                    (ActionType.PREPAID, {"mode": "prepaid"}, "/payment-mode"),
                    (ActionType.RTO, {"reason": "Refused"}, "/rto"),
                    (ActionType.OPT_OUT, {}, "/opt-out"),
                ]
                for idx, (atype, payload, suffix) in enumerate(cases):
                    rev = await _create_action_async(pg_engine, cipher, hasher, ids, atype, payload, f"all5-{idx}", pincode_policy=pincode_policy)
                    res = await ex.execute_action(tenant_id=tid, action_request_id=rev.action_request_id)
                    assert res.outcome == ExecutionOutcome.SUCCEEDED
                    assert res.action_status == ActionStatus.SUCCEEDED
                    assert res.verification_status == ActionVerificationStatus.VERIFIED
                    assert res.http_called is True
                    assert seen_calls[-1][0].endswith(suffix)
                    assert seen_calls[-1][1] == rev.idempotency_key
                    assert seen_calls[-1][2] == payload
                    if atype == ActionType.PREPAID:
                        assert res.payment_link == "https://pay.example/real-link"
                        assert "https://pay.example/real-link" not in repr(res)
            finally:
                await client.aclose()

        asyncio.run(run())
    finally:
        cleanup_tenant(pg_engine, tid)


def test_executor_outcomes_mismatch_204_4xx_5xx_timeout_and_presend_retry(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid = ids["tenant_id"]
    awb = str(ids["awb"])

    def run_case(handler, intent_id: str, atype: ActionType = ActionType.REATTEMPT, payload: dict | None = None):
        body = payload if payload is not None else {"date": VALID_REATTEMPT_DATE, "slot": "evening"}
        rev = _create_action(pg_engine, cipher, hasher, ids, atype, body, intent_id)

        async def _go():
            client = make_single_attempt_client(handler)
            try:
                ex = ActionExecutor(
                    session_factory=factory,
                    tms_client=client,
                    write_service=TMSWriteService(client, utc_clock=lambda: FIXED_NOW_UTC),
                    cipher=cipher,
                    phone_hasher=hasher,
                    utc_clock=lambda: FIXED_NOW_UTC,
                    max_presend_retries=2,
                )
                return await ex.execute_action(tenant_id=tid, action_request_id=rev.action_request_id)
            finally:
                await client.aclose()

        return rev, asyncio.run(_go())

    try:
        # 1. Silent cached HTTP 200 slot mismatch -> UNKNOWN (MISMATCH)
        _, res_mm = run_case(
            lambda r: httpx.Response(200, json={"awb": awb, "next_attempt": {"date": VALID_REATTEMPT_DATE, "slot": "morning"}}),
            "case-mismatch",
        )
        assert res_mm.outcome == ExecutionOutcome.UNKNOWN
        assert res_mm.action_status == ActionStatus.UNKNOWN
        assert res_mm.verification_status == ActionVerificationStatus.MISMATCH

        # 2. HTTP 204 -> UNKNOWN (no blind success!)
        _, res_204 = run_case(
            lambda r: httpx.Response(204),
            "case-204",
            atype=ActionType.OPT_OUT,
            payload={},
        )
        assert res_204.outcome == ExecutionOutcome.UNKNOWN
        assert res_204.action_status == ActionStatus.UNKNOWN

        # 3. 422 terminal -> FAILED (TERMINAL)
        _, res_422 = run_case(
            lambda r: httpx.Response(422, json={"error": {"code": "bad", "message": "secret"}}),
            "case-422",
            atype=ActionType.PREPAID,
            payload={"mode": "prepaid"},
        )
        assert res_422.outcome == ExecutionOutcome.FAILED
        assert res_422.action_status == ActionStatus.FAILED

        # 4. 500 server error -> UNKNOWN (exactly 1 HTTP call, never retried!)
        hits_500 = 0

        def h500(r: httpx.Request) -> httpx.Response:
            nonlocal hits_500
            hits_500 += 1
            return httpx.Response(500, json={"error": {"code": "err", "message": "boom"}})

        ids_500 = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876501111")
        rev_500 = _create_action(pg_engine, cipher, hasher, ids_500, ActionType.RTO, {"reason": "Refused"}, "case-500")

        async def _go_500():
            c = make_single_attempt_client(h500)
            try:
                ex = ActionExecutor(session_factory=factory, tms_client=c, write_service=TMSWriteService(c, utc_clock=lambda: FIXED_NOW_UTC), cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
                return await ex.execute_action(tenant_id=tid, action_request_id=rev_500.action_request_id)
            finally:
                await c.aclose()

        res_500 = asyncio.run(_go_500())
        assert hits_500 == 1
        assert res_500.outcome == ExecutionOutcome.UNKNOWN
        assert res_500.action_status == ActionStatus.UNKNOWN

        # 5. Ambiguous ReadTimeout -> UNKNOWN (1 call only, no blind retry!)
        hits_to = 0

        def hto(r: httpx.Request) -> httpx.Response:
            nonlocal hits_to
            hits_to += 1
            raise httpx.ReadTimeout("timed out")

        ids_to = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876502222")
        rev_to = _create_action(pg_engine, cipher, hasher, ids_to, ActionType.RTO, {"reason": "Refused"}, "case-timeout")

        async def _go_to():
            c = make_single_attempt_client(hto)
            try:
                ex = ActionExecutor(session_factory=factory, tms_client=c, write_service=TMSWriteService(c, utc_clock=lambda: FIXED_NOW_UTC), cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
                return await ex.execute_action(tenant_id=tid, action_request_id=rev_to.action_request_id)
            finally:
                await c.aclose()

        res_to = asyncio.run(_go_to())
        assert hits_to == 1
        assert res_to.outcome == ExecutionOutcome.UNKNOWN

        # 6. Confirmed pre-send 429 -> PENDING with same key, then exhausted -> FAILED
        ids_429 = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876503333")
        rev_429 = _create_action(pg_engine, cipher, hasher, ids_429, ActionType.RTO, {"reason": "Refused"}, "case-429")
        keys_429: list[str] = []

        def h429(r: httpx.Request) -> httpx.Response:
            keys_429.append(r.headers["Idempotency-Key"])
            return httpx.Response(429, headers={"Retry-After": "1"})

        async def _go_429():
            c = make_single_attempt_client(h429)
            try:
                ex = ActionExecutor(session_factory=factory, tms_client=c, write_service=TMSWriteService(c, utc_clock=lambda: FIXED_NOW_UTC), cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC, max_presend_retries=2)
                r1 = await ex.execute_action(tenant_id=tid, action_request_id=rev_429.action_request_id)
                r2 = await ex.execute_action(tenant_id=tid, action_request_id=rev_429.action_request_id)
                return r1, r2
            finally:
                await c.aclose()

        r1, r2 = asyncio.run(_go_429())
        assert r1.outcome == ExecutionOutcome.RETRY_PENDING
        assert r1.action_status == ActionStatus.PENDING
        assert r2.outcome == ExecutionOutcome.FAILED
        assert r2.reason_code == "presend_retries_exhausted"
        assert keys_429 == [rev_429.idempotency_key, rev_429.idempotency_key]
    finally:
        cleanup_tenant(pg_engine, tid)


def test_executor_lease_insufficient_aborts_before_send_and_stale_worker_is_fenced(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid = ids["tenant_id"]
    awb = str(ids["awb"])
    try:
        # A. Insufficient lease before send -> zero HTTP calls, attempt RETRYABLE w/ http_status=NULL, action PENDING.
        rev = _create_action(pg_engine, cipher, hasher, ids, ActionType.REATTEMPT, {"date": VALID_REATTEMPT_DATE, "slot": "morning"}, "lease-abort")
        clock_val = [FIXED_NOW_UTC]
        http_hits = 0

        def h_never(r: httpx.Request) -> httpx.Response:
            nonlocal http_hits
            http_hits += 1
            return httpx.Response(200, json={})

        def advance_clock_hook(_claimed) -> None:
            # Advance clock so remaining lease < total_deadline_seconds (45s).
            clock_val[0] = FIXED_NOW_UTC + timedelta(seconds=60)

        async def _go_abort():
            c = make_single_attempt_client(h_never)
            try:
                ex = ActionExecutor(
                    session_factory=factory,
                    tms_client=c,
                    write_service=TMSWriteService(c, utc_clock=lambda: FIXED_NOW_UTC),
                    cipher=cipher,
                    phone_hasher=hasher,
                    utc_clock=lambda: clock_val[0],
                    before_send_hook=advance_clock_hook,
                )
                return await ex.execute_action(tenant_id=tid, action_request_id=rev.action_request_id)
            finally:
                await c.aclose()

        abort_res = asyncio.run(_go_abort())
        assert http_hits == 0
        assert abort_res.outcome == ExecutionOutcome.LEASE_ABORTED_BEFORE_SEND
        assert abort_res.action_status == ActionStatus.PENDING
        with Session(pg_engine) as s:
            att = s.get(ActionAttempt, abort_res.action_attempt_id)
            assert att is not None
            assert att.outcome == ActionAttemptOutcome.RETRYABLE.value
            assert att.http_status is None
            assert att.error_code == "lease_insufficient_before_send"

        # B. Stale worker claim_token fencing: while Worker A is in flight, Worker B takes over claim_token=2.
        def hijack_claim_token(_claimed) -> None:
            with Session(pg_engine) as s:
                with s.begin():
                    s.execute(
                        update(ActionRequest)
                        .where(ActionRequest.id == rev.action_request_id)
                        .values(
                            claim_token=ActionRequest.claim_token + 1,
                            claimed_by="worker-b",
                            status=ActionStatus.UNKNOWN.value,
                        )
                    )

        clock_val[0] = FIXED_NOW_UTC

        async def _go_stale():
            c = make_single_attempt_client(
                lambda r: httpx.Response(200, json={"awb": awb, "next_attempt": {"date": VALID_REATTEMPT_DATE, "slot": "morning"}})
            )
            try:
                ex = ActionExecutor(
                    session_factory=factory,
                    tms_client=c,
                    write_service=TMSWriteService(c, utc_clock=lambda: FIXED_NOW_UTC),
                    cipher=cipher,
                    phone_hasher=hasher,
                    utc_clock=lambda: FIXED_NOW_UTC,
                    worker_id="worker-a",
                    before_send_hook=hijack_claim_token,
                )
                return await ex.execute_action(tenant_id=tid, action_request_id=rev.action_request_id)
            finally:
                await c.aclose()

        stale_res = asyncio.run(_go_stale())
        assert stale_res.outcome == ExecutionOutcome.STALE_WORKER_FENCED
        with Session(pg_engine) as s:
            row = s.get(ActionRequest, rev.action_request_id)
            assert row is not None
            assert row.status == ActionStatus.UNKNOWN.value  # Worker B's state preserved!
            assert row.claimed_by == "worker-b"
            assert s.scalar(
                select(func.count()).select_from(AuditLog).where(
                    AuditLog.tenant_id == tid, AuditLog.action == "stale_worker_fenced"
                )
            ) == 1
    finally:
        cleanup_tenant(pg_engine, tid)


def test_supersede_happens_only_after_new_revision_succeeds(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid = ids["tenant_id"]
    awb = str(ids["awb"])
    try:
        async def run() -> None:
            client = make_single_attempt_client(
                lambda r: httpx.Response(
                    200,
                    json={
                        "awb": awb,
                        "next_attempt": json.loads(r.content.decode("utf-8")),
                    },
                )
            )
            try:
                ex = ActionExecutor(
                    session_factory=factory,
                    tms_client=client,
                    write_service=TMSWriteService(client, utc_clock=lambda: FIXED_NOW_UTC),
                    cipher=cipher,
                    phone_hasher=hasher,
                    utc_clock=lambda: FIXED_NOW_UTC,
                )
                rev1 = await _create_action_async(pg_engine, cipher, hasher, ids, ActionType.REATTEMPT, {"date": VALID_REATTEMPT_DATE, "slot": "morning"}, "sup-1")
                r1 = await ex.execute_action(tenant_id=tid, action_request_id=rev1.action_request_id)
                assert r1.outcome == ExecutionOutcome.SUCCEEDED

                rev2 = await _create_action_async(pg_engine, cipher, hasher, ids, ActionType.REATTEMPT, {"date": VALID_REATTEMPT_DATE_2, "slot": "evening"}, "sup-2")
                r2 = await ex.execute_action(tenant_id=tid, action_request_id=rev2.action_request_id)
                assert r2.outcome == ExecutionOutcome.SUCCEEDED
                assert r2.superseded_action_id == rev1.action_request_id

                with Session(pg_engine) as s:
                    assert s.get(ActionRequest, rev1.action_request_id).status == ActionStatus.SUPERSEDED.value  # type: ignore[union-attr]
                    assert s.get(ActionRequest, rev2.action_request_id).status == ActionStatus.SUCCEEDED.value  # type: ignore[union-attr]
            finally:
                await client.aclose()

        asyncio.run(run())
    finally:
        cleanup_tenant(pg_engine, tid)


def test_executor_rejects_mismatched_write_service_client_and_guards_uncommitted_preflight(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)

    async def run() -> None:
        c1 = make_single_attempt_client(lambda r: httpx.Response(200, json={}), max_attempts=1)
        c2 = make_single_attempt_client(lambda r: httpx.Response(200, json={}), max_attempts=4)
        try:
            with pytest.raises(TMSConfigurationError):
                ActionExecutor(
                    session_factory=factory,
                    tms_client=c1,
                    write_service=TMSWriteService(c2, utc_clock=lambda: FIXED_NOW_UTC),
                    cipher=cipher,
                    phone_hasher=hasher,
                )
        finally:
            await c1.aclose()
            await c2.aclose()

    asyncio.run(run())

    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid = ids["tenant_id"]
    try:
        rev = _create_action(
            pg_engine, cipher, hasher, ids, ActionType.OPT_OUT, {}, "pf-guard-1"
        )
        validator = ActionPreflightValidator(
            cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC
        )
        with Session(pg_engine) as s:
            # Trigger an autobegun outer transaction on s.
            assert s.get(ActionRequest, rev.action_request_id) is not None
            assert s.in_transaction() is True
            with pytest.raises(RuntimeError, match="fresh session"):
                validator.record_preflight_failure(
                    s,
                    tenant_id=tid,
                    action_request_id=rev.action_request_id,
                    error_code="policy_failed",
                )
    finally:
        cleanup_tenant(pg_engine, tid)
