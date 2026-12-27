"""Canonical SQL overview, performance, latency, and AI-cost analytics (Phase 4.3B.1).

Every query:
    - Runs pure PostgreSQL aggregations (zero full-table Python loads, zero N+1).
    - Filters strictly by ``tenant_id`` and ``conversations.is_eval = false``.
    - Uses half-open UTC ``[from_at, to_at)`` via ``build_live_cohort_cte()``.
    - Never silently substitutes ``0.0`` when a denominator is ``0`` (returns ``None``).
    - Never silently treats unpriced AI turns (``token_cost_inr IS NULL``) as zero.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import and_, case, distinct, exists, func, or_, select
from sqlalchemy.orm import Session

from app.models.action import ActionRequest
from app.models.conversation import Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
)
from app.schemas.analytics import (
    AICostMetrics,
    AnalyticsWindow,
    OverviewMetricsResponse,
    PerformanceMetricsResponse,
    RatioMetric,
)
from app.services.analytics.window import (
    ACTIVE_AI_STATES,
    OPEN_CONVERSATION_STATES,
    RECOVERY_ACTION_TYPES,
    RECOVERY_OUTREACH_PURPOSES,
    TERMINAL_CONVERSATION_STATES,
    VERIFIED_ACTION_STATUSES,
    TimeWindow,
    build_live_cohort_cte,
)

COST_TARGET_INR = Decimal("10.00")

# Eligible outbound recovery outreach sender types (excludes SYSTEM and CUSTOMER).
_RECOVERY_OUTREACH_SENDER_TYPES: tuple[str, ...] = (
    MessageSenderType.AI.value,
    MessageSenderType.HUMAN.value,
)

PERFORMANCE_DISCLOSURES: list[str] = [
    "Verified Recovery Action Rate (terminal cases) reflects verified TMS recovery instructions inside the eligible terminal conversation cohort, not physical doorstep delivery confirmation.",
    "Resolution time reflects conversation-to-action duration (conversations.resolved_at - started_at), not physical delivery time.",
    "avg_time_to_dispatch_initiation_minutes measures ndr_events.attempted_at to first eligible messages.dispatch_started_at where dispatch_status='DISPATCHED' — not confirmed WhatsApp delivery or customer receipt.",
    "Contact Rate includes NORMAL_RECOVERY, REMINDER, and HUMAN_REPLY with dispatch_status='DISPATCHED' (excludes OPT_OUT_CONFIRMATION and SYSTEM_NOTICE).",
    "AI cost covers messages.token_cost_inr only (reported/estimated LLM token cost); excludes WhatsApp/messaging provider and infrastructure costs.",
]


def _ratio(
    numerator: int,
    denominator: int,
    *,
    definition: str,
    scope: str | None = None,
) -> RatioMetric:
    return RatioMetric(
        value=(round(numerator / denominator, 4) if denominator > 0 else None),
        numerator=numerator,
        denominator=denominator,
        denominator_definition=definition,
        scope=scope,
    )


def get_overview_metrics(
    session: Session,
    *,
    tenant_id: UUID,
    window: TimeWindow,
    generated_at: datetime | None = None,
) -> OverviewMetricsResponse:
    """Compute canonical KPI summary counts via bounded SQL aggregates."""
    now = generated_at or datetime.now(timezone.utc)
    cohort = build_live_cohort_cte(tenant_id=tenant_id, window=window, name="overview_cohort")

    # 1. Conversation lifecycle counts (single SQL pass over cohort).
    conv_row = session.execute(
        select(
            func.count(distinct(cohort.c.ndr_event_id)).label("total_ndrs"),
            func.count(
                distinct(case((cohort.c.state.in_(OPEN_CONVERSATION_STATES), cohort.c.ndr_event_id)))
            ).label("open_cases"),
            func.count(
                distinct(case((cohort.c.state.in_(ACTIVE_AI_STATES), cohort.c.ndr_event_id)))
            ).label("active_ai_cases"),
            func.count(
                distinct(
                    case(
                        (
                            cohort.c.state == ConversationStateCode.HUMAN_HANDOFF.value,
                            cohort.c.ndr_event_id,
                        )
                    )
                )
            ).label("human_handoff_queue"),
            func.count(
                distinct(
                    case((cohort.c.state.in_(TERMINAL_CONVERSATION_STATES), cohort.c.ndr_event_id))
                )
            ).label("closed_cases"),
            func.count(
                distinct(
                    case(
                        (
                            cohort.c.state == ConversationStateCode.OPTED_OUT.value,
                            cohort.c.ndr_event_id,
                        )
                    )
                )
            ).label("opted_out"),
        )
    ).one()

    # 2. Current action counts strictly scoped to the live cohort & tenant (single SQL pass).
    is_verified_succeeded = and_(
        ActionRequest.status == ActionStatus.SUCCEEDED.value,
        ActionRequest.verification_status.in_(VERIFIED_ACTION_STATUSES),
    )
    act_row = session.execute(
        select(
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                ActionRequest.action_type.in_(RECOVERY_ACTION_TYPES),
                                is_verified_succeeded,
                            ),
                            ActionRequest.ndr_event_id,
                        )
                    )
                )
            ).label("verified_recovery_actions"),
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                ActionRequest.action_type == ActionType.RTO.value,
                                is_verified_succeeded,
                            ),
                            ActionRequest.ndr_event_id,
                        )
                    )
                )
            ).label("confirmed_rtos"),
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                ActionRequest.action_type == ActionType.REATTEMPT.value,
                                ActionRequest.status == ActionStatus.FAILED.value,
                            ),
                            ActionRequest.ndr_event_id,
                        )
                    )
                )
            ).label("failed_reattempt_writes"),
            func.count(
                case((ActionRequest.status == ActionStatus.UNKNOWN.value, ActionRequest.id))
            ).label("unknown_actions"),
        )
        .select_from(ActionRequest)
        .join(
            cohort,
            and_(
                ActionRequest.tenant_id == cohort.c.tenant_id,
                ActionRequest.ndr_event_id == cohort.c.ndr_event_id,
                ActionRequest.conversation_id == cohort.c.conversation_id,
            ),
        )
        .where(
            ActionRequest.tenant_id == tenant_id,
            ActionRequest.is_current.is_(True),
        )
    ).one()

    return OverviewMetricsResponse(
        generated_at=now,
        window=AnalyticsWindow(from_at=window.from_at, to_at=window.to_at),
        total_ndrs=int(conv_row.total_ndrs or 0),
        open_cases=int(conv_row.open_cases or 0),
        active_ai_cases=int(conv_row.active_ai_cases or 0),
        human_handoff_queue=int(conv_row.human_handoff_queue or 0),
        closed_cases=int(conv_row.closed_cases or 0),
        verified_recovery_actions=int(act_row.verified_recovery_actions or 0),
        confirmed_rtos=int(act_row.confirmed_rtos or 0),
        failed_reattempt_writes=int(act_row.failed_reattempt_writes or 0),
        unknown_actions=int(act_row.unknown_actions or 0),
        opted_out=int(conv_row.opted_out or 0),
        physical_deliveries_confirmed=None,
    )


def get_performance_metrics(
    session: Session,
    *,
    tenant_id: UUID,
    window: TimeWindow,
    generated_at: datetime | None = None,
) -> PerformanceMetricsResponse:
    """Compute canonical terminal recovery, reattempt, contact, response, latency & AI cost."""
    now = generated_at or datetime.now(timezone.utc)
    cohort = build_live_cohort_cte(tenant_id=tenant_id, window=window, name="perf_cohort")

    # 1. Cohort counts + chat resolution time (AVG + median via PostgreSQL percentile_cont).
    res_seconds = func.extract("epoch", cohort.c.resolved_at - cohort.c.started_at)
    res_minutes = case(
        (and_(cohort.c.resolved_at.is_not(None), res_seconds >= 0), res_seconds / 60.0),
        else_=None,
    )
    base_row = session.execute(
        select(
            func.count(distinct(cohort.c.ndr_event_id)).label("total_ndrs"),
            func.count(
                distinct(
                    case((cohort.c.state.in_(TERMINAL_CONVERSATION_STATES), cohort.c.ndr_event_id))
                )
            ).label("eligible_terminal_ndrs"),
            func.avg(res_minutes).label("avg_res_min"),
            func.percentile_cont(0.5).within_group(res_minutes).label("median_res_min"),
        )
    ).one()

    total_ndrs = int(base_row.total_ndrs or 0)
    eligible_terminal_ndrs = int(base_row.eligible_terminal_ndrs or 0)

    # 2. Action-level numerators & denominators strictly inside the live cohort.
    is_verified_succeeded = and_(
        ActionRequest.status == ActionStatus.SUCCEEDED.value,
        ActionRequest.verification_status.in_(VERIFIED_ACTION_STATUSES),
    )
    act_row = session.execute(
        select(
            # Verified Recovery Action Rate numerator: MUST ALSO be in terminal cohort!
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                cohort.c.state.in_(TERMINAL_CONVERSATION_STATES),
                                ActionRequest.action_type.in_(RECOVERY_ACTION_TYPES),
                                is_verified_succeeded,
                            ),
                            cohort.c.ndr_event_id,
                        )
                    )
                )
            ).label("terminal_verified_recovery_ndrs"),
            # Independent KPI for AI cost-per-verified-recovery denominator.
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                ActionRequest.action_type.in_(RECOVERY_ACTION_TYPES),
                                is_verified_succeeded,
                            ),
                            cohort.c.ndr_event_id,
                        )
                    )
                )
            ).label("all_verified_recovery_ndrs"),
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                ActionRequest.action_type == ActionType.REATTEMPT.value,
                                is_verified_succeeded,
                            ),
                            ActionRequest.ndr_event_id,
                        )
                    )
                )
            ).label("verified_reattempts"),
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                ActionRequest.action_type == ActionType.REATTEMPT.value,
                                ActionRequest.status == ActionStatus.FAILED.value,
                            ),
                            ActionRequest.ndr_event_id,
                        )
                    )
                )
            ).label("failed_reattempts"),
        )
        .select_from(ActionRequest)
        .join(
            cohort,
            and_(
                ActionRequest.tenant_id == cohort.c.tenant_id,
                ActionRequest.ndr_event_id == cohort.c.ndr_event_id,
                ActionRequest.conversation_id == cohort.c.conversation_id,
            ),
        )
        .where(
            ActionRequest.tenant_id == tenant_id,
            ActionRequest.is_current.is_(True),
        )
    ).one()

    terminal_verified = int(act_row.terminal_verified_recovery_ndrs or 0)
    all_verified = int(act_row.all_verified_recovery_ndrs or 0)
    verified_reattempts = int(act_row.verified_reattempts or 0)
    failed_reattempts = int(act_row.failed_reattempts or 0)

    # 3. Contact Rate (all eligible DISPATCHED AI/HUMAN recovery outreach; excludes OPT_OUT_CONFIRMATION/SYSTEM_NOTICE and SYSTEM/CUSTOMER senders).
    dispatched_recovery_convs = int(
        session.execute(
            select(func.count(distinct(cohort.c.ndr_event_id)))
            .select_from(cohort)
            .where(
                exists(
                    select(1).where(
                        Message.tenant_id == tenant_id,
                        Message.conversation_id == cohort.c.conversation_id,
                        Message.message_purpose.in_(RECOVERY_OUTREACH_PURPOSES),
                        Message.sender_type.in_(_RECOVERY_OUTREACH_SENDER_TYPES),
                        Message.dispatch_status == DispatchStatus.DISPATCHED.value,
                    )
                )
            )
        ).scalar()
        or 0
    )

    # 4. Response Rate & avg_time_to_dispatch_initiation_minutes (independent cohort requiring dispatch_started_at IS NOT NULL).
    first_dispatch_cte = (
        select(
            cohort.c.conversation_id.label("conversation_id"),
            cohort.c.ndr_event_id.label("ndr_event_id"),
            cohort.c.attempted_at.label("attempted_at"),
            func.min(Message.dispatch_started_at).label("first_dispatch_started_at"),
        )
        .select_from(cohort)
        .join(
            Message,
            and_(
                Message.tenant_id == tenant_id,
                Message.conversation_id == cohort.c.conversation_id,
                Message.message_purpose.in_(RECOVERY_OUTREACH_PURPOSES),
                Message.sender_type.in_(_RECOVERY_OUTREACH_SENDER_TYPES),
                Message.dispatch_status == DispatchStatus.DISPATCHED.value,
                Message.dispatch_started_at.is_not(None),
            ),
        )
        .group_by(cohort.c.conversation_id, cohort.c.ndr_event_id, cohort.c.attempted_at)
        .cte("first_dispatch")
    )

    dispatch_seconds = func.extract(
        "epoch", first_dispatch_cte.c.first_dispatch_started_at - first_dispatch_cte.c.attempted_at
    )
    dispatch_minutes_non_neg = case(
        (dispatch_seconds >= 0, dispatch_seconds / 60.0),
        else_=None,
    )
    has_post_dispatch_inbound = exists(
        select(1).where(
            Message.tenant_id == tenant_id,
            Message.conversation_id == first_dispatch_cte.c.conversation_id,
            Message.message_purpose == MessagePurpose.INBOUND.value,
            Message.sender_type == MessageSenderType.CUSTOMER.value,
            Message.created_at > first_dispatch_cte.c.first_dispatch_started_at,
        )
    )
    resp_row = session.execute(
        select(
            func.count(distinct(first_dispatch_cte.c.ndr_event_id)).label(
                "eligible_response_conversations"
            ),
            func.count(
                distinct(
                    case((has_post_dispatch_inbound, first_dispatch_cte.c.ndr_event_id))
                )
            ).label("responded_after_dispatch_conversations"),
            func.avg(dispatch_minutes_non_neg).label("avg_dispatch_init_min"),
        )
    ).one()

    eligible_resp_convs = int(resp_row.eligible_response_conversations or 0)
    responded_after = int(resp_row.responded_after_dispatch_conversations or 0)
    avg_dispatch_min = (
        round(float(resp_row.avg_dispatch_init_min), 2)
        if resp_row.avg_dispatch_init_min is not None
        else None
    )

    # 5. AI cost & explicit pricing coverage.
    # Source inspection (`orchestrator.py:961-962`): AI extraction stores `ai_meta_json`
    # (with `"provider_outcome"` when the extractor ran) and `token_cost_inr` strictly on
    # INBOUND CUSTOMER message rows — NOT on outbound AI templates or non-customer rows.
    is_eligible_ai_turn = and_(
        Message.message_purpose == MessagePurpose.INBOUND.value,
        Message.sender_type == MessageSenderType.CUSTOMER.value,
        or_(
            and_(
                Message.ai_meta_json.is_not(None),
                Message.ai_meta_json.has_key("provider_outcome"),
            ),
            Message.token_cost_inr.is_not(None),
        ),
    )
    cost_row = session.execute(
        select(
            func.count(case((Message.token_cost_inr.is_not(None), Message.id))).label(
                "priced_ai_turns"
            ),
            func.count(case((Message.token_cost_inr.is_(None), Message.id))).label(
                "unpriced_ai_turns"
            ),
            func.sum(Message.token_cost_inr).label("total_cost"),
        )
        .select_from(Message)
        .join(
            cohort,
            and_(
                Message.tenant_id == cohort.c.tenant_id,
                Message.conversation_id == cohort.c.conversation_id,
            ),
        )
        .where(
            Message.tenant_id == tenant_id,
            is_eligible_ai_turn,
        )
    ).one()

    priced_turns = int(cost_row.priced_ai_turns or 0)
    unpriced_turns = int(cost_row.unpriced_ai_turns or 0)
    total_ai_turns = priced_turns + unpriced_turns
    coverage_pct = (
        round((priced_turns / total_ai_turns) * 100.0, 2) if total_ai_turns > 0 else None
    )
    if priced_turns == 0:
        cost_status = "unavailable"
        total_cost: Decimal | None = None
        cost_per_recovery: Decimal | None = None
    else:
        total_cost = Decimal(str(cost_row.total_cost)).quantize(Decimal("0.0001"))
        cost_status = "partial" if unpriced_turns > 0 else "complete"
        cost_per_recovery = (
            (total_cost / Decimal(all_verified)).quantize(Decimal("0.01"))
            if all_verified > 0
            else None
        )

    return PerformanceMetricsResponse(
        generated_at=now,
        window=AnalyticsWindow(from_at=window.from_at, to_at=window.to_at),
        verified_recovery_action_rate_terminal=_ratio(
            terminal_verified,
            eligible_terminal_ndrs,
            definition="eligible_terminal_ndrs",
            scope="verified_recovery_actions_in_terminal_cohort",
        ),
        reattempt_action_success_rate=_ratio(
            verified_reattempts,
            verified_reattempts + failed_reattempts,
            definition="completed_reattempt_actions_excluding_unknown",
            scope="tms_reattempt_action_level",
        ),
        contact_rate=_ratio(
            dispatched_recovery_convs,
            total_ndrs,
            definition="total_ndrs",
            scope="all_dispatched_recovery_outreach",
        ),
        response_rate=_ratio(
            responded_after,
            eligible_resp_convs,
            definition="eligible_response_conversations",
            scope="inbound_after_first_dispatch",
        ),
        avg_chat_resolution_minutes=(
            round(float(base_row.avg_res_min), 2) if base_row.avg_res_min is not None else None
        ),
        median_chat_resolution_minutes=(
            round(float(base_row.median_res_min), 2)
            if base_row.median_res_min is not None
            else None
        ),
        avg_time_to_dispatch_initiation_minutes=avg_dispatch_min,
        avg_time_to_dispatch_initiation_unavailable_reason=(
            None
            if avg_dispatch_min is not None
            else "no_dispatched_messages_with_dispatch_started_at"
        ),
        ai_cost=AICostMetrics(
            total_ai_token_cost_inr=total_cost,
            cost_per_verified_recovery_inr=cost_per_recovery,
            cost_target_inr=COST_TARGET_INR,
            priced_ai_turns=priced_turns,
            unpriced_ai_turns=unpriced_turns,
            total_ai_turns=total_ai_turns,
            pricing_coverage_pct=coverage_pct,
            status=cost_status,
        ),
        disclosures=list(PERFORMANCE_DISCLOSURES),
    )


def get_current_action_failure_rate(
    session: Session,
    *,
    tenant_id: UUID,
    window: TimeWindow,
) -> float:
    """Compute legacy failed_tms_action_rate strictly from current actions in the live cohort."""
    cohort = build_live_cohort_cte(tenant_id=tenant_id, window=window, name="fail_rate_cohort")
    row = session.execute(
        select(
            func.count(ActionRequest.id).label("total_actions"),
            func.count(
                case((ActionRequest.status == ActionStatus.FAILED.value, ActionRequest.id))
            ).label("failed_actions"),
        )
        .select_from(ActionRequest)
        .join(
            cohort,
            and_(
                ActionRequest.tenant_id == cohort.c.tenant_id,
                ActionRequest.ndr_event_id == cohort.c.ndr_event_id,
                ActionRequest.conversation_id == cohort.c.conversation_id,
            ),
        )
        .where(
            ActionRequest.tenant_id == tenant_id,
            ActionRequest.is_current.is_(True),
        )
    ).one()
    total = int(row.total_actions or 0)
    failed = int(row.failed_actions or 0)
    return round(failed / total, 4) if total > 0 else 0.0
