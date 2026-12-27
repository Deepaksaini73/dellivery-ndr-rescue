"""Deterministic RecoveryPolicyPlanner covering all 15 approved scenarios (Phase 3.3).

Design invariants:
    - Pure, deterministic, side-effect-free (no DB, no HTTP, no LLM calls).
    - Gemini supplies structured extraction ONLY (``AIExtractionResult``);
      deterministic policy code decides what happens next.
    - Never permits an LLM-generated action name or raw payload to trigger a TMS write.
    - Enforces all 15 documented scenarios from ``docs/PHASE_3_1_DESIGN.md`` §9.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import (
    ActionStatus,
    ActionType,
    ConversationOwner,
    ConversationStateCode,
)
from app.services.ai.contracts import AIExtractionResult, AIIntent, DetectedLanguage
from app.services.rules.policy import validate_reattempt_policy
from app.services.tms.write_models import IST_TZ

CONFIDENCE_THRESHOLD = 0.65
MAX_LOW_CONF_TURNS = 2
CONFIRMATION_MAX_AGE_HOURS = 24

_CONFIRM_PUNCT_RE = __import__("re").compile(r"^[\s.,!?;:\"'`()\[\]{}।-]+|[\s.,!?;:\"'`()\[\]{}।-]+$")
_CONFIRM_SPACE_RE = __import__("re").compile(r"\s+")

_SHORT_AFFIRMATIVES: frozenset[str] = frozenset(
    {
        "yes",
        "yeah",
        "yep",
        "yup",
        "ok",
        "okay",
        "sure",
        "confirm",
        "confirmed",
        "go ahead",
        "please do",
        "haan",
        "han",
        "ha",
        "ji",
        "ji haan",
        "theek hai",
        "thik hai",
        "kar do",
        "kardo",
        "haan ji",
        "हाँ",
        "हां",
        "जी",
        "जी हाँ",
        "ठीक है",
        "कर दो",
    }
)
_SHORT_NEGATIVES: frozenset[str] = frozenset(
    {
        "no",
        "nope",
        "cancel",
        "nahi",
        "nahin",
        "nhi",
        "na",
        "mat karo",
        "nahi chahiye",
        "नहीं",
        "ना",
        "मत करो",
    }
)


def classify_short_confirmation(text: str | None) -> Literal["affirmative", "negative"] | None:
    """Strictly classify exact standalone short confirmation replies (zero guessing)."""
    if not isinstance(text, str):
        return None
    normalized = _CONFIRM_SPACE_RE.sub(" ", text.replace("\u2019", "'")).strip()
    core = _CONFIRM_PUNCT_RE.sub("", normalized).strip().lower()
    if not core or len(core) > 24:
        return None
    if core in _SHORT_AFFIRMATIVES:
        return "affirmative"
    if core in _SHORT_NEGATIVES:
        return "negative"
    return None


class PendingConfirmation(BaseModel):
    """Non-PII metadata tracking the specific confirmation question just asked."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["prepaid", "never_ordered_rto", "reattempt", "address_field"]
    asked_at_utc: datetime
    date_iso: str | None = None
    slot: Literal["morning", "afternoon", "evening"] | None = None
    expected_field: Literal["line1", "landmark", "pincode", "city"] | None = None
    conflicted: bool = False


class RecoveryScenario(StrEnum):
    """Exact 15 recovery scenarios from docs/PHASE_3_1_DESIGN.md §9."""

    REATTEMPT_SCHEDULING = "REATTEMPT_SCHEDULING"
    AVAILABILITY_CONFIRMATION = "AVAILABILITY_CONFIRMATION"
    ADDRESS_CORRECTION_PINCODE = "ADDRESS_CORRECTION_PINCODE"
    PREPAID_CONVERSION = "PREPAID_CONVERSION"
    NEVER_ORDERED = "NEVER_ORDERED"
    WRONG_CUSTOMER_OR_ORDER = "WRONG_CUSTOMER_OR_ORDER"
    EXPLICIT_STOP = "EXPLICIT_STOP"
    AMBIGUOUS_OPT_OUT = "AMBIGUOUS_OPT_OUT"
    ABUSIVE_MESSAGE = "ABUSIVE_MESSAGE"
    UNCLEAR_OR_OFF_TOPIC = "UNCLEAR_OR_OFF_TOPIC"
    NO_REPLY_SINGLE_REMINDER = "NO_REPLY_SINGLE_REMINDER"
    HUMAN_TAKEOVER = "HUMAN_TAKEOVER"
    UNSUPPORTED_LANGUAGE = "UNSUPPORTED_LANGUAGE"
    INVALID_OR_CONTRADICTORY_AI = "INVALID_OR_CONTRADICTORY_AI"
    PROMISE_DEMAND_REFUND_DISCOUNT = "PROMISE_DEMAND_REFUND_DISCOUNT"


class PlannerDecisionType(StrEnum):
    """Strict typed outcomes emitted by :class:`RecoveryPolicyPlanner`."""

    SKIP_HUMAN_OWNED = "SKIP_HUMAN_OWNED"
    OPT_OUT_FLOW = "OPT_OUT_FLOW"
    ASK_MISSING_FIELD = "ASK_MISSING_FIELD"
    CREATE_ACTION = "CREATE_ACTION"
    POLITE_CLOSE_ABUSE = "POLITE_CLOSE_ABUSE"
    REDIRECT_OFF_TOPIC = "REDIRECT_OFF_TOPIC"
    NO_PROMISE_DECLINE = "NO_PROMISE_DECLINE"
    HUMAN_HANDOFF = "HUMAN_HANDOFF"
    SEND_REMINDER = "SEND_REMINDER"
    NO_REPLY_ESCALATE = "NO_REPLY_ESCALATE"
    NO_ACTION_INFO = "NO_ACTION_INFO"


class AddressDraftStatus(BaseModel):
    """Non-PII summary of encrypted draft address fields already collected."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    has_line1: bool = False
    has_landmark: bool = False
    has_city: bool = False
    has_pincode: bool = False
    pincode_invalid_format: bool = False
    pincode_verified_serviceable: bool | None = None
    has_conflict: bool = False
    city_source: Literal["customer", "shipment"] | None = None

    def missing_fields(self) -> tuple[str, ...]:
        missing: list[str] = []
        if not self.has_line1:
            missing.append("line1")
        if not self.has_landmark:
            missing.append("landmark")
        if not self.has_city:
            missing.append("city")
        if not self.has_pincode or self.pincode_invalid_format:
            missing.append("pincode")
        return tuple(missing)

    def saved_field_labels(self) -> tuple[str, ...]:
        """Return non-PII labels for address fields already captured."""
        saved: list[str] = []
        if self.has_line1:
            saved.append("house/flat line")
        if self.has_landmark:
            saved.append("landmark")
        if self.has_city:
            saved.append("city")
        if self.has_pincode and not self.pincode_invalid_format:
            saved.append("pincode")
        return tuple(saved)

    @staticmethod
    def friendly_labels(fields: tuple[str, ...]) -> str:
        mapping = {
            "line1": "house/flat line",
            "landmark": "landmark",
            "city": "city",
            "pincode": "6-digit pincode",
        }
        return ", ".join(mapping.get(f, f) for f in fields)


class PlannerInput(BaseModel):
    """All deterministic inputs required to choose the next recovery step."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    current_state: ConversationStateCode
    owner: ConversationOwner
    language: DetectedLanguage = DetectedLanguage.EN
    suppressed: bool = False
    explicit_stop_detected: bool = False
    ambiguous_stop_detected: bool = False
    unsupported_language_fail_closed: bool = False
    abuse_detected: bool = False
    pii_gate_failed_closed: bool = False
    low_conf_count: int = Field(default=0, ge=0)
    reminder_count: int = Field(default=0, ge=0)
    no_reply_event: bool = False
    active_action_status: ActionStatus | None = None
    active_action_type: ActionType | None = None
    active_action_reattempt_date: str | None = None
    active_action_reattempt_slot: str | None = None
    # Multi-action support: track every current completed / in-flight action type on this NDR.
    completed_action_types: frozenset[ActionType] = Field(default_factory=frozenset)
    in_flight_action_types: frozenset[ActionType] = Field(default_factory=frozenset)
    completed_reattempt_date: str | None = None
    completed_reattempt_slot: str | None = None
    has_new_address_input_this_turn: bool = False
    pending_confirmation: PendingConfirmation | None = None
    short_confirmation_signal: Literal["affirmative", "negative"] | None = None
    extraction: AIExtractionResult | None = None
    extraction_failed: bool = False
    payment_mode: str = "COD"
    address_draft: AddressDraftStatus = Field(default_factory=AddressDraftStatus)
    target_date_iso: str | None = None
    target_slot: str | None = None
    confirmed_rto_denial: bool = False
    confirmed_prepaid: bool = False
    # Phase 5.3C: Persistent non-PII workflow & deterministic date/slot context.
    active_intent: str | None = None
    collected_date_iso: str | None = None
    collected_slot: Literal["morning", "afternoon", "evening"] | None = None
    parsed_date_iso: str | None = None
    parsed_slot: Literal["morning", "afternoon", "evening"] | None = None
    parsed_reschedule_cue: bool = False
    parsed_day_mismatch_params: dict[str, str] | None = None
    parsed_date_ambiguous: bool = False
    parsed_explicit_other_intent: bool = False
    parsed_info_question_kind: str | None = None
    parsed_requests_human: bool = False
    parsed_has_prepaid_cue: bool = False
    parsed_has_address_cue: bool = False
    now_utc: datetime


class PlannerDecision(BaseModel):
    """Typed deterministic decision returned by :class:`RecoveryPolicyPlanner`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: RecoveryScenario
    decision: PlannerDecisionType
    next_state: ConversationStateCode
    reason_code: str
    template_key: str
    action_type: ActionType | None = None
    action_payload: dict[str, Any] | None = None
    missing_fields: tuple[str, ...] = ()
    increment_low_conf: bool = False
    reset_low_conf: bool = False
    escalate_to_human: bool = False
    skip_llm_note: bool = False
    template_params: dict[str, str] = Field(default_factory=dict)


def _is_contradictory(ext: AIExtractionResult) -> bool:
    """Detect contradictory AI intent/entity pairs that must fail safe."""
    if ext.intent == AIIntent.OPT_OUT_REQUEST and ext.secondary_intent in (
        AIIntent.REATTEMPT_REQUEST,
        AIIntent.ADDRESS_CORRECTION,
        AIIntent.PREPAID_CONVERSION,
    ):
        return True
    if ext.intent == AIIntent.NEVER_ORDERED and (
        ext.entities.slot is not None
        or ext.entities.day_offset is not None
        or ext.entities.requested_date_iso is not None
        or ext.entities.payment_preference == "prepaid"
    ):
        return True
    if ext.intent == AIIntent.REFUSAL_RTO and ext.entities.payment_preference == "prepaid":
        return True
    return False


def _resolve_reattempt_date(
    *,
    explicit_iso: str | None,
    day_offset: int | None,
    now_utc: datetime,
) -> str | None:
    if explicit_iso:
        return explicit_iso
    if day_offset is not None:
        today_ist = now_utc.astimezone(IST_TZ).date()
        return (today_ist + timedelta(days=day_offset)).isoformat()
    return None


class RecoveryPolicyPlanner:
    """Pure deterministic planner implementing all 15 approved recovery scenarios."""

    def plan(self, data: PlannerInput) -> PlannerDecision:
        """Select the single next permitted action/state transition."""
        # --- Priority 1: Scenario 7 — Explicit STOP / already suppressed ---
        if (
            data.explicit_stop_detected
            or data.suppressed
            or data.current_state == ConversationStateCode.OPTED_OUT
        ):
            return PlannerDecision(
                scenario=RecoveryScenario.EXPLICIT_STOP,
                decision=PlannerDecisionType.OPT_OUT_FLOW,
                next_state=ConversationStateCode.OPTED_OUT,
                reason_code="explicit_stop_suppressed",
                template_key="opt_out_pending",
                action_type=ActionType.OPT_OUT if data.explicit_stop_detected else None,
                action_payload={} if data.explicit_stop_detected else None,
                skip_llm_note=True,
            )

        # --- Priority 2: Scenario 12 — Human takeover pauses AI completely ---
        if data.owner == ConversationOwner.HUMAN:
            return PlannerDecision(
                scenario=RecoveryScenario.HUMAN_TAKEOVER,
                decision=PlannerDecisionType.SKIP_HUMAN_OWNED,
                next_state=data.current_state,
                reason_code="human_owner_active",
                template_key="none",
                skip_llm_note=True,
            )

        # --- Priority 3: Scenario 11 — No-reply / single reminder policy ---
        if data.no_reply_event:
            if data.current_state in (
                ConversationStateCode.RESOLVED,
                ConversationStateCode.RTO_CONFIRMED,
                ConversationStateCode.CLOSED,
                ConversationStateCode.HUMAN_HANDOFF,
            ):
                return PlannerDecision(
                    scenario=RecoveryScenario.NO_REPLY_SINGLE_REMINDER,
                    decision=PlannerDecisionType.NO_ACTION_INFO,
                    next_state=data.current_state,
                    reason_code="terminal_state_no_reminder",
                    template_key="none",
                )
            if data.reminder_count == 0:
                return PlannerDecision(
                    scenario=RecoveryScenario.NO_REPLY_SINGLE_REMINDER,
                    decision=PlannerDecisionType.SEND_REMINDER,
                    next_state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                    reason_code="single_reminder_eligible",
                    template_key="reminder",
                )
            return PlannerDecision(
                scenario=RecoveryScenario.NO_REPLY_SINGLE_REMINDER,
                decision=PlannerDecisionType.NO_REPLY_ESCALATE,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="no_reply_after_single_reminder",
                template_key="human_handoff",
                escalate_to_human=True,
            )

        # --- Priority 4: Scenario 9 — Abusive / hostile message ---
        if data.abuse_detected or (
            data.extraction is not None and data.extraction.intent == AIIntent.ABUSE_OR_HOSTILE
        ):
            return PlannerDecision(
                scenario=RecoveryScenario.ABUSIVE_MESSAGE,
                decision=PlannerDecisionType.POLITE_CLOSE_ABUSE,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="abusive_message_close_politely",
                template_key="close_politely_abuse",
                escalate_to_human=True,
                reset_low_conf=True,
            )

        # --- Priority 5: Scenario 8 — Ambiguous opt-out (fail closed!) ---
        if data.ambiguous_stop_detected:
            return PlannerDecision(
                scenario=RecoveryScenario.AMBIGUOUS_OPT_OUT,
                decision=PlannerDecisionType.HUMAN_HANDOFF,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="ambiguous_opt_out_fail_closed",
                template_key="ambiguous_opt_out_clarify",
                escalate_to_human=True,
                skip_llm_note=True,
            )

        # --- Priority 6: Scenario 13 — Unsupported language (Tamil/unknown fail closed) ---
        if data.unsupported_language_fail_closed or (
            data.extraction is not None and data.extraction.unsupported_language_detected
        ):
            return PlannerDecision(
                scenario=RecoveryScenario.UNSUPPORTED_LANGUAGE,
                decision=PlannerDecisionType.HUMAN_HANDOFF,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="unsupported_language_fail_closed",
                template_key="unsupported_language_handoff",
                escalate_to_human=True,
                skip_llm_note=True,
            )

        # --- Priority 6b: Explicit human-agent request (zero TMS writes; allowed even after completed action!) ---
        if data.parsed_requests_human or (
            data.extraction is not None
            and not _is_contradictory(data.extraction)
            and data.extraction.confidence >= CONFIDENCE_THRESHOLD
            and data.extraction.entities.requests_human is True
        ):
            return PlannerDecision(
                scenario=RecoveryScenario.INVALID_OR_CONTRADICTORY_AI,
                decision=PlannerDecisionType.HUMAN_HANDOFF,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="customer_requested_human_handoff",
                template_key="human_handoff",
                escalate_to_human=True,
                reset_low_conf=True,
                skip_llm_note=True,
            )

        # --- Priority 6c: Pincode-availability question (honest answer; zero fake pincode list!) ---
        if data.parsed_info_question_kind == "pincode_availability":
            return PlannerDecision(
                scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                decision=PlannerDecisionType.NO_ACTION_INFO,
                next_state=data.current_state,
                reason_code="verified_info_question_pincode_availability",
                template_key="pincode_list_unavailable",
                skip_llm_note=True,
            )

        # --- Priority 7: Block duplicate action execution when active/UNKNOWN ---
        if data.active_action_status in (
            ActionStatus.PENDING,
            ActionStatus.IN_PROGRESS,
            ActionStatus.UNKNOWN,
        ) or bool(data.in_flight_action_types):
            return PlannerDecision(
                scenario=RecoveryScenario.INVALID_OR_CONTRADICTORY_AI,
                decision=PlannerDecisionType.NO_ACTION_INFO,
                next_state=ConversationStateCode.ACTION_IN_PROGRESS,
                reason_code="action_already_pending_or_unknown",
                template_key="action_in_progress",
            )

        # --- Priority 7b (Phase 5.1B Fix 1 + Multi-Action Support):
        # Block duplicate writes for already-completed action types & terminal RTO,
        # while allowing customers to request a DIFFERENT uncompleted action type
        # (e.g. PREPAID -> ADDRESS_UPDATE -> REATTEMPT -> HUMAN_HANDOFF). ---
        completed_types: set[ActionType] = set(data.completed_action_types)
        if data.active_action_status == ActionStatus.SUCCEEDED and data.active_action_type is not None:
            completed_types.add(data.active_action_type)
        prev_reattempt_date = (
            data.completed_reattempt_date or data.active_action_reattempt_date or ""
        ).strip()
        prev_reattempt_slot = (
            data.completed_reattempt_slot or data.active_action_reattempt_slot or ""
        ).strip().lower()
        reattempt_completed = ActionType.REATTEMPT in completed_types
        address_completed = ActionType.ADDRESS_UPDATE in completed_types
        prepaid_completed = (
            ActionType.PREPAID in completed_types
            or data.payment_mode.strip().lower() == "prepaid"
        )
        rto_completed = (
            ActionType.RTO in completed_types
            or data.current_state == ConversationStateCode.RTO_CONFIRMED
        )

        action_already_completed = (
            data.active_action_status == ActionStatus.SUCCEEDED
            or bool(completed_types)
            or data.current_state
            in (
                ConversationStateCode.RESOLVED,
                ConversationStateCode.RTO_CONFIRMED,
                ConversationStateCode.CLOSED,
            )
        )
        if action_already_completed:
            # Read-only verified info questions (e.g. "what is my product?") perform ZERO TMS writes
            # and must NEVER be swallowed by the duplicate-write guard!
            if (
                data.parsed_info_question_kind is not None
                and not data.parsed_reschedule_cue
                and data.parsed_date_iso is None
                and data.parsed_slot is None
                and not data.parsed_day_mismatch_params
            ):
                return PlannerDecision(
                    scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                    decision=PlannerDecisionType.NO_ACTION_INFO,
                    next_state=data.current_state,
                    reason_code=f"verified_info_question_{data.parsed_info_question_kind}",
                    template_key="shipment_question_info",
                    skip_llm_note=True,
                )
            # RTO is strictly terminal — never auto-create any further action.
            if rto_completed:
                return PlannerDecision(
                    scenario=RecoveryScenario.NEVER_ORDERED,
                    decision=PlannerDecisionType.NO_ACTION_INFO,
                    next_state=data.current_state,
                    reason_code="rto_already_confirmed",
                    template_key="action_already_completed",
                    skip_llm_note=True,
                )

            # Check if the customer is explicitly requesting a DIFFERENT uncompleted action type
            # (or answering a pending confirmation / continuing an active uncompleted workflow).
            ext_check = data.extraction
            ai_ok = (
                not data.pii_gate_failed_closed
                and not data.extraction_failed
                and ext_check is not None
                and not _is_contradictory(ext_check)
                and not ext_check.is_ambiguous
                and ext_check.confidence >= CONFIDENCE_THRESHOLD
            )
            wants_new_address = (
                not address_completed
                and (
                    data.parsed_has_address_cue
                    or data.has_new_address_input_this_turn
                    or (ai_ok and ext_check is not None and ext_check.intent == AIIntent.ADDRESS_CORRECTION)
                    or (
                        data.short_confirmation_signal is not None
                        and data.pending_confirmation is not None
                        and data.pending_confirmation.kind == "address_field"
                    )
                    or (
                        data.active_intent == AIIntent.ADDRESS_CORRECTION.value
                        and data.has_new_address_input_this_turn
                    )
                )
            )
            wants_new_prepaid = (
                not prepaid_completed
                and (
                    data.parsed_has_prepaid_cue
                    or (ai_ok and ext_check is not None and ext_check.intent == AIIntent.PREPAID_CONVERSION)
                    or (
                        data.short_confirmation_signal is not None
                        and data.pending_confirmation is not None
                        and data.pending_confirmation.kind == "prepaid"
                    )
                )
            )
            wants_new_reattempt = (
                not reattempt_completed
                and (
                    data.parsed_reschedule_cue
                    or (ai_ok and ext_check is not None and ext_check.intent in (AIIntent.REATTEMPT_REQUEST, AIIntent.AVAILABILITY_CONFIRM))
                    or (
                        data.short_confirmation_signal is not None
                        and data.pending_confirmation is not None
                        and data.pending_confirmation.kind == "reattempt"
                    )
                    or (
                        data.active_intent == AIIntent.REATTEMPT_REQUEST.value
                        and (
                            data.parsed_date_iso is not None
                            or data.parsed_slot is not None
                            or data.parsed_day_mismatch_params is not None
                            or data.parsed_date_ambiguous
                        )
                    )
                )
            )
            wants_rto_confirm = (
                data.short_confirmation_signal is not None
                and data.pending_confirmation is not None
                and data.pending_confirmation.kind == "never_ordered_rto"
            )
            allow_distinct_followup = (
                wants_new_address or wants_new_prepaid or wants_new_reattempt or wants_rto_confirm
            )
            if not allow_distinct_followup:
                # For a previously completed REATTEMPT, still permit a genuinely NEW,
                # explicit, valid, DIFFERENT (date, slot) REATTEMPT_REQUEST.
                if (
                    reattempt_completed
                    and ai_ok
                    and ext_check is not None
                    and ext_check.intent == AIIntent.REATTEMPT_REQUEST
                ):
                    new_date = data.target_date_iso or _resolve_reattempt_date(
                        explicit_iso=ext_check.entities.requested_date_iso,
                        day_offset=ext_check.entities.day_offset,
                        now_utc=data.now_utc,
                    )
                    new_slot = data.target_slot or ext_check.entities.slot
                    if new_date and new_slot:
                        pol = validate_reattempt_policy(
                            target_date=new_date,
                            slot=new_slot,
                            now_utc=data.now_utc,
                        )
                        if (
                            pol.allowed
                            and (
                                pol.metadata["date"] != prev_reattempt_date
                                or pol.metadata["slot"] != prev_reattempt_slot
                            )
                        ):
                            return PlannerDecision(
                                scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                                decision=PlannerDecisionType.CREATE_ACTION,
                                next_state=ConversationStateCode.ACTION_PENDING,
                                reason_code="new_explicit_reattempt_revision",
                                template_key="action_in_progress",
                                action_type=ActionType.REATTEMPT,
                                action_payload={
                                    "date": pol.metadata["date"],
                                    "slot": pol.metadata["slot"],
                                },
                                reset_low_conf=True,
                            )
                # Duplicate PREPAID request (or prepaid already completed with no new distinct request).
                completed_type = data.active_action_type
                if (
                    (completed_type == ActionType.PREPAID and not reattempt_completed)
                    or (prepaid_completed and data.parsed_has_prepaid_cue)
                    or (
                        prepaid_completed
                        and data.pending_confirmation is not None
                        and data.pending_confirmation.kind == "prepaid"
                    )
                    or (
                        prepaid_completed
                        and ai_ok
                        and ext_check is not None
                        and ext_check.intent == AIIntent.PREPAID_CONVERSION
                    )
                ):
                    return PlannerDecision(
                        scenario=RecoveryScenario.PREPAID_CONVERSION,
                        decision=PlannerDecisionType.NO_ACTION_INFO,
                        next_state=data.current_state,
                        reason_code="prepaid_already_completed",
                        template_key="action_already_completed",
                        skip_llm_note=True,
                    )
                if (
                    reattempt_completed
                    and prev_reattempt_date
                    and prev_reattempt_slot
                    and data.parsed_reschedule_cue
                ):
                    return PlannerDecision(
                        scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                        decision=PlannerDecisionType.NO_ACTION_INFO,
                        next_state=data.current_state,
                        reason_code="action_already_completed",
                        template_key="action_already_completed_reattempt",
                        template_params={"date": prev_reattempt_date, "slot": prev_reattempt_slot},
                        skip_llm_note=True,
                    )
                return PlannerDecision(
                    scenario=RecoveryScenario.REATTEMPT_SCHEDULING
                    if completed_type == ActionType.REATTEMPT
                    else RecoveryScenario.INVALID_OR_CONTRADICTORY_AI,
                    decision=PlannerDecisionType.NO_ACTION_INFO,
                    next_state=data.current_state,
                    reason_code="action_already_completed",
                    template_key="action_already_completed",
                    skip_llm_note=True,
                )

        # --- Priority 7c (Phase 5.1B Fix 4): Context-scoped short confirmation ---
        if (
            data.short_confirmation_signal is not None
            and data.pending_confirmation is not None
            and data.current_state == ConversationStateCode.COLLECTING_INFORMATION
        ):
            pc = data.pending_confirmation
            asked_utc = pc.asked_at_utc
            age_seconds = (data.now_utc - asked_utc).total_seconds()
            is_fresh = 0.0 <= age_seconds <= (CONFIRMATION_MAX_AGE_HOURS * 3600.0)
            if not pc.conflicted and is_fresh:
                if data.short_confirmation_signal == "negative":
                    return PlannerDecision(
                        scenario=RecoveryScenario.UNCLEAR_OR_OFF_TOPIC,
                        decision=PlannerDecisionType.ASK_MISSING_FIELD,
                        next_state=ConversationStateCode.COLLECTING_INFORMATION,
                        reason_code="contextual_confirmation_declined",
                        template_key="clarify_generic",
                        reset_low_conf=True,
                        skip_llm_note=True,
                    )
                if pc.kind == "prepaid":
                    if data.payment_mode.strip().lower() == "prepaid":
                        return PlannerDecision(
                            scenario=RecoveryScenario.PREPAID_CONVERSION,
                            decision=PlannerDecisionType.NO_ACTION_INFO,
                            next_state=ConversationStateCode.COLLECTING_INFORMATION,
                            reason_code="already_prepaid",
                            template_key="already_prepaid",
                            reset_low_conf=True,
                            skip_llm_note=True,
                        )
                    return PlannerDecision(
                        scenario=RecoveryScenario.PREPAID_CONVERSION,
                        decision=PlannerDecisionType.CREATE_ACTION,
                        next_state=ConversationStateCode.ACTION_PENDING,
                        reason_code="prepaid_confirmation_accepted",
                        template_key="action_in_progress",
                        action_type=ActionType.PREPAID,
                        action_payload={"mode": "prepaid"},
                        reset_low_conf=True,
                        skip_llm_note=True,
                    )
                if pc.kind == "never_ordered_rto":
                    return PlannerDecision(
                        scenario=RecoveryScenario.NEVER_ORDERED,
                        decision=PlannerDecisionType.CREATE_ACTION,
                        next_state=ConversationStateCode.ACTION_PENDING,
                        reason_code="never_ordered_rto_confirmed_contextual",
                        template_key="action_in_progress",
                        action_type=ActionType.RTO,
                        action_payload={"reason": "Customer denies placing order"},
                        reset_low_conf=True,
                        skip_llm_note=True,
                    )
                if pc.kind == "reattempt" and pc.date_iso and pc.slot:
                    pol = validate_reattempt_policy(
                        target_date=pc.date_iso,
                        slot=pc.slot,
                        now_utc=data.now_utc,
                    )
                    if pol.allowed:
                        return PlannerDecision(
                            scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                            decision=PlannerDecisionType.CREATE_ACTION,
                            next_state=ConversationStateCode.ACTION_PENDING,
                            reason_code="reattempt_confirmed_contextual",
                            template_key="action_in_progress",
                            action_type=ActionType.REATTEMPT,
                            action_payload={
                                "date": pol.metadata["date"],
                                "slot": pol.metadata["slot"],
                            },
                            reset_low_conf=True,
                            skip_llm_note=True,
                        )
                    return PlannerDecision(
                        scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                        decision=PlannerDecisionType.ASK_MISSING_FIELD,
                        next_state=ConversationStateCode.COLLECTING_INFORMATION,
                        reason_code=pol.reason_code,
                        template_key=(
                            "reattempt_sunday_rejected"
                            if pol.reason_code == "reattempt_date_sunday"
                            else "reattempt_invalid_window"
                        ),
                        missing_fields=("date", "slot"),
                        reset_low_conf=True,
                        skip_llm_note=True,
                    )
                if pc.kind == "address_field":
                    missing = data.address_draft.missing_fields()
                    if (
                        not missing
                        and not data.address_draft.pincode_invalid_format
                        and not data.address_draft.has_conflict
                        and data.address_draft.pincode_verified_serviceable is True
                    ):
                        return PlannerDecision(
                            scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                            decision=PlannerDecisionType.CREATE_ACTION,
                            next_state=ConversationStateCode.ACTION_PENDING,
                            reason_code="address_confirmed_contextual",
                            template_key="action_in_progress",
                            action_type=ActionType.ADDRESS_UPDATE,
                            reset_low_conf=True,
                            skip_llm_note=True,
                        )
                    return self._ask_address_missing(
                        data,
                        missing=missing or ("line1",),
                        also_date=False,
                    )

        # --- Priority 8: Deterministic address draft handling when PII gate failed closed ---
        # Even if Gemini was skipped, never lose or skip invalid-pincode / partial-address feedback!
        if data.pii_gate_failed_closed:
            if data.address_draft.pincode_invalid_format:
                return PlannerDecision(
                    scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="invalid_five_digit_pincode",
                    template_key="pincode_invalid",
                    missing_fields=("pincode",),
                    skip_llm_note=True,
                )
            if data.address_draft.has_conflict:
                return PlannerDecision(
                    scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="conflicting_address_details",
                    template_key="ask_address_clarify",
                    missing_fields=data.address_draft.missing_fields() or ("line1",),
                    skip_llm_note=True,
                )
            if (
                not address_completed
                and (
                    data.address_draft.has_line1
                    or data.address_draft.has_landmark
                    or data.address_draft.has_city
                    or data.address_draft.has_pincode
                )
            ):
                missing = data.address_draft.missing_fields()
                if missing:
                    return self._ask_address_missing(
                        data,
                        missing=missing,
                        also_date=bool(data.parsed_reschedule_cue or data.parsed_date_iso or data.parsed_slot),
                    )
                if data.address_draft.pincode_verified_serviceable is False:
                    return PlannerDecision(
                        scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                        decision=PlannerDecisionType.ASK_MISSING_FIELD,
                        next_state=ConversationStateCode.COLLECTING_INFORMATION,
                        reason_code="unserviceable_pincode",
                        template_key="pincode_unserviceable",
                        missing_fields=("pincode",),
                        skip_llm_note=True,
                    )
                if data.address_draft.pincode_verified_serviceable is True:
                    # Complete verified address is handled by orchestrator reading encrypted draft.
                    return PlannerDecision(
                        scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                        decision=PlannerDecisionType.CREATE_ACTION,
                        next_state=ConversationStateCode.ACTION_PENDING,
                        reason_code="address_verified_serviceable",
                        template_key="action_in_progress",
                        action_type=ActionType.ADDRESS_UPDATE,
                        skip_llm_note=True,
                        reset_low_conf=True,
                    )

            # Do NOT swallow deterministic RESCHEDULE/PREPAID/ADDRESS requests or verified info
            # questions into generic handoff when the PII gate failed closed (zero raw text ever hits LLM).
            _can_handle_det_followup = (
                data.parsed_info_question_kind is not None
                or data.parsed_has_prepaid_cue
                or data.parsed_has_address_cue
                or (
                    not data.parsed_explicit_other_intent
                    and (
                        data.parsed_reschedule_cue
                        or (
                            data.active_intent == AIIntent.REATTEMPT_REQUEST.value
                            and (
                                data.parsed_date_iso is not None
                                or data.parsed_slot is not None
                                or data.parsed_day_mismatch_params is not None
                                or data.parsed_date_ambiguous
                            )
                        )
                    )
                )
            )
            if not _can_handle_det_followup:
                # Generic PII-gate fail closed without clear address draft -> clarify or handoff.
                if data.low_conf_count + 1 >= MAX_LOW_CONF_TURNS:
                    return PlannerDecision(
                        scenario=RecoveryScenario.INVALID_OR_CONTRADICTORY_AI,
                        decision=PlannerDecisionType.HUMAN_HANDOFF,
                        next_state=ConversationStateCode.HUMAN_HANDOFF,
                        reason_code="pii_gate_fail_closed_handoff",
                        template_key="low_conf_handoff",
                        increment_low_conf=True,
                        escalate_to_human=True,
                        skip_llm_note=True,
                    )
                return PlannerDecision(
                    scenario=RecoveryScenario.UNCLEAR_OR_OFF_TOPIC,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="pii_gate_fail_closed_clarify",
                    template_key="clarify_generic",
                    increment_low_conf=True,
                    skip_llm_note=True,
                )

        # --- Priority 8a: Deterministic multi-intent / prepaid / address-prompt cues ---
        # Guarantees quick-reply buttons & obvious intent phrases work even if Gemini fails or is slow!
        if (
            data.parsed_has_address_cue
            and data.parsed_reschedule_cue
            and not address_completed
            and not reattempt_completed
        ):
            missing_addr = data.address_draft.missing_fields() or ("line1", "landmark", "city", "pincode")
            if data.address_draft.saved_field_labels():
                return self._ask_address_missing(data, missing=missing_addr, also_date=True)
            return PlannerDecision(
                scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="multi_intent_address_then_date",
                template_key="ask_address_then_date",
                missing_fields=("line1", "landmark", "city", "pincode"),
                reset_low_conf=True,
                skip_llm_note=True,
            )
        if (
            data.parsed_has_prepaid_cue
            and not data.parsed_has_address_cue
            and not data.parsed_reschedule_cue
            and not prepaid_completed
        ):
            if data.payment_mode.strip().lower() == "prepaid":
                return PlannerDecision(
                    scenario=RecoveryScenario.PREPAID_CONVERSION,
                    decision=PlannerDecisionType.NO_ACTION_INFO,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="order_already_prepaid",
                    template_key="already_prepaid",
                    reset_low_conf=True,
                    skip_llm_note=True,
                )
            return PlannerDecision(
                scenario=RecoveryScenario.PREPAID_CONVERSION,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="prepaid_confirm_required",
                template_key="confirm_prepaid",
                missing_fields=("confirmed_prepaid",),
                reset_low_conf=True,
                skip_llm_note=True,
            )
        if (
            data.parsed_has_address_cue
            and not data.parsed_has_prepaid_cue
            and not address_completed
            and not (
                data.address_draft.has_line1
                or data.address_draft.has_landmark
                or data.address_draft.has_pincode
            )
        ):
            missing_addr = data.address_draft.missing_fields() or ("line1", "landmark", "city", "pincode")
            return self._ask_address_missing(
                data,
                missing=missing_addr,
                also_date=bool(data.parsed_reschedule_cue or data.parsed_date_iso or data.parsed_slot),
            )

        # --- Priority 8b (Phase 5.3C): Persistent RESCHEDULE workflow & deterministic date/slot handling ---
        # Runs only AFTER STOP, human-takeover, abuse, ambiguous-STOP, Tamil fail-closed,
        # active/completed duplicate-action guards, and context-scoped short confirmations.
        # Never preempt an AI-extracted safety/policy/other explicit action intent.
        ai_non_reschedule = (
            data.extraction is not None
            and data.extraction.confidence >= CONFIDENCE_THRESHOLD
            and data.extraction.intent
            in (
                AIIntent.ADDRESS_CORRECTION,
                AIIntent.PREPAID_CONVERSION,
                AIIntent.REFUSAL_RTO,
                AIIntent.NEVER_ORDERED,
                AIIntent.OPT_OUT_REQUEST,
                AIIntent.DISCOUNT_OR_REFUND_REQUEST,
                AIIntent.WRONG_CUSTOMER_OR_ORDER,
                AIIntent.ABUSE_OR_HOSTILE,
            )
        )
        if (
            data.parsed_info_question_kind is not None
            and not ai_non_reschedule
            and not data.parsed_reschedule_cue
            and data.parsed_date_iso is None
            and data.parsed_slot is None
            and not data.parsed_day_mismatch_params
        ):
            return PlannerDecision(
                scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                decision=PlannerDecisionType.NO_ACTION_INFO,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code=f"verified_info_question_{data.parsed_info_question_kind}",
                template_key="shipment_question_info",
                reset_low_conf=False,
                skip_llm_note=True,
            )

        in_reschedule_context = (
            data.active_intent == AIIntent.REATTEMPT_REQUEST.value
            and not data.parsed_explicit_other_intent
            and not ai_non_reschedule
        )
        det_reschedule_active = (
            not data.parsed_explicit_other_intent
            and not ai_non_reschedule
            and (
                data.parsed_reschedule_cue
                or (
                    in_reschedule_context
                    and (
                        data.parsed_date_iso is not None
                        or data.parsed_slot is not None
                        or data.parsed_day_mismatch_params is not None
                        or data.parsed_date_ambiguous
                    )
                )
            )
        )
        if det_reschedule_active:
            if data.parsed_day_mismatch_params is not None:
                return PlannerDecision(
                    scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="reattempt_day_date_mismatch",
                    template_key="reattempt_day_date_mismatch",
                    template_params=dict(data.parsed_day_mismatch_params),
                    missing_fields=(
                        ("date",) if (data.parsed_slot or data.collected_slot) else ("date", "slot")
                    ),
                    reset_low_conf=True,
                    skip_llm_note=True,
                )
            if data.parsed_date_ambiguous and not data.parsed_date_iso:
                return PlannerDecision(
                    scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="reattempt_date_ambiguous",
                    template_key="reattempt_date_ambiguous",
                    missing_fields=(
                        ("date",) if (data.parsed_slot or data.collected_slot) else ("date", "slot")
                    ),
                    reset_low_conf=True,
                    skip_llm_note=True,
                )
            merged_date = data.parsed_date_iso or data.collected_date_iso
            merged_slot = data.parsed_slot or data.collected_slot
            # Validate date immediately if present (even before slot is supplied!) so Sunday/window
            # errors are caught right away while preserving any already-provided slot.
            if merged_date:
                slot_for_check = merged_slot or "morning"
                policy = validate_reattempt_policy(
                    target_date=merged_date,
                    slot=slot_for_check,
                    now_utc=data.now_utc,
                )
                if not policy.allowed and policy.reason_code in (
                    "reattempt_date_sunday",
                    "reattempt_date_past",
                    "reattempt_date_out_of_window",
                ):
                    if merged_slot:
                        tpl = (
                            "reattempt_sunday_keep_slot"
                            if policy.reason_code == "reattempt_date_sunday"
                            else "reattempt_invalid_window_keep_slot"
                        )
                        return PlannerDecision(
                            scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                            decision=PlannerDecisionType.ASK_MISSING_FIELD,
                            next_state=ConversationStateCode.COLLECTING_INFORMATION,
                            reason_code=policy.reason_code,
                            template_key=tpl,
                            template_params={"rejected_date": merged_date, "slot": merged_slot},
                            missing_fields=("date",),
                            reset_low_conf=True,
                            skip_llm_note=True,
                        )
                    tpl = (
                        "reattempt_sunday_rejected"
                        if policy.reason_code == "reattempt_date_sunday"
                        else "reattempt_invalid_window"
                    )
                    return PlannerDecision(
                        scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                        decision=PlannerDecisionType.ASK_MISSING_FIELD,
                        next_state=ConversationStateCode.COLLECTING_INFORMATION,
                        reason_code=policy.reason_code,
                        template_key=tpl,
                        missing_fields=("date", "slot"),
                        reset_low_conf=True,
                        skip_llm_note=True,
                    )
                if not merged_slot:
                    return PlannerDecision(
                        scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                        decision=PlannerDecisionType.ASK_MISSING_FIELD,
                        next_state=ConversationStateCode.COLLECTING_INFORMATION,
                        reason_code="missing_reattempt_slot_only",
                        template_key="ask_slot_only",
                        template_params={"date": policy.metadata["date"]},
                        missing_fields=("slot",),
                        reset_low_conf=True,
                        skip_llm_note=True,
                    )
                return PlannerDecision(
                    scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                    decision=PlannerDecisionType.CREATE_ACTION,
                    next_state=ConversationStateCode.ACTION_PENDING,
                    reason_code="reattempt_validated_persistent",
                    template_key="action_in_progress",
                    action_type=ActionType.REATTEMPT,
                    action_payload={"date": policy.metadata["date"], "slot": policy.metadata["slot"]},
                    reset_low_conf=True,
                    skip_llm_note=True,
                )
            if merged_slot:
                return PlannerDecision(
                    scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="missing_reattempt_date_only",
                    template_key="ask_date_only",
                    template_params={"slot": merged_slot},
                    missing_fields=("date",),
                    reset_low_conf=True,
                    skip_llm_note=True,
                )
            return PlannerDecision(
                scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="missing_reattempt_date_or_slot",
                template_key="ask_date_and_slot",
                missing_fields=("date", "slot"),
                reset_low_conf=True,
                skip_llm_note=True,
            )

        # --- Priority 9: Scenario 14 — Missing / failed / contradictory / low-conf AI output ---
        ext = data.extraction
        if data.extraction_failed or ext is None:
            return self._handle_unclear(
                data,
                scenario=RecoveryScenario.INVALID_OR_CONTRADICTORY_AI,
                reason_code="ai_extraction_failed",
            )

        if _is_contradictory(ext) or ext.is_ambiguous:
            return self._handle_unclear(
                data,
                scenario=RecoveryScenario.INVALID_OR_CONTRADICTORY_AI,
                reason_code="contradictory_or_ambiguous_ai_output",
            )

        if ext.entities.requests_human:
            return PlannerDecision(
                scenario=RecoveryScenario.HUMAN_TAKEOVER,
                decision=PlannerDecisionType.HUMAN_HANDOFF,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="customer_requested_human",
                template_key="human_handoff",
                escalate_to_human=True,
                reset_low_conf=True,
            )

        if ext.confidence < CONFIDENCE_THRESHOLD:
            return self._handle_unclear(
                data,
                scenario=RecoveryScenario.UNCLEAR_OR_OFF_TOPIC,
                reason_code="low_confidence_extraction",
            )

        # --- Intent dispatch (all deterministic!) ---
        intent = ext.intent

        # Scenario 7 backup: AI spotted opt-out intent (treated conservatively as ambiguous opt-out!).
        if intent == AIIntent.OPT_OUT_REQUEST:
            return PlannerDecision(
                scenario=RecoveryScenario.AMBIGUOUS_OPT_OUT,
                decision=PlannerDecisionType.HUMAN_HANDOFF,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="llm_opt_out_signal_fail_closed",
                template_key="ambiguous_opt_out_clarify",
                escalate_to_human=True,
                reset_low_conf=True,
            )

        # Scenario 15 — Discount / refund / free-delivery demands
        if intent == AIIntent.DISCOUNT_OR_REFUND_REQUEST:
            return PlannerDecision(
                scenario=RecoveryScenario.PROMISE_DEMAND_REFUND_DISCOUNT,
                decision=PlannerDecisionType.NO_PROMISE_DECLINE,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="no_promise_refund_or_discount",
                template_key="no_promise_decline",
                reset_low_conf=True,
            )

        # Scenario 10 — Off-topic redirect
        if intent == AIIntent.OFF_TOPIC_REDIRECT:
            return PlannerDecision(
                scenario=RecoveryScenario.UNCLEAR_OR_OFF_TOPIC,
                decision=PlannerDecisionType.REDIRECT_OFF_TOPIC,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="off_topic_redirect",
                template_key="off_topic_redirect",
                increment_low_conf=True,
            )

        # Scenario 10 — Unclear
        if intent == AIIntent.UNCLEAR_OR_AMBIGUOUS:
            return self._handle_unclear(
                data,
                scenario=RecoveryScenario.UNCLEAR_OR_OFF_TOPIC,
                reason_code="unclear_customer_intent",
            )

        # Scenario 6 — Wrong customer / wrong order
        if intent == AIIntent.WRONG_CUSTOMER_OR_ORDER:
            return PlannerDecision(
                scenario=RecoveryScenario.WRONG_CUSTOMER_OR_ORDER,
                decision=PlannerDecisionType.HUMAN_HANDOFF,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code="wrong_customer_or_order",
                template_key="wrong_customer_handoff",
                escalate_to_human=True,
                reset_low_conf=True,
            )

        # Scenario 5 — Customer denies placing order
        if intent == AIIntent.NEVER_ORDERED or ext.entities.explicitly_denies_order:
            if data.confirmed_rto_denial or ext.entities.confirmed_action is True:
                return PlannerDecision(
                    scenario=RecoveryScenario.NEVER_ORDERED,
                    decision=PlannerDecisionType.CREATE_ACTION,
                    next_state=ConversationStateCode.ACTION_PENDING,
                    reason_code="never_ordered_rto_confirmed",
                    template_key="action_in_progress",
                    action_type=ActionType.RTO,
                    action_payload={"reason": "Customer denies placing order"},
                    reset_low_conf=True,
                )
            return PlannerDecision(
                scenario=RecoveryScenario.NEVER_ORDERED,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="never_ordered_confirm_rto",
                template_key="confirm_never_ordered_rto",
                missing_fields=("confirmed_rto",),
                reset_low_conf=True,
            )

        # Refusal -> RTO (requires confirmation or clear refusal)
        if intent == AIIntent.REFUSAL_RTO:
            return PlannerDecision(
                scenario=RecoveryScenario.NEVER_ORDERED,
                decision=PlannerDecisionType.CREATE_ACTION,
                next_state=ConversationStateCode.ACTION_PENDING,
                reason_code="customer_refused_delivery_rto",
                template_key="action_in_progress",
                action_type=ActionType.RTO,
                action_payload={"reason": "Customer refused delivery"},
                reset_low_conf=True,
            )

        # Scenario 4 — Prepaid conversion (explicit confirmation required!)
        if intent == AIIntent.PREPAID_CONVERSION or ext.entities.payment_preference == "prepaid":
            if data.payment_mode.strip().lower() == "prepaid":
                return PlannerDecision(
                    scenario=RecoveryScenario.PREPAID_CONVERSION,
                    decision=PlannerDecisionType.NO_ACTION_INFO,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="already_prepaid",
                    template_key="already_prepaid",
                    reset_low_conf=True,
                )
            if data.confirmed_prepaid or ext.entities.confirmed_action is True:
                return PlannerDecision(
                    scenario=RecoveryScenario.PREPAID_CONVERSION,
                    decision=PlannerDecisionType.CREATE_ACTION,
                    next_state=ConversationStateCode.ACTION_PENDING,
                    reason_code="prepaid_conversion_confirmed",
                    template_key="action_in_progress",
                    action_type=ActionType.PREPAID,
                    action_payload={"mode": "prepaid"},
                    reset_low_conf=True,
                )
            return PlannerDecision(
                scenario=RecoveryScenario.PREPAID_CONVERSION,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="prepaid_confirmation_required",
                template_key="confirm_prepaid",
                missing_fields=("confirmed_prepaid",),
                reset_low_conf=True,
            )

        # Scenario 3 — Address correction & pincode
        if intent == AIIntent.ADDRESS_CORRECTION:
            if data.address_draft.has_conflict:
                return PlannerDecision(
                    scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="conflicting_address_details",
                    template_key="ask_address_clarify",
                    missing_fields=data.address_draft.missing_fields() or ("pincode",),
                    reset_low_conf=True,
                )
            if data.address_draft.pincode_invalid_format:
                return PlannerDecision(
                    scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="invalid_five_digit_pincode",
                    template_key="pincode_invalid",
                    missing_fields=("pincode",),
                    reset_low_conf=True,
                )
            missing = data.address_draft.missing_fields()
            if missing:
                return self._ask_address_missing(
                    data,
                    missing=missing,
                    also_date=bool(data.parsed_reschedule_cue or data.parsed_date_iso or data.parsed_slot),
                )
            if data.address_draft.pincode_verified_serviceable is False:
                return PlannerDecision(
                    scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="unserviceable_pincode",
                    template_key="pincode_unserviceable",
                    missing_fields=("pincode",),
                    reset_low_conf=True,
                )
            if data.address_draft.pincode_verified_serviceable is True:
                return PlannerDecision(
                    scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                    decision=PlannerDecisionType.CREATE_ACTION,
                    next_state=ConversationStateCode.ACTION_PENDING,
                    reason_code="address_verified_serviceable",
                    template_key="action_in_progress",
                    action_type=ActionType.ADDRESS_UPDATE,
                    reset_low_conf=True,
                )
            return PlannerDecision(
                scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.VALIDATING_INFORMATION,
                reason_code="pincode_serviceability_unverified",
                template_key="action_in_progress",
                missing_fields=("serviceability",),
                reset_low_conf=True,
            )

        # Scenario 1 & 2 — Reattempt scheduling / Availability confirmation
        if intent in (AIIntent.REATTEMPT_REQUEST, AIIntent.AVAILABILITY_CONFIRM):
            scenario = (
                RecoveryScenario.REATTEMPT_SCHEDULING
                if intent == AIIntent.REATTEMPT_REQUEST
                else RecoveryScenario.AVAILABILITY_CONFIRMATION
            )
            chosen_date = data.target_date_iso or _resolve_reattempt_date(
                explicit_iso=ext.entities.requested_date_iso,
                day_offset=ext.entities.day_offset,
                now_utc=data.now_utc,
            )
            chosen_slot = data.target_slot or ext.entities.slot

            missing_r: list[str] = []
            if not chosen_date:
                missing_r.append("date")
            if not chosen_slot:
                missing_r.append("slot")
            if missing_r:
                return PlannerDecision(
                    scenario=scenario,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code="missing_reattempt_date_or_slot",
                    template_key="ask_date_and_slot",
                    missing_fields=tuple(missing_r),
                    reset_low_conf=True,
                )

            policy = validate_reattempt_policy(
                target_date=chosen_date,
                slot=chosen_slot,
                now_utc=data.now_utc,
            )
            if not policy.allowed:
                tpl = (
                    "reattempt_sunday_rejected"
                    if policy.reason_code == "reattempt_date_sunday"
                    else "reattempt_invalid_window"
                )
                return PlannerDecision(
                    scenario=scenario,
                    decision=PlannerDecisionType.ASK_MISSING_FIELD,
                    next_state=ConversationStateCode.COLLECTING_INFORMATION,
                    reason_code=policy.reason_code,
                    template_key=tpl,
                    missing_fields=("date", "slot"),
                    reset_low_conf=True,
                )

            return PlannerDecision(
                scenario=scenario,
                decision=PlannerDecisionType.CREATE_ACTION,
                next_state=ConversationStateCode.ACTION_PENDING,
                reason_code="reattempt_validated",
                template_key="action_in_progress",
                action_type=ActionType.REATTEMPT,
                action_payload={"date": policy.metadata["date"], "slot": policy.metadata["slot"]},
                reset_low_conf=True,
            )

        # Shipment question -> safe factual reply (no invented ETA/promises).
        if intent == AIIntent.SHIPMENT_QUESTION:
            return PlannerDecision(
                scenario=RecoveryScenario.REATTEMPT_SCHEDULING,
                decision=PlannerDecisionType.NO_ACTION_INFO,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="shipment_question_general",
                template_key="shipment_question_info",
                reset_low_conf=True,
            )

        return self._handle_unclear(
            data,
            scenario=RecoveryScenario.UNCLEAR_OR_OFF_TOPIC,
            reason_code="fallback_unclear",
        )

    @staticmethod
    def _ask_address_missing(
        data: PlannerInput,
        *,
        missing: tuple[str, ...],
        also_date: bool,
    ) -> PlannerDecision:
        """Render non-PII saved-vs-missing address guidance without repeating blindly."""
        saved_labels = data.address_draft.saved_field_labels()
        friendly_missing = AddressDraftStatus.friendly_labels(missing)
        if saved_labels and also_date:
            return PlannerDecision(
                scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="missing_address_fields",
                template_key="ask_address_then_date_remaining",
                missing_fields=missing,
                template_params={"saved": ", ".join(saved_labels), "fields": friendly_missing},
                reset_low_conf=True,
                skip_llm_note=True,
            )
        if saved_labels:
            return PlannerDecision(
                scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
                decision=PlannerDecisionType.ASK_MISSING_FIELD,
                next_state=ConversationStateCode.COLLECTING_INFORMATION,
                reason_code="missing_address_fields",
                template_key="ask_address_fields_with_saved",
                missing_fields=missing,
                template_params={"saved": ", ".join(saved_labels), "fields": friendly_missing},
                reset_low_conf=True,
                skip_llm_note=True,
            )
        return PlannerDecision(
            scenario=RecoveryScenario.ADDRESS_CORRECTION_PINCODE,
            decision=PlannerDecisionType.ASK_MISSING_FIELD,
            next_state=ConversationStateCode.COLLECTING_INFORMATION,
            reason_code="missing_address_fields",
            template_key="ask_address_fields",
            missing_fields=missing,
            template_params={"fields": friendly_missing},
            reset_low_conf=True,
            skip_llm_note=True,
        )

    @staticmethod
    def _handle_unclear(
        data: PlannerInput,
        *,
        scenario: RecoveryScenario,
        reason_code: str,
    ) -> PlannerDecision:
        if data.low_conf_count + 1 >= MAX_LOW_CONF_TURNS:
            return PlannerDecision(
                scenario=scenario,
                decision=PlannerDecisionType.HUMAN_HANDOFF,
                next_state=ConversationStateCode.HUMAN_HANDOFF,
                reason_code=f"{reason_code}_handoff",
                template_key="low_conf_handoff",
                increment_low_conf=True,
                escalate_to_human=True,
            )
        return PlannerDecision(
            scenario=scenario,
            decision=PlannerDecisionType.ASK_MISSING_FIELD,
            next_state=ConversationStateCode.COLLECTING_INFORMATION,
            reason_code=reason_code,
            template_key="clarify_generic",
            increment_low_conf=True,
        )
