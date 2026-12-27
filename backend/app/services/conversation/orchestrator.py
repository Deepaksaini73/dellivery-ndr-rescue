"""ConversationOrchestrator coordinating Steps 1–20 of the NDR recovery pipeline (Phase 3.3).

Supports both:
    - **Evaluation mode (``is_eval=True``):** executes the full turn synchronously,
      including real TMS writes via the scoped single-attempt ``TMSClient`` and
      verified outcome responses BEFORE returning.
    - **Live mode (``is_eval=False``):** ``enqueue_inbound_message()`` executes
      hard safety gates (suppression, STOP, takeover, dedup) synchronously and
      enqueues ``PROCESS_INBOUND``; the worker invokes ``process_inbound_turn()``
      and enqueues ``EXECUTE_ACTION`` / ``DISPATCH_OUTBOX`` jobs.

Zero phase-2 duplication: strictly reuses ``SuppressionService``,
``ActionRevisionCreator``, ``ActionExecutor``, ``TransactionalOutboxService``,
``PincodePolicy``, and ``build_safe_ai_input()``.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.locks import acquire_suppression_advisory_locks
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    TimelineActor,
    TmsOptOutStatus,
)
from app.models.ops import AuditLog, BackgroundJob
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression
from app.services.ai import (
    AIExtractionResponse,
    AIExtractor,
    AIProviderOutcome,
    CollectedFieldFlags,
    DetectedLanguage,
    ModelPricing,
    SafeAIInput,
    build_encrypted_draft_updates,
    build_safe_ai_input,
    compute_response_cost_inr,
    decrypt_draft_field,
    detect_language,
    extract_deterministic_fields,
)
from app.services.conversation.recovery_planner import (
    AddressDraftStatus,
    PendingConfirmation,
    PlannerDecision,
    PlannerDecisionType,
    PlannerInput,
    RecoveryPolicyPlanner,
    RecoveryScenario,
    classify_short_confirmation,
)
from app.services.conversation.safety_guard import (
    OutboundVerificationContext,
    validate_outbound_safety,
)
from app.services.conversation.templates import render_template
from app.services.actions.exceptions import ActionServiceError
from app.services.actions.executor import ActionExecutor, ExecutionOutcome
from app.services.actions.revisions import ActionRevisionCreator
from app.services.actions.semantic_verifier import _extract_valid_https_url
from app.services.conversation.date_parser import parse_delivery_turn
from app.services.ingestion.models import IngestionOutcome, TenantContext
from app.services.ops.automation import is_tenant_automation_enabled
from app.services.ops.telemetry import ops_telemetry
from app.services.outbox.service import TransactionalOutboxService
from app.services.rules.models import RuleStatus
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import (
    StopProcessingOutcome,
    SuppressionService,
    build_opt_out_confirmation_text,
)

logger = logging.getLogger(__name__)

JOB_PROCESS_INBOUND = "PROCESS_INBOUND"
JOB_EXECUTE_ACTION = "EXECUTE_ACTION"
JOB_RECONCILE_ACTION = "RECONCILE_ACTION"
JOB_DISPATCH_OUTBOX = "DISPATCH_OUTBOX"
JOB_REMINDER = "REMINDER"
JOB_NO_REPLY_CHECK = "NO_REPLY_CHECK"

MAX_INBOUND_LENGTH = 4000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_text(raw: str) -> str:
    cleaned = "".join(ch for ch in raw if ch in ("\n", "\t") or (ord(ch) >= 0x20 and ord(ch) != 0x7F))
    cleaned = cleaned.replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(cleaned.split()).strip()


class TurnModeOutcome(StrEnum):
    PROCESSED = "PROCESSED"
    ENQUEUED = "ENQUEUED"
    DUPLICATE = "DUPLICATE"
    SUPPRESSED_OPTED_OUT = "SUPPRESSED_OPTED_OUT"
    SKIPPED_HUMAN_OWNER = "SKIPPED_HUMAN_OWNER"
    SKIPPED_AUTOMATION_DISABLED = "SKIPPED_AUTOMATION_DISABLED"


class InboundEnqueueResult(BaseModel):
    """Typed, PII-free result of synchronous live inbound intake."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: TurnModeOutcome
    conversation_id: UUID
    inbound_message_id: UUID | None = None
    job_id: UUID | None = None
    suppression_id: UUID | None = None
    opt_out_confirmation_message_id: UUID | None = None
    reason_code: str


class TurnExecutionResult(BaseModel):
    """Typed result of executing one conversation turn (zero raw PII logged)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: TurnModeOutcome
    conversation_id: UUID
    inbound_message_id: UUID | None = None
    outbound_message_id: UUID | None = None
    outbound_text: str | None = Field(default=None, repr=False)
    scenario: RecoveryScenario | None = None
    decision: PlannerDecisionType | None = None
    state: ConversationStateCode | None = None
    action_request_id: UUID | None = None
    action_status: ActionStatus | None = None
    enqueued_action_job_id: UUID | None = None
    detected_language: str | None = None
    token_cost_inr: Decimal | None = None
    reason_code: str
    duplicate: bool = False


class ConversationOrchestrator:
    """Coordinates inbound turns across Phase 2 safety/action services & Phase 3.2 AI."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        cipher: PIIEnvelopeCipher,
        phone_hasher: PhoneHasher,
        ai_extractor: AIExtractor,
        model_name: str,
        suppression_service: SuppressionService,
        outbox_service: TransactionalOutboxService,
        revision_creator: ActionRevisionCreator,
        action_executor: ActionExecutor | None = None,
        pincode_policy: PincodePolicy | None = None,
        planner: RecoveryPolicyPlanner | None = None,
        pricing: ModelPricing | None = None,
        pricing_catalog: Sequence[ModelPricing] | None = None,
        known_cities: frozenset[str] | None = None,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(ai_extractor, AIExtractor):
            raise TypeError("ai_extractor must implement AIExtractor protocol.")
        self._session_factory = session_factory
        self._cipher = cipher
        self._phone_hasher = phone_hasher
        self._ai_extractor = ai_extractor
        self._model_name = model_name
        self._suppression = suppression_service
        self._outbox = outbox_service
        self._revisions = revision_creator
        self._executor = action_executor
        self._pincode_policy = pincode_policy
        self._planner = planner or RecoveryPolicyPlanner()
        self._pricing = pricing
        self._pricing_catalog = pricing_catalog
        self._known_cities = known_cities
        self._utc_clock = utc_clock or _utcnow

    def _validate_inbound_text(self, raw_text: str) -> str:
        if not isinstance(raw_text, str):
            raise ValueError("Inbound message text must be a string.")
        if len(raw_text) > MAX_INBOUND_LENGTH:
            raise ValueError(f"Inbound message exceeds {MAX_INBOUND_LENGTH} characters.")
        normalized = _normalize_text(raw_text)
        if not normalized:
            raise ValueError("Inbound message must not be blank.")
        return normalized

    def _insert_inbound_message(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        body_raw: str,
        language: str | None,
        external_msg_id: str | None,
        now: datetime,
    ) -> tuple[UUID, bool]:
        """Insert INBOUND message row with optional external_msg_id dedup."""
        msg_id = uuid.uuid4()
        if external_msg_id:
            inserted_id = session.execute(
                pg_insert(Message)
                .values(
                    id=msg_id,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    sender_type=MessageSenderType.CUSTOMER.value,
                    message_purpose=MessagePurpose.INBOUND.value,
                    suppression_id=None,
                    body_raw=body_raw,
                    body_redacted=None,
                    language=language,
                    dispatch_status=None,
                    external_msg_id=external_msg_id,
                    created_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=["conversation_id", "external_msg_id"],
                    index_where=(Message.external_msg_id.is_not(None)),
                )
                .returning(Message.id)
            ).scalar_one_or_none()
            if inserted_id is None:
                existing_id = session.execute(
                    select(Message.id).where(
                        Message.conversation_id == conversation_id,
                        Message.external_msg_id == external_msg_id,
                    )
                ).scalar_one()
                return existing_id, False
            return inserted_id, True

        session.add(
            Message(
                id=msg_id,
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                sender_type=MessageSenderType.CUSTOMER.value,
                message_purpose=MessagePurpose.INBOUND.value,
                suppression_id=None,
                body_raw=body_raw,
                body_redacted=None,
                language=language,
                dispatch_status=None,
                external_msg_id=None,
                created_at=now,
            )
        )
        session.flush()
        return msg_id, True

    def _enqueue_job(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        job_type: str,
        dedup_key: str,
        payload_json: dict[str, Any],
        now: datetime,
        max_attempts: int = 5,
    ) -> UUID | None:
        return session.execute(
            pg_insert(BackgroundJob)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                job_type=job_type,
                dedup_key=dedup_key,
                payload_json=payload_json,
                status=BackgroundJobStatus.PENDING.value,
                run_at=now,
                attempts=0,
                max_attempts=max_attempts,
                created_at=now,
            )
            .on_conflict_do_nothing(
                index_elements=["tenant_id", "dedup_key"],
                index_where=text("status IN ('PENDING', 'RUNNING')"),
            )
            .returning(BackgroundJob.id)
        ).scalar_one_or_none()

    def _load_conv_meta(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
    ) -> tuple[Conversation, ConversationState, NdrEvent, Shipment]:
        conv = session.execute(
            select(Conversation).where(
                Conversation.tenant_id == tenant_id,
                Conversation.id == conversation_id,
            )
        ).scalar_one_or_none()
        if conv is None:
            raise LookupError("Conversation not found for tenant.")
        state = session.execute(
            select(ConversationState).where(ConversationState.conversation_id == conv.id)
        ).scalar_one()
        ndr = session.execute(
            select(NdrEvent).where(NdrEvent.tenant_id == tenant_id, NdrEvent.id == conv.ndr_event_id)
        ).scalar_one()
        shipment = session.execute(
            select(Shipment).where(Shipment.tenant_id == tenant_id, Shipment.id == conv.shipment_id)
        ).scalar_one()
        return conv, state, ndr, shipment

    def _is_phone_suppressed(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        customer_phone_enc: str | None,
    ) -> bool:
        if not customer_phone_enc:
            return True  # Fail closed!
        try:
            raw_phone = self._cipher.decrypt(customer_phone_enc, aad=f"{tenant_id}:customer_phone_enc")
            candidates = self._phone_hasher.hash_phone_candidates(raw_phone)
        except CryptoError:
            return True
        acquire_suppression_advisory_locks(session, tenant_id=tenant_id, candidate_hashes=candidates)
        found = session.execute(
            select(CustomerSuppression.id)
            .where(
                CustomerSuppression.tenant_id == tenant_id,
                CustomerSuppression.phone_hash.in_(candidates),
            )
            .limit(1)
        ).scalar_one_or_none()
        return found is not None

    def enqueue_inbound_message(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        raw_text: str,
        external_msg_id: str | None = None,
    ) -> InboundEnqueueResult:
        """Live mode intake (Steps 1–6 sync + enqueue PROCESS_INBOUND job)."""
        normalized = self._validate_inbound_text(raw_text)
        now = self._utc_clock()
        lang_res = detect_language(raw_text)

        # Check conversation & STOP gate first.
        with self._session_factory() as session:
            with session.begin():
                conv, state, _ndr, shipment = self._load_conv_meta(
                    session, tenant_id=tenant_id, conversation_id=conversation_id
                )
                msg_id, is_new = self._insert_inbound_message(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    body_raw=raw_text,
                    language=lang_res.language.value,
                    external_msg_id=external_msg_id,
                    now=now,
                )
                if not is_new:
                    return InboundEnqueueResult(
                        outcome=TurnModeOutcome.DUPLICATE,
                        conversation_id=conversation_id,
                        inbound_message_id=msg_id,
                        reason_code="duplicate_inbound_message",
                    )

                already_suppressed = (
                    state.state == ConversationStateCode.OPTED_OUT.value
                    or self._is_phone_suppressed(
                        session, tenant_id=tenant_id, customer_phone_enc=shipment.customer_phone_enc
                    )
                )
                owner_is_human = state.owner == ConversationOwner.HUMAN.value

        # Explicit STOP check runs outside the insert txn because SuppressionService owns its txn/locks.
        stop_res = self._suppression.process_inbound_message(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            raw_message_text=raw_text,
            source="stop_keyword",
        )
        if stop_res.outcome == StopProcessingOutcome.SUPPRESSED_OPTED_OUT and stop_res.suppression_id is not None:
            conf_msg_id = self._suppression.enqueue_opt_out_confirmation(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                suppression_id=stop_res.suppression_id,
                language=lang_res.language.value,
            )
            return InboundEnqueueResult(
                outcome=TurnModeOutcome.SUPPRESSED_OPTED_OUT,
                conversation_id=conversation_id,
                inbound_message_id=msg_id,
                suppression_id=stop_res.suppression_id,
                opt_out_confirmation_message_id=conf_msg_id,
                reason_code=stop_res.reason_code,
            )

        if already_suppressed:
            return InboundEnqueueResult(
                outcome=TurnModeOutcome.SUPPRESSED_OPTED_OUT,
                conversation_id=conversation_id,
                inbound_message_id=msg_id,
                reason_code="already_suppressed",
            )

        if owner_is_human:
            return InboundEnqueueResult(
                outcome=TurnModeOutcome.SKIPPED_HUMAN_OWNER,
                conversation_id=conversation_id,
                inbound_message_id=msg_id,
                reason_code="human_owner_active",
            )

        with self._session_factory() as session:
            with session.begin():
                job_id = self._enqueue_job(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    job_type=JOB_PROCESS_INBOUND,
                    dedup_key=f"process_inbound:{msg_id}",
                    payload_json={
                        "conversation_id": str(conversation_id),
                        "inbound_message_id": str(msg_id),
                    },
                    now=now,
                )
        return InboundEnqueueResult(
            outcome=TurnModeOutcome.ENQUEUED,
            conversation_id=conversation_id,
            inbound_message_id=msg_id,
            job_id=job_id,
            reason_code="process_inbound_enqueued",
        )

    async def handle_inbound_turn(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID,
        raw_text: str,
        external_msg_id: str | None = None,
        existing_inbound_message_id: UUID | None = None,
        is_eval: bool = False,
        execute_sync: bool = False,
        known_customer_name: str | None = None,
    ) -> TurnExecutionResult:
        """Execute full Steps 1–20 turn pipeline.

        Synchronous TMS execution runs ONLY when ``is_eval=True`` or explicitly
        requested via ``execute_sync=True`` (used by the bounded tenant-scoped
        customer-chat endpoint without bypassing any safety, revision,
        idempotency, suppression, or takeover checks).
        """
        _ = self._validate_inbound_text(raw_text)
        now = self._utc_clock()
        lang_res = detect_language(raw_text)

        # --- Step 1–6: Load context, dedup inbound, check suppression & takeover ---
        with self._session_factory() as session:
            with session.begin():
                conv, state, ndr, shipment = self._load_conv_meta(
                    session, tenant_id=tenant_id, conversation_id=conversation_id
                )
                if existing_inbound_message_id is not None:
                    inbound_msg_id = existing_inbound_message_id
                    is_new = True
                else:
                    inbound_msg_id, is_new = self._insert_inbound_message(
                        session,
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        body_raw=raw_text,
                        language=lang_res.language.value,
                        external_msg_id=external_msg_id,
                        now=now,
                    )
                if not is_new:
                    return TurnExecutionResult(
                        outcome=TurnModeOutcome.DUPLICATE,
                        conversation_id=conversation_id,
                        inbound_message_id=inbound_msg_id,
                        state=ConversationStateCode(state.state),
                        detected_language=lang_res.language.value,
                        reason_code="duplicate_inbound_message",
                        duplicate=True,
                    )

                already_suppressed = (
                    state.state == ConversationStateCode.OPTED_OUT.value
                    or self._is_phone_suppressed(
                        session, tenant_id=tenant_id, customer_phone_enc=shipment.customer_phone_enc
                    )
                )
                conv_state_code = ConversationStateCode(state.state)
                conv_owner = ConversationOwner(state.owner)
                low_conf_count = state.low_conf_count
                reminder_count = state.reminder_count
                collected_existing = dict(state.collected_data or {})
                ndr_id = ndr.id
                ndr_reason = ndr.reason_code
                attempt_no = ndr.attempt_no
                ndr_items_json = ndr.items_json
                shipment_id = shipment.id
                shipment_awb = shipment.awb
                shipment_brand = shipment.brand_name
                shipment_city = shipment.city
                shipment_pincode = shipment.pincode
                cod_amount_inr = shipment.cod_amount_inr
                payment_mode = shipment.payment_mode
                prev_conv_lang = conv.detected_language

                current_actions = list(
                    session.execute(
                        select(ActionRequest)
                        .where(
                            ActionRequest.tenant_id == tenant_id,
                            ActionRequest.ndr_event_id == ndr_id,
                            ActionRequest.is_current.is_(True),
                        )
                        .order_by(ActionRequest.updated_at.desc())
                    ).scalars()
                )
                in_flight_statuses = {
                    ActionStatus.PENDING.value,
                    ActionStatus.IN_PROGRESS.value,
                    ActionStatus.UNKNOWN.value,
                }
                completed_action_types: set[ActionType] = set()
                in_flight_action_types: set[ActionType] = set()
                completed_reattempt_date: str | None = None
                completed_reattempt_slot: str | None = None
                for act in current_actions:
                    try:
                        act_type = ActionType(act.action_type)
                    except ValueError:
                        continue
                    if act.status in in_flight_statuses:
                        in_flight_action_types.add(act_type)
                    elif act.status == ActionStatus.SUCCEEDED.value:
                        completed_action_types.add(act_type)
                        if act_type == ActionType.REATTEMPT and isinstance(act.payload_json, dict):
                            raw_d = act.payload_json.get("date")
                            raw_s = act.payload_json.get("slot")
                            if isinstance(raw_d, str):
                                completed_reattempt_date = raw_d
                            if isinstance(raw_s, str):
                                completed_reattempt_slot = raw_s

                in_flight_row = next(
                    (a for a in current_actions if a.status in in_flight_statuses),
                    None,
                )
                latest_action = in_flight_row or (current_actions[0] if current_actions else None)
                active_action_status = ActionStatus(latest_action.status) if latest_action else None
                active_action_type = ActionType(latest_action.action_type) if latest_action else None
                active_reattempt_date: str | None = completed_reattempt_date
                active_reattempt_slot: str | None = completed_reattempt_slot
                if (
                    latest_action is not None
                    and active_action_type == ActionType.REATTEMPT
                    and isinstance(latest_action.payload_json, dict)
                ):
                    raw_d = latest_action.payload_json.get("date")
                    raw_s = latest_action.payload_json.get("slot")
                    active_reattempt_date = raw_d if isinstance(raw_d, str) else active_reattempt_date
                    active_reattempt_slot = raw_s if isinstance(raw_s, str) else active_reattempt_slot

                # Load strictly redacted previous turns (last 15 persisted; NEVER body_raw!).
                recent_rows = list(
                    session.execute(
                        select(Message.body_redacted)
                        .where(
                            Message.tenant_id == tenant_id,
                            Message.conversation_id == conversation_id,
                            Message.id != inbound_msg_id,
                            Message.body_redacted.is_not(None),
                        )
                        .order_by(Message.created_at.desc())
                        .limit(15)
                    ).scalars()
                )
                recent_redacted = tuple(reversed(recent_rows))
                # SafeAIInput contract caps recent_redacted_turns at 6 turns for prompt budget.
                ai_recent_redacted = recent_redacted[-6:]

        # Step 4: STOP check (independent of Gemini and automation kill switch).
        try:
            stop_res = self._suppression.process_inbound_message(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                raw_message_text=raw_text,
                source="stop_keyword",
            )
        except Exception:
            ops_telemetry.record_stop_failure()
            raise
        if stop_res.outcome == StopProcessingOutcome.SUPPRESSED_OPTED_OUT and stop_res.suppression_id is not None:
            tms_opt_status = stop_res.tms_opt_out_status or TmsOptOutStatus.PENDING
            if (is_eval or execute_sync) and self._executor is not None:
                try:
                    rev = await self._create_action_revision(
                        tenant_id=tenant_id,
                        ndr_event_id=ndr_id,
                        conversation_id=conversation_id,
                        shipment_id=shipment_id,
                        action_type=ActionType.OPT_OUT,
                        raw_payload={},
                        business_intent_id=f"conv-{conversation_id.hex}-msg-{inbound_msg_id.hex}-opt_out",
                    )
                    exec_res = await self._executor.execute_action(
                        tenant_id=tenant_id,
                        action_request_id=rev.action_request_id,
                    )
                    if exec_res.outcome == ExecutionOutcome.SUCCEEDED:
                        tms_opt_status = TmsOptOutStatus.SUCCEEDED
                    elif exec_res.outcome == ExecutionOutcome.UNKNOWN:
                        tms_opt_status = TmsOptOutStatus.UNKNOWN
                    else:
                        tms_opt_status = TmsOptOutStatus.FAILED_NEEDS_REVIEW
                    self._suppression.sync_tms_opt_out_status(
                        tenant_id=tenant_id,
                        suppression_id=stop_res.suppression_id,
                        new_status=tms_opt_status,
                    )
                except ActionServiceError:
                    tms_opt_status = TmsOptOutStatus.FAILED_NEEDS_REVIEW
                    self._suppression.sync_tms_opt_out_status(
                        tenant_id=tenant_id,
                        suppression_id=stop_res.suppression_id,
                        new_status=tms_opt_status,
                    )

            conf_msg_id = self._suppression.enqueue_opt_out_confirmation(
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                suppression_id=stop_res.suppression_id,
                language=lang_res.language.value,
            )
            conf_text = build_opt_out_confirmation_text(tms_opt_status, lang_res.language.value)
            return TurnExecutionResult(
                outcome=TurnModeOutcome.SUPPRESSED_OPTED_OUT,
                conversation_id=conversation_id,
                inbound_message_id=inbound_msg_id,
                outbound_message_id=conf_msg_id,
                outbound_text=conf_text,
                scenario=RecoveryScenario.EXPLICIT_STOP,
                decision=PlannerDecisionType.OPT_OUT_FLOW,
                state=ConversationStateCode.OPTED_OUT,
                detected_language=lang_res.language.value,
                reason_code=stop_res.reason_code,
            )

        if already_suppressed:
            return TurnExecutionResult(
                outcome=TurnModeOutcome.SUPPRESSED_OPTED_OUT,
                conversation_id=conversation_id,
                inbound_message_id=inbound_msg_id,
                scenario=RecoveryScenario.EXPLICIT_STOP,
                decision=PlannerDecisionType.OPT_OUT_FLOW,
                state=ConversationStateCode.OPTED_OUT,
                detected_language=lang_res.language.value,
                reason_code="already_suppressed",
            )

        # Step 5: Human takeover pauses AI completely.
        if conv_owner == ConversationOwner.HUMAN:
            return TurnExecutionResult(
                outcome=TurnModeOutcome.SKIPPED_HUMAN_OWNER,
                conversation_id=conversation_id,
                inbound_message_id=inbound_msg_id,
                scenario=RecoveryScenario.HUMAN_TAKEOVER,
                decision=PlannerDecisionType.SKIP_HUMAN_OWNED,
                state=conv_state_code,
                detected_language=lang_res.language.value,
                reason_code="human_owner_active",
            )

        # Step 5b (GAP-17): Tenant automation kill switch pauses autonomous AI/TMS execution.
        # Note: STOP suppression already ran above and ALWAYS takes precedence.
        with self._session_factory() as auto_session:
            automation_on = is_tenant_automation_enabled(auto_session, tenant_id=tenant_id)
        if not automation_on:
            return TurnExecutionResult(
                outcome=TurnModeOutcome.SKIPPED_AUTOMATION_DISABLED,
                conversation_id=conversation_id,
                inbound_message_id=inbound_msg_id,
                state=conv_state_code,
                detected_language=lang_res.language.value,
                reason_code="automation_disabled",
            )

        # --- Step 10: Local deterministic extraction & encrypted draft merge ---
        # Augment known_cities with the shipment's own city so any Indian city splits line1 cleanly
        # AND is reliably masked as [CITY] by evaluate_pii_gate before Gemini sees it.
        effective_known_cities: frozenset[str] | None = self._known_cities
        if isinstance(shipment_city, str) and shipment_city.strip():
            from app.services.ai.extractor import DEFAULT_KNOWN_CITIES

            base_cities = self._known_cities if self._known_cities is not None else DEFAULT_KNOWN_CITIES
            effective_known_cities = base_cities | frozenset({shipment_city.strip().lower()})

        det = extract_deterministic_fields(raw_text, known_cities=effective_known_cities)
        merged_draft = dict(collected_existing)
        persistent_pin_conflict = bool(merged_draft.get("pincode_conflict"))
        enc_updates = build_encrypted_draft_updates(
            cipher=self._cipher,
            tenant_id=tenant_id,
            extraction=det,
        )
        # Only mutate address draft while ADDRESS_UPDATE has not already succeeded on this NDR.
        if ActionType.ADDRESS_UPDATE not in completed_action_types:
            if det.line1:
                merged_draft["line1_enc"] = enc_updates["line1_enc"]
                merged_draft["has_line1"] = True
            if det.landmark:
                merged_draft["landmark_enc"] = enc_updates["landmark_enc"]
                merged_draft["has_landmark"] = True
            if det.city:
                # Explicit customer city always wins and is never overwritten by shipment.city.
                merged_draft["city"] = det.city
                merged_draft["city_source"] = "customer"
                merged_draft["has_city"] = True
            elif (
                not merged_draft.get("city")
                and isinstance(shipment_city, str)
                and shipment_city.strip()
                and (
                    det.line1
                    or det.landmark
                    or det.pincode
                    or det.invalid_pincode_candidates
                )
            ):
                # Safe context fallback: fill city ONLY when customer is explicitly updating address.
                merged_draft["city"] = shipment_city.strip()
                merged_draft["city_source"] = "shipment"
                merged_draft["has_city"] = True

        # Within-turn conflicting pincodes must also persist a durable conflict marker.
        within_turn_pin_conflict = (
            "multiple_pincode_candidates" in det.ambiguity_reason_codes
            or "conflicting_pincode_candidates" in det.ambiguity_reason_codes
        )
        skip_pin_check_this_turn = ActionType.ADDRESS_UPDATE in completed_action_types
        if ActionType.ADDRESS_UPDATE not in completed_action_types:
            if within_turn_pin_conflict:
                persistent_pin_conflict = True
                merged_draft["pincode_conflict"] = True
                merged_draft.pop("pincode", None)
                merged_draft["has_pincode"] = False
                merged_draft.pop("pincode_verified_valid", None)
                merged_draft.pop("pincode_verified_serviceable", None)
                merged_draft.pop("pending_confirmation", None)
                skip_pin_check_this_turn = True
            elif det.pincode:
                prev_pin = merged_draft.get("pincode")
                prev_serv = merged_draft.get("pincode_verified_serviceable")
                prev_valid = merged_draft.get("pincode_verified_valid")
                # New valid pincode conflicts with previously verified serviceable pincode ->
                # persist durable conflict marker and clear the old pincode so it can NEVER execute!
                if (
                    not persistent_pin_conflict
                    and isinstance(prev_pin, str)
                    and prev_pin != det.pincode
                    and prev_valid is True
                    and prev_serv is True
                ):
                    persistent_pin_conflict = True
                    merged_draft["pincode_conflict"] = True
                    merged_draft.pop("pincode", None)
                    merged_draft["has_pincode"] = False
                    merged_draft.pop("pincode_verified_valid", None)
                    merged_draft.pop("pincode_verified_serviceable", None)
                    merged_draft.pop("pending_confirmation", None)
                    skip_pin_check_this_turn = True
                else:
                    # Either normal entry OR explicit single pincode supplied to resolve an active conflict.
                    # NOTE: keep pincode_conflict=True until serviceability validation succeeds below!
                    merged_draft["pincode"] = det.pincode
                    merged_draft["has_pincode"] = True
                    merged_draft["pincode_invalid_format"] = False
                    merged_draft.pop("pincode_verified_valid", None)
                    merged_draft.pop("pincode_verified_serviceable", None)
            elif det.invalid_pincode_candidates:
                merged_draft["pincode_invalid_format"] = True
                merged_draft["pincode_verified_valid"] = False
                merged_draft["pincode_verified_serviceable"] = None

        # Check live pincode serviceability OUTSIDE DB locks when a valid 6-digit pincode is present.
        # Strictly track `valid` and `serviceable` independently — never infer valid=True from serviceable!
        raw_valid = merged_draft.get("pincode_verified_valid")
        raw_serv = merged_draft.get("pincode_verified_serviceable")
        pin_valid: bool | None = raw_valid if isinstance(raw_valid, bool) else None
        pin_serviceable: bool | None = raw_serv if isinstance(raw_serv, bool) else None
        candidate_pin = merged_draft.get("pincode")
        if (
            not skip_pin_check_this_turn
            and self._pincode_policy is not None
            and isinstance(candidate_pin, str)
            and (pin_valid is None or pin_serviceable is None)
            and not det.invalid_pincode_candidates
            and not det.has_conflicting_values
        ):
            pin_decision = await self._pincode_policy.validate_pincode_serviceability(candidate_pin)
            meta_valid = pin_decision.metadata.get("valid")
            meta_serv = pin_decision.metadata.get("serviceable")
            pin_valid = meta_valid if isinstance(meta_valid, bool) else None
            pin_serviceable = meta_serv if isinstance(meta_serv, bool) else None

            if pin_decision.allowed and pin_valid is True and pin_serviceable is True:
                merged_draft["pincode_verified_valid"] = True
                merged_draft["pincode_verified_serviceable"] = True
                # Only clear durable pincode conflict AFTER explicit new pincode passes format + TMS validation!
                if persistent_pin_conflict and det.pincode:
                    persistent_pin_conflict = False
                    merged_draft.pop("pincode_conflict", None)
            elif pin_decision.status == RuleStatus.POLICY_REJECTED:
                merged_draft["pincode_verified_valid"] = pin_valid
                merged_draft["pincode_verified_serviceable"] = pin_serviceable
                if persistent_pin_conflict:
                    merged_draft["pincode_conflict"] = True
            else:
                # Verification unavailable or incomplete flags: fail closed as unknown (None).
                merged_draft["pincode_verified_valid"] = pin_valid
                merged_draft["pincode_verified_serviceable"] = pin_serviceable
                if persistent_pin_conflict:
                    merged_draft["pincode_conflict"] = True

        raw_city_source = merged_draft.get("city_source")
        city_source = raw_city_source if raw_city_source in ("customer", "shipment") else None
        draft_status = AddressDraftStatus(
            has_line1=bool(merged_draft.get("has_line1")),
            has_landmark=bool(merged_draft.get("has_landmark")),
            has_city=bool(merged_draft.get("has_city")),
            has_pincode=bool(merged_draft.get("has_pincode")) and not persistent_pin_conflict,
            pincode_invalid_format=bool(merged_draft.get("pincode_invalid_format")) or (pin_valid is False),
            pincode_verified_serviceable=(
                pin_serviceable if (pin_valid is True and not persistent_pin_conflict) else None
            ),
            has_conflict=det.has_conflicting_values or persistent_pin_conflict,
            city_source=city_source,
        )

        # Load optional non-PII pending confirmation context (Phase 5.1B Fix 4).
        pending_conf: PendingConfirmation | None = None
        raw_pc = merged_draft.get("pending_confirmation")
        if isinstance(raw_pc, dict):
            try:
                pending_conf = PendingConfirmation.model_validate(raw_pc)
            except Exception:
                pending_conf = None
        short_conf_signal = classify_short_confirmation(raw_text)

        # --- Steps 11–13: PII gate -> AIExtractor (ONLY if safe & no hard-stop/unsupported script) ---
        ambiguous_stop = stop_res.outcome == StopProcessingOutcome.AMBIGUOUS_FAIL_CLOSED
        unsupported_lang = (
            lang_res.language == DetectedLanguage.TA
            or lang_res.reason_code == "unsupported_script_detected"
        )
        safe_ai_input: SafeAIInput | None = None
        ai_resp: AIExtractionResponse | None = None
        pii_failed_closed = False
        extraction_failed = False

        if not ambiguous_stop and not unsupported_lang and not det.abuse_detected:
            flags = CollectedFieldFlags(
                has_line1=draft_status.has_line1,
                has_landmark=draft_status.has_landmark,
                has_pincode=draft_status.has_pincode,
                has_city=draft_status.has_city,
            )
            try:
                safe_ai_input = build_safe_ai_input(
                    text=raw_text,
                    ndr_reason_code=ndr_reason,
                    attempt_no=attempt_no,
                    payment_mode=payment_mode,
                    collected_flags=flags,
                    recent_redacted_turns=ai_recent_redacted,
                    known_customer_name=known_customer_name,
                    known_cities=effective_known_cities,
                )
            except ValueError:
                pii_failed_closed = True

            if safe_ai_input is not None:
                ai_resp = await self._ai_extractor.extract(safe_ai_input)
                if ai_resp.outcome != AIProviderOutcome.OK or ai_resp.result is None:
                    extraction_failed = True
                    ops_telemetry.record_gemini_error()
                    ops_telemetry.record_gemini_fallback()

        # --- Step 14–15: Deterministic persistent workflow + RecoveryPolicyPlanner ---
        existing_workflow = (
            dict(collected_existing.get("workflow"))
            if isinstance(collected_existing.get("workflow"), dict)
            else {}
        )
        wf_collected = (
            dict(existing_workflow.get("collected"))
            if isinstance(existing_workflow.get("collected"), dict)
            else {}
        )
        wf_active_intent = (
            str(existing_workflow.get("active_intent"))
            if isinstance(existing_workflow.get("active_intent"), str)
            else None
        )
        wf_collected_date = (
            str(wf_collected.get("date"))
            if isinstance(wf_collected.get("date"), str)
            else None
        )
        raw_wf_slot = wf_collected.get("slot")
        wf_collected_slot = (
            raw_wf_slot if raw_wf_slot in ("morning", "afternoon", "evening") else None
        )
        wf_last_rejected_date = (
            str(wf_collected.get("last_rejected_date"))
            if isinstance(wf_collected.get("last_rejected_date"), str)
            else None
        )
        parsed_turn = parse_delivery_turn(
            raw_text,
            now_utc=now,
            last_rejected_date_iso=wf_last_rejected_date,
        )
        day_mismatch_params = (
            {
                "date": parsed_turn.mismatch_date_iso,
                "actual_day": parsed_turn.actual_weekday,
                "stated_day": parsed_turn.stated_weekday,
            }
            if (
                parsed_turn.has_day_date_mismatch
                and parsed_turn.mismatch_date_iso
                and parsed_turn.actual_weekday
                and parsed_turn.stated_weekday
            )
            else None
        )

        # Preserve customer language across short neutral replies (e.g. "evening", "28 december").
        wf_lang = existing_workflow.get("language") or prev_conv_lang
        valid_prev_lang = (
            DetectedLanguage(wf_lang)
            if isinstance(wf_lang, str) and wf_lang in ("en", "hi", "hinglish", "ta")
            else None
        )
        ai_lang = (
            ai_resp.result.language
            if ai_resp is not None and ai_resp.result is not None and ai_resp.result.language != DetectedLanguage.UNKNOWN
            else None
        )
        is_short_neutral_turn = len(raw_text.strip().split()) <= 4 and (
            parsed_turn.slot is not None
            or parsed_turn.date_iso is not None
            or short_conf_signal is not None
        )
        if lang_res.language == DetectedLanguage.TA or lang_res.reason_code == "unsupported_script_detected":
            effective_lang = lang_res.language
        elif lang_res.language in (DetectedLanguage.HI, DetectedLanguage.HINGLISH):
            effective_lang = lang_res.language
        elif is_short_neutral_turn and valid_prev_lang is not None and valid_prev_lang != DetectedLanguage.TA:
            effective_lang = valid_prev_lang
        elif ai_lang is not None:
            effective_lang = ai_lang
        elif lang_res.language != DetectedLanguage.UNKNOWN:
            effective_lang = lang_res.language
        elif valid_prev_lang is not None:
            effective_lang = valid_prev_lang
        else:
            effective_lang = DetectedLanguage.EN

        has_new_address_input_this_turn = bool(
            det.line1
            or det.landmark
            or det.pincode
            or det.invalid_pincode_candidates
            or (det.city and (parsed_turn.has_address_cue or wf_active_intent == "ADDRESS_CORRECTION"))
        )
        planner_input = PlannerInput(
            current_state=conv_state_code,
            owner=conv_owner,
            language=effective_lang,
            suppressed=False,
            explicit_stop_detected=False,
            ambiguous_stop_detected=ambiguous_stop,
            unsupported_language_fail_closed=unsupported_lang,
            abuse_detected=det.abuse_detected,
            pii_gate_failed_closed=pii_failed_closed,
            low_conf_count=low_conf_count,
            reminder_count=reminder_count,
            active_action_status=active_action_status,
            active_action_type=active_action_type,
            active_action_reattempt_date=active_reattempt_date,
            active_action_reattempt_slot=active_reattempt_slot,
            completed_action_types=frozenset(completed_action_types),
            in_flight_action_types=frozenset(in_flight_action_types),
            completed_reattempt_date=completed_reattempt_date,
            completed_reattempt_slot=completed_reattempt_slot,
            has_new_address_input_this_turn=has_new_address_input_this_turn,
            pending_confirmation=pending_conf,
            short_confirmation_signal=short_conf_signal,
            extraction=ai_resp.result if ai_resp is not None else None,
            extraction_failed=extraction_failed,
            payment_mode=payment_mode,
            address_draft=draft_status,
            active_intent=wf_active_intent,
            collected_date_iso=wf_collected_date,
            collected_slot=wf_collected_slot,  # type: ignore[arg-type]
            parsed_date_iso=parsed_turn.date_iso,
            parsed_slot=parsed_turn.slot,
            parsed_reschedule_cue=parsed_turn.has_reschedule_cue,
            parsed_day_mismatch_params=day_mismatch_params,
            parsed_date_ambiguous=parsed_turn.date_ambiguous,
            parsed_explicit_other_intent=parsed_turn.explicit_other_intent,
            parsed_info_question_kind=parsed_turn.info_question_kind,
            parsed_requests_human=parsed_turn.requests_human,
            parsed_has_prepaid_cue=parsed_turn.has_prepaid_cue,
            parsed_has_address_cue=parsed_turn.has_address_cue,
            now_utc=now,
        )
        decision = self._planner.plan(planner_input)

        # Persist updated structured workflow state (non-PII ONLY; zero DB migration needed!).
        next_wf_collected = dict(wf_collected)
        next_wf_intent = wf_active_intent
        if decision.reason_code.startswith("verified_info_question_"):
            # Answering a factual question preserves the active workflow intact!
            pass
        elif decision.scenario == RecoveryScenario.REATTEMPT_SCHEDULING and decision.decision in (
            PlannerDecisionType.ASK_MISSING_FIELD,
            PlannerDecisionType.CREATE_ACTION,
        ):
            next_wf_intent = "REATTEMPT_REQUEST"
            if decision.decision == PlannerDecisionType.CREATE_ACTION:
                next_wf_collected["date"] = (
                    decision.action_payload.get("date")
                    if isinstance(decision.action_payload, dict)
                    else None
                )
                next_wf_collected["slot"] = (
                    decision.action_payload.get("slot")
                    if isinstance(decision.action_payload, dict)
                    else None
                )
                next_wf_collected.pop("last_rejected_date", None)
                next_wf_collected.pop("last_rejected_reason", None)
            elif decision.reason_code in (
                "reattempt_date_sunday",
                "reattempt_date_past",
                "reattempt_date_out_of_window",
            ):
                rej_date = parsed_turn.date_iso or wf_collected_date
                if rej_date:
                    next_wf_collected["last_rejected_date"] = rej_date
                next_wf_collected["last_rejected_reason"] = decision.reason_code
                next_wf_collected["date"] = None
                if parsed_turn.slot or wf_collected_slot:
                    next_wf_collected["slot"] = parsed_turn.slot or wf_collected_slot
            elif decision.reason_code == "reattempt_day_date_mismatch":
                next_wf_collected["date"] = None
                if parsed_turn.slot or wf_collected_slot:
                    next_wf_collected["slot"] = parsed_turn.slot or wf_collected_slot
            else:
                if parsed_turn.date_iso:
                    next_wf_collected["date"] = parsed_turn.date_iso
                if parsed_turn.slot:
                    next_wf_collected["slot"] = parsed_turn.slot
        elif decision.scenario == RecoveryScenario.ADDRESS_CORRECTION_PINCODE:
            next_wf_intent = "ADDRESS_CORRECTION"
        elif decision.scenario == RecoveryScenario.PREPAID_CONVERSION:
            next_wf_intent = "PREPAID_CONVERSION"
        elif decision.scenario == RecoveryScenario.NEVER_ORDERED:
            next_wf_intent = "REFUSAL_RTO"
        elif decision.decision in (
            PlannerDecisionType.OPT_OUT_FLOW,
            PlannerDecisionType.POLITE_CLOSE_ABUSE,
        ):
            next_wf_intent = None
            next_wf_collected = {}

        merged_draft["workflow"] = {
            "active_intent": next_wf_intent,
            "workflow_state": decision.next_state.value,
            "collected": next_wf_collected,
            "missing_fields": list(decision.missing_fields),
            "pending_action": decision.action_type.value if decision.action_type else None,
            "language": effective_lang.value,
            "last_successful_action": existing_workflow.get("last_successful_action"),
        }

        # Update/clear non-PII pending confirmation metadata strictly from planner decision.
        if decision.template_key == "confirm_prepaid":
            merged_draft["pending_confirmation"] = PendingConfirmation(
                kind="prepaid",
                asked_at_utc=now,
            ).model_dump(mode="json")
        elif decision.template_key == "confirm_never_ordered_rto":
            merged_draft["pending_confirmation"] = PendingConfirmation(
                kind="never_ordered_rto",
                asked_at_utc=now,
            ).model_dump(mode="json")
        elif decision.template_key == "confirm_reattempt" and decision.template_params.get("date") and decision.template_params.get("slot"):
            merged_draft["pending_confirmation"] = PendingConfirmation(
                kind="reattempt",
                asked_at_utc=now,
                date_iso=decision.template_params["date"],
                slot=decision.template_params["slot"],  # type: ignore[arg-type]
            ).model_dump(mode="json")
        else:
            merged_draft.pop("pending_confirmation", None)

        # --- Step 16–18: Action creation (& sync execution in eval mode) ---
        action_request_id: UUID | None = None
        action_status: ActionStatus | None = None
        enqueued_action_job_id: UUID | None = None
        ver_ctx = OutboundVerificationContext(
            state=decision.next_state,
            owner=conv_owner,
            suppressed=False,
            message_purpose=MessagePurpose.NORMAL_RECOVERY,
            pincode_valid=pin_valid,
            pincode_serviceable=pin_serviceable,
        )
        if decision.reason_code.startswith("verified_info_question_"):
            q_kind = decision.reason_code.removeprefix("verified_info_question_")
            response_text = self._build_verified_info_reply(
                kind=q_kind,
                language=effective_lang.value,
                awb=shipment_awb,
                brand_name=shipment_brand,
                city=shipment_city,
                pincode=shipment_pincode,
                payment_mode=payment_mode,
                cod_amount_inr=cod_amount_inr,
                ndr_reason=ndr_reason,
                attempt_no=attempt_no,
                items_json=ndr_items_json,
                detected_language=effective_lang.value,
            )
        else:
            response_text = render_template(
                decision.template_key,
                effective_lang.value,
                params=decision.template_params or None,
            )
        next_state = decision.next_state

        if decision.decision == PlannerDecisionType.CREATE_ACTION and decision.action_type is not None:
            action_payload = decision.action_payload
            if decision.action_type == ActionType.ADDRESS_UPDATE and action_payload is None:
                try:
                    line1_plain = decrypt_draft_field(
                        cipher=self._cipher,
                        tenant_id=tenant_id,
                        field_name="line1_enc",
                        envelope=str(merged_draft["line1_enc"]),
                    )
                    landmark_plain = decrypt_draft_field(
                        cipher=self._cipher,
                        tenant_id=tenant_id,
                        field_name="landmark_enc",
                        envelope=str(merged_draft["landmark_enc"]),
                    )
                    action_payload = {
                        "line1": line1_plain,
                        "landmark": landmark_plain,
                        "city": str(merged_draft["city"]),
                        "pincode": str(merged_draft["pincode"]),
                    }
                except (KeyError, CryptoError):
                    action_payload = None
                    response_text = render_template("ask_address_clarify", effective_lang.value)
                    next_state = ConversationStateCode.COLLECTING_INFORMATION

            if action_payload is not None:
                business_intent_id = (
                    f"conv-{conversation_id.hex}-msg-{inbound_msg_id.hex}-{decision.action_type.value}"
                )
                try:
                    rev = await self._create_action_revision(
                        tenant_id=tenant_id,
                        ndr_event_id=ndr_id,
                        conversation_id=conversation_id,
                        shipment_id=shipment_id,
                        action_type=decision.action_type,
                        raw_payload=action_payload,
                        business_intent_id=business_intent_id,
                    )
                    action_request_id = rev.action_request_id
                    action_status = rev.status

                    if (is_eval or execute_sync) and self._executor is not None:
                        exec_res = await self._executor.execute_action(
                            tenant_id=tenant_id,
                            action_request_id=rev.action_request_id,
                        )
                        action_status = exec_res.action_status
                        if exec_res.outcome == ExecutionOutcome.SUCCEEDED:
                            wf_obj = dict(merged_draft.get("workflow") or {})
                            wf_obj["last_successful_action"] = decision.action_type.value
                            wf_obj["pending_action"] = None
                            if decision.action_type in (ActionType.REATTEMPT, ActionType.ADDRESS_UPDATE):
                                wf_obj["active_intent"] = None
                            merged_draft["workflow"] = wf_obj
                        response_text, next_state, ver_ctx = self._build_post_execution_reply(
                            action_type=decision.action_type,
                            action_payload=action_payload,
                            exec_outcome=exec_res.outcome,
                            payment_link=exec_res.payment_link,
                            language=effective_lang.value,
                            owner=conv_owner,
                            pin_valid=pin_valid,
                            pin_serviceable=pin_serviceable,
                            exec_reason_code=exec_res.reason_code,
                        )
                    else:
                        with self._session_factory() as job_session:
                            with job_session.begin():
                                enqueued_action_job_id = self._enqueue_job(
                                    job_session,
                                    tenant_id=tenant_id,
                                    conversation_id=conversation_id,
                                    job_type=JOB_EXECUTE_ACTION,
                                    dedup_key=f"execute_action:{rev.action_request_id}",
                                    payload_json={
                                        "action_request_id": str(rev.action_request_id),
                                        "conversation_id": str(conversation_id),
                                    },
                                    now=now,
                                )
                        next_state = ConversationStateCode.ACTION_PENDING
                        response_text = render_template("action_in_progress", effective_lang.value)
                except ActionServiceError:
                    response_text = render_template("action_failed", effective_lang.value)
                    next_state = ConversationStateCode.HUMAN_HANDOFF

        # --- Step 17: Mandatory outbound safety & no-promise validation ---
        safety = validate_outbound_safety(response_text, context=ver_ctx)
        if not safety.allowed:
            response_text = render_template("human_handoff", effective_lang.value)
            next_state = ConversationStateCode.HUMAN_HANDOFF

        # --- Cost attribution (never fabricates usage/pricing) ---
        cost_inr: Decimal | None = None
        ai_meta: dict[str, Any] = {
            "language": effective_lang.value,
            "scenario": decision.scenario.value,
            "decision": decision.decision.value,
            "reason_code": decision.reason_code,
            "pii_gate_failed_closed": pii_failed_closed,
        }
        if ai_resp is not None:
            cost = compute_response_cost_inr(
                response=ai_resp,
                model=self._model_name,
                pricing=self._pricing,
                pricing_catalog=self._pricing_catalog,
                conversation_id=conversation_id,
            )
            cost_inr = cost.cost_inr
            ai_meta.update(
                {
                    "schema_version": ai_resp.result.schema_version if ai_resp.result else None,
                    "intent": ai_resp.result.intent.value if ai_resp.result else None,
                    "confidence": ai_resp.result.confidence if ai_resp.result else None,
                    "provider_outcome": ai_resp.outcome.value,
                    "attempts": ai_resp.attempts,
                    "cost_status": cost.status.value,
                    "pricing_version": cost.pricing_version,
                }
            )

        # --- Steps 19–20: Persist state, metadata, outbound outbox msg & audit trail ---
        outbound_msg_id: UUID | None = None
        with self._session_factory() as session:
            with session.begin():
                state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conversation_id)
                    .with_for_update()
                ).scalar_one()
                conv_row = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.id == conversation_id,
                    )
                ).scalar_one()

                # Do not overwrite OPTED_OUT or HUMAN takeover that happened concurrently!
                if state.state == ConversationStateCode.OPTED_OUT.value or state.owner == ConversationOwner.HUMAN.value:
                    return TurnExecutionResult(
                        outcome=(
                            TurnModeOutcome.SUPPRESSED_OPTED_OUT
                            if state.state == ConversationStateCode.OPTED_OUT.value
                            else TurnModeOutcome.SKIPPED_HUMAN_OWNER
                        ),
                        conversation_id=conversation_id,
                        inbound_message_id=inbound_msg_id,
                        state=ConversationStateCode(state.state),
                        detected_language=effective_lang.value,
                        reason_code="concurrent_stop_or_takeover",
                    )

                state.state = next_state.value
                state.collected_data = merged_draft if merged_draft else None
                if decision.reset_low_conf:
                    state.low_conf_count = 0
                elif decision.increment_low_conf:
                    state.low_conf_count = state.low_conf_count + 1
                state.updated_at = now
                if next_state in (ConversationStateCode.RESOLVED, ConversationStateCode.RTO_CONFIRMED):
                    conv_row.resolved_at = conv_row.resolved_at or now
                conv_row.detected_language = effective_lang.value

                inbound_row = session.execute(
                    select(Message).where(Message.tenant_id == tenant_id, Message.id == inbound_msg_id)
                ).scalar_one()
                inbound_row.body_redacted = safe_ai_input.redacted_text if safe_ai_input is not None else None
                inbound_row.language = effective_lang.value
                inbound_row.ai_meta_json = ai_meta
                inbound_row.token_cost_inr = cost_inr

                outbound_redacted = re.sub(r"https?://\S+", "[PAYMENT_LINK]", response_text)
                outbound_msg = self._outbox.create_outbound_message(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    sender_type=MessageSenderType.AI,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY,
                    body_raw=response_text,
                    body_redacted=outbound_redacted,
                    language=effective_lang.value,
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH,
                )
                outbound_msg_id = outbound_msg.id
                if not (is_eval or execute_sync):
                    self._enqueue_job(
                        session,
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        job_type=JOB_DISPATCH_OUTBOX,
                        dedup_key=f"dispatch_outbox:{outbound_msg_id}",
                        payload_json={
                            "conversation_id": str(conversation_id),
                            "message_id": str(outbound_msg_id),
                        },
                        now=now,
                    )

                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        actor_type=TimelineActor.AI.value,
                        actor_id=None,
                        action="conversation_turn_processed",
                        entity_type="conversation",
                        entity_id=str(conversation_id),
                        diff_summary={
                            "scenario": decision.scenario.value,
                            "decision": decision.decision.value,
                            "new_state": next_state.value,
                            "reason_code": decision.reason_code,
                            "is_eval": is_eval,
                            "action_request_id": str(action_request_id) if action_request_id else None,
                            "enqueued_action_job_id": str(enqueued_action_job_id) if enqueued_action_job_id else None,
                        },
                        created_at=now,
                    )
                )
                session.flush()

        return TurnExecutionResult(
            outcome=TurnModeOutcome.PROCESSED,
            conversation_id=conversation_id,
            inbound_message_id=inbound_msg_id,
            outbound_message_id=outbound_msg_id,
            outbound_text=response_text,
            scenario=decision.scenario,
            decision=decision.decision,
            state=next_state,
            action_request_id=action_request_id,
            action_status=action_status,
            enqueued_action_job_id=enqueued_action_job_id,
            detected_language=effective_lang.value,
            token_cost_inr=cost_inr,
            reason_code=decision.reason_code,
        )

    async def _create_action_revision(
        self,
        *,
        tenant_id: UUID,
        ndr_event_id: UUID,
        conversation_id: UUID,
        shipment_id: UUID,
        action_type: ActionType,
        raw_payload: dict[str, Any],
        business_intent_id: str,
    ):
        with self._session_factory() as rev_session:
            return await self._revisions.create_revision(
                rev_session,
                tenant_id=tenant_id,
                ndr_event_id=ndr_event_id,
                conversation_id=conversation_id,
                expected_shipment_id=shipment_id,
                action_type=action_type,
                raw_payload=raw_payload,
                business_intent_id=business_intent_id,
            )

    @staticmethod
    def _build_verified_info_reply(
        *,
        kind: str,
        language: str,
        awb: str,
        brand_name: str | None,
        city: str | None,
        pincode: str | None,
        payment_mode: str,
        cod_amount_inr: int | None,
        ndr_reason: str,
        attempt_no: int,
        items_json: Any,
        detected_language: str,
    ) -> str:
        """Answer factual customer questions strictly from verified DB/TMS records (zero PII leaks)."""
        lang_labels = {
            "en": "English",
            "hi": "Hindi",
            "hinglish": "Hinglish",
            "ta": "Tamil",
        }
        lang_label = lang_labels.get(detected_language, "English")
        masked_pin = f"****{pincode[-2:]}" if pincode and len(pincode) >= 2 else "Unavailable"

        if kind == "pincode_availability":
            return render_template("pincode_list_unavailable", language)

        if kind == "name":
            if language == "hinglish":
                return "Privacy security ke liye hum yahan aapka customer name store nahi karte. Delivery details ke liye mujhe bataiye."
            if language == "hi":
                return "गोपनीयता सुरक्षा के कारण हम यहाँ आपका नाम संग्रहीत नहीं करते हैं।"
            return "Your customer name is not stored here for privacy protection. I can still help with your delivery details."

        if kind == "language":
            if language == "hinglish":
                return f"Aapki current chat language {lang_label} hai."
            if language == "hi":
                return f"आपकी वर्तमान चैट भाषा {lang_label} है।"
            return f"Your current conversation language is {lang_label}."

        if kind == "product":
            item_parts: list[str] = []
            if isinstance(items_json, list):
                for entry in items_json[:5]:
                    if isinstance(entry, dict):
                        name = entry.get("name")
                        qty = entry.get("qty")
                        if isinstance(name, str) and name.strip():
                            if isinstance(qty, int) and qty > 0:
                                item_parts.append(f"{name.strip()} (qty {qty})")
                            else:
                                item_parts.append(name.strip())
            if item_parts:
                summary = ", ".join(item_parts)
                return f"Verified order item(s) for AWB {awb}: {summary}."
            return "Product description is unavailable for this shipment."

        if kind == "details":
            parts = [f"AWB: {awb}"]
            if brand_name:
                parts.append(f"Brand: {brand_name}")
            parts.append(f"Reason: {ndr_reason}")
            parts.append(f"Attempt: {attempt_no}")
            parts.append(f"Payment: {payment_mode}" + (f" (INR {cod_amount_inr})" if cod_amount_inr is not None else ""))
            parts.append(f"City: {city or 'Unavailable'}")
            parts.append(f"Pincode: {masked_pin}")
            return "Verified delivery details — " + " | ".join(parts) + "."

        return render_template("shipment_question_info", language)

    @staticmethod
    def _build_post_execution_reply(
        *,
        action_type: ActionType,
        action_payload: dict[str, Any],
        exec_outcome: ExecutionOutcome,
        payment_link: str | None,
        language: str,
        owner: ConversationOwner,
        pin_valid: bool | None,
        pin_serviceable: bool | None,
        exec_reason_code: str | None = None,
    ) -> tuple[str, ConversationStateCode, OutboundVerificationContext]:
        if exec_outcome == ExecutionOutcome.SUCCEEDED:
            if action_type == ActionType.REATTEMPT:
                text = render_template(
                    "reattempt_verified",
                    language,
                    params={
                        "date": str(action_payload.get("date", "")),
                        "slot": str(action_payload.get("slot", "")),
                    },
                )
                return (
                    text,
                    ConversationStateCode.RESOLVED,
                    OutboundVerificationContext(
                        state=ConversationStateCode.RESOLVED,
                        owner=owner,
                        reattempt_verified=True,
                        verified_reattempt_date=str(action_payload.get("date", "")),
                    ),
                )
            if action_type == ActionType.ADDRESS_UPDATE:
                return (
                    render_template("address_verified", language),
                    ConversationStateCode.RESOLVED,
                    OutboundVerificationContext(
                        state=ConversationStateCode.RESOLVED,
                        owner=owner,
                        address_verified=True,
                        pincode_valid=pin_valid,
                        pincode_serviceable=pin_serviceable,
                    ),
                )
            if action_type == ActionType.PREPAID:
                # Phase 5.2B-R2/R3: Keep payment-link issuance, prepaid-mode conversion, and
                # payment completion strictly separated. PREPAID_PENDING authorizes link issuance
                # ONLY — never conversion or payment-completion claims — and stays WAITING_FOR_CUSTOMER.
                safe_https_link = _extract_valid_https_url(payment_link)
                is_mode_confirmed = exec_reason_code == "prepaid_mode_confirmed"
                if safe_https_link is not None:
                    return (
                        render_template(
                            "prepaid_link_pending",
                            language,
                            params={"payment_link": safe_https_link},
                        ),
                        ConversationStateCode.WAITING_FOR_CUSTOMER,
                        OutboundVerificationContext(
                            state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                            owner=owner,
                            payment_link_issued_verified=True,
                            prepaid_mode_converted_verified=is_mode_confirmed,
                            payment_completed_verified=False,
                            verified_payment_link=safe_https_link,
                        ),
                    )
                return (
                    render_template("prepaid_pending_no_link", language),
                    ConversationStateCode.WAITING_FOR_CUSTOMER,
                    OutboundVerificationContext(
                        state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                        owner=owner,
                        payment_link_issued_verified=False,
                        prepaid_mode_converted_verified=is_mode_confirmed,
                        payment_completed_verified=False,
                    ),
                )
            if action_type == ActionType.RTO:
                return (
                    render_template("rto_verified", language),
                    ConversationStateCode.RTO_CONFIRMED,
                    OutboundVerificationContext(
                        state=ConversationStateCode.RTO_CONFIRMED,
                        owner=owner,
                        rto_verified=True,
                    ),
                )
            return (
                render_template("action_in_progress", language),
                ConversationStateCode.ACTION_IN_PROGRESS,
                OutboundVerificationContext(state=ConversationStateCode.ACTION_IN_PROGRESS, owner=owner),
            )

        if exec_outcome == ExecutionOutcome.UNKNOWN:
            return (
                render_template("action_in_progress", language),
                ConversationStateCode.ACTION_IN_PROGRESS,
                OutboundVerificationContext(state=ConversationStateCode.ACTION_IN_PROGRESS, owner=owner),
            )

        return (
            render_template("action_failed", language),
            ConversationStateCode.HUMAN_HANDOFF,
            OutboundVerificationContext(state=ConversationStateCode.HUMAN_HANDOFF, owner=owner),
        )
