"""SQL GROUP BY distribution queries for dashboard breakdown panels (Phase 4.3B.1)."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.models.action import ActionRequest
from app.schemas.analytics import (
    ActionOutcomeBreakdownItem,
    AnalyticsWindow,
    BreakdownItem,
    BreakdownResponse,
    UnavailableBreakdown,
)
from app.services.analytics.window import (
    TimeWindow,
    action_is_verified_expr,
    build_live_cohort_cte,
)


def get_breakdowns(
    session: Session,
    *,
    tenant_id: UUID,
    window: TimeWindow,
    generated_at: datetime | None = None,
) -> BreakdownResponse:
    """Compute reason, detected_language, conversation_state & action_outcome breakdowns."""
    now = generated_at or datetime.now(timezone.utc)
    cohort = build_live_cohort_cte(tenant_id=tenant_id, window=window, name="breakdown_cohort")

    reason_key = func.coalesce(func.nullif(func.btrim(cohort.c.reason_code), ""), "UNKNOWN")
    by_reason = [
        BreakdownItem(key=str(r.key), count=int(r.cnt))
        for r in session.execute(
            select(reason_key.label("key"), func.count().label("cnt"))
            .group_by(reason_key)
            .order_by(func.count().desc(), reason_key.asc())
        ).all()
    ]

    lang_key = func.coalesce(
        func.lower(func.nullif(func.btrim(cohort.c.detected_language), "")),
        "unknown",
    )
    by_language = [
        BreakdownItem(key=str(r.key), count=int(r.cnt))
        for r in session.execute(
            select(lang_key.label("key"), func.count().label("cnt"))
            .group_by(lang_key)
            .order_by(func.count().desc(), lang_key.asc())
        ).all()
    ]

    by_state = [
        BreakdownItem(key=str(r.state), count=int(r.cnt))
        for r in session.execute(
            select(cohort.c.state, func.count().label("cnt"))
            .group_by(cohort.c.state)
            .order_by(func.count().desc(), cohort.c.state.asc())
        ).all()
    ]

    # Verified strictly requires BOTH status == SUCCEEDED AND verification_status IN VERIFIED_ACTION_STATUSES.
    verified_flag = case(
        (action_is_verified_expr(ActionRequest), True),
        else_=False,
    )
    by_action = [
        ActionOutcomeBreakdownItem(
            action_type=str(r.action_type),
            status=str(r.status),
            verified=bool(r.verified),
            count=int(r.cnt),
        )
        for r in session.execute(
            select(
                ActionRequest.action_type,
                ActionRequest.status,
                verified_flag.label("verified"),
                func.count(ActionRequest.id).label("cnt"),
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
            .group_by(ActionRequest.action_type, ActionRequest.status, verified_flag)
            .order_by(
                func.count(ActionRequest.id).desc(),
                ActionRequest.action_type.asc(),
                ActionRequest.status.asc(),
            )
        ).all()
    ]

    return BreakdownResponse(
        generated_at=now,
        window=AnalyticsWindow(from_at=window.from_at, to_at=window.to_at),
        by_reason=by_reason,
        by_language=by_language,
        by_conversation_state=by_state,
        by_action_outcome=by_action,
        by_shipment_status=UnavailableBreakdown(
            available=False,
            reason="tms_delivery_status_not_persisted",
            items=[],
        ),
    )
