"""Shared UTC window validation, cohort definitions & canonical status sets (Phase 4.3B.1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.sql.selectable import CTE

from app.models.conversation import Conversation, ConversationState
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationStateCode,
    MessagePurpose,
)
from app.models.shipment import NdrEvent

DEFAULT_WINDOW_DAYS = 30
MAX_WINDOW_DAYS = 90

# Explicit verified verification statuses (HTTP 200 / SUCCEEDED alone is never sufficient).
VERIFIED_ACTION_STATUSES: tuple[str, ...] = (
    ActionVerificationStatus.VERIFIED.value,
    ActionVerificationStatus.RECONCILED_FROM_READ.value,
    ActionVerificationStatus.MANUALLY_VERIFIED.value,
)

# Non-RTO, non-opt-out recovery actions.
RECOVERY_ACTION_TYPES: tuple[str, ...] = (
    ActionType.REATTEMPT.value,
    ActionType.ADDRESS_UPDATE.value,
    ActionType.PREPAID.value,
)

# Eligible terminal states defining `eligible_terminal_ndrs` (Verified Recovery Action Rate).
TERMINAL_CONVERSATION_STATES: tuple[str, ...] = (
    ConversationStateCode.RESOLVED.value,
    ConversationStateCode.RTO_CONFIRMED.value,
    ConversationStateCode.OPTED_OUT.value,
    ConversationStateCode.NO_REPLY.value,
    ConversationStateCode.CLOSED.value,
)

# Active/open states (excluding terminal states).
OPEN_CONVERSATION_STATES: tuple[str, ...] = (
    ConversationStateCode.NDR_CREATED.value,
    ConversationStateCode.CONTACT_PENDING.value,
    ConversationStateCode.WAITING_FOR_CUSTOMER.value,
    ConversationStateCode.COLLECTING_INFORMATION.value,
    ConversationStateCode.VALIDATING_INFORMATION.value,
    ConversationStateCode.ACTION_PENDING.value,
    ConversationStateCode.ACTION_IN_PROGRESS.value,
    ConversationStateCode.HUMAN_HANDOFF.value,
)

# Active AI states (open minus human handoff queue).
ACTIVE_AI_STATES: tuple[str, ...] = tuple(
    s for s in OPEN_CONVERSATION_STATES if s != ConversationStateCode.HUMAN_HANDOFF.value
)

# Eligible outbound recovery outreach purposes (explicitly excludes OPT_OUT_CONFIRMATION & SYSTEM_NOTICE).
RECOVERY_OUTREACH_PURPOSES: tuple[str, ...] = (
    MessagePurpose.NORMAL_RECOVERY.value,
    MessagePurpose.REMINDER.value,
    MessagePurpose.HUMAN_REPLY.value,
)


@dataclass(frozen=True)
class TimeWindow:
    """Validated half-open UTC analytics interval ``[from_at, to_at)``."""

    from_at: datetime
    to_at: datetime


def _ensure_utc(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{label} must be a datetime.")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware.")
    return value.astimezone(timezone.utc)


def resolve_time_window(
    *,
    from_at: datetime | None = None,
    to_at: datetime | None = None,
    now: datetime | None = None,
    default_days: int = DEFAULT_WINDOW_DAYS,
    max_days: int = MAX_WINDOW_DAYS,
) -> TimeWindow:
    """Validate and normalize a half-open UTC date window ``[from_at, to_at)``."""
    resolved_now = _ensure_utc(now, "now") if now is not None else datetime.now(timezone.utc)
    end = _ensure_utc(to_at, "to_at") if to_at is not None else resolved_now
    start = (
        _ensure_utc(from_at, "from_at")
        if from_at is not None
        else end - timedelta(days=default_days)
    )
    if start >= end:
        raise ValueError("from_at must be strictly earlier than to_at.")
    if (end - start) > timedelta(days=max_days):
        raise ValueError(f"Date range must not exceed {max_days} days.")
    return TimeWindow(from_at=start, to_at=end)


def build_live_cohort_cte(
    *,
    tenant_id: UUID,
    window: TimeWindow,
    name: str = "live_cohort",
) -> CTE:
    """Build the canonical tenant-scoped, eval-excluded ``[from_at, to_at)`` cohort CTE.

    Every dashboard metric (overview, performance, trends, breakdowns) derives
    from this exact conversation-start cohort so denominators stay consistent.
    """
    return (
        select(
            Conversation.id.label("conversation_id"),
            Conversation.tenant_id.label("tenant_id"),
            Conversation.ndr_event_id.label("ndr_event_id"),
            Conversation.shipment_id.label("shipment_id"),
            Conversation.started_at.label("started_at"),
            Conversation.resolved_at.label("resolved_at"),
            Conversation.detected_language.label("detected_language"),
            ConversationState.state.label("state"),
            NdrEvent.reason_code.label("reason_code"),
            NdrEvent.attempted_at.label("attempted_at"),
        )
        .join(ConversationState, ConversationState.conversation_id == Conversation.id)
        .join(
            NdrEvent,
            and_(
                NdrEvent.tenant_id == Conversation.tenant_id,
                NdrEvent.id == Conversation.ndr_event_id,
            ),
        )
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.is_eval.is_(False),
            Conversation.started_at >= window.from_at,
            Conversation.started_at < window.to_at,
        )
        .cte(name)
    )


def action_is_verified_expr(action_table):
    """Reusable SQL predicate: SUCCEEDED + verified verification_status."""
    return and_(
        action_table.status == ActionStatus.SUCCEEDED.value,
        action_table.verification_status.in_(VERIFIED_ACTION_STATUSES),
    )
