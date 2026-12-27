"""Regression tests for chatbot UX & transcript bug fixes.

Covers:
1. "what is my product" after a completed action returns verified info (never duplicate-action boilerplate).
2. "i want to talk the human please arrange" & Hinglish/Hindi equivalents escalate cleanly to HUMAN_HANDOFF
   even after a completed action (zero TMS writes).
3. All upgraded EN/HI/Hinglish/TA templates pass outbound safety validation cleanly.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.models.enums import (
    ActionStatus,
    ActionType,
    ConversationOwner,
    ConversationStateCode,
    MessagePurpose,
)
from app.services.conversation.date_parser import parse_delivery_turn
from app.services.conversation.recovery_planner import (
    PlannerDecisionType,
    PlannerInput,
    RecoveryPolicyPlanner,
)
from app.services.conversation.safety_guard import (
    OutboundVerificationContext,
    validate_outbound_safety,
)
from app.services.conversation.templates import render_template

_NOW = datetime(2026, 12, 27, 8, 0, 0, tzinfo=timezone.utc)


def test_human_request_variants_detected() -> None:
    for phrase in (
        "i want to talk the human please arrange",
        "talk to a human",
        "Please connect me to customer care",
        "agent se baat karni hai",
        "insaan se baat karwao",
        "एजेंट से बात करनी है",
    ):
        parsed = parse_delivery_turn(phrase, now_utc=_NOW)
        assert parsed.requests_human is True, f"Expected requests_human=True for: {phrase!r}"
        assert parsed.explicit_other_intent is True


def test_product_question_and_human_request_not_swallowed_after_completed_action() -> None:
    planner = RecoveryPolicyPlanner()

    # 1. "what is my product" after a SUCCEEDED REATTEMPT -> verified info reply, NOT action_already_completed!
    parsed_prod = parse_delivery_turn("what is my product", now_utc=_NOW)
    d_prod = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            parsed_info_question_kind=parsed_prod.info_question_kind,
            now_utc=_NOW,
        )
    )
    assert d_prod.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d_prod.reason_code == "verified_info_question_product"
    assert d_prod.action_type is None

    # 2. "i want to talk the human please arrange" after a SUCCEEDED REATTEMPT -> HUMAN_HANDOFF!
    parsed_hum = parse_delivery_turn("i want to talk the human please arrange", now_utc=_NOW)
    d_hum = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            parsed_requests_human=parsed_hum.requests_human,
            parsed_explicit_other_intent=parsed_hum.explicit_other_intent,
            now_utc=_NOW,
        )
    )
    assert d_hum.decision == PlannerDecisionType.HUMAN_HANDOFF
    assert d_hum.next_state == ConversationStateCode.HUMAN_HANDOFF
    assert d_hum.escalate_to_human is True
    assert d_hum.action_type is None

    # 3. Normal duplicate reschedule request after SUCCEEDED REATTEMPT stays blocked!
    d_dup = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            now_utc=_NOW,
        )
    )
    assert d_dup.reason_code == "action_already_completed"
    assert d_dup.action_type is None


def test_updated_templates_pass_outbound_safety_guard() -> None:
    ctx = OutboundVerificationContext(
        state=ConversationStateCode.COLLECTING_INFORMATION,
        owner=ConversationOwner.AI,
        suppressed=False,
        message_purpose=MessagePurpose.NORMAL_RECOVERY,
    )
    for key in (
        "greeting",
        "clarify_generic",
        "ask_date_and_slot",
        "human_handoff",
        "low_conf_handoff",
        "ask_address_then_date",
    ):
        for lang in ("en", "hi", "hinglish", "ta"):
            text = render_template(key, lang)
            res = validate_outbound_safety(text, context=ctx)
            assert res.allowed is True, f"Template {key}/{lang} blocked: {res.violations}"
    for key, params in (
        ("ask_slot_only", {"date": "2026-12-28"}),
        ("ask_date_only", {"slot": "morning"}),
        ("action_already_completed_reattempt", {"date": "2026-12-29", "slot": "afternoon"}),
        ("action_already_completed_other_request", {"date": "2026-12-29", "slot": "afternoon"}),
        ("ask_address_fields_with_saved", {"saved": "city, pincode", "fields": "house/flat line, landmark"}),
        ("ask_address_then_date_remaining", {"saved": "house/flat line, city, pincode", "fields": "landmark"}),
    ):
        for lang in ("en", "hi", "hinglish", "ta"):
            text = render_template(key, lang, params=params)
            res = validate_outbound_safety(text, context=ctx)
            assert res.allowed is True, f"Template {key}/{lang} blocked: {res.violations}"
    for lang in ("en", "hi", "hinglish", "ta"):
        text = render_template("pincode_list_unavailable", lang)
        res = validate_outbound_safety(text, context=ctx)
        assert res.allowed is True, f"Template pincode_list_unavailable/{lang} blocked: {res.violations}"


def test_deepak_all_five_chat_scenarios_deterministic_even_without_ai() -> None:
    planner = RecoveryPolicyPlanner()

    # Chat 1 & 3: Prepaid & Address button phrases work even if AI fails or PII gate fails closed!
    for phrase in ("I want to switch to prepaid online payment", "i want payemnt link"):
        p = parse_delivery_turn(phrase, now_utc=_NOW)
        assert p.has_prepaid_cue is True
        d = planner.plan(
            PlannerInput(
                current_state=ConversationStateCode.COLLECTING_INFORMATION,
                owner=ConversationOwner.AI,
                extraction_failed=True,
                payment_mode="COD",
                parsed_has_prepaid_cue=p.has_prepaid_cue,
                parsed_has_address_cue=p.has_address_cue,
                parsed_reschedule_cue=p.has_reschedule_cue,
                parsed_explicit_other_intent=p.explicit_other_intent,
                now_utc=_NOW,
            )
        )
        assert d.template_key == "confirm_prepaid"
        assert d.action_type is None

    p_addr = parse_delivery_turn("I want to update my delivery address", now_utc=_NOW)
    d_addr = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            parsed_has_address_cue=p_addr.has_address_cue,
            parsed_explicit_other_intent=p_addr.explicit_other_intent,
            now_utc=_NOW,
        )
    )
    assert d_addr.template_key == "ask_address_fields"

    # Chat 2: After SUCCEEDED REATTEMPT, replies mention exact scheduled date & slot (zero dup write!)
    p_re = parse_delivery_turn("I want to reschedule my delivery", now_utc=_NOW)
    d_re = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            active_action_reattempt_date="2026-12-29",
            active_action_reattempt_slot="afternoon",
            parsed_reschedule_cue=p_re.has_reschedule_cue,
            now_utc=_NOW,
        )
    )
    assert d_re.reason_code == "action_already_completed"
    assert d_re.template_key == "action_already_completed_reattempt"
    assert d_re.template_params == {"date": "2026-12-29", "slot": "afternoon"}

    # Multi-action support: after SUCCEEDED REATTEMPT, customer CAN now request a DIFFERENT action (e.g. ADDRESS_UPDATE)!
    p_oth = parse_delivery_turn("I want to update my delivery address", now_utc=_NOW)
    d_oth = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            completed_action_types=frozenset({ActionType.REATTEMPT}),
            active_action_reattempt_date="2026-12-29",
            active_action_reattempt_slot="afternoon",
            parsed_has_address_cue=p_oth.has_address_cue,
            now_utc=_NOW,
        )
    )
    assert d_oth.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert d_oth.template_key == "ask_address_fields"
    assert d_oth.next_state == ConversationStateCode.COLLECTING_INFORMATION

    # Chat 4: Combined address + delivery date request gets step-by-step guidance!
    p_both = parse_delivery_turn("i want to change my address and delivery date both", now_utc=_NOW)
    assert p_both.has_address_cue is True and p_both.has_reschedule_cue is True
    d_both = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            extraction_failed=True,
            parsed_has_address_cue=p_both.has_address_cue,
            parsed_reschedule_cue=p_both.has_reschedule_cue,
            parsed_explicit_other_intent=p_both.explicit_other_intent,
            now_utc=_NOW,
        )
    )
    assert d_both.template_key == "ask_address_then_date"

    # Chat 5: Typo "waht you do for me" answered as capabilities!
    p_cap = parse_delivery_turn("waht you do for me", now_utc=_NOW)
    assert p_cap.info_question_kind == "capabilities"

    # Low-confidence handoff uses honest low_conf_handoff template (never "Of course...").
    d_low = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            extraction_failed=True,
            low_conf_count=1,
            now_utc=_NOW,
        )
    )
    assert d_low.template_key == "low_conf_handoff"


def test_chat1_multi_action_after_prepaid_allows_address_reschedule_and_human_blocks_dup_prepaid() -> None:
    """Reproduces Chat 1 (DLVSE293CD11): PREPAID -> ADDRESS_UPDATE -> REATTEMPT -> HUMAN_HANDOFF."""
    planner = RecoveryPolicyPlanner()

    # 1. After PREPAID link generated (WAITING_FOR_CUSTOMER), customer asks to update address -> ALLOWED!
    p_addr = parse_delivery_turn("I want to update my delivery address", now_utc=_NOW)
    d_addr = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.WAITING_FOR_CUSTOMER,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.PREPAID,
            completed_action_types=frozenset({ActionType.PREPAID}),
            parsed_has_address_cue=p_addr.has_address_cue,
            now_utc=_NOW,
        )
    )
    assert d_addr.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert d_addr.template_key == "ask_address_fields"
    assert d_addr.next_state == ConversationStateCode.COLLECTING_INFORMATION

    # 2. After PREPAID link generated, customer asks to reschedule -> ALLOWED!
    p_res = parse_delivery_turn("I want to reschedule my delivery", now_utc=_NOW)
    d_res = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.WAITING_FOR_CUSTOMER,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.PREPAID,
            completed_action_types=frozenset({ActionType.PREPAID}),
            parsed_reschedule_cue=p_res.has_reschedule_cue,
            now_utc=_NOW,
        )
    )
    assert d_res.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert d_res.template_key == "ask_date_and_slot"
    assert d_res.next_state == ConversationStateCode.COLLECTING_INFORMATION

    # 3. After PREPAID + ADDRESS_UPDATE both completed, customer can STILL reschedule!
    d_res2 = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.ADDRESS_UPDATE,
            completed_action_types=frozenset({ActionType.PREPAID, ActionType.ADDRESS_UPDATE}),
            parsed_reschedule_cue=True,
            parsed_date_iso="2026-12-28",
            parsed_slot="morning",
            now_utc=_NOW,
        )
    )
    assert d_res2.decision == PlannerDecisionType.CREATE_ACTION
    assert d_res2.action_type == ActionType.REATTEMPT
    assert d_res2.action_payload == {"date": "2026-12-28", "slot": "morning"}

    # 4. Duplicate PREPAID request stays blocked!
    p_pre = parse_delivery_turn("I want to switch to prepaid online payment", now_utc=_NOW)
    d_dup_pre = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.ADDRESS_UPDATE,
            completed_action_types=frozenset({ActionType.PREPAID, ActionType.ADDRESS_UPDATE}),
            parsed_has_prepaid_cue=p_pre.has_prepaid_cue,
            now_utc=_NOW,
        )
    )
    assert d_dup_pre.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d_dup_pre.reason_code == "prepaid_already_completed"

    # 5. Duplicate ADDRESS_UPDATE stays blocked once completed!
    d_dup_addr = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.ADDRESS_UPDATE,
            completed_action_types=frozenset({ActionType.PREPAID, ActionType.ADDRESS_UPDATE}),
            parsed_has_address_cue=True,
            now_utc=_NOW,
        )
    )
    assert d_dup_addr.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d_dup_addr.reason_code == "action_already_completed"

    # 6. Human handoff still works after ALL actions!
    p_hum = parse_delivery_turn("talk to a human", now_utc=_NOW)
    d_hum = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            completed_action_types=frozenset({ActionType.PREPAID, ActionType.ADDRESS_UPDATE, ActionType.REATTEMPT}),
            parsed_requests_human=p_hum.requests_human,
            now_utc=_NOW,
        )
    )
    assert d_hum.decision == PlannerDecisionType.HUMAN_HANDOFF
    assert d_hum.next_state == ConversationStateCode.HUMAN_HANDOFF


def test_chat2_address_landmark_saved_ack_typo_and_pincode_availability_question() -> None:
    """Reproduces Chat 2: comma-separated landmark, saved-field ack, 'addresh' typo, 'konshe pinode avalible h'."""
    from app.services.ai.extractor import DEFAULT_KNOWN_CITIES, extract_deterministic_fields
    from app.services.conversation.recovery_planner import AddressDraftStatus

    # 1. Comma-separated landmark + "pincode:- 305001" + shipment city augmented allowlist
    ext = extract_deterministic_fields(
        "room no 15 , GIrls UG hostel ajmer , dayal veena hospital , pincode:- 305001",
        known_cities=DEFAULT_KNOWN_CITIES | frozenset({"ajmer"}),
    )
    assert ext.line1 == "room no 15, GIrls UG hostel"
    assert ext.landmark == "dayal veena hospital"
    assert ext.city == "ajmer"
    assert ext.pincode == "305001"

    # 2. Missing landmark with saved fields acknowledges what is already saved (never echoes raw PII)
    planner = RecoveryPolicyPlanner()
    p_typo = parse_delivery_turn("mera addresh aaj ke sath change kardo .", now_utc=_NOW)
    assert p_typo.has_address_cue is True
    d_saved = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(has_line1=True, has_landmark=False, has_city=True, has_pincode=True),
            has_new_address_input_this_turn=False,
            parsed_has_address_cue=p_typo.has_address_cue,
            parsed_date_iso=p_typo.date_iso,
            now_utc=_NOW,
        )
    )
    assert d_saved.template_key == "ask_address_then_date_remaining"
    assert "house/flat line" in d_saved.template_params["saved"]
    assert d_saved.template_params["fields"] == "landmark"

    # 3. Asking which pincodes are available gets honest pincode_list_unavailable reply (even after unserviceable!)
    for q in (
        "konshe pinode avalible h",
        "kaunse pincode available hai",
        "which pincodes are serviceable?",
        "available pincodes list",
    ):
        pq = parse_delivery_turn(q, now_utc=_NOW)
        assert pq.info_question_kind == "pincode_availability", f"Missed pincode question: {q!r}"

    p_pinq = parse_delivery_turn("konshe pinode avalible h", now_utc=_NOW)
    d_pinq = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(
                has_line1=True,
                has_landmark=True,
                has_city=True,
                has_pincode=True,
                pincode_verified_serviceable=False,
            ),
            parsed_info_question_kind=p_pinq.info_question_kind,
            now_utc=_NOW,
        )
    )
    assert d_pinq.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d_pinq.template_key == "pincode_list_unavailable"
    assert d_pinq.reason_code == "verified_info_question_pincode_availability"
    assert d_pinq.next_state == ConversationStateCode.COLLECTING_INFORMATION

    # 4. Supplying an actual 6-digit pincode is NOT mistaken for pincode_availability question!
    p_actual = parse_delivery_turn("is pincode 305001 available?", now_utc=_NOW)
    assert p_actual.info_question_kind is None
