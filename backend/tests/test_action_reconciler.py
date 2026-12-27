"""PostgreSQL 18 tests for Subphase 2.4B.5 UNKNOWN reconciler, crash scenarios A-E & manual resolution."""

from __future__ import annotations

import asyncio
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.models.action import ActionAttempt, ActionRequest
from app.models.enums import (
    ActionAttemptOutcome,
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
)
from app.models.ops import AuditLog
from app.models.shipment import ShipmentTimeline
from app.services.actions import (
    ActionReconciler,
    ActionRevisionCreator,
    ActionValidationError,
    ManualResolutionCategory,
    ReconciliationConfig,
    ReconciliationOutcome,
)
from app.services.tms.reads import TMSReadService
from tests._phase2_helpers import (
    FIXED_NOW_UTC,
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
    reason="TEST_DATABASE_URL not set; reconciler tests require real PostgreSQL.",
)


@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)  # type: ignore[arg-type]
    yield engine
    engine.dispose()


def _seed_in_progress_or_unknown(
    engine,
    cipher,
    hasher,
    ids,
    *,
    status: ActionStatus,
    payload: dict,
    intent_id: str,
    claim_expired: bool = True,
    supersedes_action_id: uuid.UUID | None = None,
):
    creator = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, utc_clock=lambda: FIXED_NOW_UTC)
    with Session(engine) as s:
        rev = asyncio.run(
            creator.create_revision(
                s,
                tenant_id=ids["tenant_id"],
                ndr_event_id=ids["ndr_event_id"],
                conversation_id=ids["conversation_id"],
                action_type=ActionType.REATTEMPT,
                raw_payload=payload,
                business_intent_id=intent_id,
            )
        )
    with Session(engine) as s:
        with s.begin():
            exp = FIXED_NOW_UTC - timedelta(seconds=10) if claim_expired else FIXED_NOW_UTC + timedelta(seconds=60)
            s.execute(
                update(ActionRequest)
                .where(ActionRequest.id == rev.action_request_id)
                .values(
                    status=status.value,
                    claim_token=1,
                    claimed_by="crashed-worker",
                    claim_expires_at=exp if status == ActionStatus.IN_PROGRESS else None,
                    next_reconcile_at=FIXED_NOW_UTC - timedelta(seconds=5) if status == ActionStatus.UNKNOWN else None,
                )
            )
            s.add(
                ActionAttempt(
                    id=uuid.uuid4(),
                    tenant_id=ids["tenant_id"],
                    action_request_id=rev.action_request_id,
                    attempt_no=1,
                    payload_hash=rev.payload_hash,
                    outcome=ActionAttemptOutcome.UNKNOWN.value,
                    started_at=FIXED_NOW_UTC - timedelta(seconds=120),
                )
            )
    return rev


def test_reconciliation_config_blocks_unguarded_ambiguous_replay() -> None:
    cfg = ReconciliationConfig()
    assert cfg.allow_ambiguous_replay is False
    with pytest.raises(ValueError):
        ReconciliationConfig(allow_ambiguous_replay=True)


def test_crash_scenarios_a_through_e_and_expired_lease_recovery(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid, awb = ids["tenant_id"], str(ids["awb"])
    try:
        # Scenario A & B: Expired IN_PROGRESS lease reclaimed into UNKNOWN; GET confirms applied -> SUCCEEDED (RECONCILED_FROM_READ).
        rev_b = _seed_in_progress_or_unknown(
            pg_engine, cipher, hasher, ids,
            status=ActionStatus.IN_PROGRESS,
            payload={"date": VALID_REATTEMPT_DATE, "slot": "evening"},
            intent_id="crash-b",
        )

        # Concurrent recovery workers: only ONE wins via FOR UPDATE SKIP LOCKED!
        def compete(worker_name: str) -> int:
            c = make_single_attempt_client(lambda r: httpx.Response(200, json={}))
            rec = ActionReconciler(session_factory=factory, read_service=TMSReadService(c), worker_id=worker_name, utc_clock=lambda: FIXED_NOW_UTC)
            claims = rec.recover_expired_in_progress(tenant_id=tid)
            asyncio.run(c.aclose())
            return len(claims)

        barrier = threading.Barrier(2)

        def compete_synced(name: str) -> int:
            barrier.wait()
            return compete(name)

        with ThreadPoolExecutor(max_workers=2) as pool:
            wins = sorted(pool.map(compete_synced, ["rec-1", "rec-2"]))
        assert wins == [0, 1]

        async def reconcile_b():
            c = make_single_attempt_client(
                lambda r: httpx.Response(200, json={"awb": awb, "next_attempt": {"date": VALID_REATTEMPT_DATE, "slot": "evening"}})
            )
            try:
                rec = ActionReconciler(session_factory=factory, read_service=TMSReadService(c), worker_id="rec-winner", utc_clock=lambda: FIXED_NOW_UTC)
                with Session(pg_engine) as s:
                    row = s.get(ActionRequest, rev_b.action_request_id)
                    assert row is not None and row.status == ActionStatus.UNKNOWN.value and row.claim_token == 2
                # Release winner lease back as expired so rec-winner claims cleanly.
                with Session(pg_engine) as s:
                    with s.begin():
                        s.execute(update(ActionRequest).where(ActionRequest.id == rev_b.action_request_id).values(claim_expires_at=FIXED_NOW_UTC - timedelta(seconds=1)))
                claims = rec.claim_due_unknown(tenant_id=tid)
                assert len(claims) == 1
                assert claims[0].claim_token == 3
                res = await rec.reconcile_claimed_action(claims[0])
                assert res.outcome == ReconciliationOutcome.RECONCILED_SUCCEEDED
                assert res.action_status == ActionStatus.SUCCEEDED
                assert res.verification_status == ActionVerificationStatus.RECONCILED_FROM_READ
            finally:
                await c.aclose()

        asyncio.run(reconcile_b())

        # Scenario E: GET repeatedly fails -> stays UNKNOWN (NEVER FAILED!), escalates after max_reconcile_attempts!
        ids_e = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876504444")
        rev_e = _seed_in_progress_or_unknown(
            pg_engine, cipher, hasher, ids_e,
            status=ActionStatus.UNKNOWN,
            payload={"date": VALID_REATTEMPT_DATE_2, "slot": "morning"},
            intent_id="crash-e",
        )
        clock_now = [FIXED_NOW_UTC]

        async def run_exhaustion():
            c = make_single_attempt_client(lambda r: httpx.Response(503))
            try:
                cfg = ReconciliationConfig(max_reconcile_attempts=2, base_backoff_seconds=10.0, max_backoff_seconds=20.0)
                rec = ActionReconciler(session_factory=factory, read_service=TMSReadService(c), config=cfg, utc_clock=lambda: clock_now[0])

                c1 = rec.claim_due_unknown(tenant_id=tid)
                assert len(c1) == 1
                r1 = await rec.reconcile_claimed_action(c1[0])
                assert r1.outcome == ReconciliationOutcome.STILL_UNKNOWN
                assert r1.action_status == ActionStatus.UNKNOWN
                assert r1.reconciliation_attempts == 1
                assert r1.next_reconcile_at == FIXED_NOW_UTC + timedelta(seconds=10)

                clock_now[0] = FIXED_NOW_UTC + timedelta(seconds=15)
                c2 = rec.claim_due_unknown(tenant_id=tid)
                assert len(c2) == 1
                r2 = await rec.reconcile_claimed_action(c2[0])
                assert r2.outcome == ReconciliationOutcome.EXHAUSTED_NEEDS_HUMAN
                assert r2.action_status == ActionStatus.UNKNOWN
                assert r2.next_reconcile_at is None
                assert r2.reason_code == "reconciliation_exhausted_needs_human"
            finally:
                await c.aclose()

        asyncio.run(run_exhaustion())

        # Preserves original idempotency key and attempt row untouched!
        with Session(pg_engine) as s:
            row_e = s.get(ActionRequest, rev_e.action_request_id)
            assert row_e is not None
            assert row_e.idempotency_key == rev_e.idempotency_key
            assert row_e.status == ActionStatus.UNKNOWN.value
            assert s.scalar(
                select(func.count()).select_from(ActionAttempt).where(ActionAttempt.action_request_id == rev_e.action_request_id)
            ) == 1
            assert s.scalar(
                select(func.count()).select_from(ShipmentTimeline).where(
                    ShipmentTimeline.tenant_id == tid,
                    ShipmentTimeline.event_type == "ACTION_RECONCILIATION_EXHAUSTED",
                )
            ) == 1
    finally:
        cleanup_tenant(pg_engine, tid)


def test_reconciler_negative_get_stays_unknown_and_stale_reconciler_fenced(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid, awb = ids["tenant_id"], str(ids["awb"])
    try:
        rev = _seed_in_progress_or_unknown(
            pg_engine, cipher, hasher, ids,
            status=ActionStatus.UNKNOWN,
            payload={"date": VALID_REATTEMPT_DATE, "slot": "evening"},
            intent_id="neg-get",
        )

        async def run():
            c = make_single_attempt_client(lambda r: httpx.Response(200, json={"awb": awb, "next_attempt": None}))
            try:
                rec = ActionReconciler(session_factory=factory, read_service=TMSReadService(c), utc_clock=lambda: FIXED_NOW_UTC)
                claims = rec.claim_due_unknown(tenant_id=tid)
                assert len(claims) == 1
                res = await rec.reconcile_claimed_action(claims[0])
                assert res.outcome == ReconciliationOutcome.STILL_UNKNOWN
                assert res.action_status == ActionStatus.UNKNOWN  # Negative GET never marks FAILED!

                # Stale reconciler fencing: claim token bumped externally before commit.
                with Session(pg_engine) as s:
                    with s.begin():
                        s.execute(update(ActionRequest).where(ActionRequest.id == rev.action_request_id).values(claim_token=99))
                fenced = await rec.reconcile_claimed_action(claims[0])
                assert fenced.outcome == ReconciliationOutcome.STALE_WORKER_FENCED
            finally:
                await c.aclose()

        asyncio.run(run())
    finally:
        cleanup_tenant(pg_engine, tid)


def test_manual_resolution_categories_and_validation_guards(pg_engine) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids1 = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, phone="9876511111")
    tid = ids1["tenant_id"]
    ids2 = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876522222")
    ids3 = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher, tenant_id=tid, phone="9876533333")
    try:
        r1 = _seed_in_progress_or_unknown(pg_engine, cipher, hasher, ids1, status=ActionStatus.UNKNOWN, payload={"date": VALID_REATTEMPT_DATE, "slot": "morning"}, intent_id="mr-1")
        r2 = _seed_in_progress_or_unknown(pg_engine, cipher, hasher, ids2, status=ActionStatus.UNKNOWN, payload={"date": VALID_REATTEMPT_DATE, "slot": "morning"}, intent_id="mr-2")
        r3 = _seed_in_progress_or_unknown(pg_engine, cipher=cipher, hasher=hasher, ids=ids3, status=ActionStatus.UNKNOWN, payload={"date": VALID_REATTEMPT_DATE, "slot": "morning"}, intent_id="mr-3")

        c = make_single_attempt_client(lambda r: httpx.Response(200, json={}))
        rec = ActionReconciler(session_factory=factory, read_service=TMSReadService(c), utc_clock=lambda: FIXED_NOW_UTC)

        # Blank operator identity rejected (real authentication is caller-enforced; internal-only method).
        with pytest.raises(ActionValidationError):
            rec.resolve_unknown_manually(
                tenant_id=tid, action_request_id=r1.action_request_id,
                operator_id="   ",
                category=ManualResolutionCategory.VERIFIED_APPLIED,
                evidence_type="tms_ticket", evidence_ref="TKT-1", reason_code="ops_confirmed", resolution_reason="Confirmed by courier",
            )

        # Category A: VERIFIED_APPLIED -> SUCCEEDED + MANUALLY_VERIFIED (NOT RECONCILED_FROM_READ!)
        res1 = rec.resolve_unknown_manually(
            tenant_id=tid, action_request_id=r1.action_request_id,
            operator_id="op-1",
            category=ManualResolutionCategory.VERIFIED_APPLIED,
            evidence_type="tms_ticket", evidence_ref="TKT-101", reason_code="ops_confirmed", resolution_reason="Courier confirmed slot",
        )
        assert res1.action_status == ActionStatus.SUCCEEDED
        assert res1.verification_status == ActionVerificationStatus.MANUALLY_VERIFIED

        # Category B: STILL_INCONCLUSIVE -> stays UNKNOWN
        res2 = rec.resolve_unknown_manually(
            tenant_id=tid, action_request_id=r2.action_request_id,
            operator_id="op-1",
            category=ManualResolutionCategory.STILL_INCONCLUSIVE,
            evidence_type="tms_ticket", evidence_ref="TKT-102", reason_code="pending_hub", resolution_reason="Awaiting hub reply",
        )
        assert res2.action_status == ActionStatus.UNKNOWN

        # Category C: CONFIRMED_NOT_APPLIED requires explicit attestation flag!
        with pytest.raises(ActionValidationError):
            rec.resolve_unknown_manually(
                tenant_id=tid, action_request_id=r3.action_request_id,
                operator_id="op-1",
                category=ManualResolutionCategory.CONFIRMED_NOT_APPLIED,
                evidence_type="tms_ticket", evidence_ref="TKT-103", reason_code="ops_confirmed_absent", resolution_reason="TMS confirmed absent",
                confirmed_not_applied=False,
            )
        res3 = rec.resolve_unknown_manually(
            tenant_id=tid, action_request_id=r3.action_request_id,
            operator_id="op-1",
            category=ManualResolutionCategory.CONFIRMED_NOT_APPLIED,
            evidence_type="tms_ticket", evidence_ref="TKT-103", reason_code="ops_confirmed_absent", resolution_reason="TMS confirmed absent",
            confirmed_not_applied=True,
        )
        assert res3.action_status == ActionStatus.FAILED
        assert res3.error_code == "manually_confirmed_not_applied"

        with Session(pg_engine) as s:
            assert s.scalar(
                select(func.count()).select_from(AuditLog).where(
                    AuditLog.tenant_id == tid, AuditLog.action == "resolve_unknown_action"
                )
            ) == 3
        asyncio.run(c.aclose())
    finally:
        cleanup_tenant(pg_engine, tid)


@pytest.mark.parametrize(
    ("category", "confirmed_flag", "expected_status", "expected_ver"),
    [
        (ManualResolutionCategory.VERIFIED_APPLIED, False, ActionStatus.SUCCEEDED, ActionVerificationStatus.MANUALLY_VERIFIED),
        (ManualResolutionCategory.CONFIRMED_NOT_APPLIED, True, ActionStatus.FAILED, ActionVerificationStatus.UNVERIFIED),
        (ManualResolutionCategory.STILL_INCONCLUSIVE, False, ActionStatus.UNKNOWN, ActionVerificationStatus.UNVERIFIED),
    ],
)
def test_manual_resolution_fences_in_flight_reconciler_all_categories(
    pg_engine,
    category: ManualResolutionCategory,
    confirmed_flag: bool,
    expected_status: ActionStatus,
    expected_ver: ActionVerificationStatus,
) -> None:
    cipher, hasher = make_crypto()
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    ids = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    tid, awb = ids["tenant_id"], str(ids["awb"])
    try:
        rev = _seed_in_progress_or_unknown(
            pg_engine, cipher, hasher, ids,
            status=ActionStatus.UNKNOWN,
            payload={"date": VALID_REATTEMPT_DATE, "slot": "evening"},
            intent_id=f"fence-{category.value}",
        )

        async def run() -> None:
            # Reconciler GET returns a verified snapshot (would overwrite if NOT fenced!).
            c = make_single_attempt_client(
                lambda r: httpx.Response(
                    200,
                    json={"awb": awb, "next_attempt": {"date": VALID_REATTEMPT_DATE, "slot": "evening"}},
                )
            )
            try:
                rec = ActionReconciler(
                    session_factory=factory,
                    read_service=TMSReadService(c),
                    worker_id="reconciler-1",
                    utc_clock=lambda: FIXED_NOW_UTC,
                )
                # 1. Reconciler claims UNKNOWN action (claim_token bumped 1 -> 2).
                claims = rec.claim_due_unknown(tenant_id=tid)
                assert len(claims) == 1
                stale_claim = claims[0]
                assert stale_claim.claim_token == 2

                # 2. Before GET commits, operator manually resolves -> claim_token MUST bump 2 -> 3!
                manual = rec.resolve_unknown_manually(
                    tenant_id=tid,
                    action_request_id=rev.action_request_id,
                    operator_id="op-lead",
                    category=category,
                    evidence_type="tms_ticket",
                    evidence_ref="TKT-FENCE-1",
                    reason_code="ops_decision",
                    resolution_reason="Manual decision while GET in flight",
                    confirmed_not_applied=confirmed_flag,
                )
                assert manual.action_status == expected_status
                assert manual.verification_status == expected_ver

                # 3. Old reconciler returns and attempts commit with stale claim_token=2.
                rec_res = await rec.reconcile_claimed_action(stale_claim)
                assert rec_res.outcome == ReconciliationOutcome.STALE_WORKER_FENCED

                # 4. Verify manual resolution remained completely intact.
                with Session(pg_engine) as s:
                    row = s.get(ActionRequest, rev.action_request_id)
                    assert row is not None
                    assert row.status == expected_status.value
                    assert row.verification_status == expected_ver.value
                    assert row.claim_token == 3
                    assert row.claimed_by is None
                    assert row.claim_expires_at is None
            finally:
                await c.aclose()

        asyncio.run(run())
    finally:
        cleanup_tenant(pg_engine, tid)


def test_multi_unknown_selects_target_action_by_id_without_confusion(pg_engine) -> None:
    """Regression for Phase 5.2B T6: two due UNKNOWN rows (T3 + T6) handled safely."""
    cipher, hasher = make_crypto()
    ids_other = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    ids_target = seed_chain(pg_engine, cipher=cipher, phone_hasher=hasher)
    try:
        other_rev = _seed_in_progress_or_unknown(
            pg_engine,
            cipher,
            hasher,
            ids_other,
            status=ActionStatus.UNKNOWN,
            payload={"date": VALID_REATTEMPT_DATE, "slot": "morning"},
            intent_id="r1-other-unknown",
        )
        target_rev = _seed_in_progress_or_unknown(
            pg_engine,
            cipher,
            hasher,
            ids_target,
            status=ActionStatus.UNKNOWN,
            payload={"date": VALID_REATTEMPT_DATE_2, "slot": "afternoon"},
            intent_id="r1-target-unknown",
        )
        other_id = other_rev.action_request_id
        target_id = target_rev.action_request_id

        with Session(pg_engine) as s:
            pre_target = s.execute(select(ActionRequest).where(ActionRequest.id == target_id)).scalar_one()
            pre_idem = pre_target.idempotency_key
            pre_hash = pre_target.payload_hash

        post_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal post_count
            if request.method != "GET":
                post_count += 1
                raise AssertionError("Reconciler must never issue non-GET requests!")
            return httpx.Response(
                200,
                json={
                    "awb": ids_target["awb"],
                    "status": "REATTEMPT_SCHEDULED",
                    "next_attempt": {"date": VALID_REATTEMPT_DATE_2, "slot": "afternoon"},
                },
            )

        sf = sessionmaker(bind=pg_engine, autoflush=False, autocommit=False, expire_on_commit=False)
        client = make_single_attempt_client(handler)
        reconciler = ActionReconciler(
            session_factory=sf,
            read_service=TMSReadService(client),
            worker_id="r1-multi-unknown-reconciler",
            utc_clock=lambda: FIXED_NOW_UTC,
        )

        # Must handle multiple returned claims safely without asserting len(claims) == 1.
        claims = reconciler.claim_due_unknown(tenant_id=None, limit=10)
        claim_ids = {c.action_request_id for c in claims}
        assert other_id in claim_ids and target_id in claim_ids
        assert len(claims) >= 2

        target_claim = next(c for c in claims if c.action_request_id == target_id)
        rec_res = asyncio.run(reconciler.reconcile_claimed_action(target_claim))
        assert rec_res.outcome == ReconciliationOutcome.RECONCILED_SUCCEEDED
        assert post_count == 0

        with Session(pg_engine) as s:
            after_target = s.execute(select(ActionRequest).where(ActionRequest.id == target_id)).scalar_one()
            after_other = s.execute(select(ActionRequest).where(ActionRequest.id == other_id)).scalar_one()
            assert after_target.status == ActionStatus.SUCCEEDED.value
            assert after_target.verification_status == ActionVerificationStatus.RECONCILED_FROM_READ.value
            assert after_target.idempotency_key == pre_idem
            assert after_target.payload_hash == pre_hash
            assert after_other.status == ActionStatus.UNKNOWN.value
            assert after_other.verification_status != ActionVerificationStatus.RECONCILED_FROM_READ.value
        asyncio.run(client.aclose())
    finally:
        cleanup_tenant(pg_engine, ids_other["tenant_id"])
        cleanup_tenant(pg_engine, ids_target["tenant_id"])
