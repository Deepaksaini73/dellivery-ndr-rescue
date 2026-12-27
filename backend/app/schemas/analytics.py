"""Strict Pydantic v2 response contracts for Phase 4.3B.1 analytics foundation.

Security invariants:
    - Every schema inherits ``SafeResponseModel`` (never leaks undeclared fields).
    - Zero PII, zero raw conversation text, zero action payloads, zero diff_summary.
    - Nullable rates return ``None`` when denominator is 0 (never fabricated ``0.0``).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.common import PaginationMeta, SafeResponseModel

CostStatus = Literal["complete", "partial", "unavailable"]
TrendGranularity = Literal["day", "week"]
ActivityCategory = Literal["all", "ndr", "action", "handoff", "opt_out", "operator"]


class AnalyticsWindow(SafeResponseModel):
    """Normalized UTC half-open window ``[from_at, to_at)``."""

    from_at: datetime
    to_at: datetime


class RatioMetric(SafeResponseModel):
    """Transparent ratio carrying explicit numerator, denominator, and scope."""

    value: float | None = Field(default=None, ge=0.0, le=1.0)
    numerator: int = Field(ge=0)
    denominator: int = Field(ge=0)
    denominator_definition: str
    scope: str | None = None


class AICostMetrics(SafeResponseModel):
    """AI provider token-cost metrics with explicit pricing coverage disclosure."""

    total_ai_token_cost_inr: Decimal | None = Field(default=None, ge=0)
    cost_per_verified_recovery_inr: Decimal | None = Field(default=None, ge=0)
    cost_target_inr: Decimal = Decimal("10.00")
    priced_ai_turns: int = Field(ge=0)
    unpriced_ai_turns: int = Field(ge=0)
    total_ai_turns: int = Field(ge=0)
    pricing_coverage_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    status: CostStatus
    scope_note: str = (
        "Includes reported/estimated AI token costs on messages.token_cost_inr only; "
        "excludes WhatsApp/messaging provider and infrastructure costs."
    )


class OverviewMetricsResponse(SafeResponseModel):
    """KPI summary payload for the Operations Dashboard overview."""

    generated_at: datetime
    window: AnalyticsWindow
    total_ndrs: int = Field(ge=0)
    open_cases: int = Field(ge=0)
    active_ai_cases: int = Field(ge=0)
    human_handoff_queue: int = Field(ge=0)
    closed_cases: int = Field(ge=0)
    verified_recovery_actions: int = Field(ge=0)
    confirmed_rtos: int = Field(ge=0)
    failed_reattempt_writes: int = Field(ge=0)
    unknown_actions: int = Field(ge=0)
    opted_out: int = Field(ge=0)
    physical_deliveries_confirmed: int | None = None
    unavailable_metrics: dict[str, str] = Field(
        default_factory=lambda: {
            "physical_deliveries_confirmed": "tms_delivery_status_not_persisted",
            "physical_failed_reattempts": "tms_delivery_attempt_outcomes_not_persisted",
        }
    )


class PerformanceMetricsResponse(SafeResponseModel):
    """Canonical recovery, contact, response, latency, and AI-cost metrics."""

    generated_at: datetime
    window: AnalyticsWindow
    verified_recovery_action_rate_terminal: RatioMetric
    reattempt_action_success_rate: RatioMetric
    contact_rate: RatioMetric
    response_rate: RatioMetric
    avg_chat_resolution_minutes: float | None = Field(default=None, ge=0.0)
    median_chat_resolution_minutes: float | None = Field(default=None, ge=0.0)
    avg_time_to_dispatch_initiation_minutes: float | None = Field(default=None, ge=0.0)
    avg_time_to_dispatch_initiation_unavailable_reason: str | None = None
    ai_cost: AICostMetrics
    disclosures: list[str]


class TrendPoint(SafeResponseModel):
    """Zero-filled UTC time bucket for grouped trend bars (non-mutually-exclusive series)."""

    bucket_start: datetime
    total_ndrs: int = Field(ge=0)
    verified_recovery_actions: int = Field(ge=0)
    confirmed_rtos: int = Field(ge=0)
    opted_out: int = Field(ge=0)


class TrendsResponse(SafeResponseModel):
    generated_at: datetime
    window: AnalyticsWindow
    granularity: TrendGranularity
    points: list[TrendPoint]


class BreakdownItem(SafeResponseModel):
    key: str
    count: int = Field(ge=0)


class ActionOutcomeBreakdownItem(SafeResponseModel):
    action_type: str
    status: str
    verified: bool
    count: int = Field(ge=0)


class UnavailableBreakdown(SafeResponseModel):
    available: bool = False
    reason: str
    items: list[BreakdownItem] = Field(default_factory=list)


class BreakdownResponse(SafeResponseModel):
    generated_at: datetime
    window: AnalyticsWindow
    by_reason: list[BreakdownItem]
    by_language: list[BreakdownItem]
    by_conversation_state: list[BreakdownItem]
    by_action_outcome: list[ActionOutcomeBreakdownItem]
    by_shipment_status: UnavailableBreakdown


class ActivityItem(SafeResponseModel):
    """PII-free operational event with static server-side summary template."""

    id: UUID
    occurred_at: datetime
    category: Literal["ndr", "action", "handoff", "opt_out", "operator"]
    event_type: str
    actor_type: str
    entity_type: Literal["shipment", "conversation", "action_request"]
    entity_ref: str
    summary: str


class ActivityFeedResponse(SafeResponseModel):
    items: list[ActivityItem]
    pagination: PaginationMeta
