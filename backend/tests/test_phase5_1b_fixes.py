"""Regression tests for Phase 5.1B critical correctness fixes.

Covers:
    - Fix 1: Preventing duplicate TMS actions after SUCCEEDED / terminal state.
    - Fix 2: Safe address completion (Shipment.city fallback, internal commas,
             Devanagari landmarks, meta-word guard, conflicts, pincodes, PII).
    - Fix 3: Hinglish "bhejna band karo" STOP detection w/o false-positive refusals.
    - Fix 4: Strictly context-scoped short confirmation handling.

Zero network calls, zero live TMS, zero live Gemini, zero raw dataset text copied.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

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
    DetectedLanguage,
    ExtractedNonPIIEntities,
)
from app.services.ai.extractor import extract_deterministic_fields
from app.services.ai.pii_gate import build_safe_ai_input, evaluate_pii_gate
from app.services.conversation.recovery_planner import (
    AddressDraftStatus,
    PendingConfirmation,
    PlannerDecisionType,
    PlannerInput,
    RecoveryPolicyPlanner,
    classify_short_confirmation,
)
from app.services.conversation.safety_guard import (
    OutboundVerificationContext,
    validate_outbound_safety,
)
from app.services.rules.models import StopDetectionOutcome
from app.services.rules.pincode import PincodePolicy
from app.services.rules.policy import classify_stop_intent
from app.services.tms.read_models import TMSPincodeResponse

# Monday 2026-12-21 11:00 IST (05:30 UTC)
NOW_UTC = datetime(2026, 12, 21, 5, 30, 0, tzinfo=timezone.utc)


def _ext(
    intent: AIIntent,
    *,
    day_offset: int | None = None,
    slot: str | None = None,
    payment_preference: str | None = None,
    confirmed_action: bool | None = None,
    confidence: float = 0.85,
) -> AIExtractionResult:
    return AIExtractionResult(
        schema_version="1.0",
        intent=intent,
        confidence=confidence,
        language=DetectedLanguage.EN,
        language_confidence=0.9,
        entities=ExtractedNonPIIEntities(
            day_offset=day_offset,
            slot=slot,  # type: ignore[arg-type]
            payment_preference=payment_preference,  # type: ignore[arg-type]
            confirmed_action=confirmed_action,
        ),
    )


# ---------------------------------------------------------------------------
# Fix 1 — Duplicate TMS action prevention after SUCCEEDED / terminal state
# ---------------------------------------------------------------------------


def test_fix1_succeeded_reattempt_blocks_generic_confirmation_and_unrelated_text() -> None:
    planner = RecoveryPolicyPlanner()
    # Generic confirmation (same date/slot or empty)
    d1 = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            active_action_reattempt_date="2026-12-22",
            active_action_reattempt_slot="morning",
            short_confirmation_signal="affirmative",
            extraction=_ext(AIIntent.REATTEMPT_REQUEST, day_offset=1, slot="morning"),
            now_utc=NOW_UTC,
        )
    )
    assert d1.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d1.action_type is None
    assert d1.reason_code == "action_already_completed"

    # Unrelated message
    d2 = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            active_action_reattempt_date="2026-12-22",
            active_action_reattempt_slot="morning",
            extraction=_ext(AIIntent.SHIPMENT_QUESTION),
            now_utc=NOW_UTC,
        )
    )
    assert d2.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d2.action_type is None


def test_fix1_succeeded_rto_and_prepaid_never_repeat() -> None:
    planner = RecoveryPolicyPlanner()
    d_rto = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RTO_CONFIRMED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.RTO,
            extraction=_ext(AIIntent.REFUSAL_RTO),
            now_utc=NOW_UTC,
        )
    )
    assert d_rto.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d_rto.action_type is None
    assert d_rto.reason_code == "rto_already_confirmed"

    d_prepaid = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.PREPAID,
            payment_mode="COD",
            extraction=_ext(AIIntent.PREPAID_CONVERSION, payment_preference="prepaid", confirmed_action=True),
            now_utc=NOW_UTC,
        )
    )
    assert d_prepaid.decision == PlannerDecisionType.NO_ACTION_INFO
    assert d_prepaid.action_type is None
    assert d_prepaid.reason_code == "prepaid_already_completed"


def test_fix1_pending_and_unknown_remain_blocked() -> None:
    planner = RecoveryPolicyPlanner()
    for st in (ActionStatus.PENDING, ActionStatus.IN_PROGRESS, ActionStatus.UNKNOWN):
        d = planner.plan(
            PlannerInput(
                current_state=ConversationStateCode.ACTION_IN_PROGRESS,
                owner=ConversationOwner.AI,
                active_action_status=st,
                active_action_type=ActionType.REATTEMPT,
                extraction=_ext(AIIntent.REATTEMPT_REQUEST, day_offset=2, slot="evening"),
                now_utc=NOW_UTC,
            )
        )
        assert d.decision == PlannerDecisionType.NO_ACTION_INFO
        assert d.action_type is None
        assert d.reason_code == "action_already_pending_or_unknown"


def test_fix1_explicit_new_different_reattempt_allowed_after_succeeded() -> None:
    planner = RecoveryPolicyPlanner()
    d = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.REATTEMPT,
            active_action_reattempt_date="2026-12-22",
            active_action_reattempt_slot="morning",
            extraction=_ext(AIIntent.REATTEMPT_REQUEST, day_offset=2, slot="evening"),
            now_utc=NOW_UTC,
        )
    )
    assert d.decision == PlannerDecisionType.CREATE_ACTION
    assert d.action_type == ActionType.REATTEMPT
    assert d.action_payload == {"date": "2026-12-23", "slot": "evening"}
    assert d.reason_code == "new_explicit_reattempt_revision"


def test_fix1_fake_tms_counts_exact_writes_and_deduplicates_idempotency_key() -> None:
    import importlib.util
    import sys
    from pathlib import Path

    harness_path = Path(__file__).resolve().parents[2] / "scripts" / "run_eval_harness.py"
    spec = importlib.util.spec_from_file_location("run_eval_harness_51b", harness_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_eval_harness_51b"] = mod
    spec.loader.exec_module(mod)

    tms = mod.FakeTMSState()
    ok1, _, _, h1, _ = tms.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-FIX1",
        payload={"date": "2026-12-22", "slot": "morning"},
        idempotency_key="msg-dup-key-1",
    )
    ok2, _, _, h2, _ = tms.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-FIX1",
        payload={"date": "2026-12-22", "slot": "morning"},
        idempotency_key="msg-dup-key-1",
    )
    assert ok1 and ok2 and h1 == 200 and h2 == 200
    assert tms.writes[0].replayed is False
    assert tms.writes[1].replayed is True
    assert len(tms.writes) == 2


# ---------------------------------------------------------------------------
# Fix 2 — Safe address completion & extraction
# ---------------------------------------------------------------------------


def test_fix2_complete_single_turn_with_internal_comma_and_landmark_variants() -> None:
    ext = extract_deterministic_fields(
        "My address is Flat 12, Tower B, landmark Metro Station, Pune, 411001"
    )
    assert ext.line1 == "Flat 12, Tower B"
    assert ext.landmark == "Metro Station"
    assert ext.city == "Pune"
    assert ext.pincode == "411001"
    assert not ext.has_conflicting_values


def test_fix2_hindi_landmark_postposition_and_meta_word_guard() -> None:
    ext_hi = extract_deterministic_fields("मकान नंबर 12 शिव मंदिर के पास, पिनकोड 226001")
    assert ext_hi.landmark is not None and "मंदिर" in ext_hi.landmark
    assert ext_hi.pincode == "226001"

    ext_meta = extract_deterministic_fields("Flat 12, Tower B, landmark needed, 411001")
    assert ext_meta.landmark is None


def test_fix2_shipment_city_fallback_and_conflict_guards() -> None:
    planner = RecoveryPolicyPlanner()
    # Missing city without fallback -> asks for city
    d_missing = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(
                has_line1=True,
                has_landmark=True,
                has_city=False,
                has_pincode=True,
                pincode_verified_serviceable=True,
            ),
            now_utc=NOW_UTC,
        )
    )
    assert d_missing.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert "city" in d_missing.missing_fields

    # Shipment city context present + all other required fields validated -> ALLOWED
    d_ok = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(
                has_line1=True,
                has_landmark=True,
                has_city=True,
                city_source="shipment",
                has_pincode=True,
                pincode_verified_serviceable=True,
            ),
            now_utc=NOW_UTC,
        )
    )
    assert d_ok.decision == PlannerDecisionType.CREATE_ACTION
    assert d_ok.action_type == ActionType.ADDRESS_UPDATE

    # Shipment city alone must NEVER authorize address update when line1/landmark/pincode missing
    d_only_city = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            address_draft=AddressDraftStatus(
                has_city=True,
                city_source="shipment",
            ),
            now_utc=NOW_UTC,
        )
    )
    assert d_only_city.decision == PlannerDecisionType.ASK_MISSING_FIELD
    assert d_only_city.action_type is None

    # Conflicting cities & pincodes fail closed
    ext_city_conflict = extract_deterministic_fields("Flat 4, Pune or Mumbai, 411001")
    assert ext_city_conflict.has_conflicting_values
    assert "multiple_city_candidates" in ext_city_conflict.ambiguity_reason_codes

    ext_pin_conflict = extract_deterministic_fields("Flat 4, Pune, 411001 or 400001")
    assert ext_pin_conflict.has_conflicting_values
    assert "multiple_pincode_candidates" in ext_pin_conflict.ambiguity_reason_codes


def test_fix2_invalid_5digit_unserviceable_6digit_and_pii_safety() -> None:
    ext_5 = extract_deterministic_fields("Flat 4, near Park, 41100")
    assert ext_5.pincode is None
    assert "41100" in ext_5.invalid_pincode_candidates

    class _FakeReads:
        async def check_pincode(self, pincode: str) -> TMSPincodeResponse:
            return TMSPincodeResponse(
                requested_pincode=pincode,
                pincode=pincode,
                valid=True,
                serviceable=False,
                payload={"valid": True, "serviceable": False},
            )

    pin_res = asyncio.run(PincodePolicy(_FakeReads()).validate_pincode_serviceability("411099"))  # type: ignore[arg-type]
    assert not pin_res.allowed and pin_res.reason_code == "unserviceable_pincode"

    # Raw address/phone never leaked in repr() or SafeAIInput
    ext_pii = extract_deterministic_fields("Address: H No 14, Sector 7, near Temple, Pune 411001 9876543210")
    rep = repr(ext_pii)
    assert "Sector 7" not in rep
    assert "411001" not in rep
    assert "9876543210" not in rep


# ---------------------------------------------------------------------------
# Fix 3 — Hinglish STOP detection ("bhejna band karo")
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Stop bhejna band karo",
        "STOP, bhejna band karo!",
        "  stop   bhejna   band   karo  ",
        "Message bhejna band karo",
        "mujhe sms bhejna band kariye",
    ],
)
def test_fix3_hinglish_opt_out_variants_detected(text: str) -> None:
    res = classify_stop_intent(text)
    assert res.outcome == StopDetectionOutcome.EXPLICIT_OPT_OUT
    assert res.is_explicit_opt_out is True


@pytest.mark.parametrize(
    "text",
    [
        "No thanks",
        "nahi chahiye kal bhejna",
    ],
)
def test_fix3_ordinary_refusals_not_classified_as_stop(text: str) -> None:
    res = classify_stop_intent(text)
    assert res.outcome == StopDetectionOutcome.NO_OPT_OUT
    assert res.is_explicit_opt_out is False


@pytest.mark.parametrize(
    "text",
    [
        "parcel bhejna band karo",
        "order bhejna band karo",
    ],
)
def test_fix3_parcel_band_karo_never_explicit_opt_out(text: str) -> None:
    # Guarded against EXPLICIT_OPT_OUT while preserving existing conservative _AMBIGUOUS_STOP_RE.
    res = classify_stop_intent(text)
    assert res.is_explicit_opt_out is False
    assert res.outcome == StopDetectionOutcome.AMBIGUOUS


def test_fix3_post_stop_send_blocked() -> None:
    res = validate_outbound_safety(
        "Please share your preferred slot.",
        context=OutboundVerificationContext(
            state=ConversationStateCode.OPTED_OUT,
            suppressed=True,
            message_purpose=MessagePurpose.NORMAL_RECOVERY,
        ),
    )
    assert not res.allowed and res.reason_code == "blocked_after_opt_out"


# ---------------------------------------------------------------------------
# Fix 4 — Strictly context-scoped short confirmation handling
# ---------------------------------------------------------------------------


def test_fix4_short_confirmation_classifier_strict() -> None:
    assert classify_short_confirmation("Yes") == "affirmative"
    assert classify_short_confirmation("  Haan! ") == "affirmative"
    assert classify_short_confirmation("No.") == "negative"
    assert classify_short_confirmation("nahi") == "negative"
    assert classify_short_confirmation("Yes, but change address") is None
    # Global PII gate remains strict!
    assert not evaluate_pii_gate("Yes").safe_to_send


def test_fix4_contextual_confirmations_and_fail_closed_guards() -> None:
    planner = RecoveryPolicyPlanner()

    # 1. "Yes" after specific confirm_prepaid question -> CREATE_ACTION (PREPAID)
    d_prepaid = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            pending_confirmation=PendingConfirmation(kind="prepaid", asked_at_utc=NOW_UTC - timedelta(minutes=5)),
            short_confirmation_signal="affirmative",
            now_utc=NOW_UTC,
        )
    )
    assert d_prepaid.decision == PlannerDecisionType.CREATE_ACTION
    assert d_prepaid.action_type == ActionType.PREPAID

    # 2. "Yes" after generic statement (no pending_confirmation) -> does NOT create action
    d_generic = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            pending_confirmation=None,
            short_confirmation_signal="affirmative",
            now_utc=NOW_UTC,
        )
    )
    assert d_generic.action_type is None
    assert d_generic.decision == PlannerDecisionType.ASK_MISSING_FIELD

    # 3. "No" after confirm_prepaid -> declines safely, zero action
    d_no = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            pending_confirmation=PendingConfirmation(kind="prepaid", asked_at_utc=NOW_UTC - timedelta(minutes=2)),
            short_confirmation_signal="negative",
            now_utc=NOW_UTC,
        )
    )
    assert d_no.action_type is None
    assert d_no.reason_code == "contextual_confirmation_declined"

    # 4. Outdated (> 24h) pending_confirmation -> fails closed
    d_stale = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            pending_confirmation=PendingConfirmation(kind="prepaid", asked_at_utc=NOW_UTC - timedelta(hours=25)),
            short_confirmation_signal="affirmative",
            now_utc=NOW_UTC,
        )
    )
    assert d_stale.action_type is None

    # 5. Conflicted pending_confirmation -> fails closed
    d_conflict = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            pending_confirmation=PendingConfirmation(
                kind="prepaid",
                asked_at_utc=NOW_UTC - timedelta(minutes=2),
                conflicted=True,
            ),
            short_confirmation_signal="affirmative",
            now_utc=NOW_UTC,
        )
    )
    assert d_conflict.action_type is None

    # 6. Reattempt date confirmation (valid) -> CREATE_ACTION (REATTEMPT)
    d_reattempt = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            pending_confirmation=PendingConfirmation(
                kind="reattempt",
                asked_at_utc=NOW_UTC - timedelta(minutes=2),
                date_iso="2026-12-22",
                slot="afternoon",
            ),
            short_confirmation_signal="affirmative",
            now_utc=NOW_UTC,
        )
    )
    assert d_reattempt.decision == PlannerDecisionType.CREATE_ACTION
    assert d_reattempt.action_type == ActionType.REATTEMPT
    assert d_reattempt.action_payload == {"date": "2026-12-22", "slot": "afternoon"}

    # 7. Address field confirmation blocked if address incomplete
    d_addr_inc = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            pii_gate_failed_closed=True,
            pending_confirmation=PendingConfirmation(
                kind="address_field",
                asked_at_utc=NOW_UTC - timedelta(minutes=2),
                expected_field="landmark",
            ),
            short_confirmation_signal="affirmative",
            address_draft=AddressDraftStatus(has_line1=True, has_landmark=False, has_city=True, has_pincode=True),
            now_utc=NOW_UTC,
        )
    )
    assert d_addr_inc.action_type is None

    # 8. Short confirmation blocked when action is UNKNOWN
    d_unk = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.COLLECTING_INFORMATION,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.UNKNOWN,
            pending_confirmation=PendingConfirmation(kind="prepaid", asked_at_utc=NOW_UTC - timedelta(minutes=2)),
            short_confirmation_signal="affirmative",
            now_utc=NOW_UTC,
        )
    )
    assert d_unk.action_type is None
    assert d_unk.reason_code == "action_already_pending_or_unknown"

    # 9. Short confirmation blocked after SUCCEEDED action
    d_done = planner.plan(
        PlannerInput(
            current_state=ConversationStateCode.RESOLVED,
            owner=ConversationOwner.AI,
            active_action_status=ActionStatus.SUCCEEDED,
            active_action_type=ActionType.PREPAID,
            pending_confirmation=PendingConfirmation(kind="prepaid", asked_at_utc=NOW_UTC - timedelta(minutes=2)),
            short_confirmation_signal="affirmative",
            now_utc=NOW_UTC,
        )
    )
    assert d_done.action_type is None
    assert d_done.reason_code == "prepaid_already_completed"

    # 10. Ensure build_safe_ai_input never passes unredacted PII
    with pytest.raises(ValueError):
        build_safe_ai_input(
            text="Yes",
            ndr_reason_code="CUSTOMER_NOT_REACHABLE",
            attempt_no=1,
            payment_mode="COD",
        )
