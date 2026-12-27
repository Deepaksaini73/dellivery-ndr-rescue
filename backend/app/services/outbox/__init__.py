"""Transactional outbox, atomic send-claim, human takeover & dispatcher protocol (Phase 2.5)."""

from app.services.outbox.service import (
    ClaimResult,
    DispatchOutcomeKind,
    DispatchRecoveryResult,
    DispatchResult,
    FakeMessageDispatcher,
    MessageDispatcher,
    OutboundDispatchRequest,
    ReleaseResult,
    TakeoverResult,
    TransactionalOutboxService,
)

__all__ = [
    "ClaimResult",
    "DispatchOutcomeKind",
    "DispatchRecoveryResult",
    "DispatchResult",
    "FakeMessageDispatcher",
    "MessageDispatcher",
    "OutboundDispatchRequest",
    "ReleaseResult",
    "TakeoverResult",
    "TransactionalOutboxService",
]
