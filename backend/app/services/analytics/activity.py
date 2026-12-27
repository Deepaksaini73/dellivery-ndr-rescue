"""Fail-closed, PII-free operational activity feed query foundation (Phase 4.3B.1).

Security invariants:
    - Strict ``INNER JOIN`` to ``conversations (is_eval = false)`` on BOTH
      ``shipment_timeline`` (rows with ``ndr_event_id IS NULL`` excluded) AND
      ``audit_logs`` (``entity_type IN ('conversation','action_request')`` only;
      ``customer_suppression`` & operator/auth events excluded).
    - NEVER selects ``diff_summary``, ``metadata_json``, raw ``summary``,
      ``body_raw``, ``body_redacted``, or ``payload_json``.
    - Every returned summary comes strictly from static allowlisted templates;
      unknown event types or actions fail closed (omitted).
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from sqlalchemy import String, and_, cast, func, literal, select, union_all
from sqlalchemy.orm import Session

from app.models.action import ActionRequest
from app.models.conversation import Conversation
from app.models.ops import AuditLog
from app.models.shipment import Shipment, ShipmentTimeline
from app.schemas.analytics import ActivityCategory, ActivityFeedResponse, ActivityItem
from app.schemas.common import PaginationMeta

_CategoryLiteral = Literal["ndr", "action", "handoff", "opt_out", "operator"]

TIMELINE_ALLOWLIST: dict[str, tuple[_CategoryLiteral, str]] = {
    "NDR_INGESTED": ("ndr", "NDR event ingested."),
    "ACTION_REVISION_CREATED": ("action", "Recovery action revision created."),
    "ACTION_PREFLIGHT_FAILED": ("action", "Recovery action failed preflight checks."),
    "ACTION_SUCCEEDED": ("action", "TMS action succeeded."),
    "ACTION_OUTCOME_UNKNOWN": ("action", "TMS action outcome requires reconciliation."),
    "ACTION_FAILED": ("action", "TMS action failed."),
    "ACTION_RECONCILED_SUCCEEDED": ("action", "Unknown action reconciled as succeeded."),
    "ACTION_RECONCILIATION_EXHAUSTED": (
        "action",
        "Action reconciliation exhausted; human review required.",
    ),
    "ACTION_MANUALLY_RESOLVED_SUCCEEDED": (
        "action",
        "UNKNOWN action manually resolved as succeeded.",
    ),
    "ACTION_MANUALLY_RESOLVED_FAILED": (
        "action",
        "UNKNOWN action manually resolved as failed.",
    ),
    "ACTION_HUMAN_REVIEW_STILL_UNKNOWN": (
        "handoff",
        "UNKNOWN action reviewed; outcome remains unknown.",
    ),
    "HUMAN_TAKEOVER": ("handoff", "Conversation taken over by operator."),
    "HUMAN_RELEASED": ("handoff", "Conversation released back to AI."),
    "OPERATOR_REPLY_QUEUED": ("handoff", "Human operator reply queued for dispatch."),
    "CUSTOMER_OPTED_OUT": ("opt_out", "Customer opted out (STOP suppression active)."),
    "NO_REPLY_ESCALATED": ("handoff", "No reply after reminder; escalated for human review."),
}

# Verified against source creation sites (Phase 4.3A v2.1):
# - customer_suppression (`tms_opt_out_status_updated`) intentionally excluded.
# - operator/auth events intentionally excluded from view_metrics dashboard feed.
AUDIT_ALLOWLIST: dict[str, tuple[str, _CategoryLiteral, str]] = {
    "resolve_unknown_action": (
        "action_request",
        "operator",
        "UNKNOWN action resolved manually by authorized reviewer.",
    ),
    "single_reminder_queued": (
        "conversation",
        "ndr",
        "Single customer reminder queued.",
    ),
    "reconciliation_exhausted_needs_human": (
        "action_request",
        "handoff",
        "Action reconciliation escalated for human review.",
    ),
    "reconcile_hash_mismatch": (
        "action_request",
        "action",
        "Action reconciliation stopped due to payload hash mismatch.",
    ),
}


def get_activity_feed(
    session: Session,
    *,
    tenant_id: UUID,
    page: int = 1,
    per_page: int = 20,
    category: ActivityCategory = "all",
) -> ActivityFeedResponse:
    """Query paginated, allowlisted, PII-free live operational events."""
    if page < 1:
        raise ValueError("page must be >= 1.")
    if per_page < 1 or per_page > 50:
        raise ValueError("per_page must be between 1 and 50.")

    timeline_keys = [
        k for k, (cat, _msg) in TIMELINE_ALLOWLIST.items() if category == "all" or cat == category
    ]
    conv_audit_keys = [
        k
        for k, (etype, cat, _msg) in AUDIT_ALLOWLIST.items()
        if etype == "conversation" and (category == "all" or cat == category)
    ]
    action_audit_keys = [
        k
        for k, (etype, cat, _msg) in AUDIT_ALLOWLIST.items()
        if etype == "action_request" and (category == "all" or cat == category)
    ]

    branches = []
    if timeline_keys:
        branches.append(
            select(
                ShipmentTimeline.id.label("id"),
                ShipmentTimeline.created_at.label("occurred_at"),
                literal("timeline").label("source"),
                ShipmentTimeline.event_type.label("event_type"),
                ShipmentTimeline.actor.label("actor_type"),
                literal("shipment").label("entity_type"),
                Shipment.awb.label("entity_ref"),
            )
            .join(
                Conversation,
                and_(
                    Conversation.tenant_id == ShipmentTimeline.tenant_id,
                    Conversation.ndr_event_id == ShipmentTimeline.ndr_event_id,
                    Conversation.is_eval.is_(False),
                ),
            )
            .join(
                Shipment,
                and_(
                    Shipment.tenant_id == ShipmentTimeline.tenant_id,
                    Shipment.id == ShipmentTimeline.shipment_id,
                ),
            )
            .where(
                ShipmentTimeline.tenant_id == tenant_id,
                ShipmentTimeline.ndr_event_id.is_not(None),
                ShipmentTimeline.event_type.in_(timeline_keys),
            )
        )

    if conv_audit_keys:
        branches.append(
            select(
                AuditLog.id.label("id"),
                AuditLog.created_at.label("occurred_at"),
                literal("audit").label("source"),
                AuditLog.action.label("event_type"),
                AuditLog.actor_type.label("actor_type"),
                literal("conversation").label("entity_type"),
                AuditLog.entity_id.label("entity_ref"),
            )
            .join(
                Conversation,
                and_(
                    Conversation.tenant_id == AuditLog.tenant_id,
                    cast(Conversation.id, String) == AuditLog.entity_id,
                    Conversation.is_eval.is_(False),
                ),
            )
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.entity_type == "conversation",
                AuditLog.action.in_(conv_audit_keys),
            )
        )

    if action_audit_keys:
        branches.append(
            select(
                AuditLog.id.label("id"),
                AuditLog.created_at.label("occurred_at"),
                literal("audit").label("source"),
                AuditLog.action.label("event_type"),
                AuditLog.actor_type.label("actor_type"),
                literal("action_request").label("entity_type"),
                AuditLog.entity_id.label("entity_ref"),
            )
            .join(
                ActionRequest,
                and_(
                    ActionRequest.tenant_id == AuditLog.tenant_id,
                    cast(ActionRequest.id, String) == AuditLog.entity_id,
                ),
            )
            .join(
                Conversation,
                and_(
                    Conversation.tenant_id == ActionRequest.tenant_id,
                    Conversation.id == ActionRequest.conversation_id,
                    Conversation.is_eval.is_(False),
                ),
            )
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.entity_type == "action_request",
                AuditLog.action.in_(action_audit_keys),
            )
        )

    if not branches:
        return ActivityFeedResponse(
            items=[],
            pagination=PaginationMeta(page=page, per_page=per_page, total=0, has_next=False),
        )

    combined = union_all(*branches).subquery("activity_union")
    total = int(session.execute(select(func.count()).select_from(combined)).scalar() or 0)
    rows = list(
        session.execute(
            select(combined)
            .order_by(combined.c.occurred_at.desc(), combined.c.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        ).all()
    )

    items: list[ActivityItem] = []
    for row in rows:
        if row.source == "timeline":
            entry = TIMELINE_ALLOWLIST.get(row.event_type)
            if entry is None:
                continue  # Fail closed
            cat, summary = entry
            entity_type: Literal["shipment", "conversation", "action_request"] = "shipment"
        else:
            audit_entry = AUDIT_ALLOWLIST.get(row.event_type)
            if audit_entry is None:
                continue  # Fail closed
            etype, cat, summary = audit_entry
            entity_type = (
                "conversation" if etype == "conversation" else "action_request"
            )
        items.append(
            ActivityItem(
                id=row.id,
                occurred_at=row.occurred_at,
                category=cat,
                event_type=row.event_type,
                actor_type=row.actor_type,
                entity_type=entity_type,
                entity_ref=row.entity_ref,
                summary=summary,
            )
        )

    return ActivityFeedResponse(
        items=items,
        pagination=PaginationMeta(
            page=page,
            per_page=per_page,
            total=total,
            has_next=(page * per_page) < total,
        ),
    )
