"""STOP suppression writer and independent TMS opt-out tracker (Phase 2.5).

Safety invariants:
    - Reuses Phase 2.3 ``classify_stop_intent()`` and the exact shared advisory
      lock helper ``acquire_suppression_advisory_locks()`` used by ``ActionExecutor``.
    - Explicit ``STOP`` immediately persists tenant-scoped local suppression,
      transitions ``conversation_state`` to ``OPTED_OUT``, increments ``owner_version``,
      cancels pending contact/reminder jobs, and cancels unclaimed ``DRAFT`` /
      ``READY_TO_DISPATCH`` outbound messages inside one atomic transaction.
    - Local suppression NEVER depends on TMS availability and is NEVER removed if
      the TMS opt-out request fails or remains ``UNKNOWN``.
    - ``AMBIGUOUS`` (including Tamil/unsupported scripts) fails closed: no Gemini
      call, no permission to send, routes to deterministic clarification or human review.
    - Already-``CLAIMED`` in-flight messages cannot be rolled back by PostgreSQL;
      they are surfaced explicitly via ``in_flight_message_warning=True``.
    - Zero plaintext phones, customer messages, or AWBs in logs, audit logs, or timelines.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.locks import acquire_suppression_advisory_locks
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    BackgroundJobStatus,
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
from app.services.rules.models import StopDetectionOutcome
from app.services.rules.policy import classify_stop_intent

logger = logging.getLogger(__name__)

CANCELLABLE_CONTACT_JOB_TYPES: tuple[str, ...] = (
    "INITIATE_CONTACT",
    "REMINDER",
    "NO_REPLY_CHECK",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class StopProcessingOutcome(StrEnum):
    SUPPRESSED_OPTED_OUT = "SUPPRESSED_OPTED_OUT"
    NO_OPT_OUT = "NO_OPT_OUT"
    AMBIGUOUS_FAIL_CLOSED = "AMBIGUOUS_FAIL_CLOSED"


class StopProcessingResult(BaseModel):
    """Typed, PII-free result returned by STOP processing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: StopProcessingOutcome
    reason_code: str
    can_call_llm: bool
    can_send_outbound: bool
    route: str | None = None
    suppression_id: UUID | None = None
    tms_opt_out_status: TmsOptOutStatus | None = None
    cancelled_jobs: int = 0
    cancelled_messages: int = 0
    in_flight_message_count: int = 0
    in_flight_message_warning: bool = False


_SUCCEEDED_TEMPLATES: dict[str, str] = {
    "en": (
        "You are opted out and will not receive further messages from us regarding this delivery. "
        "Your opt-out has also been recorded in the delivery system."
    ),
    "hi": (
        "आपको ऑप्ट-आउट कर दिया गया है और इस डिलीवरी के बारे में अब कोई संदेश नहीं भेजा जाएगा। "
        "आपका अनुरोध डिलीवरी सिस्टम में भी दर्ज कर दिया गया है।"
    ),
    "hinglish": (
        "Aapko opt-out kar diya gaya hai aur is delivery ke baare mein aage koi message nahi aayega. "
        "Aapka opt-out delivery system mein bhi record kar diya gaya hai."
    ),
    "ta": (
        "நீங்கள் செய்திகளில் இருந்து விலக்கப்பட்டுள்ளீர்கள். இந்த டெலிவரி குறித்து இனி செய்திகள் வராது. "
        "உங்கள் விருப்பம் டெலிவரி அமைப்பிலும் பதிவு செய்யப்பட்டுள்ளது."
    ),
}

_PENDING_TEMPLATES: dict[str, str] = {
    "en": (
        "We have immediately stopped messaging you and recorded your opt-out request. "
        "Updating the delivery system is still in progress, and no further delivery reminders will be sent."
    ),
    "hi": (
        "हमने आपको तुरंत संदेश भेजना बंद कर दिया है और आपका ऑप्ट-आउट अनुरोध दर्ज कर लिया है। "
        "डिलीवरी सिस्टम को अपडेट करने की प्रक्रिया जारी है और आगे कोई रिमाइंडर नहीं भेजा जाएगा।"
    ),
    "hinglish": (
        "Humne aapko turant messages bhejna band kar diya hai aur aapka opt-out request record kar liya hai. "
        "Delivery system update abhi progress mein hai, aur aage koi reminder nahi bheja jayega."
    ),
    "ta": (
        "உங்களுக்கு செய்திகள் அனுப்புவதை உடனடியாக நிறுத்தி, உங்கள் விலகல் கோரிக்கையை பதிவு செய்துள்ளோம். "
        "டெலிவரி அமைப்பைப் புதுப்பிக்கும் பணி நடைபெறுகிறது; இனி நினைவூட்டல்கள் அனுப்பப்படாது."
    ),
}


def build_opt_out_confirmation_text(
    tms_status: TmsOptOutStatus,
    language: str | None = "en",
) -> str:
    """Return honest status-matched confirmation copy (never falsely claiming TMS success)."""
    lang = (language or "en").strip().lower()
    if tms_status == TmsOptOutStatus.SUCCEEDED:
        return _SUCCEEDED_TEMPLATES.get(lang, _SUCCEEDED_TEMPLATES["en"])
    return _PENDING_TEMPLATES.get(lang, _PENDING_TEMPLATES["en"])


class SuppressionService:
    """Atomic tenant-scoped STOP suppression and independent TMS opt-out status manager."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        cipher: PIIEnvelopeCipher,
        phone_hasher: PhoneHasher,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._cipher = cipher
        self._phone_hasher = phone_hasher
        self._utc_clock = utc_clock or _utcnow

    def process_inbound_message(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        raw_message_text: str | None,
        source: str = "stop_keyword",
        actor_id: str | None = None,
    ) -> StopProcessingResult:
        """Classify inbound text for STOP; apply immediate local suppression on explicit match."""
        detection = classify_stop_intent(raw_message_text)

        if detection.outcome == StopDetectionOutcome.NO_OPT_OUT:
            return StopProcessingResult(
                outcome=StopProcessingOutcome.NO_OPT_OUT,
                reason_code=detection.reason_code,
                can_call_llm=True,
                can_send_outbound=True,
            )

        if detection.outcome == StopDetectionOutcome.AMBIGUOUS:
            logger.info(
                "Ambiguous STOP signal failed closed",
                extra={
                    "context": {
                        "operation": "stop_check",
                        "outcome": StopProcessingOutcome.AMBIGUOUS_FAIL_CLOSED.value,
                        "reason_code": detection.reason_code,
                    }
                },
            )
            return StopProcessingResult(
                outcome=StopProcessingOutcome.AMBIGUOUS_FAIL_CLOSED,
                reason_code=detection.reason_code,
                can_call_llm=False,
                can_send_outbound=False,
                route="deterministic_clarification_or_human_review",
            )

        # EXPLICIT_OPT_OUT -> apply atomic local suppression independent of TMS.
        return self.apply_explicit_opt_out(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            source=source,
            reason_code=detection.reason_code,
            actor_id=actor_id,
        )

    def apply_explicit_opt_out(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        source: str = "stop_keyword",
        reason_code: str = "explicit_opt_out",
        actor_id: str | None = None,
    ) -> StopProcessingResult:
        """Atomically suppress ``(tenant_id, phone_hash)`` and cancel unclaimed outbound work."""
        # Pre-read encrypted phone outside lock so we can acquire advisory locks BEFORE row locks.
        with self._session_factory() as read_session:
            meta = read_session.execute(
                select(
                    Conversation.id,
                    Conversation.ndr_event_id,
                    Conversation.shipment_id,
                    Shipment.awb,
                    Shipment.customer_phone_enc,
                )
                .join(Shipment, (Shipment.id == Conversation.shipment_id) & (Shipment.tenant_id == tenant_id))
                .where(
                    Conversation.tenant_id == tenant_id,
                    Conversation.id == conversation_id,
                )
            ).one_or_none()
            if meta is None:
                raise LookupError("Conversation not found for tenant.")

        if not meta.customer_phone_enc:
            raise CryptoError("Missing encrypted phone for STOP suppression.")
        raw_phone = self._cipher.decrypt(
            meta.customer_phone_enc,
            aad=f"{tenant_id}:customer_phone_enc",
        )
        candidate_hashes = self._phone_hasher.hash_phone_candidates(raw_phone)
        active_hash = candidate_hashes[0]

        now = self._utc_clock()
        with self._session_factory() as session:
            with session.begin():
                # Lock order step 1: shared tenant+phone advisory locks (sorted ascending).
                acquire_suppression_advisory_locks(
                    session,
                    tenant_id=tenant_id,
                    candidate_hashes=candidate_hashes,
                )

                # Lock order step 2: conversation_state.
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one()

                # Reuse existing suppression matching ANY rotated HMAC candidate, else insert active hash.
                existing_sup = session.execute(
                    select(CustomerSuppression)
                    .where(
                        CustomerSuppression.tenant_id == tenant_id,
                        CustomerSuppression.phone_hash.in_(candidate_hashes),
                    )
                    .order_by(CustomerSuppression.created_at.asc())
                    .limit(1)
                ).scalar_one_or_none()

                if existing_sup is not None:
                    suppression_id = existing_sup.id
                    tms_status = TmsOptOutStatus(existing_sup.tms_opt_out_status)
                else:
                    new_sup_id = uuid.uuid4()
                    inserted = session.execute(
                        pg_insert(CustomerSuppression)
                        .values(
                            id=new_sup_id,
                            tenant_id=tenant_id,
                            phone_hash=active_hash,
                            source=source,
                            awb=meta.awb,
                            tms_opt_out_status=TmsOptOutStatus.PENDING.value,
                            created_at=now,
                        )
                        .on_conflict_do_nothing(index_elements=["tenant_id", "phone_hash"])
                        .returning(CustomerSuppression.id, CustomerSuppression.tms_opt_out_status)
                    ).one_or_none()
                    if inserted is not None:
                        suppression_id = inserted.id
                        tms_status = TmsOptOutStatus(inserted.tms_opt_out_status)
                    else:
                        fetched = session.execute(
                            select(CustomerSuppression.id, CustomerSuppression.tms_opt_out_status).where(
                                CustomerSuppression.tenant_id == tenant_id,
                                CustomerSuppression.phone_hash == active_hash,
                            )
                        ).one()
                        suppression_id = fetched.id
                        tms_status = TmsOptOutStatus(fetched.tms_opt_out_status)

                # Set OPTED_OUT & increment owner_version immediately (independent of TMS).
                prev_state = state.state
                state.state = ConversationStateCode.OPTED_OUT.value
                state.owner_version = state.owner_version + 1
                state.updated_at = now

                # Cancel pending contact/reminder/no-reply jobs.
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
                            last_error="cancelled_by_opt_out",
                        )
                    ).rowcount
                    or 0
                )

                # Cancel unclaimed / pre-dispatch-start outbound messages (exclude OPT_OUT_CONFIRMATION).
                # CLAIMED messages have not started provider I/O yet; DISPATCH_STARTED is truly in flight.
                cancelled_messages = int(
                    session.execute(
                        update(Message)
                        .where(
                            Message.tenant_id == tenant_id,
                            Message.conversation_id == conversation_id,
                            Message.message_purpose.notin_(
                                (MessagePurpose.INBOUND.value, MessagePurpose.OPT_OUT_CONFIRMATION.value)
                            ),
                            Message.dispatch_status.in_(
                                (
                                    DispatchStatus.DRAFT.value,
                                    DispatchStatus.READY_TO_DISPATCH.value,
                                    DispatchStatus.CLAIMED.value,
                                )
                            ),
                        )
                        .values(
                            dispatch_status=DispatchStatus.CANCELLED_BY_OPT_OUT.value,
                            cancelled_reason="customer_opt_out",
                            dispatch_lease_expires_at=None,
                        )
                    ).rowcount
                    or 0
                )

                # Detect already-DISPATCH_STARTED in-flight messages honestly (PG cannot unsend HTTP!).
                in_flight_count = len(
                    list(
                        session.execute(
                            select(Message.id).where(
                                Message.tenant_id == tenant_id,
                                Message.conversation_id == conversation_id,
                                Message.message_purpose.notin_(
                                    (MessagePurpose.INBOUND.value, MessagePurpose.OPT_OUT_CONFIRMATION.value)
                                ),
                                Message.dispatch_status == DispatchStatus.DISPATCH_STARTED.value,
                            )
                        ).scalars()
                    )
                )
                in_flight_warning = in_flight_count > 0

                # Strictly PII-free audit and timeline entries.
                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        actor_type=TimelineActor.CUSTOMER.value,
                        actor_id=actor_id,
                        action="customer_opted_out",
                        entity_type="conversation",
                        entity_id=str(conversation_id),
                        diff_summary={
                            "old_state": prev_state,
                            "new_state": ConversationStateCode.OPTED_OUT.value,
                            "owner_version": state.owner_version,
                            "suppression_id": str(suppression_id),
                            "tms_opt_out_status": tms_status.value,
                            "reason_code": reason_code,
                            "cancelled_jobs": cancelled_jobs,
                            "cancelled_messages": cancelled_messages,
                            "in_flight_message_warning": in_flight_warning,
                            "in_flight_message_count": in_flight_count,
                        },
                        created_at=now,
                    )
                )
                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        shipment_id=meta.shipment_id,
                        ndr_event_id=meta.ndr_event_id,
                        event_type="CUSTOMER_OPTED_OUT",
                        actor=TimelineActor.CUSTOMER.value,
                        summary="Customer opted out; local suppression enabled immediately.",
                        metadata_json={
                            "conversation_id": str(conversation_id),
                            "suppression_id": str(suppression_id),
                            "tms_opt_out_status": tms_status.value,
                            "cancelled_jobs": cancelled_jobs,
                            "cancelled_messages": cancelled_messages,
                            "in_flight_message_warning": in_flight_warning,
                        },
                        created_at=now,
                    )
                )
                session.flush()

        logger.info(
            "Local STOP suppression activated",
            extra={
                "context": {
                    "operation": "apply_explicit_opt_out",
                    "tms_opt_out_status": tms_status.value,
                    "cancelled_jobs": cancelled_jobs,
                    "cancelled_messages": cancelled_messages,
                    "in_flight_message_warning": in_flight_warning,
                }
            },
        )
        return StopProcessingResult(
            outcome=StopProcessingOutcome.SUPPRESSED_OPTED_OUT,
            reason_code=reason_code,
            can_call_llm=False,
            can_send_outbound=False,
            suppression_id=suppression_id,
            tms_opt_out_status=tms_status,
            cancelled_jobs=cancelled_jobs,
            cancelled_messages=cancelled_messages,
            in_flight_message_count=in_flight_count,
            in_flight_message_warning=in_flight_warning,
        )

    def sync_tms_opt_out_status(
        self,
        *,
        tenant_id: UUID,
        suppression_id: UUID,
        new_status: TmsOptOutStatus,
    ) -> TmsOptOutStatus:
        """Update TMS opt-out sync status independently without removing local suppression."""
        with self._session_factory() as session:
            with session.begin():
                sup = session.execute(
                    select(CustomerSuppression)
                    .where(
                        CustomerSuppression.tenant_id == tenant_id,
                        CustomerSuppression.id == suppression_id,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if sup is None:
                    raise LookupError("Suppression record not found for tenant.")
                old_status = sup.tms_opt_out_status
                # Never downgrade SUCCEEDED back to PENDING/UNKNOWN.
                if old_status == TmsOptOutStatus.SUCCEEDED.value and new_status != TmsOptOutStatus.SUCCEEDED:
                    return TmsOptOutStatus.SUCCEEDED
                sup.tms_opt_out_status = new_status.value
                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        actor_type=TimelineActor.TMS.value,
                        actor_id=None,
                        action="tms_opt_out_status_updated",
                        entity_type="customer_suppression",
                        entity_id=str(suppression_id),
                        diff_summary={
                            "old_status": old_status,
                            "new_status": new_status.value,
                        },
                        created_at=self._utc_clock(),
                    )
                )
                session.flush()
                return new_status

    def enqueue_opt_out_confirmation(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        suppression_id: UUID,
        language: str | None = "en",
    ) -> UUID | None:
        """Insert the single approved OPT_OUT_CONFIRMATION row as READY_TO_DISPATCH.

        Returns the message UUID, or ``None`` if a confirmation already exists for
        this conversation (partial unique index guarantees at-most-one confirmation).
        """
        now = self._utc_clock()
        with self._session_factory() as session:
            with session.begin():
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if state is None or state.opt_out_confirmation_status != OptOutConfirmationStatus.NONE.value:
                    return None

                sup = session.execute(
                    select(CustomerSuppression).where(
                        CustomerSuppression.tenant_id == tenant_id,
                        CustomerSuppression.id == suppression_id,
                    )
                ).scalar_one_or_none()
                if sup is None:
                    raise LookupError("Suppression record not found for tenant.")

                tms_status = TmsOptOutStatus(sup.tms_opt_out_status)
                body = build_opt_out_confirmation_text(tms_status, language)
                msg_id = uuid.uuid4()
                inserted_id = session.execute(
                    pg_insert(Message)
                    .values(
                        id=msg_id,
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        sender_type=MessageSenderType.SYSTEM.value,
                        message_purpose=MessagePurpose.OPT_OUT_CONFIRMATION.value,
                        suppression_id=suppression_id,
                        body_raw=body,
                        body_redacted=body,
                        language=(language or "en").strip().lower(),
                        dispatch_status=DispatchStatus.READY_TO_DISPATCH.value,
                        owner_version_at_claim=state.owner_version,
                        created_at=now,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["conversation_id"],
                        index_where=text("message_purpose = 'OPT_OUT_CONFIRMATION'"),
                    )
                    .returning(Message.id)
                ).scalar_one_or_none()
                session.flush()
                return inserted_id
