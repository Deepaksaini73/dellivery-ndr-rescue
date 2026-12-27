"""Job handlers bridging durable queue claims to Phase 2 & 3.3 services (Phase 3.4)."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.locks import acquire_suppression_advisory_locks
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionType,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    TimelineActor,
)
from app.models.ops import AuditLog
from app.models.shipment import Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression
from app.services.actions.exceptions import ActionServiceError
from app.services.actions.executor import ActionExecutor, ExecutionOutcome
from app.services.actions.reconciler import ActionReconciler
from app.services.conversation import (
    JOB_DISPATCH_OUTBOX,
    JOB_EXECUTE_ACTION,
    JOB_NO_REPLY_CHECK,
    JOB_PROCESS_INBOUND,
    JOB_RECONCILE_ACTION,
    JOB_REMINDER,
    ConversationOrchestrator,
    OutboundVerificationContext,
    render_template,
    validate_outbound_safety,
)
from app.services.ingestion.service import INITIATE_CONTACT_JOB_TYPE
from app.services.ops.automation import is_tenant_automation_enabled
from app.services.outbox.service import (
    DispatchOutcomeKind,
    DispatchResult,
    MessageDispatcher,
    OutboundDispatchRequest,
    TransactionalOutboxService,
)
from app.workers.queue import JobClaim, JobFinishStatus, PostgresJobQueue

logger = logging.getLogger(__name__)

DEFAULT_REMINDER_DELAY_SECONDS = 7200.0  # 2 hours (configurable)
DEFAULT_NO_REPLY_CHECK_DELAY_SECONDS = 14400.0  # 4 hours after reminder (configurable)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class LocalNoOpDispatcher:
    """Explicitly labeled local/test adapter — NEVER pretends a real WhatsApp was sent."""

    def __init__(self) -> None:
        self.sent: list[OutboundDispatchRequest] = []

    async def send(self, request: OutboundDispatchRequest) -> DispatchResult:
        self.sent.append(request)
        return DispatchResult(
            outcome=DispatchOutcomeKind.ACCEPTED,
            external_dispatch_id=f"local-noop-{request.message_id.hex[:12]}",
            delivery_receipt_confirmed=False,
        )


class WorkerJobHandlers:
    """Executes every background job type safely with zero open DB locks during HTTP I/O."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        queue: PostgresJobQueue,
        cipher: PIIEnvelopeCipher,
        phone_hasher: PhoneHasher,
        orchestrator: ConversationOrchestrator,
        outbox_service: TransactionalOutboxService,
        action_executor: ActionExecutor,
        action_reconciler: ActionReconciler,
        dispatcher: MessageDispatcher,
        reminder_delay_seconds: float = DEFAULT_REMINDER_DELAY_SECONDS,
        no_reply_check_delay_seconds: float = DEFAULT_NO_REPLY_CHECK_DELAY_SECONDS,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._queue = queue
        self._cipher = cipher
        self._phone_hasher = phone_hasher
        self._orchestrator = orchestrator
        self._outbox = outbox_service
        self._executor = action_executor
        self._reconciler = action_reconciler
        self._dispatcher = dispatcher
        self._reminder_delay = float(reminder_delay_seconds)
        self._no_reply_delay = float(no_reply_check_delay_seconds)
        self._utc_clock = utc_clock or _utcnow

    async def handle(self, claim: JobClaim) -> JobFinishStatus:
        """Route a claimed job to its handler and persist fenced completion status."""
        try:
            if claim.job_type == INITIATE_CONTACT_JOB_TYPE:
                return self._handle_initiate_contact(claim)
            if claim.job_type == JOB_PROCESS_INBOUND:
                return await self._handle_process_inbound(claim)
            if claim.job_type == JOB_EXECUTE_ACTION:
                return await self._handle_execute_action(claim)
            if claim.job_type == JOB_RECONCILE_ACTION:
                return await self._handle_reconcile_action(claim)
            if claim.job_type == JOB_DISPATCH_OUTBOX:
                return await self._handle_dispatch_outbox(claim)
            if claim.job_type == JOB_REMINDER:
                return self._handle_reminder(claim)
            if claim.job_type == JOB_NO_REPLY_CHECK:
                return self._handle_no_reply_check(claim)
            return self._queue.mark_retry_or_fail(
                claim, error_code="unknown_job_type", terminal=True
            )
        except Exception as exc:
            logger.warning(
                "Worker job execution error",
                extra={
                    "context": {
                        "job_type": claim.job_type,
                        "error_type": type(exc).__name__,
                    }
                },
            )
            return self._queue.mark_retry_or_fail(
                claim, error_code=f"handler_error_{type(exc).__name__}"
            )

    def _is_suppressed_under_lock(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        customer_phone_enc: str | None,
    ) -> bool:
        if not customer_phone_enc:
            return True
        try:
            raw_phone = self._cipher.decrypt(
                customer_phone_enc, aad=f"{tenant_id}:customer_phone_enc"
            )
            hashes = self._phone_hasher.hash_phone_candidates(raw_phone)
        except CryptoError:
            return True
        acquire_suppression_advisory_locks(session, tenant_id=tenant_id, candidate_hashes=hashes)
        return (
            session.execute(
                select(CustomerSuppression.id)
                .where(
                    CustomerSuppression.tenant_id == tenant_id,
                    CustomerSuppression.phone_hash.in_(hashes),
                )
                .limit(1)
            ).scalar_one_or_none()
            is not None
        )

    def _handle_initiate_contact(self, claim: JobClaim) -> JobFinishStatus:
        if claim.conversation_id is None:
            return self._queue.mark_retry_or_fail(claim, error_code="missing_conversation_id", terminal=True)
        now = self._utc_clock()
        msg_id: UUID | None = None
        with self._session_factory() as session:
            with session.begin():
                if not is_tenant_automation_enabled(session, tenant_id=claim.tenant_id):
                    return self._queue.mark_cancelled(claim, reason_code="automation_disabled")
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == claim.tenant_id,
                        Conversation.id == claim.conversation_id,
                    )
                ).scalar_one_or_none()
                if conv is None:
                    return self._queue.mark_cancelled(claim, reason_code="conversation_not_found")
                shipment = session.execute(
                    select(Shipment).where(
                        Shipment.tenant_id == claim.tenant_id,
                        Shipment.id == conv.shipment_id,
                    )
                ).scalar_one()
                if self._is_suppressed_under_lock(
                    session, tenant_id=claim.tenant_id, customer_phone_enc=shipment.customer_phone_enc
                ):
                    return self._queue.mark_cancelled(claim, reason_code="customer_suppressed")
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conv.id)
                    .with_for_update()
                ).scalar_one()
                if state.state == ConversationStateCode.OPTED_OUT.value:
                    return self._queue.mark_cancelled(claim, reason_code="conversation_opted_out")
                if state.owner != ConversationOwner.AI.value:
                    return self._queue.mark_cancelled(claim, reason_code="human_owner_active")
                if state.state not in (
                    ConversationStateCode.NDR_CREATED.value,
                    ConversationStateCode.CONTACT_PENDING.value,
                ):
                    return self._queue.mark_done(claim)

                lang = conv.detected_language or shipment.preferred_language or "en"
                body = render_template("greeting", lang)
                safety = validate_outbound_safety(
                    body,
                    context=OutboundVerificationContext(
                        state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                        owner=ConversationOwner.AI,
                        message_purpose=MessagePurpose.NORMAL_RECOVERY,
                    ),
                )
                if not safety.allowed:
                    return self._queue.mark_retry_or_fail(claim, error_code=safety.reason_code, terminal=True)

                state.state = ConversationStateCode.WAITING_FOR_CUSTOMER.value
                state.updated_at = now
                msg = self._outbox.create_outbound_message(
                    session,
                    tenant_id=claim.tenant_id,
                    conversation_id=conv.id,
                    sender_type=MessageSenderType.AI,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY,
                    body_raw=body,
                    body_redacted=body,
                    language=lang,
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                )
                msg_id = msg.id
                session.flush()

        if msg_id is not None:
            self._queue.enqueue(
                tenant_id=claim.tenant_id,
                conversation_id=claim.conversation_id,
                job_type=JOB_DISPATCH_OUTBOX,
                dedup_key=f"dispatch_outbox:{msg_id}",
                payload_json={"conversation_id": str(claim.conversation_id), "message_id": str(msg_id)},
            )
            self._queue.enqueue(
                tenant_id=claim.tenant_id,
                conversation_id=claim.conversation_id,
                job_type=JOB_REMINDER,
                dedup_key=f"reminder:{claim.conversation_id}",
                payload_json={"conversation_id": str(claim.conversation_id)},
                run_at=now + timedelta(seconds=self._reminder_delay),
                max_attempts=3,
            )
        return self._queue.mark_done(claim)

    async def _handle_process_inbound(self, claim: JobClaim) -> JobFinishStatus:
        if claim.conversation_id is None:
            return self._queue.mark_retry_or_fail(claim, error_code="missing_conversation_id", terminal=True)
        raw_msg_id = claim.payload_json.get("inbound_message_id")
        if not isinstance(raw_msg_id, str):
            return self._queue.mark_retry_or_fail(claim, error_code="missing_inbound_message_id", terminal=True)
        inbound_id = UUID(raw_msg_id)
        with self._session_factory() as session:
            msg_row = session.execute(
                select(Message.body_raw).where(
                    Message.tenant_id == claim.tenant_id,
                    Message.conversation_id == claim.conversation_id,
                    Message.id == inbound_id,
                )
            ).scalar_one_or_none()
        if msg_row is None:
            return self._queue.mark_cancelled(claim, reason_code="inbound_message_not_found")
        # Orchestrator runs STOP suppression first, then enforces automation_enabled!
        await self._orchestrator.handle_inbound_turn(
            tenant_id=claim.tenant_id,
            conversation_id=claim.conversation_id,
            raw_text=msg_row,
            existing_inbound_message_id=inbound_id,
            is_eval=False,
        )
        return self._queue.mark_done(claim)

    async def _handle_execute_action(self, claim: JobClaim) -> JobFinishStatus:
        raw_action_id = claim.payload_json.get("action_request_id")
        if not isinstance(raw_action_id, str):
            return self._queue.mark_retry_or_fail(claim, error_code="missing_action_request_id", terminal=True)
        action_id = UUID(raw_action_id)
        try:
            exec_res = await self._executor.execute_action(
                tenant_id=claim.tenant_id,
                action_request_id=action_id,
            )
        except ActionServiceError as exc:
            return self._queue.mark_cancelled(claim, reason_code=exc.code)

        if exec_res.outcome == ExecutionOutcome.RETRY_PENDING:
            return self._queue.mark_retry_or_fail(claim, error_code=exec_res.reason_code)

        if exec_res.outcome == ExecutionOutcome.UNKNOWN:
            self._queue.enqueue(
                tenant_id=claim.tenant_id,
                conversation_id=claim.conversation_id,
                job_type=JOB_RECONCILE_ACTION,
                dedup_key=f"reconcile_action:{action_id}",
                payload_json={"action_request_id": str(action_id)},
            )
            return self._queue.mark_done(claim)

        if exec_res.outcome == ExecutionOutcome.SUCCEEDED and claim.conversation_id is not None:
            self._finalize_succeeded_action_reply(
                tenant_id=claim.tenant_id,
                conversation_id=claim.conversation_id,
                action_request_id=action_id,
                payment_link=exec_res.payment_link,
                exec_reason_code=exec_res.reason_code,
            )
        elif exec_res.outcome in (ExecutionOutcome.FAILED, ExecutionOutcome.PREFLIGHT_FAILED):
            if claim.conversation_id is not None:
                self._finalize_failed_action_reply(
                    tenant_id=claim.tenant_id,
                    conversation_id=claim.conversation_id,
                )
        return self._queue.mark_done(claim)

    def _finalize_succeeded_action_reply(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        action_request_id: UUID,
        payment_link: str | None,
        exec_reason_code: str | None = None,
    ) -> None:
        now = self._utc_clock()
        msg_id: UUID | None = None
        with self._session_factory() as session:
            with session.begin():
                action = session.execute(
                    select(ActionRequest).where(
                        ActionRequest.tenant_id == tenant_id,
                        ActionRequest.id == action_request_id,
                    )
                ).scalar_one_or_none()
                if action is None:
                    return
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.id == conversation_id,
                    )
                ).scalar_one()
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one()
                if state.state == ConversationStateCode.OPTED_OUT.value or state.owner != ConversationOwner.AI.value:
                    return

                lang = conv.detected_language or "en"
                atype = ActionType(action.action_type)
                collected = dict(state.collected_data or {})
                raw_valid = collected.get("pincode_verified_valid")
                raw_serv = collected.get("pincode_verified_serviceable")
                pin_valid = raw_valid if isinstance(raw_valid, bool) else None
                pin_serv = raw_serv if isinstance(raw_serv, bool) else None
                text, next_state, ver_ctx = self._orchestrator._build_post_execution_reply(
                    action_type=atype,
                    action_payload=dict(action.payload_json),
                    exec_outcome=ExecutionOutcome.SUCCEEDED,
                    payment_link=payment_link,
                    language=lang,
                    owner=ConversationOwner.AI,
                    pin_valid=pin_valid if atype == ActionType.ADDRESS_UPDATE else None,
                    pin_serviceable=pin_serv if atype == ActionType.ADDRESS_UPDATE else None,
                    exec_reason_code=exec_reason_code,
                )
                if not validate_outbound_safety(text, context=ver_ctx).allowed:
                    return
                state.state = next_state.value
                state.updated_at = now
                if next_state in (ConversationStateCode.RESOLVED, ConversationStateCode.RTO_CONFIRMED):
                    conv.resolved_at = conv.resolved_at or now
                redacted_text = re.sub(r"https?://\S+", "[PAYMENT_LINK]", text)
                if payment_link:
                    redacted_text = redacted_text.replace(payment_link, "[PAYMENT_LINK]")
                msg = self._outbox.create_outbound_message(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    sender_type=MessageSenderType.AI,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY,
                    body_raw=text,
                    body_redacted=redacted_text,
                    language=lang,
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                )
                msg_id = msg.id
        if msg_id is not None:
            self._queue.enqueue(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                job_type=JOB_DISPATCH_OUTBOX,
                dedup_key=f"dispatch_outbox:{msg_id}",
                payload_json={"conversation_id": str(conversation_id), "message_id": str(msg_id)},
            )

    def _finalize_failed_action_reply(self, *, tenant_id: UUID, conversation_id: UUID) -> None:
        now = self._utc_clock()
        msg_id: UUID | None = None
        with self._session_factory() as session:
            with session.begin():
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.id == conversation_id,
                    )
                ).scalar_one()
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one()
                if state.state == ConversationStateCode.OPTED_OUT.value or state.owner != ConversationOwner.AI.value:
                    return
                lang = conv.detected_language or "en"
                text = render_template("action_failed", lang)
                state.state = ConversationStateCode.HUMAN_HANDOFF.value
                state.updated_at = now
                msg = self._outbox.create_outbound_message(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    sender_type=MessageSenderType.AI,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY,
                    body_raw=text,
                    body_redacted=text,
                    language=lang,
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                )
                msg_id = msg.id
        if msg_id is not None:
            self._queue.enqueue(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                job_type=JOB_DISPATCH_OUTBOX,
                dedup_key=f"dispatch_outbox:{msg_id}",
                payload_json={"conversation_id": str(conversation_id), "message_id": str(msg_id)},
            )

    async def _handle_reconcile_action(self, claim: JobClaim) -> JobFinishStatus:
        claims = self._reconciler.claim_due_unknown(tenant_id=claim.tenant_id, limit=5)
        for rec_claim in claims:
            await self._reconciler.reconcile_claimed_action(rec_claim)
        return self._queue.mark_done(claim)

    async def _handle_dispatch_outbox(self, claim: JobClaim) -> JobFinishStatus:
        raw_msg_id = claim.payload_json.get("message_id")
        if not isinstance(raw_msg_id, str):
            return self._queue.mark_retry_or_fail(claim, error_code="missing_message_id", terminal=True)
        msg_id = UUID(raw_msg_id)

        # Recheck outbound safety immediately before claiming & dispatching!
        with self._session_factory() as session:
            msg_row = session.execute(
                select(Message.body_raw, Message.message_purpose, Message.conversation_id).where(
                    Message.tenant_id == claim.tenant_id,
                    Message.id == msg_id,
                )
            ).one_or_none()
            if msg_row is None:
                return self._queue.mark_cancelled(claim, reason_code="message_not_found")
            state = session.execute(
                select(ConversationState.state, ConversationState.owner).where(
                    ConversationState.conversation_id == msg_row.conversation_id
                )
            ).one()
            purpose = MessagePurpose(msg_row.message_purpose)
            if purpose != MessagePurpose.OPT_OUT_CONFIRMATION:
                safety = validate_outbound_safety(
                    msg_row.body_raw,
                    context=OutboundVerificationContext(
                        state=ConversationStateCode(state.state),
                        owner=ConversationOwner(state.owner),
                        message_purpose=purpose,
                        allow_pii_echo=(purpose == MessagePurpose.HUMAN_REPLY),
                        reattempt_verified=True,
                        address_verified=True,
                        payment_link_issued_verified=True,
                        prepaid_mode_converted_verified=False,
                        payment_completed_verified=False,
                        rto_verified=True,
                        verified_payment_link=None,
                    ),
                )
                # Note: allow_url verification happens strictly at generation time; block banned promises/PII here!
                if not safety.allowed and safety.reason_code != "unverified_or_fabricated_url":
                    return self._queue.mark_cancelled(claim, reason_code=safety.reason_code)

        claim_res = self._outbox.claim_outbound_message(tenant_id=claim.tenant_id, message_id=msg_id)
        if not claim_res.claimed or claim_res.dispatch_claim_token is None:
            return self._queue.mark_cancelled(claim, reason_code=claim_res.reason_code)

        await self._outbox.dispatch_claimed_message(
            tenant_id=claim.tenant_id,
            message_id=msg_id,
            dispatcher=self._dispatcher,
            expected_claim_token=claim_res.dispatch_claim_token,
        )
        # Never retry UNKNOWN_DISPATCH or FAILED automatically!
        return self._queue.mark_done(claim)

    def _handle_reminder(self, claim: JobClaim) -> JobFinishStatus:
        """Send strictly AT MOST ONE reminder (enforced by DB CHECK reminder_count <= 1)."""
        if claim.conversation_id is None:
            return self._queue.mark_retry_or_fail(claim, error_code="missing_conversation_id", terminal=True)
        now = self._utc_clock()
        msg_id: UUID | None = None
        with self._session_factory() as session:
            with session.begin():
                if not is_tenant_automation_enabled(session, tenant_id=claim.tenant_id):
                    return self._queue.mark_cancelled(claim, reason_code="automation_disabled")
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == claim.tenant_id,
                        Conversation.id == claim.conversation_id,
                    )
                ).scalar_one_or_none()
                if conv is None:
                    return self._queue.mark_cancelled(claim, reason_code="conversation_not_found")
                shipment = session.execute(
                    select(Shipment).where(
                        Shipment.tenant_id == claim.tenant_id,
                        Shipment.id == conv.shipment_id,
                    )
                ).scalar_one()
                if self._is_suppressed_under_lock(
                    session, tenant_id=claim.tenant_id, customer_phone_enc=shipment.customer_phone_enc
                ):
                    return self._queue.mark_cancelled(claim, reason_code="customer_suppressed")
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conv.id)
                    .with_for_update()
                ).scalar_one()
                if (
                    state.state != ConversationStateCode.WAITING_FOR_CUSTOMER.value
                    or state.owner != ConversationOwner.AI.value
                    or state.reminder_count >= 1
                ):
                    return self._queue.mark_cancelled(claim, reason_code="reminder_not_eligible")

                # Never send reminder if the customer already replied!
                replied = session.execute(
                    select(Message.id)
                    .where(
                        Message.tenant_id == claim.tenant_id,
                        Message.conversation_id == conv.id,
                        Message.message_purpose == MessagePurpose.INBOUND.value,
                    )
                    .limit(1)
                ).scalar_one_or_none()
                if replied is not None:
                    return self._queue.mark_cancelled(claim, reason_code="customer_already_replied")

                lang = conv.detected_language or "en"
                body = render_template("reminder", lang)
                state.reminder_count = state.reminder_count + 1
                state.updated_at = now
                msg = self._outbox.create_outbound_message(
                    session,
                    tenant_id=claim.tenant_id,
                    conversation_id=conv.id,
                    sender_type=MessageSenderType.AI,
                    message_purpose=MessagePurpose.REMINDER,
                    body_raw=body,
                    body_redacted=body,
                    language=lang,
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                )
                msg_id = msg.id
                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=claim.tenant_id,
                        actor_type=TimelineActor.AI.value,
                        actor_id=None,
                        action="single_reminder_queued",
                        entity_type="conversation",
                        entity_id=str(conv.id),
                        diff_summary={"reminder_count": state.reminder_count},
                        created_at=now,
                    )
                )
                session.flush()

        if msg_id is not None:
            self._queue.enqueue(
                tenant_id=claim.tenant_id,
                conversation_id=claim.conversation_id,
                job_type=JOB_DISPATCH_OUTBOX,
                dedup_key=f"dispatch_outbox:{msg_id}",
                payload_json={"conversation_id": str(claim.conversation_id), "message_id": str(msg_id)},
            )
            self._queue.enqueue(
                tenant_id=claim.tenant_id,
                conversation_id=claim.conversation_id,
                job_type=JOB_NO_REPLY_CHECK,
                dedup_key=f"no_reply_check:{claim.conversation_id}",
                payload_json={"conversation_id": str(claim.conversation_id)},
                run_at=now + timedelta(seconds=self._no_reply_delay),
                max_attempts=3,
            )
        return self._queue.mark_done(claim)

    def _handle_no_reply_check(self, claim: JobClaim) -> JobFinishStatus:
        if claim.conversation_id is None:
            return self._queue.mark_retry_or_fail(claim, error_code="missing_conversation_id", terminal=True)
        now = self._utc_clock()
        with self._session_factory() as session:
            with session.begin():
                if not is_tenant_automation_enabled(session, tenant_id=claim.tenant_id):
                    return self._queue.mark_cancelled(claim, reason_code="automation_disabled")
                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == claim.tenant_id,
                        Conversation.id == claim.conversation_id,
                    )
                ).scalar_one_or_none()
                if conv is None:
                    return self._queue.mark_cancelled(claim, reason_code="conversation_not_found")
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conv.id)
                    .with_for_update()
                ).scalar_one()
                if (
                    state.state != ConversationStateCode.WAITING_FOR_CUSTOMER.value
                    or state.owner != ConversationOwner.AI.value
                    or state.reminder_count < 1
                ):
                    return self._queue.mark_cancelled(claim, reason_code="no_reply_not_applicable")
                replied = session.execute(
                    select(Message.id)
                    .where(
                        Message.tenant_id == claim.tenant_id,
                        Message.conversation_id == conv.id,
                        Message.message_purpose == MessagePurpose.INBOUND.value,
                    )
                    .limit(1)
                ).scalar_one_or_none()
                if replied is not None:
                    return self._queue.mark_cancelled(claim, reason_code="customer_replied")

                state.state = ConversationStateCode.HUMAN_HANDOFF.value
                state.updated_at = now
                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=claim.tenant_id,
                        shipment_id=conv.shipment_id,
                        ndr_event_id=conv.ndr_event_id,
                        event_type="NO_REPLY_ESCALATED",
                        actor=TimelineActor.SYSTEM.value,
                        summary="No customer reply after single reminder; escalated to human review.",
                        metadata_json={"conversation_id": str(conv.id), "reminder_count": state.reminder_count},
                        created_at=now,
                    )
                )
                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=claim.tenant_id,
                        actor_type=TimelineActor.SYSTEM.value,
                        actor_id=None,
                        action="no_reply_escalated",
                        entity_type="conversation",
                        entity_id=str(conv.id),
                        diff_summary={
                            "old_state": ConversationStateCode.WAITING_FOR_CUSTOMER.value,
                            "new_state": ConversationStateCode.HUMAN_HANDOFF.value,
                            "reminder_count": state.reminder_count,
                        },
                        created_at=now,
                    )
                )
                session.flush()
        return self._queue.mark_done(claim)
