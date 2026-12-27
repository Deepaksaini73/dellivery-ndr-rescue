"""Zero-filled PostgreSQL trend aggregation queries (Phase 4.3B.1)."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, case, distinct, func, select, text
from sqlalchemy.orm import Session

from app.models.action import ActionRequest
from app.models.conversation import Conversation
from app.models.enums import ActionType, ConversationStateCode
from app.models.shipment import NdrEvent
from app.schemas.analytics import (
    AnalyticsWindow,
    TrendGranularity,
    TrendPoint,
    TrendsResponse,
)
from app.services.analytics.window import (
    RECOVERY_ACTION_TYPES,
    TimeWindow,
    action_is_verified_expr,
    build_live_cohort_cte,
)


def get_trends(
    session: Session,
    *,
    tenant_id: UUID,
    window: TimeWindow,
    granularity: TrendGranularity = "day",
    generated_at: datetime | None = None,
) -> TrendsResponse:
    """Return zero-filled UTC day/week buckets for grouped bar charts.

    Two intentionally separate cohorts per Phase 4.3A v2.1:
      - ``total_ndrs``: anchored on ``ndr_events.attempted_at`` in ``[from_at, to_at)``,
        requiring a tenant-matched live conversation (``is_eval = false``).
      - ``verified_recovery_actions``, ``confirmed_rtos``, ``opted_out``: anchored on
        ``conversations.started_at`` in ``[from_at, to_at)`` via ``build_live_cohort_cte()``.

    Series are independent (not mutually exclusive) because one NDR can hold
    multiple action types during its lifecycle.
    """
    if granularity not in ("day", "week"):
        raise ValueError("granularity must be 'day' or 'week'.")

    now = generated_at or datetime.now(timezone.utc)
    step = "1 day" if granularity == "day" else "1 week"

    # Explicitly truncate in UTC so buckets never shift with the PostgreSQL server's TimeZone (e.g. IST +05:30).
    buckets = (
        select(
            func.generate_series(
                func.date_trunc(granularity, window.from_at, "UTC"),
                func.date_trunc(granularity, window.to_at, "UTC"),
                text(f"interval '{step}'"),
            ).label("bucket_start")
        ).cte("buckets")
    )

    # 1. Pure NDR volume cohort anchored on ndr_events.attempted_at (live conversations only).
    ndr_bucket = func.date_trunc(granularity, NdrEvent.attempted_at, "UTC")
    ndr_agg = (
        select(
            ndr_bucket.label("bucket_start"),
            func.count(distinct(NdrEvent.id)).label("total_ndrs"),
        )
        .select_from(NdrEvent)
        .join(
            Conversation,
            and_(
                Conversation.tenant_id == NdrEvent.tenant_id,
                Conversation.ndr_event_id == NdrEvent.id,
                Conversation.is_eval.is_(False),
            ),
        )
        .where(
            NdrEvent.tenant_id == tenant_id,
            NdrEvent.attempted_at >= window.from_at,
            NdrEvent.attempted_at < window.to_at,
        )
        .group_by(ndr_bucket)
        .cte("ndr_agg")
    )

    # 2. Conversation/action outcome cohort anchored on conversations.started_at.
    cohort = build_live_cohort_cte(tenant_id=tenant_id, window=window, name="trend_conv_cohort")
    conv_bucket = func.date_trunc(granularity, cohort.c.started_at, "UTC")
    conv_agg = (
        select(
            conv_bucket.label("bucket_start"),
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
        .group_by(conv_bucket)
        .cte("conv_agg")
    )

    is_verified_succeeded = action_is_verified_expr(ActionRequest)
    act_agg = (
        select(
            conv_bucket.label("bucket_start"),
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
            ).label("verified_recovery_actions"),
            func.count(
                distinct(
                    case(
                        (
                            and_(
                                ActionRequest.action_type == ActionType.RTO.value,
                                is_verified_succeeded,
                            ),
                            cohort.c.ndr_event_id,
                        )
                    )
                )
            ).label("confirmed_rtos"),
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
        .group_by(conv_bucket)
        .cte("act_agg")
    )

    rows = list(
        session.execute(
            select(
                buckets.c.bucket_start,
                func.coalesce(ndr_agg.c.total_ndrs, 0).label("total_ndrs"),
                func.coalesce(act_agg.c.verified_recovery_actions, 0).label(
                    "verified_recovery_actions"
                ),
                func.coalesce(act_agg.c.confirmed_rtos, 0).label("confirmed_rtos"),
                func.coalesce(conv_agg.c.opted_out, 0).label("opted_out"),
            )
            .select_from(buckets)
            .outerjoin(ndr_agg, ndr_agg.c.bucket_start == buckets.c.bucket_start)
            .outerjoin(conv_agg, conv_agg.c.bucket_start == buckets.c.bucket_start)
            .outerjoin(act_agg, act_agg.c.bucket_start == buckets.c.bucket_start)
            .order_by(buckets.c.bucket_start.asc())
        ).all()
    )

    points = [
        TrendPoint(
            bucket_start=r.bucket_start.astimezone(timezone.utc),
            total_ndrs=int(r.total_ndrs),
            verified_recovery_actions=int(r.verified_recovery_actions),
            confirmed_rtos=int(r.confirmed_rtos),
            opted_out=int(r.opted_out),
        )
        for r in rows
        if r.bucket_start.astimezone(timezone.utc) < window.to_at
    ]

    return TrendsResponse(
        generated_at=now,
        window=AnalyticsWindow(from_at=window.from_at, to_at=window.to_at),
        granularity=granularity,
        points=points,
    )
