"""Authenticated, tenant-isolated Operations Dashboard analytics APIs (Phase 3.5 + 4.3B.2).

Routes (all read-only, ``require_permission(Permission.VIEW_METRICS)``, ``Cache-Control: private, no-store``):
    - GET /api/v1/metrics              (legacy DashboardMetricsResponse backed by canonical helpers)
    - GET /api/v1/metrics/overview     (OverviewMetricsResponse)
    - GET /api/v1/metrics/performance  (PerformanceMetricsResponse)
    - GET /api/v1/metrics/trends       (TrendsResponse, granularity=day|week)
    - GET /api/v1/metrics/breakdown    (BreakdownResponse)
    - GET /api/v1/metrics/activity     (ActivityFeedResponse, allowlisted PII-free feed)

Security invariants:
    - Never accepts ``tenant_id`` from query or body; strictly uses ``principal.tenant_id``.
    - Excludes ``conversations.is_eval = true`` via canonical analytics services.
    - Never duplicates metric formulas inside route handlers.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import OperatorPrincipal, Permission, require_permission
from app.core.exceptions import AppError
from app.schemas.analytics import (
    ActivityCategory,
    ActivityFeedResponse,
    BreakdownResponse,
    OverviewMetricsResponse,
    PerformanceMetricsResponse,
    TrendGranularity,
    TrendsResponse,
)
from app.schemas.dashboard import (
    ClientTargetProgress,
    DashboardMetricsResponse,
    OperationalRates,
)
from app.services.analytics import (
    TimeWindow,
    get_activity_feed,
    get_breakdowns,
    get_current_action_failure_rate,
    get_overview_metrics,
    get_performance_metrics,
    get_trends,
    resolve_time_window,
)

router = APIRouter(prefix="/metrics", tags=["metrics"])

_NO_STORE_CACHE = "private, no-store"


def _set_no_store(response: Response) -> None:
    response.headers["Cache-Control"] = _NO_STORE_CACHE


def _parse_window(
    from_at: datetime | None,
    to_at: datetime | None,
    *,
    now: datetime,
) -> TimeWindow:
    try:
        return resolve_time_window(from_at=from_at, to_at=to_at, now=now)
    except ValueError as exc:
        msg = str(exc)
        code = "date_range_too_large" if "90 days" in msg else "invalid_date_window"
        raise AppError(msg, code=code, status_code=status.HTTP_422_UNPROCESSABLE_ENTITY) from exc


@router.get("", response_model=DashboardMetricsResponse)
async def get_metrics(
    response: Response,
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_METRICS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> DashboardMetricsResponse:
    """Legacy summary endpoint preserving ``DashboardMetricsResponse`` via canonical helpers.

    Legacy field mappings (for compatibility without contradictory formulas):
        - ``rescued_shipments`` -> verified recovery actions (NOT physical doorstep delivery).
        - ``avg_first_contact_minutes`` -> dispatch initiation time (NOT WhatsApp receipt).
        - ``rto_confirmed`` -> current successful verified RTO action.
        - ``recovery_rate`` -> terminal-cohort Verified Recovery Action Rate (``0.0`` when null
          due to non-nullable legacy float contract).
    """
    _set_no_store(response)
    now = datetime.now(timezone.utc)
    window = resolve_time_window(now=now)
    tid = principal.tenant_id

    with session_factory() as session:
        overview = get_overview_metrics(session, tenant_id=tid, window=window, generated_at=now)
        performance = get_performance_metrics(
            session, tenant_id=tid, window=window, generated_at=now
        )
        failed_tms_action_rate = get_current_action_failure_rate(
            session, tenant_id=tid, window=window
        )

    total = overview.total_ndrs
    denom = total or 1
    return DashboardMetricsResponse(
        generated_at=now,
        total_ndrs=total,
        active_conversations=overview.active_ai_cases,
        rescued_shipments=overview.verified_recovery_actions,
        rto_confirmed=overview.confirmed_rtos,
        opted_out=overview.opted_out,
        human_handoff_queue=overview.human_handoff_queue,
        client_targets=ClientTargetProgress(
            avg_first_contact_minutes=performance.avg_time_to_dispatch_initiation_minutes,
            pilot_rto_rate=(round(overview.confirmed_rtos / total, 4) if total > 0 else None),
            reattempt_success_rate=performance.reattempt_action_success_rate.value,
            median_resolution_minutes=performance.median_chat_resolution_minutes,
            cost_per_rescued_shipment_inr=performance.ai_cost.cost_per_verified_recovery_inr,
            cost_target_inr=performance.ai_cost.cost_target_inr,
        ),
        operational_rates=OperationalRates(
            contact_rate=performance.contact_rate.value or 0.0,
            response_rate=performance.response_rate.value or 0.0,
            recovery_rate=performance.verified_recovery_action_rate_terminal.value or 0.0,
            human_handoff_rate=(round(overview.human_handoff_queue / denom, 4) if total > 0 else 0.0),
            opt_out_rate=(round(overview.opted_out / denom, 4) if total > 0 else 0.0),
            failed_tms_action_rate=failed_tms_action_rate,
        ),
    )


@router.get("/overview", response_model=OverviewMetricsResponse)
async def get_metrics_overview(
    response: Response,
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_METRICS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> OverviewMetricsResponse:
    _set_no_store(response)
    now = datetime.now(timezone.utc)
    window = _parse_window(from_at, to_at, now=now)
    with session_factory() as session:
        return get_overview_metrics(
            session, tenant_id=principal.tenant_id, window=window, generated_at=now
        )


@router.get("/performance", response_model=PerformanceMetricsResponse)
async def get_metrics_performance(
    response: Response,
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_METRICS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> PerformanceMetricsResponse:
    _set_no_store(response)
    now = datetime.now(timezone.utc)
    window = _parse_window(from_at, to_at, now=now)
    with session_factory() as session:
        return get_performance_metrics(
            session, tenant_id=principal.tenant_id, window=window, generated_at=now
        )


@router.get("/trends", response_model=TrendsResponse)
async def get_metrics_trends(
    response: Response,
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    granularity: TrendGranularity = Query(default="day"),
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_METRICS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> TrendsResponse:
    _set_no_store(response)
    now = datetime.now(timezone.utc)
    window = _parse_window(from_at, to_at, now=now)
    with session_factory() as session:
        return get_trends(
            session,
            tenant_id=principal.tenant_id,
            window=window,
            granularity=granularity,
            generated_at=now,
        )


@router.get("/breakdown", response_model=BreakdownResponse)
async def get_metrics_breakdown(
    response: Response,
    from_at: datetime | None = Query(default=None),
    to_at: datetime | None = Query(default=None),
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_METRICS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> BreakdownResponse:
    _set_no_store(response)
    now = datetime.now(timezone.utc)
    window = _parse_window(from_at, to_at, now=now)
    with session_factory() as session:
        return get_breakdowns(
            session, tenant_id=principal.tenant_id, window=window, generated_at=now
        )


@router.get("/activity", response_model=ActivityFeedResponse)
async def get_metrics_activity(
    response: Response,
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=50),
    category: ActivityCategory = Query(default="all"),
    principal: OperatorPrincipal = Depends(require_permission(Permission.VIEW_METRICS)),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
) -> ActivityFeedResponse:
    _set_no_store(response)
    with session_factory() as session:
        return get_activity_feed(
            session,
            tenant_id=principal.tenant_id,
            page=page,
            per_page=per_page,
            category=category,
        )
