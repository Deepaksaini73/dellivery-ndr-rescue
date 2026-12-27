"""Transactional outbox safety boundary & human takeover orchestration (Phase 2.5).

Uses the existing ``messages`` table as the transactional outbox (extended by
additive migration ``20261222_0004`` with ``DISPATCH_STARTED``,
``dispatch_started_at``, ``dispatch_claim_token``, and ``dispatch_lease_expires_at``).

Enforces ``ARCHITECTURE.md`` Flow G & Flow I with atomic one-shot dispatch-start:
    - Outbound messages persist in the caller's transaction as ``DRAFT`` or
      ``READY_TO_DISPATCH`` with ``owner_version_at_claim = conversation_state.owner_version``.
    - ``claim_outbound_message()`` transitions ``READY_TO_DISPATCH -> CLAIMED``,
      increments ``dispatch_claim_token``, sets ``dispatch_lease_expires_at``, and
      verifies tenant, suppression (rotated HMACs), owner, ``owner_version``, or
      all 5 ``OPT_OUT_CONFIRMATION`` conditions.
    - ``dispatch_claimed_message()`` executes an atomic one-shot
      ``CLAIMED -> DISPATCH_STARTED`` transition under
      ``phone_suppression_advisory_lock(s) [sorted] -> conversation_state -> messages``,
      RECHECKING local suppression, ``OPTED_OUT``, and owner/version (or all
      ``OPT_OUT_CONFIRMATION`` invariants) immediately before invoking the provider!
      - If STOP/takeover committed between claim and dispatch-start, the message is
        cancelled and the provider receives **zero** calls.
      - Concurrent dispatch callers race atomically; **at most one** enters
        ``DISPATCH_STARTED`` and invokes the provider.
      - External provider I/O runs strictly OUTSIDE all DB transactions/locks.
      - Once ``DISPATCH_STARTED`` commits, PostgreSQL cannot roll back an in-flight
        provider call; any concurrent STOP/takeover reports ``in_flight_*_warning=True``.
    - ``record_dispatch_outcome()`` is fenced on ``dispatch_claim_token`` and
      ``dispatch_status == 'DISPATCH_STARTED'``. ``DISPATCHED`` means accepted by
      the provider — **NOT** guaranteed device delivery.
    - ``recover_expired_dispatches()`` reclaims expired leases via
      ``FOR UPDATE SKIP LOCKED``:
      - ``DISPATCH_STARTED`` (crash after start) transitions conservatively to
        ``UNKNOWN_DISPATCH`` (NEVER blindly resends!).
      - ``CLAIMED`` with ``dispatch_started_at IS NULL`` (proven pre-start) is
        cancelled if suppressed/stale or returned to ``READY_TO_DISPATCH``.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.locks import acquire_suppression_advisory_locks
from app.models.conversation import Conversation, ConversationState, HumanAssignment, Message
from app.models.enums import (
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    OptOutConfirmationStatus,
    TimelineActor,
    TmsOptOutStatus,
)
from app.models.ops import AuditLog, BackgroundJob
from app.models.shipment import Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression
from app.services.ops.automation import is_tenant_automation_enabled
from app.services.outbox.redaction import build_safe_release_reason_metadata
from app.services.suppression.service import (
    CANCELLABLE_CONTACT_JOB_TYPES,
    build_opt_out_confirmation_text,
)

logger = logging.getLogger(__name__)

DEFAULT_DISPATCH_LEASE_SECONDS = 90.0

_AI_OWNED_PURPOSES: frozenset[str] = frozenset(
    {
        MessagePurpose.NORMAL_RECOVERY.value,
        MessagePurpose.REMINDER.value,
        MessagePurpose.SYSTEM_NOTICE.value,
    }
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DispatchOutcomeKind(StrEnum):
    """Provider acceptance or pre-send outcome (ACCEPTED != confirmed device delivery)."""

    ACCEPTED = "ACCEPTED"
    FAILED = "FAILED"
    AMBIGUOUS_TIMEOUT = "AMBIGUOUS_TIMEOUT"
    CANCELLED_BEFORE_SEND = "CANCELLED_BEFORE_SEND"
    ALREADY_STARTED_OR_NOT_CLAIMED = "ALREADY_STARTED_OR_NOT_CLAIMED"


class OutboundDispatchRequest(BaseModel):
    """Detached payload passed to a provider adapter strictly outside DB locks."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: UUID
    conversation_id: UUID
    message_id: UUID
    message_purpose: MessagePurpose
    recipient_phone: str = Field(repr=False)
    body: str = Field(repr=False)
    idempotency_ref: str = Field(repr=False)


class DispatchResult(BaseModel):
    """Result returned by a messaging provider adapter or pre-send abort."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: DispatchOutcomeKind
    external_dispatch_id: str | None = Field(default=None, repr=False)
    error_code: str | None = None
    delivery_receipt_confirmed: bool = False


class MessageDispatcher(Protocol):
    """Typed boundary for the future WhatsApp/SMS provider (unselected in Phase 2)."""

    async def send(self, request: OutboundDispatchRequest) -> DispatchResult: ...


class FakeMessageDispatcher:
    """Deterministic test-only dispatcher recording calls in memory."""

    def __init__(
        self,
        *,
        result: DispatchResult | None = None,
        handler: Callable[[OutboundDispatchRequest], DispatchResult] | None = None,
    ) -> None:
        self._result = result or DispatchResult(
            outcome=DispatchOutcomeKind.ACCEPTED,
            external_dispatch_id="fake-dispatch-1",
            delivery_receipt_confirmed=False,
        )
        self._handler = handler
        self.calls: list[OutboundDispatchRequest] = []

    async def send(self, request: OutboundDispatchRequest) -> DispatchResult:
        self.calls.append(request)
        if self._handler is not None:
            return self._handler(request)
        return self._result


class ClaimResult(BaseModel):
    """Typed, PII-free result of an atomic outbox send-claim."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    claimed: bool
    message_id: UUID
    dispatch_status: DispatchStatus | None = None
    reason_code: str
    is_opt_out_confirmation: bool = False
    owner_version_at_claim: int | None = None
    dispatch_claim_token: int | None = None


class DispatchRecoveryResult(BaseModel):
    """Typed, PII-free record for one recovered expired outbox lease."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: UUID
    previous_status: DispatchStatus
    new_status: DispatchStatus
    reason_code: str
    is_opt_out_confirmation: bool = False


class TakeoverResult(BaseModel):
    """Typed, PII-free result of atomic AI -> HUMAN takeover."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    conversation_id: UUID
    owner_version: int
    cancelled_jobs: int
    cancelled_messages: int
    in_flight_ai_message_count: int
    in_flight_ai_message_warning: bool


class ReleaseResult(BaseModel):
    """Typed, PII-free result of atomic HUMAN -> AI release."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    conversation_id: UUID
    owner_version: int
    released_assignment_id: UUID | None


class _StartedDispatch:
    """Detached payload & fencing token carried across dispatch-start -> send -> commit."""

    def __init__(
        self,
        *,
        request: OutboundDispatchRequest,
        start_claim_token: int,
    ) -> None:
        self.request = request
        self.start_claim_token = start_claim_token


class TransactionalOutboxService:
    """Atomic send-claim, one-shot dispatch-start, lease recovery, takeover & release."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        cipher: PIIEnvelopeCipher,
        phone_hasher: PhoneHasher,
        worker_id: str = "outbox-dispatcher",
        dispatch_lease_seconds: float = DEFAULT_DISPATCH_LEASE_SECONDS,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string.")
        if dispatch_lease_seconds <= 0:
            raise ValueError("dispatch_lease_seconds must be > 0.")
        self._session_factory = session_factory
        self._cipher = cipher
        self._phone_hasher = phone_hasher
        self._worker_id = worker_id.strip()
        self._dispatch_lease_seconds = float(dispatch_lease_seconds)
        self._utc_clock = utc_clock or _utcnow

    def create_outbound_message(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        sender_type: MessageSenderType,
        message_purpose: MessagePurpose,
        body_raw: str,
        body_redacted: str | None = None,
        language: str | None = "en",
        dispatch_status: DispatchStatus = DispatchStatus.READY_TO_DISPATCH,
        idempotency_key: str | None = None,
        idempotency_operator_id: str | None = None,
        idempotency_payload_hash: str | None = None,
    ) -> Message:
        """Persist an outbound message inside the caller's transaction with captured owner_version."""
        if message_purpose == MessagePurpose.INBOUND:
            raise ValueError("Use inbound message insertion for INBOUND messages.")
        if message_purpose == MessagePurpose.OPT_OUT_CONFIRMATION:
            raise ValueError("Use SuppressionService.enqueue_opt_out_confirmation() for OPT_OUT_CONFIRMATION.")
        if dispatch_status not in (DispatchStatus.DRAFT, DispatchStatus.READY_TO_DISPATCH):
            raise ValueError("New outbound messages must start in DRAFT or READY_TO_DISPATCH.")

        idem_values = (idempotency_key, idempotency_operator_id, idempotency_payload_hash)
        if any(v is not None for v in idem_values) and not all(v is not None for v in idem_values):
            raise ValueError("All idempotency tuple fields must be provided together.")

        state = session.execute(
            select(ConversationState).where(ConversationState.conversation_id == conversation_id)
        ).scalar_one()
        msg = Message(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            sender_type=sender_type.value,
            message_purpose=message_purpose.value,
            suppression_id=None,
            body_raw=body_raw,
            body_redacted=body_redacted,
            language=(language or "en").strip().lower(),
            dispatch_status=dispatch_status.value,
            dispatch_claim_token=0,
            owner_version_at_claim=state.owner_version,
            idempotency_key=idempotency_key,
            idempotency_operator_id=idempotency_operator_id,
            idempotency_payload_hash=idempotency_payload_hash,
            created_at=self._utc_clock(),
        )
        session.add(msg)
        session.flush()
        return msg

    def _decrypt_phone_and_candidates(
        self,
        *,
        tenant_id: UUID,
        customer_phone_enc: str | None,
    ) -> tuple[str, tuple[str, ...]]:
        if not customer_phone_enc:
            raise CryptoError("Missing encrypted phone.")
        raw_phone = self._cipher.decrypt(
            customer_phone_enc,
            aad=f"{tenant_id}:customer_phone_enc",
        )
        return raw_phone, self._phone_hasher.hash_phone_candidates(raw_phone)

    def _check_standard_eligibility_under_lock(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        state: ConversationState,
        msg: Message,
        candidate_hashes: tuple[str, ...],
        opt_out_reason: str,
        owner_reason: str,
    ) -> tuple[DispatchStatus, str] | None:
        suppressed_id = session.execute(
            select(CustomerSuppression.id)
            .where(
                CustomerSuppression.tenant_id == tenant_id,
                CustomerSuppression.phone_hash.in_(candidate_hashes),
            )
            .limit(1)
        ).scalar_one_or_none()
        if state.state == ConversationStateCode.OPTED_OUT.value or suppressed_id is not None:
            return DispatchStatus.CANCELLED_BY_OPT_OUT, opt_out_reason

        if msg.message_purpose == MessagePurpose.HUMAN_REPLY.value:
            if state.owner != ConversationOwner.HUMAN.value:
                return DispatchStatus.CANCELLED_BY_TAKEOVER, owner_reason
            if msg.owner_version_at_claim is not None and msg.owner_version_at_claim != state.owner_version:
                return DispatchStatus.CANCELLED_BY_TAKEOVER, "owner_version_stale"
        elif msg.message_purpose in _AI_OWNED_PURPOSES:
            if not is_tenant_automation_enabled(session, tenant_id=tenant_id):
                return DispatchStatus.CANCELLED_BY_TAKEOVER, "automation_disabled"
            if state.owner != ConversationOwner.AI.value:
                return DispatchStatus.CANCELLED_BY_TAKEOVER, owner_reason
            if msg.owner_version_at_claim != state.owner_version:
                return DispatchStatus.CANCELLED_BY_TAKEOVER, "owner_version_stale"
        return None

    def _check_opt_out_confirmation_under_lock(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        state: ConversationState,
        msg: Message,
        candidate_hashes: tuple[str, ...],
        expected_state_status: OptOutConfirmationStatus,
    ) -> str | None:
        # Condition 1: exact purpose.
        if msg.message_purpose != MessagePurpose.OPT_OUT_CONFIRMATION.value:
            return "invalid_confirmation_purpose"
        # Condition 2: expected single-use confirmation status.
        if state.opt_out_confirmation_status != expected_state_status.value:
            return "confirmation_status_invalid"
        # Condition 3: matching conversation AND active suppression for (tenant_id, phone_hash).
        sup = session.execute(
            select(CustomerSuppression).where(
                CustomerSuppression.tenant_id == tenant_id,
                CustomerSuppression.id == msg.suppression_id,
                CustomerSuppression.phone_hash.in_(candidate_hashes),
            )
        ).scalar_one_or_none()
        if msg.conversation_id != state.conversation_id or sup is None:
            return "confirmation_suppression_mismatch"
        # Condition 4: wording must strictly match actual TMS opt-out status!
        expected_text = build_opt_out_confirmation_text(
            TmsOptOutStatus(sup.tms_opt_out_status),
            msg.language,
        )
        if (msg.body_raw or "") != expected_text:
            return "confirmation_wording_mismatch"
        # Condition 5: no other confirmation attempt exists for this conversation.
        prior_attempt_id = session.execute(
            select(Message.id).where(
                Message.tenant_id == tenant_id,
                Message.conversation_id == state.conversation_id,
                Message.message_purpose == MessagePurpose.OPT_OUT_CONFIRMATION.value,
                Message.id != msg.id,
            )
        ).scalar_one_or_none()
        if prior_attempt_id is not None:
            return "confirmation_duplicate_exists"
        return None

    def claim_outbound_message(
        self,
        *,
        tenant_id: UUID,
        message_id: UUID,
    ) -> ClaimResult:
        """Atomically claim a READY_TO_DISPATCH message into CLAIMED."""
        with self._session_factory() as read_session:
            meta = read_session.execute(
                select(
                    Message.id,
                    Message.conversation_id,
                    Message.message_purpose,
                    Shipment.customer_phone_enc,
                )
                .join(Conversation, (Conversation.id == Message.conversation_id) & (Conversation.tenant_id == tenant_id))
                .join(Shipment, (Shipment.id == Conversation.shipment_id) & (Shipment.tenant_id == tenant_id))
                .where(
                    Message.tenant_id == tenant_id,
                    Message.id == message_id,
                )
            ).one_or_none()
            if meta is None:
                return ClaimResult(claimed=False, message_id=message_id, reason_code="message_not_found")

        if meta.message_purpose == MessagePurpose.INBOUND.value:
            return ClaimResult(claimed=False, message_id=message_id, reason_code="cannot_claim_inbound_message")

        is_opt_out_conf = meta.message_purpose == MessagePurpose.OPT_OUT_CONFIRMATION.value
        candidate_hashes: tuple[str, ...]
        try:
            _, candidate_hashes = self._decrypt_phone_and_candidates(
                tenant_id=tenant_id,
                customer_phone_enc=meta.customer_phone_enc,
            )
        except (CryptoError, ValueError):
            if not is_opt_out_conf:
                return ClaimResult(claimed=False, message_id=message_id, reason_code="suppression_identity_unavailable")
            candidate_hashes = ()

        now = self._utc_clock()
        lease_expires = now + timedelta(seconds=self._dispatch_lease_seconds)
        with self._session_factory() as session:
            with session.begin():
                if candidate_hashes:
                    acquire_suppression_advisory_locks(
                        session,
                        tenant_id=tenant_id,
                        candidate_hashes=candidate_hashes,
                    )
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == meta.conversation_id)
                    .with_for_update()
                ).scalar_one()
                msg = session.execute(
                    select(Message)
                    .where(Message.tenant_id == tenant_id, Message.id == message_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if msg is None:
                    return ClaimResult(claimed=False, message_id=message_id, reason_code="message_not_found")
                if msg.dispatch_status != DispatchStatus.READY_TO_DISPATCH.value:
                    return ClaimResult(
                        claimed=False,
                        message_id=msg.id,
                        dispatch_status=DispatchStatus(msg.dispatch_status) if msg.dispatch_status else None,
                        reason_code="message_not_ready_to_dispatch",
                        is_opt_out_confirmation=is_opt_out_conf,
                    )

                if is_opt_out_conf:
                    if not candidate_hashes:
                        return self._reject_opt_out_confirmation(session, msg, "suppression_identity_unavailable")
                    err = self._check_opt_out_confirmation_under_lock(
                        session,
                        tenant_id=tenant_id,
                        state=state,
                        msg=msg,
                        candidate_hashes=candidate_hashes,
                        expected_state_status=OptOutConfirmationStatus.NONE,
                    )
                    if err is not None:
                        return self._reject_opt_out_confirmation(session, msg, err)

                    msg.dispatch_status = DispatchStatus.CLAIMED.value
                    msg.dispatch_started_at = None
                    msg.dispatch_claim_token = msg.dispatch_claim_token + 1
                    msg.dispatch_lease_expires_at = lease_expires
                    msg.claimed_by = self._worker_id
                    msg.claimed_at = now
                    msg.owner_version_at_claim = state.owner_version
                    state.opt_out_confirmation_status = OptOutConfirmationStatus.CLAIMED.value
                    state.updated_at = now
                    session.flush()
                    return ClaimResult(
                        claimed=True,
                        message_id=msg.id,
                        dispatch_status=DispatchStatus.CLAIMED,
                        reason_code="opt_out_confirmation_claimed",
                        is_opt_out_confirmation=True,
                        owner_version_at_claim=state.owner_version,
                        dispatch_claim_token=msg.dispatch_claim_token,
                    )

                violation = self._check_standard_eligibility_under_lock(
                    session,
                    tenant_id=tenant_id,
                    state=state,
                    msg=msg,
                    candidate_hashes=candidate_hashes,
                    opt_out_reason="suppressed_by_opt_out",
                    owner_reason="owner_is_human" if msg.message_purpose in _AI_OWNED_PURPOSES else "owner_not_human",
                )
                if violation is not None:
                    new_status, reason = violation
                    msg.dispatch_status = new_status.value
                    msg.cancelled_reason = "customer_opt_out" if new_status == DispatchStatus.CANCELLED_BY_OPT_OUT else reason
                    msg.dispatch_lease_expires_at = None
                    session.flush()
                    return ClaimResult(
                        claimed=False,
                        message_id=msg.id,
                        dispatch_status=new_status,
                        reason_code=reason,
                    )

                msg.dispatch_status = DispatchStatus.CLAIMED.value
                msg.dispatch_started_at = None
                msg.dispatch_claim_token = msg.dispatch_claim_token + 1
                msg.dispatch_lease_expires_at = lease_expires
                msg.claimed_by = self._worker_id
                msg.claimed_at = now
                msg.owner_version_at_claim = state.owner_version
                session.flush()
                return ClaimResult(
                    claimed=True,
                    message_id=msg.id,
                    dispatch_status=DispatchStatus.CLAIMED,
                    reason_code="message_claimed",
                    owner_version_at_claim=state.owner_version,
                    dispatch_claim_token=msg.dispatch_claim_token,
                )

    @staticmethod
    def _reject_opt_out_confirmation(
        session: Session,
        msg: Message,
        reason_code: str,
    ) -> ClaimResult:
        msg.dispatch_status = DispatchStatus.CANCELLED_BY_OPT_OUT.value
        msg.cancelled_reason = reason_code
        msg.dispatch_lease_expires_at = None
        session.flush()
        return ClaimResult(
            claimed=False,
            message_id=msg.id,
            dispatch_status=DispatchStatus.CANCELLED_BY_OPT_OUT,
            reason_code=reason_code,
            is_opt_out_confirmation=True,
        )

    def _begin_dispatch(
        self,
        *,
        tenant_id: UUID,
        message_id: UUID,
        expected_claim_token: int,
    ) -> _StartedDispatch | DispatchResult:
        """Atomic one-shot CLAIMED -> DISPATCH_STARTED gate under advisory+row locks."""
        if (
            isinstance(expected_claim_token, bool)
            or not isinstance(expected_claim_token, int)
            or expected_claim_token <= 0
        ):
            return DispatchResult(
                outcome=DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED,
                error_code="invalid_dispatch_claim_token",
            )

        with self._session_factory() as read_session:
            meta = read_session.execute(
                select(
                    Message.id,
                    Message.conversation_id,
                    Message.message_purpose,
                    Shipment.customer_phone_enc,
                )
                .join(Conversation, (Conversation.id == Message.conversation_id) & (Conversation.tenant_id == tenant_id))
                .join(Shipment, (Shipment.id == Conversation.shipment_id) & (Shipment.tenant_id == tenant_id))
                .where(Message.tenant_id == tenant_id, Message.id == message_id)
            ).one_or_none()
            if meta is None:
                return DispatchResult(
                    outcome=DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED,
                    error_code="message_not_found",
                )

        is_opt_out_conf = meta.message_purpose == MessagePurpose.OPT_OUT_CONFIRMATION.value
        try:
            recipient, candidate_hashes = self._decrypt_phone_and_candidates(
                tenant_id=tenant_id,
                customer_phone_enc=meta.customer_phone_enc,
            )
        except (CryptoError, ValueError):
            return DispatchResult(
                outcome=DispatchOutcomeKind.CANCELLED_BEFORE_SEND,
                error_code="suppression_identity_unavailable",
            )

        with self._session_factory() as session:
            with session.begin():
                # Lock order: shared tenant+phone advisory locks -> conversation_state -> messages.
                acquire_suppression_advisory_locks(
                    session,
                    tenant_id=tenant_id,
                    candidate_hashes=candidate_hashes,
                )
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == meta.conversation_id)
                    .with_for_update()
                ).scalar_one()
                msg = session.execute(
                    select(Message)
                    .where(Message.tenant_id == tenant_id, Message.id == message_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if msg is None:
                    return DispatchResult(
                        outcome=DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED,
                        error_code="message_not_found",
                    )

                # Sample clock strictly AFTER all locks are acquired so lock-wait time cannot bypass expiry.
                now = self._utc_clock()
                lease_expires = now + timedelta(seconds=self._dispatch_lease_seconds)

                # One-shot guard: only a currently CLAIMED message with matching token & unexpired lease can start.
                if msg.dispatch_status != DispatchStatus.CLAIMED.value:
                    return DispatchResult(
                        outcome=DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED,
                        error_code="dispatch_already_started_or_not_claimed",
                    )
                if msg.dispatch_claim_token != expected_claim_token:
                    return DispatchResult(
                        outcome=DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED,
                        error_code="dispatch_claim_token_mismatch",
                    )
                if msg.dispatch_lease_expires_at is None or msg.dispatch_lease_expires_at <= now:
                    return DispatchResult(
                        outcome=DispatchOutcomeKind.ALREADY_STARTED_OR_NOT_CLAIMED,
                        error_code="dispatch_claim_expired",
                    )

                # Recheck STOP / OPTED_OUT / owner / version (or all 5 OPT_OUT_CONFIRMATION rules) RIGHT NOW.
                if is_opt_out_conf:
                    err = self._check_opt_out_confirmation_under_lock(
                        session,
                        tenant_id=tenant_id,
                        state=state,
                        msg=msg,
                        candidate_hashes=candidate_hashes,
                        expected_state_status=OptOutConfirmationStatus.CLAIMED,
                    )
                    if err is not None:
                        msg.dispatch_status = DispatchStatus.CANCELLED_BY_OPT_OUT.value
                        msg.cancelled_reason = err
                        msg.dispatch_lease_expires_at = None
                        state.opt_out_confirmation_status = OptOutConfirmationStatus.DELIVERY_FAILED.value
                        state.updated_at = now
                        session.flush()
                        return DispatchResult(
                            outcome=DispatchOutcomeKind.CANCELLED_BEFORE_SEND,
                            error_code=err,
                        )
                else:
                    violation = self._check_standard_eligibility_under_lock(
                        session,
                        tenant_id=tenant_id,
                        state=state,
                        msg=msg,
                        candidate_hashes=candidate_hashes,
                        opt_out_reason="customer_opt_out_before_dispatch",
                        owner_reason="owner_changed_before_dispatch",
                    )
                    if violation is not None:
                        new_status, reason = violation
                        msg.dispatch_status = new_status.value
                        msg.cancelled_reason = reason
                        msg.dispatch_lease_expires_at = None
                        session.flush()
                        return DispatchResult(
                            outcome=DispatchOutcomeKind.CANCELLED_BEFORE_SEND,
                            error_code=reason,
                        )

                # Atomic one-shot transition into DISPATCH_STARTED.
                msg.dispatch_status = DispatchStatus.DISPATCH_STARTED.value
                msg.dispatch_started_at = now
                msg.dispatch_claim_token = msg.dispatch_claim_token + 1
                msg.dispatch_lease_expires_at = lease_expires
                msg.claimed_by = self._worker_id
                start_token = msg.dispatch_claim_token
                req = OutboundDispatchRequest(
                    tenant_id=tenant_id,
                    conversation_id=msg.conversation_id,
                    message_id=msg.id,
                    message_purpose=MessagePurpose(msg.message_purpose),
                    recipient_phone=recipient,
                    body=msg.body_raw or "",
                    idempotency_ref=f"msg-{msg.id.hex}",
                )
                session.flush()
                return _StartedDispatch(request=req, start_claim_token=start_token)

    async def dispatch_claimed_message(
        self,
        *,
        tenant_id: UUID,
        message_id: UUID,
        dispatcher: MessageDispatcher,
        expected_claim_token: int,
    ) -> DispatchResult:
        """Atomically start dispatch, call provider outside DB locks, and record outcome.

        ``expected_claim_token`` is mandatory and must come from ``claim_outbound_message()``.
        Missing, invalid, stale, or expired claims are rejected before any provider call.
        """
        started = self._begin_dispatch(
            tenant_id=tenant_id,
            message_id=message_id,
            expected_claim_token=expected_claim_token,
        )
        if isinstance(started, DispatchResult):
            # Cancelled before send or another worker already started — ZERO provider calls!
            return started

        # Provider I/O strictly outside any DB transaction/lock!
        try:
            dispatch_result = await dispatcher.send(started.request)
        except Exception:
            dispatch_result = DispatchResult(
                outcome=DispatchOutcomeKind.AMBIGUOUS_TIMEOUT,
                error_code="dispatcher_exception_ambiguous",
                delivery_receipt_confirmed=False,
            )

        self.record_dispatch_outcome(
            tenant_id=tenant_id,
            message_id=message_id,
            result=dispatch_result,
            expected_claim_token=started.start_claim_token,
        )
        return dispatch_result

    def record_dispatch_outcome(
        self,
        *,
        tenant_id: UUID,
        message_id: UUID,
        result: DispatchResult,
        expected_claim_token: int | None = None,
    ) -> DispatchStatus:
        """Persist final provider acceptance/failure/ambiguous status (fenced, never auto-retries)."""
        now = self._utc_clock()
        with self._session_factory() as session:
            with session.begin():
                conv_id = session.execute(
                    select(Message.conversation_id).where(
                        Message.tenant_id == tenant_id,
                        Message.id == message_id,
                    )
                ).scalar_one()
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conv_id)
                    .with_for_update()
                ).scalar_one()
                msg = session.execute(
                    select(Message)
                    .where(Message.tenant_id == tenant_id, Message.id == message_id)
                    .with_for_update()
                ).scalar_one()

                # Fencing guard: never overwrite a recovered/newer worker's status.
                if (
                    msg.dispatch_status != DispatchStatus.DISPATCH_STARTED.value
                    or (expected_claim_token is not None and msg.dispatch_claim_token != expected_claim_token)
                ):
                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=tenant_id,
                            actor_type=TimelineActor.SYSTEM.value,
                            actor_id=self._worker_id,
                            action="stale_outbox_worker_fenced",
                            entity_type="message",
                            entity_id=str(msg.id),
                            diff_summary={
                                "current_dispatch_status": msg.dispatch_status,
                                "expected_claim_token": expected_claim_token,
                                "current_claim_token": msg.dispatch_claim_token,
                            },
                            created_at=now,
                        )
                    )
                    session.flush()
                    return DispatchStatus(msg.dispatch_status) if msg.dispatch_status else DispatchStatus.UNKNOWN_DISPATCH

                is_opt_out_conf = msg.message_purpose == MessagePurpose.OPT_OUT_CONFIRMATION.value
                msg.dispatch_lease_expires_at = None
                if result.outcome == DispatchOutcomeKind.ACCEPTED:
                    # Provider accepted request — NOT guaranteed device delivery.
                    msg.dispatch_status = DispatchStatus.DISPATCHED.value
                    msg.external_dispatch_id = result.external_dispatch_id
                    if is_opt_out_conf:
                        state.opt_out_confirmation_status = OptOutConfirmationStatus.DISPATCHED.value
                elif result.outcome == DispatchOutcomeKind.FAILED:
                    msg.dispatch_status = DispatchStatus.DISPATCH_FAILED.value
                    msg.cancelled_reason = result.error_code or "provider_rejected"
                    if is_opt_out_conf:
                        state.opt_out_confirmation_status = OptOutConfirmationStatus.DELIVERY_FAILED.value
                else:
                    msg.dispatch_status = DispatchStatus.UNKNOWN_DISPATCH.value
                    msg.cancelled_reason = result.error_code or "provider_ambiguous_timeout"
                    if is_opt_out_conf:
                        state.opt_out_confirmation_status = OptOutConfirmationStatus.UNKNOWN_DISPATCH.value

                state.updated_at = now
                if is_opt_out_conf and result.outcome != DispatchOutcomeKind.ACCEPTED:
                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=tenant_id,
                            actor_type=TimelineActor.SYSTEM.value,
                            actor_id=self._worker_id,
                            action="opt_out_confirmation_dispatch_issue",
                            entity_type="message",
                            entity_id=str(msg.id),
                            diff_summary={
                                "dispatch_status": msg.dispatch_status,
                                "opt_out_confirmation_status": state.opt_out_confirmation_status,
                                "retry_permitted": False,
                            },
                            created_at=now,
                        )
                    )
                session.flush()
                return DispatchStatus(msg.dispatch_status)

    def recover_expired_dispatches(
        self,
        *,
        tenant_id: UUID | None = None,
        limit: int = 10,
    ) -> list[DispatchRecoveryResult]:
        """Recover abandoned CLAIMED / DISPATCH_STARTED messages without blind resends.

        - ``DISPATCH_STARTED`` (crash after dispatch-start committed): conservatively
          transitions to ``UNKNOWN_DISPATCH`` — NEVER resends automatically.
        - ``CLAIMED`` with ``dispatch_started_at IS NULL`` (proven zero provider I/O):
          resets to ``READY_TO_DISPATCH`` (or cancels on STOP/takeover).
        """
        now = self._utc_clock()
        results: list[DispatchRecoveryResult] = []
        with self._session_factory() as session:
            with session.begin():
                stmt = (
                    select(Message)
                    .where(
                        Message.dispatch_status.in_(
                            (DispatchStatus.CLAIMED.value, DispatchStatus.DISPATCH_STARTED.value)
                        ),
                        Message.dispatch_lease_expires_at.is_not(None),
                        Message.dispatch_lease_expires_at < now,
                    )
                    .order_by(Message.dispatch_lease_expires_at.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                if tenant_id is not None:
                    stmt = stmt.where(Message.tenant_id == tenant_id)
                rows = list(session.execute(stmt).scalars())
                for msg in rows:
                    prev_status = DispatchStatus(msg.dispatch_status)
                    is_opt_out_conf = msg.message_purpose == MessagePurpose.OPT_OUT_CONFIRMATION.value
                    msg.dispatch_claim_token = msg.dispatch_claim_token + 1
                    msg.dispatch_lease_expires_at = None

                    if prev_status == DispatchStatus.DISPATCH_STARTED or msg.dispatch_started_at is not None:
                        # Crash after dispatch-start: provider may have accepted -> UNKNOWN_DISPATCH (no resend!).
                        msg.dispatch_status = DispatchStatus.UNKNOWN_DISPATCH.value
                        msg.cancelled_reason = "expired_after_dispatch_start"
                        if is_opt_out_conf:
                            state = session.execute(
                                select(ConversationState)
                                .where(ConversationState.conversation_id == msg.conversation_id)
                                .with_for_update()
                            ).scalar_one()
                            state.opt_out_confirmation_status = OptOutConfirmationStatus.UNKNOWN_DISPATCH.value
                            state.updated_at = now
                        new_status = DispatchStatus.UNKNOWN_DISPATCH
                        reason_code = "expired_after_dispatch_start"
                    else:
                        # Proven pre-dispatch-start abandonment (dispatch_started_at IS NULL).
                        msg.dispatch_status = DispatchStatus.READY_TO_DISPATCH.value
                        msg.claimed_by = None
                        msg.claimed_at = None
                        if is_opt_out_conf:
                            state = session.execute(
                                select(ConversationState)
                                .where(ConversationState.conversation_id == msg.conversation_id)
                                .with_for_update()
                            ).scalar_one()
                            state.opt_out_confirmation_status = OptOutConfirmationStatus.NONE.value
                            state.updated_at = now
                        new_status = DispatchStatus.READY_TO_DISPATCH
                        reason_code = "expired_before_dispatch_start_requeued"

                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=msg.tenant_id,
                            actor_type=TimelineActor.SYSTEM.value,
                            actor_id=self._worker_id,
                            action="expired_dispatch_recovered",
                            entity_type="message",
                            entity_id=str(msg.id),
                            diff_summary={
                                "old_status": prev_status.value,
                                "new_status": new_status.value,
                                "new_claim_token": msg.dispatch_claim_token,
                                "reason_code": reason_code,
                            },
                            created_at=now,
                        )
                    )
                    results.append(
                        DispatchRecoveryResult(
                            message_id=msg.id,
                            previous_status=prev_status,
                            new_status=new_status,
                            reason_code=reason_code,
                            is_opt_out_confirmation=is_opt_out_conf,
                        )
                    )
                session.flush()
        return results

    def takeover_conversation(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        operator_id: str,
        reason: str | None = None,
    ) -> TakeoverResult:
        """Atomically transfer AI -> HUMAN, cancel pre-start AI work, and report in-flight msgs."""
        if not operator_id or not operator_id.strip():
            raise ValueError("operator_id is required.")
        clean_op = operator_id.strip()
        now = self._utc_clock()

        with self._session_factory() as session:
            with session.begin():
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.id == conversation_id,
                    )
                ).scalar_one_or_none()
                if conv is None:
                    raise LookupError("Conversation not found for tenant.")

                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one()
                if state.state == ConversationStateCode.OPTED_OUT.value:
                    raise ValueError("OPTED_OUT conversation cannot be resumed for takeover sending.")

                prev_owner = state.owner
                prev_state = state.state
                state.owner = ConversationOwner.HUMAN.value
                state.owner_version = state.owner_version + 1
                state.state = ConversationStateCode.HUMAN_HANDOFF.value
                state.updated_at = now

                active_assignment = session.execute(
                    select(HumanAssignment)
                    .where(
                        HumanAssignment.tenant_id == tenant_id,
                        HumanAssignment.conversation_id == conversation_id,
                        HumanAssignment.released_at.is_(None),
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if active_assignment is None:
                    session.add(
                        HumanAssignment(
                            id=uuid.uuid4(),
                            tenant_id=tenant_id,
                            conversation_id=conversation_id,
                            operator_id=clean_op,
                            reason=reason,
                            taken_over_at=now,
                            released_at=None,
                        )
                    )

                cancelled_jobs = int(
                    session.execute(
                        update(BackgroundJob)
                        .where(
                            BackgroundJob.tenant_id == tenant_id,
                            BackgroundJob.conversation_id == conversation_id,
                            BackgroundJob.job_type.in_(CANCELLABLE_CONTACT_JOB_TYPES),
                            BackgroundJob.status == BackgroundJobStatus.PENDING.value,
                        )
                        .values(
                            status=BackgroundJobStatus.CANCELLED.value,
                            last_error="cancelled_by_takeover",
                        )
                    ).rowcount
                    or 0
                )

                # Cancel DRAFT, READY_TO_DISPATCH, and pre-start CLAIMED AI messages.
                cancelled_messages = int(
                    session.execute(
                        update(Message)
                        .where(
                            Message.tenant_id == tenant_id,
                            Message.conversation_id == conversation_id,
                            Message.message_purpose.in_(_AI_OWNED_PURPOSES),
                            Message.dispatch_status.in_(
                                (
                                    DispatchStatus.DRAFT.value,
                                    DispatchStatus.READY_TO_DISPATCH.value,
                                    DispatchStatus.CLAIMED.value,
                                )
                            ),
                        )
                        .values(
                            dispatch_status=DispatchStatus.CANCELLED_BY_TAKEOVER.value,
                            cancelled_reason="human_takeover",
                            dispatch_lease_expires_at=None,
                        )
                    ).rowcount
                    or 0
                )

                # Only DISPATCH_STARTED messages are truly in flight against the external provider.
                in_flight_count = len(
                    list(
                        session.execute(
                            select(Message.id).where(
                                Message.tenant_id == tenant_id,
                                Message.conversation_id == conversation_id,
                                Message.message_purpose.in_(_AI_OWNED_PURPOSES),
                                Message.dispatch_status == DispatchStatus.DISPATCH_STARTED.value,
                            )
                        ).scalars()
                    )
                )
                in_flight_warning = in_flight_count > 0

                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id=clean_op,
                        action="human_takeover",
                        entity_type="conversation",
                        entity_id=str(conversation_id),
                        diff_summary={
                            "old_owner": prev_owner,
                            "new_owner": ConversationOwner.HUMAN.value,
                            "old_state": prev_state,
                            "new_state": ConversationStateCode.HUMAN_HANDOFF.value,
                            "owner_version": state.owner_version,
                            "cancelled_jobs": cancelled_jobs,
                            "cancelled_messages": cancelled_messages,
                            "in_flight_ai_message_warning": in_flight_warning,
                            "in_flight_ai_message_count": in_flight_count,
                        },
                        created_at=now,
                    )
                )
                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        shipment_id=conv.shipment_id,
                        ndr_event_id=conv.ndr_event_id,
                        event_type="HUMAN_TAKEOVER",
                        actor=TimelineActor.HUMAN.value,
                        summary="Human operator took over conversation.",
                        metadata_json={
                            "conversation_id": str(conversation_id),
                            "owner_version": state.owner_version,
                            "cancelled_jobs": cancelled_jobs,
                            "cancelled_messages": cancelled_messages,
                            "in_flight_ai_message_warning": in_flight_warning,
                        },
                        created_at=now,
                    )
                )
                session.flush()

                return TakeoverResult(
                    conversation_id=conversation_id,
                    owner_version=state.owner_version,
                    cancelled_jobs=cancelled_jobs,
                    cancelled_messages=cancelled_messages,
                    in_flight_ai_message_count=in_flight_count,
                    in_flight_ai_message_warning=in_flight_warning,
                )

    def release_conversation(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        operator_id: str,
        reason: str | None = None,
    ) -> ReleaseResult:
        """Atomically release HUMAN -> AI, incrementing owner_version without reviving cancelled msgs.

        Records safe metadata for ``reason`` (category/length/sha256) in ``audit_logs``
        and ``shipment_timeline`` — never persists arbitrary free-form sensitive text.
        """
        if not operator_id or not operator_id.strip():
            raise ValueError("operator_id is required.")
        clean_op = operator_id.strip()
        reason_meta = build_safe_release_reason_metadata(reason)
        now = self._utc_clock()

        with self._session_factory() as session:
            with session.begin():
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.id == conversation_id,
                    )
                ).scalar_one_or_none()
                if conv is None:
                    raise LookupError("Conversation not found for tenant.")

                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one()
                if state.state == ConversationStateCode.OPTED_OUT.value:
                    raise ValueError("OPTED_OUT conversation cannot be released back to AI.")

                prev_owner = state.owner
                state.owner = ConversationOwner.AI.value
                state.owner_version = state.owner_version + 1
                state.updated_at = now

                active_assignment = session.execute(
                    select(HumanAssignment)
                    .where(
                        HumanAssignment.tenant_id == tenant_id,
                        HumanAssignment.conversation_id == conversation_id,
                        HumanAssignment.released_at.is_(None),
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                released_id: UUID | None = None
                if active_assignment is not None:
                    active_assignment.released_at = now
                    released_id = active_assignment.id

                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id=clean_op,
                        action="human_released",
                        entity_type="conversation",
                        entity_id=str(conversation_id),
                        diff_summary={
                            "old_owner": prev_owner,
                            "new_owner": ConversationOwner.AI.value,
                            "state": state.state,
                            "owner_version": state.owner_version,
                            "released_assignment_id": str(released_id) if released_id else None,
                            **reason_meta,
                        },
                        created_at=now,
                    )
                )
                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        shipment_id=conv.shipment_id,
                        ndr_event_id=conv.ndr_event_id,
                        event_type="HUMAN_RELEASED",
                        actor=TimelineActor.HUMAN.value,
                        summary="Human operator released conversation back to AI.",
                        metadata_json={
                            "conversation_id": str(conversation_id),
                            "owner_version": state.owner_version,
                            "state": state.state,
                            "reason_provided": reason_meta["reason_provided"],
                            "reason_category": reason_meta["reason_category"],
                        },
                        created_at=now,
                    )
                )
                session.flush()

                return ReleaseResult(
                    conversation_id=conversation_id,
                    owner_version=state.owner_version,
                    released_assignment_id=released_id,
                )
