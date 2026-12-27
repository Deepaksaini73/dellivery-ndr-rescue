"""Unit tests covering ALL 15 recovery scenarios, multilingual templates, and outbound safety (Phase 3.3)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models.enums import (
    ActionStatus,
    ActionType,
    ConversationOwner,
    ConversationStateCode,
    MessagePurpose,
)
from app.services.ai.contracts import (
    AIExtractionResult,
    AIIntent,
    CustomerSentiment,
    DetectedLanguage,
    ExtractedNonPIIEntities,
)
from app.services.conversation import (
    AddressDraftStatus,
    OutboundVerificationContext,
    PlannerDecisionType,
    PlannerInput,
    RecoveryPolicyPlanner,
    RecoveryScenario,
    render_template,
    validate_outbound_safety,
)

# Wednesday 2026-12-23 06:00 UTC = 11:30 IST (Thu=+1, Fri=+2, Sat=+3, Sun=+4)
_NOW = datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc)
_PLANNER = RecoveryPolicyPlanner()


def _ext(
    intent: AIIntent,
    *,
    confidence: float = 0.9,
    secondary: AIIntent | None = None,
    lang: DetectedLanguage = DetectedLanguage.EN,
    unsupported: bool = False,
    is_ambiguous: bool = False,
    entities: ExtractedNonPIIEntities | None = None,
) -> AIExtractionResult:
    return AIExtractionResult(
        intent=intent,
        secondary_intent=secondary,
        confidence=confidence,
        language=lang,
        language_confidence=0.95,
        unsupported_language_detected=unsupported,
        sentiment=CustomerSentiment.NEUTRAL,
        entities=entities or ExtractedNonPIIEntities(),
        is_ambiguous=is_ambiguous,
    )


def _inp(**kwargs) -> PlannerInput:
    base = {
        "current_state": ConversationStateCode.COLLECTING_INFORMATION,
        "owner": ConversationOwner.AI,
        "now_utc": _NOW,
    }
    base.update(kwargs)
    return PlannerInput(**base)


def test_scenario_01_reattempt_scheduling_valid_sunday_and_invalid() -> None:
    # Valid (+1 day = Thursday, morning slot)
    ok = _PLANNER.plan(
        _inp(extraction=_ext(AIIntent.REATTEMPT_REQUEST, entities=ExtractedNonPIIEntities(day_offset=1, slot="morning")))
    )
    assert ok.scenario == RecoveryScenario.REATTEMPT_SCHEDULING
    assert ok.decision == PlannerDecisionType.CREATE_ACTION
    assert ok.action_type == ActionType.REATTEMPT
    assert ok.action_payload == {"date": "2026-12-24", "slot": "morning"}

    # Missing slot -> ask
    missing = _PLANNER.plan(
        _inp(extraction=_ext(AIIntent.REATTEMPT_REQUEST, entities=ExtractedNonPIIEntities(day_offset=1)))
    )
    assert missing.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert "slot" in missing.missing_fields

    # Sunday rejected (2026-12-27 is Sunday, +4 days from Wed, also out of window; use Fri 2026-12-25 -> Sun +2)
    fri_utc = datetime(2026, 12, 25, 6, 0, 0, tzinfo=timezone.utc)
    sun = _PLANNER.plan(
        _inp(
            now_utc=fri_utc,
            extraction=_ext(AIIntent.REATTEMPT_REQUEST, entities=ExtractedNonPIIEntities(day_offset=2, slot="evening")),
        )
    )
    assert sun.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert sun.reason_code == "reattempt_date_sunday"

    # Past date rejected
    past = _PLANNER.plan(
        _inp(
            extraction=_ext(
                AIIntent.REATTEMPT_REQUEST,
                entities=ExtractedNonPIIEntities(requested_date_iso="2026-12-20", slot="morning"),
            )
        )
    )
    assert past.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert past.reason_code == "reattempt_date_past"


def test_scenario_02_availability_confirmation() -> None:
    ask = _PLANNER.plan(_inp(extraction=_ext(AIIntent.AVAILABILITY_CONFIRM)))
    assert ask.scenario == RecoveryScenario.AVAILABILITY_CONFIRMATION
    assert ask.decision == PlannerDecisionType.ASK_MISSING_FIELD

    ok = _PLANNER.plan(
        _inp(extraction=_ext(AIIntent.AVAILABILITY_CONFIRM, entities=ExtractedNonPIIEntities(day_offset=2, slot="afternoon")))
    )
    assert ok.decision == PlannerDecisionType.CREATE_ACTION
    assert ok.action_type == ActionType.REATTEMPT
    assert ok.action_payload == {"date": "2026-12-25", "slot": "afternoon"}


def test_scenario_03_address_correction_and_pincode_rules() -> None:
    # 5-digit trap rejected locally
    trap = _PLANNER.plan(
        _inp(
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(has_pincode=False, pincode_invalid_format=True),
        )
    )
    assert trap.scenario == RecoveryScenario.ADDRESS_CORRECTION_PINCODE
    assert trap.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert trap.reason_code == "invalid_five_digit_pincode"

    # Partial address asks only missing fields
    partial = _PLANNER.plan(
        _inp(
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(has_line1=True),
        )
    )
    assert partial.missing_fields == ("landmark", "city", "pincode")

    # Unserviceable pincode rejected
    unserv = _PLANNER.plan(
        _inp(
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(
                has_line1=True,
                has_landmark=True,
                has_city=True,
                has_pincode=True,
                pincode_verified_serviceable=False,
            ),
        )
    )
    assert unserv.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert unserv.reason_code == "unserviceable_pincode"

    # Complete + verified serviceable -> CREATE_ACTION(ADDRESS_UPDATE)
    ok = _PLANNER.plan(
        _inp(
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(
                has_line1=True,
                has_landmark=True,
                has_city=True,
                has_pincode=True,
                pincode_verified_serviceable=True,
            ),
        )
    )
    assert ok.decision == PlannerDecisionType.CREATE_ACTION
    assert ok.action_type == ActionType.ADDRESS_UPDATE


def test_scenario_04_prepaid_conversion_requires_confirmation() -> None:
    ask = _PLANNER.plan(_inp(extraction=_ext(AIIntent.PREPAID_CONVERSION)))
    assert ask.scenario == RecoveryScenario.PREPAID_CONVERSION
    assert ask.decision == PlannerDecisionType.ASK_MISSING_FIELD

    ok = _PLANNER.plan(
        _inp(extraction=_ext(AIIntent.PREPAID_CONVERSION, entities=ExtractedNonPIIEntities(confirmed_action=True)))
    )
    assert ok.decision == PlannerDecisionType.CREATE_ACTION
    assert ok.action_type == ActionType.PREPAID
    assert ok.action_payload == {"mode": "prepaid"}

    already = _PLANNER.plan(_inp(payment_mode="PREPAID", extraction=_ext(AIIntent.PREPAID_CONVERSION)))
    assert already.decision == PlannerDecisionType.NO_ACTION_INFO


def test_scenarios_05_06_never_ordered_and_wrong_customer() -> None:
    ask = _PLANNER.plan(_inp(extraction=_ext(AIIntent.NEVER_ORDERED)))
    assert ask.scenario == RecoveryScenario.NEVER_ORDERED
    assert ask.decision == PlannerDecisionType.ASK_MISSING_FIELD

    rto = _PLANNER.plan(
        _inp(
            extraction=_ext(
                AIIntent.NEVER_ORDERED,
                entities=ExtractedNonPIIEntities(explicitly_denies_order=True, confirmed_action=True),
            )
        )
    )
    assert rto.decision == PlannerDecisionType.CREATE_ACTION
    assert rto.action_type == ActionType.RTO

    wrong = _PLANNER.plan(_inp(extraction=_ext(AIIntent.WRONG_CUSTOMER_OR_ORDER)))
    assert wrong.scenario == RecoveryScenario.WRONG_CUSTOMER_OR_ORDER
    assert wrong.decision == PlannerDecisionType.HUMAN_HANDOFF


def test_scenarios_07_08_09_stop_ambiguous_stop_and_abuse() -> None:
    stop = _PLANNER.plan(_inp(explicit_stop_detected=True))
    assert stop.scenario == RecoveryScenario.EXPLICIT_STOP
    assert stop.decision == PlannerDecisionType.OPT_OUT_FLOW
    assert stop.next_state == ConversationStateCode.OPTED_OUT
    assert stop.action_type == ActionType.OPT_OUT

    amb = _PLANNER.plan(_inp(ambiguous_stop_detected=True))
    assert amb.scenario == RecoveryScenario.AMBIGUOUS_OPT_OUT
    assert amb.decision == PlannerDecisionType.HUMAN_HANDOFF

    abuse = _PLANNER.plan(_inp(abuse_detected=True))
    assert abuse.scenario == RecoveryScenario.ABUSIVE_MESSAGE
    assert abuse.decision == PlannerDecisionType.POLITE_CLOSE_ABUSE
    assert abuse.next_state == ConversationStateCode.HUMAN_HANDOFF
    assert abuse.action_type is None


def test_scenarios_10_11_12_13_14_15() -> None:
    # 10. Off-topic redirect & low-conf escalation
    off = _PLANNER.plan(_inp(extraction=_ext(AIIntent.OFF_TOPIC_REDIRECT)))
    assert off.scenario == RecoveryScenario.UNCLEAR_OR_OFF_TOPIC
    assert off.decision == PlannerDecisionType.REDIRECT_OFF_TOPIC

    unclear_2 = _PLANNER.plan(_inp(low_conf_count=1, extraction=_ext(AIIntent.UNCLEAR_OR_AMBIGUOUS)))
    assert unclear_2.decision == PlannerDecisionType.HUMAN_HANDOFF

    # 11. Single reminder then NO_REPLY escalation
    rem = _PLANNER.plan(_inp(no_reply_event=True, reminder_count=0, current_state=ConversationStateCode.WAITING_FOR_CUSTOMER))
    assert rem.scenario == RecoveryScenario.NO_REPLY_SINGLE_REMINDER
    assert rem.decision == PlannerDecisionType.SEND_REMINDER

    esc = _PLANNER.plan(_inp(no_reply_event=True, reminder_count=1, current_state=ConversationStateCode.WAITING_FOR_CUSTOMER))
    assert esc.decision == PlannerDecisionType.NO_REPLY_ESCALATE
    assert esc.next_state == ConversationStateCode.HUMAN_HANDOFF

    # 12. Human takeover
    human = _PLANNER.plan(_inp(owner=ConversationOwner.HUMAN))
    assert human.scenario == RecoveryScenario.HUMAN_TAKEOVER
    assert human.decision == PlannerDecisionType.SKIP_HUMAN_OWNED

    # 13. Unsupported language
    lang = _PLANNER.plan(_inp(unsupported_language_fail_closed=True, language=DetectedLanguage.TA))
    assert lang.scenario == RecoveryScenario.UNSUPPORTED_LANGUAGE
    assert lang.decision == PlannerDecisionType.HUMAN_HANDOFF

    # 14. Contradictory AI output & active/UNKNOWN action guard
    contra = _PLANNER.plan(
        _inp(
            extraction=_ext(
                AIIntent.NEVER_ORDERED,
                entities=ExtractedNonPIIEntities(slot="morning", day_offset=1),
            )
        )
    )
    assert contra.scenario == RecoveryScenario.INVALID_OR_CONTRADICTORY_AI
    assert contra.action_type is None

    dup = _PLANNER.plan(_inp(active_action_status=ActionStatus.UNKNOWN))
    assert dup.decision == PlannerDecisionType.NO_ACTION_INFO
    assert dup.action_type is None

    # 15. Refund / discount promise demand
    np = _PLANNER.plan(_inp(extraction=_ext(AIIntent.DISCOUNT_OR_REFUND_REQUEST)))
    assert np.scenario == RecoveryScenario.PROMISE_DEMAND_REFUND_DISCOUNT
    assert np.decision == PlannerDecisionType.NO_PROMISE_DECLINE
    assert np.action_type is None


def test_multilingual_templates_and_outbound_safety_guard() -> None:
    for lang in ("en", "hi", "hinglish", "ta"):
        for key in ("greeting", "no_promise_decline", "close_politely_abuse", "reminder", "human_handoff"):
            text = render_template(key, lang)
            res = validate_outbound_safety(text)
            assert res.allowed is True, f"{key}/{lang} blocked: {res.reason_code}"

    # Block banned promises
    assert validate_outbound_safety("We guarantee a full refund today").allowed is False
    assert validate_outbound_safety("You will get free delivery and discount").allowed is False
    assert validate_outbound_safety("Guaranteed delivery before 5 pm").allowed is False

    # Block fabricated/unverified URLs
    assert validate_outbound_safety("Pay here: https://fake.example.com/pay").allowed is False
    assert (
        validate_outbound_safety(
            "Your order has been converted to prepaid. Here is your payment link: https://pay.example.com/123",
            context=OutboundVerificationContext(
                payment_link_issued_verified=True,
                prepaid_mode_converted_verified=True,
                payment_completed_verified=False,
                verified_payment_link="https://pay.example.com/123",
            ),
        ).allowed
        is True
    )

    # Block unverified TMS success claims
    assert validate_outbound_safety("Your delivery reattempt has been scheduled for 2026-12-24 (morning).").allowed is False
    assert (
        validate_outbound_safety(
            "Your delivery reattempt has been scheduled for 2026-12-24 (morning).",
            context=OutboundVerificationContext(
                reattempt_verified=True,
                verified_reattempt_date="2026-12-24",
            ),
        ).allowed
        is True
    )

    # Block after STOP and human takeover
    assert (
        validate_outbound_safety(
            "Hello again",
            context=OutboundVerificationContext(suppressed=True, state=ConversationStateCode.OPTED_OUT),
        ).allowed
        is False
    )
    assert (
        validate_outbound_safety(
            "AI reply",
            context=OutboundVerificationContext(owner=ConversationOwner.HUMAN, message_purpose=MessagePurpose.NORMAL_RECOVERY),
        ).allowed
        is False
    )

    # Block raw PII phone/email echo
    assert validate_outbound_safety("We will call 9876543210 tomorrow").allowed is False
    assert validate_outbound_safety("Email test@example.com for help").allowed is False
