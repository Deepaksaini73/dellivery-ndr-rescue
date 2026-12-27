"""PostgreSQL 18 integration tests for Phase 4.3B.1 backend analytics foundation.

Covers all 19 mandatory test requirements plus trends, breakdowns, and the
fail-closed, PII-free activity feed.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.hashing import compute_payload_hash
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
    TimelineActor,
)
from app.models.ops import AuditLog
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression, Tenant
from app.services.analytics import (
    get_activity_feed,
    get_breakdowns,
    get_overview_metrics,
    get_performance_metrics,
    get_trends,
    resolve_time_window,
)

_BASE = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)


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


def _create_case(
    db,
    *,
    tenant_id: uuid.UUID,
    state: ConversationStateCode,
    started_at: datetime,
    attempted_at: datetime | None = None,
    resolved_at: datetime | None = None,
    is_eval: bool = False,
    reason_code: str = "FUTURE_DELIVERY_REQUESTED",
    detected_language: str | None = "en",
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]:
    ship_id, ndr_id, conv_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    awb = f"AWB{uuid.uuid4().hex[:10].upper()}"
    db.add(
        Shipment(
            id=ship_id,
            tenant_id=tenant_id,
            awb=awb,
            brand_name="AnalyticsBrand",
            payment_mode="COD",
            cod_amount_inr=1000,
            customer_phone_hash=uuid.uuid4().hex,
        )
    )
    db.flush()
    db.add(
        NdrEvent(
            id=ndr_id,
            tenant_id=tenant_id,
            shipment_id=ship_id,
            ndr_id=f"NDR-{uuid.uuid4().hex[:8]}",
            reason_code=reason_code,
            attempt_no=1,
            attempted_at=attempted_at or (started_at - timedelta(minutes=10)),
            source=NdrSource.EVAL.value if is_eval else NdrSource.WEBHOOK.value,
        )
    )
    db.flush()
    db.add(
        Conversation(
            id=conv_id,
            tenant_id=tenant_id,
            shipment_id=ship_id,
            ndr_event_id=ndr_id,
            is_eval=is_eval,
            detected_language=detected_language,
            started_at=started_at,
            resolved_at=resolved_at,
        )
    )
    db.flush()
    db.add(
        ConversationState(
            conversation_id=conv_id,
            state=state.value,
            owner=ConversationOwner.AI.value,
        )
    )
    return ship_id, ndr_id, conv_id, awb


def _add_action(
    db,
    *,
    tenant_id: uuid.UUID,
    ndr_id: uuid.UUID,
    conv_id: uuid.UUID,
    action_type: ActionType,
    status: ActionStatus,
    verification_status: ActionVerificationStatus,
    revision_no: int = 1,
    is_current: bool = True,
) -> uuid.UUID:
    act_id = uuid.uuid4()
    payload = {"rev": revision_no, "type": action_type.value}
    db.add(
        ActionRequest(
            id=act_id,
            tenant_id=tenant_id,
            ndr_event_id=ndr_id,
            conversation_id=conv_id,
            action_type=action_type.value,
            business_intent_id=f"intent-{act_id.hex}",
            revision_no=revision_no,
            is_current=is_current,
            payload_json=payload,
            payload_hash=compute_payload_hash(payload),
            idempotency_key=f"act-{act_id.hex}",
            status=status.value,
            verification_status=verification_status.value,
        )
    )
    return act_id


def _add_outbound(
    db,
    *,
    tenant_id: uuid.UUID,
    conv_id: uuid.UUID,
    purpose: MessagePurpose,
    dispatch_status: DispatchStatus,
    created_at: datetime,
    dispatch_started_at: datetime | None,
    suppression_id: uuid.UUID | None = None,
) -> uuid.UUID:
    msg_id = uuid.uuid4()
    db.add(
        Message(
            id=msg_id,
            tenant_id=tenant_id,
            conversation_id=conv_id,
            sender_type=(
                MessageSenderType.HUMAN.value
                if purpose == MessagePurpose.HUMAN_REPLY
                else MessageSenderType.AI.value
            ),
            message_purpose=purpose.value,
            suppression_id=suppression_id,
            dispatch_status=dispatch_status.value,
            created_at=created_at,
            dispatch_started_at=dispatch_started_at,
        )
    )
    return msg_id


def _add_inbound(
    db,
    *,
    tenant_id: uuid.UUID,
    conv_id: uuid.UUID,
    created_at: datetime,
    ai_meta_json: dict | None = None,
    token_cost_inr: Decimal | None = None,
) -> uuid.UUID:
    msg_id = uuid.uuid4()
    db.add(
        Message(
            id=msg_id,
            tenant_id=tenant_id,
            conversation_id=conv_id,
            sender_type=MessageSenderType.CUSTOMER.value,
            message_purpose=MessagePurpose.INBOUND.value,
            dispatch_status=None,
            created_at=created_at,
            ai_meta_json=ai_meta_json,
            token_cost_inr=token_cost_inr,
        )
    )
    return msg_id


def test_window_validation_utc_and_90_day_limit() -> None:
    # Default 30-day window.
    w = resolve_time_window(now=_BASE)
    assert w.to_at == _BASE
    assert w.from_at == _BASE - timedelta(days=30)

    # Naive datetime rejected.
    with pytest.raises(ValueError, match="timezone-aware"):
        resolve_time_window(from_at=datetime(2026, 12, 1), to_at=_BASE)

    # Inverted / empty window rejected.
    with pytest.raises(ValueError, match="strictly earlier"):
        resolve_time_window(from_at=_BASE, to_at=_BASE)

    # > 90 days rejected; exactly 90 days allowed.
    with pytest.raises(ValueError, match="90 days"):
        resolve_time_window(from_at=_BASE - timedelta(days=91), to_at=_BASE)
    w90 = resolve_time_window(from_at=_BASE - timedelta(days=90), to_at=_BASE)
    assert (w90.to_at - w90.from_at) == timedelta(days=90)


def test_empty_window_and_zero_denominators_return_null(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid = uuid.uuid4()
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid, name=f"empty-{tid.hex[:8]}", is_eval_tenant=False))

    win = resolve_time_window(from_at=_BASE - timedelta(days=7), to_at=_BASE)
    with pg_session_factory() as db:
        ov = get_overview_metrics(db, tenant_id=tid, window=win, generated_at=_BASE)
        pf = get_performance_metrics(db, tenant_id=tid, window=win, generated_at=_BASE)
        tr = get_trends(db, tenant_id=tid, window=win, granularity="day", generated_at=_BASE)
        br = get_breakdowns(db, tenant_id=tid, window=win, generated_at=_BASE)
        ac = get_activity_feed(db, tenant_id=tid)

    assert ov.total_ndrs == 0
    assert ov.open_cases == 0
    assert ov.physical_deliveries_confirmed is None
    assert pf.verified_recovery_action_rate_terminal.value is None
    assert pf.verified_recovery_action_rate_terminal.denominator == 0
    assert pf.reattempt_action_success_rate.value is None
    assert pf.contact_rate.value is None
    assert pf.response_rate.value is None
    assert pf.response_rate.denominator_definition == "eligible_response_conversations"
    assert pf.avg_chat_resolution_minutes is None
    assert pf.median_chat_resolution_minutes is None
    assert pf.avg_time_to_dispatch_initiation_minutes is None
    assert pf.ai_cost.status == "unavailable"
    assert pf.ai_cost.total_ai_token_cost_inr is None
    assert pf.ai_cost.cost_per_verified_recovery_inr is None
    assert pf.ai_cost.pricing_coverage_pct is None
    # [2026-12-13 10:00Z, 2026-12-20 10:00Z) intersects 8 UTC calendar days (Dec 13..20 inclusive).
    assert len(tr.points) == 8
    assert all(p.bucket_start.hour == 0 and p.bucket_start.minute == 0 for p in tr.points)
    assert all(p.total_ndrs == 0 for p in tr.points)
    assert br.by_shipment_status.available is False
    assert ac.items == [] and ac.pagination.total == 0


def test_full_analytics_semantics_isolation_cost_trends_breakdowns_and_activity(
    pg_session_factory,
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid_a, tid_b = uuid.uuid4(), uuid.uuid4()
    win = resolve_time_window(
        from_at=datetime(2026, 12, 18, 0, 0, 0, tzinfo=timezone.utc),
        to_at=datetime(2026, 12, 22, 0, 0, 0, tzinfo=timezone.utc),
    )

    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid_a, name=f"ana-a-{tid_a.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=tid_b, name=f"ana-b-{tid_b.hex[:8]}", is_eval_tenant=False))
            db.flush()

            # Case 1 (Terminal RESOLVED): verified reattempt, dispatched at +5m, inbound AFTER (+10m), priced AI turn.
            s1, n1, c1, awb1 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RESOLVED,
                started_at=datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc),
                attempted_at=datetime(2026, 12, 18, 9, 55, tzinfo=timezone.utc),
                resolved_at=datetime(2026, 12, 18, 10, 30, tzinfo=timezone.utc),
                reason_code="ADDRESS_ISSUE",
                detected_language="hinglish",
            )
            # Superseded old verified action (is_current=False) must NOT double-count.
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n1,
                conv_id=c1,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUPERSEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
                revision_no=1,
                is_current=False,
            )
            act1 = _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n1,
                conv_id=c1,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
                revision_no=2,
                is_current=True,
            )
            _add_outbound(
                db,
                tenant_id=tid_a,
                conv_id=c1,
                purpose=MessagePurpose.NORMAL_RECOVERY,
                dispatch_status=DispatchStatus.DISPATCHED,
                created_at=datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc),
                dispatch_started_at=datetime(2026, 12, 18, 10, 5, tzinfo=timezone.utc),  # 10m after attempted_at
            )
            _add_inbound(
                db,
                tenant_id=tid_a,
                conv_id=c1,
                created_at=datetime(2026, 12, 18, 10, 15, tzinfo=timezone.utc),  # AFTER dispatch -> counts!
                ai_meta_json={"provider_outcome": "OK"},
                token_cost_inr=Decimal("1.5000"),
            )

            # Case 2 (Terminal RTO_CONFIRMED): BOTH a verified recovery action AND a verified RTO action!
            # Tests that terminal denominator counts distinct NDR ONCE (not 2!).
            s2, n2, c2, _awb2 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RTO_CONFIRMED,
                started_at=datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc),
                attempted_at=datetime(2026, 12, 19, 9, 40, tzinfo=timezone.utc),
                resolved_at=datetime(2026, 12, 19, 11, 0, tzinfo=timezone.utc),
                reason_code="CUSTOMER_REFUSED",
                detected_language=None,  # explicit 'unknown' bucket
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n2,
                conv_id=c2,
                action_type=ActionType.ADDRESS_UPDATE,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.MANUALLY_VERIFIED,
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n2,
                conv_id=c2,
                action_type=ActionType.RTO,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.RECONCILED_FROM_READ,
            )
            # Dispatched HUMAN_REPLY with NULL dispatch_started_at -> counts for Contact Rate, EXCLUDED from Response Rate!
            _add_outbound(
                db,
                tenant_id=tid_a,
                conv_id=c2,
                purpose=MessagePurpose.HUMAN_REPLY,
                dispatch_status=DispatchStatus.DISPATCHED,
                created_at=datetime(2026, 12, 19, 10, 2, tzinfo=timezone.utc),
                dispatch_started_at=None,
            )
            # Unpriced AI turn (provider_outcome present, token_cost_inr=None) -> partial pricing coverage!
            _add_inbound(
                db,
                tenant_id=tid_a,
                conv_id=c2,
                created_at=datetime(2026, 12, 19, 10, 10, tzinfo=timezone.utc),
                ai_meta_json={"provider_outcome": "OK"},
                token_cost_inr=None,
            )

            # Case 3 (Terminal OPTED_OUT): ONLY unverified RTO + OPT_OUT_CONFIRMATION (excluded from Contact Rate).
            sup = CustomerSuppression(
                id=uuid.uuid4(),
                tenant_id=tid_a,
                phone_hash=uuid.uuid4().hex,
                source="stop_keyword",
            )
            db.add(sup)
            db.flush()
            _s3, n3, c3, _awb3 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.OPTED_OUT,
                started_at=datetime(2026, 12, 19, 14, 0, tzinfo=timezone.utc),
                reason_code="ADDRESS_ISSUE",
                detected_language="hi",
            )
            # Unverified RTO must NOT count as confirmed RTO!
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n3,
                conv_id=c3,
                action_type=ActionType.RTO,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.UNVERIFIED,
            )
            _add_outbound(
                db,
                tenant_id=tid_a,
                conv_id=c3,
                purpose=MessagePurpose.OPT_OUT_CONFIRMATION,
                dispatch_status=DispatchStatus.DISPATCHED,
                created_at=datetime(2026, 12, 19, 14, 1, tzinfo=timezone.utc),
                dispatch_started_at=datetime(2026, 12, 19, 14, 1, tzinfo=timezone.utc),
                suppression_id=sup.id,
            )

            # Case 4 (Open HUMAN_HANDOFF): FAILED reattempt write + inbound BEFORE dispatch (excluded from Response Rate!).
            _s4, n4, c4, _awb4 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.HUMAN_HANDOFF,
                started_at=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
                attempted_at=datetime(2026, 12, 20, 9, 50, tzinfo=timezone.utc),
                reason_code="FUTURE_DELIVERY_REQUESTED",
                detected_language="en",
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n4,
                conv_id=c4,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.FAILED,
                verification_status=ActionVerificationStatus.UNVERIFIED,
            )
            # Non-terminal verified recovery -> counts in overview KPI, NOT in terminal rate numerator!
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n4,
                conv_id=c4,
                action_type=ActionType.PREPAID,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
            )
            _add_inbound(
                db,
                tenant_id=tid_a,
                conv_id=c4,
                created_at=datetime(2026, 12, 20, 10, 1, tzinfo=timezone.utc),  # BEFORE dispatch!
                ai_meta_json={"pii_gate_failed_closed": True},  # NO provider_outcome -> NOT an AI turn!
                token_cost_inr=None,
            )
            _add_outbound(
                db,
                tenant_id=tid_a,
                conv_id=c4,
                purpose=MessagePurpose.REMINDER,
                dispatch_status=DispatchStatus.DISPATCHED,
                created_at=datetime(2026, 12, 20, 10, 10, tzinfo=timezone.utc),
                dispatch_started_at=datetime(2026, 12, 20, 10, 10, tzinfo=timezone.utc),  # 20m after attempted_at
            )

            # Case 5 (Open ACTION_PENDING): UNVERIFIED SUCCEEDED reattempt + READY_TO_DISPATCH (not dispatched!) + UNKNOWN.
            _s5, n5, c5, _awb5 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.ACTION_PENDING,
                started_at=datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
                reason_code="FUTURE_DELIVERY_REQUESTED",
                detected_language="ta",
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n5,
                conv_id=c5,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.UNVERIFIED,  # MUST be excluded!
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n5,
                conv_id=c5,
                action_type=ActionType.ADDRESS_UPDATE,
                status=ActionStatus.UNKNOWN,
                verification_status=ActionVerificationStatus.UNVERIFIED,
            )
            _add_outbound(
                db,
                tenant_id=tid_a,
                conv_id=c5,
                purpose=MessagePurpose.NORMAL_RECOVERY,
                dispatch_status=DispatchStatus.READY_TO_DISPATCH,  # NOT dispatched!
                created_at=datetime(2026, 12, 21, 10, 1, tzinfo=timezone.utc),
                dispatch_started_at=None,
            )

            # Excluded Case E (EVAL conversation in same tenant & window!).
            se, ne, ce, _awbe = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RESOLVED,
                started_at=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
                is_eval=True,
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=ne,
                conv_id=ce,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
            )

            # Excluded Case O (out-of-window at exact boundary to_at for BOTH started_at and attempted_at!).
            _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RESOLVED,
                attempted_at=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
                started_at=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
            )

            # Excluded Case B (different tenant!).
            _sb, nb, cb, _awbb = _create_case(
                db,
                tenant_id=tid_b,
                state=ConversationStateCode.RESOLVED,
                started_at=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
            )
            _add_action(
                db,
                tenant_id=tid_b,
                ndr_id=nb,
                conv_id=cb,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
            )

            # Activity feed fixtures: allowed timeline, eval timeline (blocked!), unknown timeline (blocked!),
            # null-ndr timeline (blocked!), allowed audit, customer_suppression audit (blocked!), operator audit (blocked!).
            db.add_all(
                [
                    ShipmentTimeline(
                        tenant_id=tid_a,
                        shipment_id=s1,
                        ndr_event_id=n1,
                        event_type="ACTION_SUCCEEDED",
                        actor=TimelineActor.SYSTEM.value,
                        summary="SENSITIVE RAW PHONE 9876543210 MUST NEVER APPEAR",
                        created_at=datetime(2026, 12, 18, 10, 30, tzinfo=timezone.utc),
                    ),
                    ShipmentTimeline(
                        tenant_id=tid_a,
                        shipment_id=s1,
                        ndr_event_id=None,  # NULL ndr_event_id -> excluded!
                        event_type="ACTION_SUCCEEDED",
                        actor=TimelineActor.SYSTEM.value,
                        summary="should not appear",
                        created_at=datetime(2026, 12, 18, 10, 31, tzinfo=timezone.utc),
                    ),
                    ShipmentTimeline(
                        tenant_id=tid_a,
                        shipment_id=se,
                        ndr_event_id=ne,  # EVAL -> excluded!
                        event_type="ACTION_SUCCEEDED",
                        actor=TimelineActor.SYSTEM.value,
                        summary="eval should not appear",
                        created_at=datetime(2026, 12, 18, 12, 1, tzinfo=timezone.utc),
                    ),
                    ShipmentTimeline(
                        tenant_id=tid_a,
                        shipment_id=s1,
                        ndr_event_id=n1,
                        event_type="UNALLOWLISTED_CUSTOM_EVENT",  # Fail closed!
                        actor=TimelineActor.SYSTEM.value,
                        summary="unknown should not appear",
                        created_at=datetime(2026, 12, 18, 10, 32, tzinfo=timezone.utc),
                    ),
                    AuditLog(
                        tenant_id=tid_a,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id="mgr-1",
                        action="resolve_unknown_action",
                        entity_type="action_request",
                        entity_id=str(act1),
                        diff_summary={"secret_note": "PRIVATE_PII_DO_NOT_LEAK"},
                        created_at=datetime(2026, 12, 18, 10, 40, tzinfo=timezone.utc),
                    ),
                    AuditLog(
                        tenant_id=tid_a,
                        actor_type=TimelineActor.AI.value,
                        actor_id=None,
                        action="single_reminder_queued",
                        entity_type="conversation",
                        entity_id=str(c1),
                        created_at=datetime(2026, 12, 18, 10, 35, tzinfo=timezone.utc),
                    ),
                    AuditLog(
                        tenant_id=tid_a,
                        actor_type=TimelineActor.SYSTEM.value,
                        actor_id=None,
                        action="tms_opt_out_status_updated",  # customer_suppression -> excluded!
                        entity_type="customer_suppression",
                        entity_id=str(sup.id),
                        created_at=datetime(2026, 12, 19, 14, 2, tzinfo=timezone.utc),
                    ),
                    AuditLog(
                        tenant_id=tid_a,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id="adm-1",
                        action="operator_login_succeeded",  # auth event -> excluded!
                        entity_type="operator",
                        entity_id=str(uuid.uuid4()),
                        created_at=datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc),
                    ),
                ]
            )

    with pg_session_factory() as db:
        ov = get_overview_metrics(db, tenant_id=tid_a, window=win, generated_at=_BASE)
        pf = get_performance_metrics(db, tenant_id=tid_a, window=win, generated_at=_BASE)
        tr = get_trends(db, tenant_id=tid_a, window=win, granularity="day", generated_at=_BASE)
        br = get_breakdowns(db, tenant_id=tid_a, window=win, generated_at=_BASE)
        ac = get_activity_feed(db, tenant_id=tid_a, page=1, per_page=20, category="all")

    # Overview assertions (eval, tenant B, and exact to_at boundary excluded!).
    assert ov.total_ndrs == 5
    assert ov.open_cases == 2  # Case 4 (HUMAN_HANDOFF) + Case 5 (ACTION_PENDING)
    assert ov.active_ai_cases == 1  # Case 5
    assert ov.human_handoff_queue == 1  # Case 4
    assert ov.closed_cases == 3  # Cases 1, 2, 3
    assert ov.verified_recovery_actions == 3  # Cases 1, 2, 4 (Case 5 is UNVERIFIED!)
    assert ov.confirmed_rtos == 1  # Case 2 only (Case 3 RTO is UNVERIFIED!)
    assert ov.failed_reattempt_writes == 1  # Case 4
    assert ov.unknown_actions == 1  # Case 5
    assert ov.opted_out == 1  # Case 3
    assert ov.physical_deliveries_confirmed is None

    # Performance assertions:
    # Verified Recovery Action Rate (terminal cases): Cases 1 & 2 out of terminal Cases 1, 2, 3 = 2/3!
    # Case 4 (prepaid verified, non-terminal) is excluded from numerator!
    assert pf.verified_recovery_action_rate_terminal.numerator == 2
    assert pf.verified_recovery_action_rate_terminal.denominator == 3
    assert pf.verified_recovery_action_rate_terminal.denominator_definition == "eligible_terminal_ndrs"
    assert pf.verified_recovery_action_rate_terminal.value == round(2 / 3, 4)

    # Reattempt Action Success Rate: Case 1 (verified) / (Case 1 + Case 4 failed) = 1/2 (Case 5 UNVERIFIED excluded!)
    assert pf.reattempt_action_success_rate.numerator == 1
    assert pf.reattempt_action_success_rate.denominator == 2
    assert pf.reattempt_action_success_rate.value == 0.5

    # Contact Rate: Cases 1, 2, 4 (Case 3 OPT_OUT_CONFIRMATION & Case 5 READY_TO_DISPATCH excluded!) = 3/5
    assert pf.contact_rate.numerator == 3
    assert pf.contact_rate.denominator == 5
    assert pf.contact_rate.value == 0.6

    # Response Rate (independent cohort!): Cases 1 & 4 have non-null dispatch_started_at (Case 2 NULL excluded!)
    # Only Case 1 replied AFTER dispatch (Case 4 replied BEFORE!) -> 1/2!
    assert pf.response_rate.numerator == 1
    assert pf.response_rate.denominator == 2
    assert pf.response_rate.denominator_definition == "eligible_response_conversations"
    assert pf.response_rate.value == 0.5

    # Dispatch initiation time: Case 1 (10m) and Case 4 (20m) -> avg 15.0m!
    assert pf.avg_time_to_dispatch_initiation_minutes == 15.0
    assert pf.avg_time_to_dispatch_initiation_unavailable_reason is None

    # Chat resolution time: Case 1 (30m) and Case 2 (60m) -> avg/median 45.0m!
    assert pf.avg_chat_resolution_minutes == 45.0
    assert pf.median_chat_resolution_minutes == 45.0

    # AI cost: 2 eligible AI turns (Case 1 priced 1.5000, Case 2 unpriced NULL); Case 4 PII-gate-skipped excluded!
    assert pf.ai_cost.priced_ai_turns == 1
    assert pf.ai_cost.unpriced_ai_turns == 1
    assert pf.ai_cost.total_ai_turns == 2
    assert pf.ai_cost.pricing_coverage_pct == 50.0
    assert pf.ai_cost.status == "partial"
    assert pf.ai_cost.total_ai_token_cost_inr == Decimal("1.5000")
    # Cost per verified recovery: 1.5000 / 3 verified recoveries = 0.50
    assert pf.ai_cost.cost_per_verified_recovery_inr == Decimal("0.50")

    # Trends: 4 zero-filled day buckets (Dec 18, 19, 20, 21; Dec 22 excluded by half-open [from_at, to_at)).
    assert len(tr.points) == 4
    by_day = {p.bucket_start.day: p for p in tr.points}
    assert by_day[18].total_ndrs == 1 and by_day[18].verified_recovery_actions == 1
    # Dec 19 Case 2 has BOTH verified recovery & confirmed RTO (independent series!).
    assert by_day[19].total_ndrs == 2 and by_day[19].verified_recovery_actions == 1 and by_day[19].confirmed_rtos == 1 and by_day[19].opted_out == 1
    assert by_day[20].total_ndrs == 1 and by_day[20].verified_recovery_actions == 1
    assert by_day[21].total_ndrs == 1 and by_day[21].verified_recovery_actions == 0

    # Breakdowns: unknown language bucket preserved!
    lang_map = {item.key: item.count for item in br.by_language}
    assert lang_map["unknown"] == 1
    assert lang_map["hinglish"] == 1
    assert br.by_shipment_status.available is False

    # Activity feed: ONLY 3 safe allowlisted live events; ZERO PII, ZERO raw summary, ZERO diff_summary!
    assert ac.pagination.total == 3
    assert len(ac.items) == 3
    event_types = [i.event_type for i in ac.items]
    assert set(event_types) == {"ACTION_SUCCEEDED", "resolve_unknown_action", "single_reminder_queued"}
    serialized = " ".join(i.summary + " " + i.entity_ref for i in ac.items)
    assert "9876543210" not in serialized
    assert "PRIVATE_PII_DO_NOT_LEAK" not in serialized
    assert awb1 in serialized


def test_trends_separate_attempted_at_and_started_at_cohorts(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid_a, tid_b = uuid.uuid4(), uuid.uuid4()
    win = resolve_time_window(
        from_at=datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc),
        to_at=datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc),
    )

    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid_a, name=f"tr-a-{tid_a.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=tid_b, name=f"tr-b-{tid_b.hex[:8]}", is_eval_tenant=False))
            db.flush()

            # 1. Both inside window, DIFFERENT UTC calendar days:
            #    attempted_at on Dec 10 -> total_ndrs[Dec 10] += 1
            #    started_at on Dec 11   -> verified_recovery_actions[Dec 11] += 1
            _s1, n1, c1, _a1 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RESOLVED,
                attempted_at=datetime(2026, 12, 10, 23, 50, tzinfo=timezone.utc),
                started_at=datetime(2026, 12, 11, 0, 10, tzinfo=timezone.utc),
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n1,
                conv_id=c1,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
            )

            # 2. attempted_at INSIDE window (Dec 12), started_at OUTSIDE window (Dec 13 exact to_at):
            #    total_ndrs[Dec 12] += 1, outcomes MUST NOT appear in window!
            _s2, n2, c2, _a2 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RTO_CONFIRMED,
                attempted_at=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
                started_at=datetime(2026, 12, 13, 0, 0, tzinfo=timezone.utc),
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n2,
                conv_id=c2,
                action_type=ActionType.RTO,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
            )

            # 3. started_at INSIDE window (Dec 12), attempted_at OUTSIDE window (Dec 9):
            #    verified_recovery_actions[Dec 12] += 1, total_ndrs MUST NOT include it!
            _s3, n3, c3, _a3 = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RESOLVED,
                attempted_at=datetime(2026, 12, 9, 23, 59, tzinfo=timezone.utc),
                started_at=datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc),
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=n3,
                conv_id=c3,
                action_type=ActionType.PREPAID,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.RECONCILED_FROM_READ,
            )

            # 4. Eval & cross-tenant rows inside window MUST be excluded from both series!
            _se, ne, ce, _ae = _create_case(
                db,
                tenant_id=tid_a,
                state=ConversationStateCode.RESOLVED,
                attempted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                started_at=datetime(2026, 12, 10, 12, 5, tzinfo=timezone.utc),
                is_eval=True,
            )
            _add_action(
                db,
                tenant_id=tid_a,
                ndr_id=ne,
                conv_id=ce,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
            )
            _sb, nb, cb, _ab = _create_case(
                db,
                tenant_id=tid_b,
                state=ConversationStateCode.RESOLVED,
                attempted_at=datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc),
                started_at=datetime(2026, 12, 10, 12, 5, tzinfo=timezone.utc),
            )
            _add_action(
                db,
                tenant_id=tid_b,
                ndr_id=nb,
                conv_id=cb,
                action_type=ActionType.REATTEMPT,
                status=ActionStatus.SUCCEEDED,
                verification_status=ActionVerificationStatus.VERIFIED,
            )

    with pg_session_factory() as db:
        tr = get_trends(db, tenant_id=tid_a, window=win, granularity="day", generated_at=_BASE)

    assert len(tr.points) == 3
    by_day = {p.bucket_start.day: p for p in tr.points}
    assert by_day[10].total_ndrs == 1
    assert by_day[10].verified_recovery_actions == 0
    assert by_day[10].confirmed_rtos == 0

    assert by_day[11].total_ndrs == 0
    assert by_day[11].verified_recovery_actions == 1

    assert by_day[12].total_ndrs == 1
    assert by_day[12].verified_recovery_actions == 1
    assert by_day[12].confirmed_rtos == 0


def test_breakdown_verified_flag_requires_succeeded_and_verified_status(
    pg_session_factory,
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid = uuid.uuid4()
    win = resolve_time_window(
        from_at=datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc),
        to_at=datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc),
    )
    combos = [
        (ActionType.REATTEMPT, ActionStatus.SUCCEEDED, ActionVerificationStatus.VERIFIED, True),
        (
            ActionType.ADDRESS_UPDATE,
            ActionStatus.SUCCEEDED,
            ActionVerificationStatus.RECONCILED_FROM_READ,
            True,
        ),
        (
            ActionType.PREPAID,
            ActionStatus.SUCCEEDED,
            ActionVerificationStatus.MANUALLY_VERIFIED,
            True,
        ),
        (ActionType.REATTEMPT, ActionStatus.FAILED, ActionVerificationStatus.VERIFIED, False),
        (
            ActionType.ADDRESS_UPDATE,
            ActionStatus.UNKNOWN,
            ActionVerificationStatus.VERIFIED,
            False,
        ),
        (ActionType.PREPAID, ActionStatus.SUCCEEDED, ActionVerificationStatus.UNVERIFIED, False),
    ]

    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid, name=f"brk-{tid.hex[:8]}", is_eval_tenant=False))
            db.flush()
            for idx, (atype, astatus, vstatus, _expected) in enumerate(combos):
                _s, n, c, _awb = _create_case(
                    db,
                    tenant_id=tid,
                    state=ConversationStateCode.RESOLVED,
                    started_at=datetime(2026, 12, 15, 10 + idx, 0, tzinfo=timezone.utc),
                )
                _add_action(
                    db,
                    tenant_id=tid,
                    ndr_id=n,
                    conv_id=c,
                    action_type=atype,
                    status=astatus,
                    verification_status=vstatus,
                )

    with pg_session_factory() as db:
        br = get_breakdowns(db, tenant_id=tid, window=win, generated_at=_BASE)

    result_map = {
        (item.action_type, item.status, item.verified): item.count
        for item in br.by_action_outcome
    }
    assert len(result_map) == 6
    assert result_map[(ActionType.REATTEMPT.value, ActionStatus.SUCCEEDED.value, True)] == 1
    assert result_map[(ActionType.ADDRESS_UPDATE.value, ActionStatus.SUCCEEDED.value, True)] == 1
    assert result_map[(ActionType.PREPAID.value, ActionStatus.SUCCEEDED.value, True)] == 1
    assert result_map[(ActionType.REATTEMPT.value, ActionStatus.FAILED.value, False)] == 1
    assert result_map[(ActionType.ADDRESS_UPDATE.value, ActionStatus.UNKNOWN.value, False)] == 1
    assert result_map[(ActionType.PREPAID.value, ActionStatus.SUCCEEDED.value, False)] == 1


def test_ai_turn_source_filtering_and_pricing_statuses(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    win = resolve_time_window(
        from_at=datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc),
        to_at=datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc),
    )

    def _run_case(
        *,
        with_verified_recovery: bool,
        inbound_turns: list[tuple[dict | None, Decimal | None, MessageSenderType]],
        add_outbound_with_cost: bool = False,
    ):
        tid = uuid.uuid4()
        with pg_session_factory() as db:
            with db.begin():
                db.add(Tenant(id=tid, name=f"ai-{tid.hex[:8]}", is_eval_tenant=False))
                db.flush()
                _s, n, c, _awb = _create_case(
                    db,
                    tenant_id=tid,
                    state=ConversationStateCode.RESOLVED,
                    started_at=datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),
                )
                if with_verified_recovery:
                    _add_action(
                        db,
                        tenant_id=tid,
                        ndr_id=n,
                        conv_id=c,
                        action_type=ActionType.REATTEMPT,
                        status=ActionStatus.SUCCEEDED,
                        verification_status=ActionVerificationStatus.VERIFIED,
                    )
                for idx, (meta, cost, sender) in enumerate(inbound_turns):
                    db.add(
                        Message(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            conversation_id=c,
                            sender_type=sender.value,
                            message_purpose=MessagePurpose.INBOUND.value,
                            dispatch_status=None,
                            created_at=datetime(2026, 12, 15, 10, idx + 1, tzinfo=timezone.utc),
                            ai_meta_json=meta,
                            token_cost_inr=cost,
                        )
                    )
                if add_outbound_with_cost:
                    db.add(
                        Message(
                            id=uuid.uuid4(),
                            tenant_id=tid,
                            conversation_id=c,
                            sender_type=MessageSenderType.AI.value,
                            message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                            dispatch_status=DispatchStatus.DISPATCHED.value,
                            created_at=datetime(2026, 12, 15, 10, 30, tzinfo=timezone.utc),
                            ai_meta_json={"provider_outcome": "OK"},
                            token_cost_inr=Decimal("99.0000"),
                        )
                    )
        with pg_session_factory() as db:
            return get_performance_metrics(db, tenant_id=tid, window=win, generated_at=_BASE).ai_cost

    # 1. Complete pricing + excludes outbound AI template & non-customer SYSTEM & PII-skipped rows!
    complete = _run_case(
        with_verified_recovery=True,
        inbound_turns=[
            ({"provider_outcome": "OK"}, Decimal("2.5000"), MessageSenderType.CUSTOMER),
            ({"provider_outcome": "OK"}, Decimal("5.0000"), MessageSenderType.SYSTEM),  # excluded!
            ({"pii_gate_failed_closed": True}, None, MessageSenderType.CUSTOMER),  # excluded!
        ],
        add_outbound_with_cost=True,  # excluded!
    )
    assert complete.status == "complete"
    assert complete.priced_ai_turns == 1
    assert complete.unpriced_ai_turns == 0
    assert complete.total_ai_turns == 1
    assert complete.pricing_coverage_pct == 100.0
    assert complete.total_ai_token_cost_inr == Decimal("2.5000")
    assert complete.cost_per_verified_recovery_inr == Decimal("2.50")

    # 2. Partial pricing -> priced-turn estimate with status="partial" (NOT silently complete or null).
    partial = _run_case(
        with_verified_recovery=True,
        inbound_turns=[
            ({"provider_outcome": "OK"}, Decimal("2.5000"), MessageSenderType.CUSTOMER),
            ({"provider_outcome": "OK"}, None, MessageSenderType.CUSTOMER),
        ],
    )
    assert partial.status == "partial"
    assert partial.priced_ai_turns == 1
    assert partial.unpriced_ai_turns == 1
    assert partial.total_ai_turns == 2
    assert partial.pricing_coverage_pct == 50.0
    assert partial.total_ai_token_cost_inr == Decimal("2.5000")
    assert partial.cost_per_verified_recovery_inr == Decimal("2.50")

    # 3. Unavailable pricing (0 priced, 1 unpriced) -> all cost fields None.
    unavailable = _run_case(
        with_verified_recovery=True,
        inbound_turns=[({"provider_outcome": "OK"}, None, MessageSenderType.CUSTOMER)],
    )
    assert unavailable.status == "unavailable"
    assert unavailable.priced_ai_turns == 0
    assert unavailable.unpriced_ai_turns == 1
    assert unavailable.pricing_coverage_pct == 0.0
    assert unavailable.total_ai_token_cost_inr is None
    assert unavailable.cost_per_verified_recovery_inr is None

    # 4. Zero verified recoveries -> total cost reported, cost_per_verified_recovery_inr is None.
    zero_rec = _run_case(
        with_verified_recovery=False,
        inbound_turns=[
            ({"provider_outcome": "OK"}, Decimal("2.5000"), MessageSenderType.CUSTOMER)
        ],
    )
    assert zero_rec.status == "complete"
    assert zero_rec.total_ai_token_cost_inr == Decimal("2.5000")
    assert zero_rec.cost_per_verified_recovery_inr is None


def test_sender_type_eligibility_for_contact_dispatch_and_response_rate(
    pg_session_factory,
) -> None:
    """Phase 4.3B.2 targeted fix: sender_type eligibility for Contact Rate, latency & Response Rate."""
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid = uuid.uuid4()
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    win = resolve_time_window(
        from_at=datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc),
        to_at=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
        now=_BASE,
    )

    def _msg(db, conv_id, *, sender, purpose, created_at, dispatch_status=None, dispatch_started_at=None):
        db.add(
            Message(
                id=uuid.uuid4(),
                tenant_id=tid,
                conversation_id=conv_id,
                sender_type=sender.value,
                message_purpose=purpose.value,
                dispatch_status=dispatch_status.value if dispatch_status else None,
                created_at=created_at,
                dispatch_started_at=dispatch_started_at,
            )
        )

    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid, name=f"st-{tid.hex[:8]}", is_eval_tenant=False))
            db.flush()

            # Case 1: Decoy dispatched SYSTEM message with eligible outbound purpose (+ inbound CUSTOMER).
            _, _, c1, _ = _create_case(
                db, tenant_id=tid, state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                attempted_at=t0, started_at=t0 + timedelta(minutes=1),
            )
            _msg(db, c1, sender=MessageSenderType.SYSTEM, purpose=MessagePurpose.NORMAL_RECOVERY,
                 dispatch_status=DispatchStatus.DISPATCHED, created_at=t0 + timedelta(minutes=1),
                 dispatch_started_at=t0 + timedelta(minutes=2))
            _msg(db, c1, sender=MessageSenderType.CUSTOMER, purpose=MessagePurpose.INBOUND,
                 created_at=t0 + timedelta(minutes=5))

            # Case 2: Decoy dispatched CUSTOMER message with eligible outbound purpose (+ inbound CUSTOMER).
            _, _, c2, _ = _create_case(
                db, tenant_id=tid, state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                attempted_at=t0, started_at=t0 + timedelta(minutes=1),
            )
            _msg(db, c2, sender=MessageSenderType.CUSTOMER, purpose=MessagePurpose.NORMAL_RECOVERY,
                 dispatch_status=DispatchStatus.DISPATCHED, created_at=t0 + timedelta(minutes=1),
                 dispatch_started_at=t0 + timedelta(minutes=3))
            _msg(db, c2, sender=MessageSenderType.CUSTOMER, purpose=MessagePurpose.INBOUND,
                 created_at=t0 + timedelta(minutes=6))

            # Case 3: Earlier decoy SYSTEM/CUSTOMER dispatches + genuine AI dispatch (+10m)
            #         + decoy INBOUND HUMAN/AI/SYSTEM after dispatch.
            _, _, c3, _ = _create_case(
                db, tenant_id=tid, state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                attempted_at=t0, started_at=t0 + timedelta(minutes=1),
            )
            _msg(db, c3, sender=MessageSenderType.SYSTEM, purpose=MessagePurpose.NORMAL_RECOVERY,
                 dispatch_status=DispatchStatus.DISPATCHED, created_at=t0 + timedelta(minutes=1),
                 dispatch_started_at=t0 + timedelta(minutes=1))
            _msg(db, c3, sender=MessageSenderType.CUSTOMER, purpose=MessagePurpose.NORMAL_RECOVERY,
                 dispatch_status=DispatchStatus.DISPATCHED, created_at=t0 + timedelta(minutes=1),
                 dispatch_started_at=t0 + timedelta(minutes=2))
            _msg(db, c3, sender=MessageSenderType.AI, purpose=MessagePurpose.NORMAL_RECOVERY,
                 dispatch_status=DispatchStatus.DISPATCHED, created_at=t0 + timedelta(minutes=9),
                 dispatch_started_at=t0 + timedelta(minutes=10))
            _msg(db, c3, sender=MessageSenderType.HUMAN, purpose=MessagePurpose.INBOUND,
                 created_at=t0 + timedelta(minutes=12))
            _msg(db, c3, sender=MessageSenderType.AI, purpose=MessagePurpose.INBOUND,
                 created_at=t0 + timedelta(minutes=13))
            _msg(db, c3, sender=MessageSenderType.SYSTEM, purpose=MessagePurpose.INBOUND,
                 created_at=t0 + timedelta(minutes=14))

            # Case 4: Genuine HUMAN outbound recovery (+20m) + decoy INBOUND AI after dispatch.
            _, _, c4, _ = _create_case(
                db, tenant_id=tid, state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                attempted_at=t0, started_at=t0 + timedelta(minutes=1),
            )
            _msg(db, c4, sender=MessageSenderType.HUMAN, purpose=MessagePurpose.HUMAN_REPLY,
                 dispatch_status=DispatchStatus.DISPATCHED, created_at=t0 + timedelta(minutes=19),
                 dispatch_started_at=t0 + timedelta(minutes=20))
            _msg(db, c4, sender=MessageSenderType.AI, purpose=MessagePurpose.INBOUND,
                 created_at=t0 + timedelta(minutes=22))

            # Case 5: Genuine AI REMINDER outbound (+30m) + genuine INBOUND CUSTOMER after dispatch.
            _, _, c5, _ = _create_case(
                db, tenant_id=tid, state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                attempted_at=t0, started_at=t0 + timedelta(minutes=1),
            )
            _msg(db, c5, sender=MessageSenderType.AI, purpose=MessagePurpose.REMINDER,
                 dispatch_status=DispatchStatus.DISPATCHED, created_at=t0 + timedelta(minutes=29),
                 dispatch_started_at=t0 + timedelta(minutes=30))
            _msg(db, c5, sender=MessageSenderType.CUSTOMER, purpose=MessagePurpose.INBOUND,
                 created_at=t0 + timedelta(minutes=35))

    with pg_session_factory() as db:
        perf = get_performance_metrics(db, tenant_id=tid, window=win, generated_at=_BASE)

    # Contact Rate: only Cases 3, 4, 5 (AI/HUMAN) out of 5 NDRs; Cases 1 & 2 (SYSTEM/CUSTOMER) excluded.
    assert perf.contact_rate.numerator == 3
    assert perf.contact_rate.denominator == 5
    assert perf.contact_rate.value == 0.6

    # Response Rate: denominator = Cases 3, 4, 5; numerator = Case 5 only (decoy INBOUND HUMAN/AI/SYSTEM excluded).
    assert perf.response_rate.numerator == 1
    assert perf.response_rate.denominator == 3
    assert perf.response_rate.value == 0.3333

    # First dispatch latency: average of 10, 20, 30 min (decoys at 1, 2, 3 min ignored).
    assert perf.avg_time_to_dispatch_initiation_minutes == 20.0

