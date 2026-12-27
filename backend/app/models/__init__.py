"""Central SQLAlchemy model registry for Alembic metadata discovery.

All 14 approved pilot tables from ARCHITECTURE.md §8 are registered here.
Optional future table `brands` is intentionally excluded in Phase 0.4.
"""

from app.models.action import ActionAttempt, ActionRequest
from app.models.conversation import (
    Conversation,
    ConversationState,
    HumanAssignment,
    Message,
)
from app.models.operator import Operator, OperatorSession
from app.models.ops import AuditLog, BackgroundJob, RateLimitBucket, WebhookEvent, WorkerHeartbeat
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression, Tenant

__all__ = [
    "ActionAttempt",
    "ActionRequest",
    "AuditLog",
    "BackgroundJob",
    "Conversation",
    "ConversationState",
    "CustomerSuppression",
    "HumanAssignment",
    "Message",
    "NdrEvent",
    "Operator",
    "OperatorSession",
    "RateLimitBucket",
    "Shipment",
    "ShipmentTimeline",
    "Tenant",
    "WebhookEvent",
    "WorkerHeartbeat",
]
