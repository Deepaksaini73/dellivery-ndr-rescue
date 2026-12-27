"""Offline unit tests for Phase 3.2 Checkpoint A (contracts & language detection)."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from app.services.ai import (
    AIExtractionResponse,
    AIExtractionResult,
    AIIntent,
    AIProviderOutcome,
    CollectedFieldFlags,
    CustomerSentiment,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    PIIGateOutcome,
    SafeAIInput,
    TokenUsage,
    detect_language,
)

EXPECTED_INTENTS = {
    "REATTEMPT_REQUEST",
    "AVAILABILITY_CONFIRM",
    "ADDRESS_CORRECTION",
    "PREPAID_CONVERSION",
    "REFUSAL_RTO",
    "NEVER_ORDERED",
    "WRONG_CUSTOMER_OR_ORDER",
    "OPT_OUT_REQUEST",
    "DISCOUNT_OR_REFUND_REQUEST",
    "ABUSE_OR_HOSTILE",
    "OFF_TOPIC_REDIRECT",
    "SHIPMENT_QUESTION",
    "UNCLEAR_OR_AMBIGUOUS",
}


# --- Contract tests ---
def test_enum_values_match_approved_design() -> None:
    assert {m.value for m in AIIntent} == EXPECTED_INTENTS
    assert {m.value for m in DetectedLanguage} == {"en", "hi", "hinglish", "ta", "unknown"}
    assert {m.value for m in CustomerSentiment} == {"positive", "neutral", "frustrated", "abusive", "unknown"}
    assert {m.value for m in PIIGateOutcome} == {"SAFE_TO_SEND", "AMBIGUOUS_FAIL_CLOSED"}


def test_valid_ai_extraction_result_and_frozen_immutability() -> None:
    res = AIExtractionResult(
        intent=AIIntent.REATTEMPT_REQUEST,
        confidence=0.91,
        language=DetectedLanguage.EN,
        language_confidence=0.95,
        sentiment=CustomerSentiment.NEUTRAL,
        entities=ExtractedNonPIIEntities(
            day_offset=1,
            requested_date_iso="2026-12-24",
            slot="evening",
            confirmed_action=True,
        ),
        missing_fields=(),
    )
    assert res.schema_version == "1.0"
    assert res.entities.slot == "evening"
    with pytest.raises(ValidationError):
        res.confidence = 0.5  # type: ignore[misc]


def test_ai_extraction_result_rejects_missing_extra_wrong_type_bad_confidence_and_bad_version() -> None:
    base = {
        "intent": "REATTEMPT_REQUEST",
        "confidence": 0.8,
        "language": "en",
        "language_confidence": 0.9,
    }
    # Missing required field.
    with pytest.raises(ValidationError):
        AIExtractionResult.model_validate({k: v for k, v in base.items() if k != "intent"})
    # Extra field rejected.
    with pytest.raises(ValidationError):
        AIExtractionResult.model_validate({**base, "execute_tms": True})
    # Wrong schema version rejected.
    with pytest.raises(ValidationError):
        AIExtractionResult.model_validate({**base, "schema_version": "2.0"})
    # Confidence out of bounds / NaN / Inf / bool rejected.
    for bad_conf in (-0.01, 1.01, math.nan, math.inf, -math.inf, True):
        with pytest.raises(ValidationError):
            AIExtractionResult.model_validate({**base, "confidence": bad_conf})
        with pytest.raises(ValidationError):
            AIExtractionResult.model_validate({**base, "language_confidence": bad_conf})
    # Invalid calendar date rejected.
    with pytest.raises(ValidationError):
        ExtractedNonPIIEntities(requested_date_iso="2026-02-30")
    # Bool-as-int rejected.
    with pytest.raises(ValidationError):
        ExtractedNonPIIEntities(day_offset=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TokenUsage(input_tokens=True)  # type: ignore[arg-type]


def test_contracts_reject_string_coercion_for_int_float_and_bool() -> None:
    base = {
        "intent": "REATTEMPT_REQUEST",
        "confidence": 0.8,
        "language": "en",
        "language_confidence": 0.9,
    }
    # String-as-float rejected.
    for bad_float in ("0.8", "1.0", "true", ""):
        with pytest.raises(ValidationError):
            AIExtractionResult.model_validate({**base, "confidence": bad_float})
        with pytest.raises(ValidationError):
            AIExtractionResult.model_validate({**base, "language_confidence": bad_float})
    # String-as-bool rejected.
    for bad_bool in ("true", "false", "1", 1, 0):
        with pytest.raises(ValidationError):
            AIExtractionResult.model_validate({**base, "is_ambiguous": bad_bool})
        with pytest.raises(ValidationError):
            AIExtractionResult.model_validate({**base, "unsupported_language_detected": bad_bool})
        with pytest.raises(ValidationError):
            CollectedFieldFlags.model_validate({"has_line1": bad_bool})
        with pytest.raises(ValidationError):
            ExtractedNonPIIEntities.model_validate({"has_pincode_in_turn": bad_bool})
        with pytest.raises(ValidationError):
            ExtractedNonPIIEntities.model_validate({"confirmed_action": bad_bool})
    # String-as-int & float-as-int rejected.
    for bad_int in ("1", "2", 1.0, True):
        with pytest.raises(ValidationError):
            ExtractedNonPIIEntities.model_validate({"day_offset": bad_int})
        with pytest.raises(ValidationError):
            TokenUsage.model_validate({"input_tokens": bad_int})
        with pytest.raises(ValidationError):
            SafeAIInput.model_validate(
                {
                    "redacted_text": "please deliver tomorrow evening",
                    "detected_language": "en",
                    "ndr_reason_code": "ADDRESS_ISSUE",
                    "attempt_no": bad_int,
                    "payment_mode": "COD",
                }
            )
        with pytest.raises(ValidationError):
            AIExtractionResponse.model_validate({"outcome": "OK", "attempts": bad_int})
    # Valid JSON-decoded dict & model_validate_json continue working seamlessly.
    parsed = AIExtractionResult.model_validate_json(
        '{"intent":"REATTEMPT_REQUEST","confidence":0.9,"language":"en",'
        '"language_confidence":0.95,"entities":{"day_offset":1,"slot":"evening","confirmed_action":true},'
        '"missing_fields":["landmark"]}'
    )
    assert parsed.intent == AIIntent.REATTEMPT_REQUEST
    assert parsed.entities.day_offset == 1
    assert parsed.entities.confirmed_action is True
    assert parsed.missing_fields == ("landmark",)


def test_safe_ai_input_excludes_pii_fields_and_hides_text_from_repr() -> None:
    safe = SafeAIInput(
        redacted_text="Please deliver to [ADDRESS] tomorrow evening",
        detected_language=DetectedLanguage.EN,
        ndr_reason_code="ADDRESS_ISSUE",
        attempt_no=1,
        payment_mode="COD",
        collected_flags=CollectedFieldFlags(has_line1=True, has_landmark=False, has_pincode=True),
        recent_redacted_turns=("Prior [PHONE] turn",),
    )
    assert "Prior [PHONE] turn" not in repr(safe)
    assert "Please deliver to [ADDRESS]" not in repr(safe)
    for forbidden_key in ("phone", "customer_name", "address", "city", "pincode", "body_raw", "tms_api_key"):
        with pytest.raises(ValidationError):
            SafeAIInput.model_validate(
                {
                    "redacted_text": "hi there please deliver tomorrow",
                    "detected_language": "en",
                    "ndr_reason_code": "ADDRESS_ISSUE",
                    "attempt_no": 1,
                    "payment_mode": "COD",
                    forbidden_key: "secret-value",
                }
            )
    # Blank text rejected.
    with pytest.raises(ValidationError):
        SafeAIInput(
            redacted_text="   ",
            detected_language=DetectedLanguage.EN,
            ndr_reason_code="ADDRESS_ISSUE",
            attempt_no=1,
            payment_mode="COD",
        )
    # AIExtractionResponse wraps cleanly.
    resp = AIExtractionResponse(
        outcome=AIProviderOutcome.TIMEOUT,
        attempts=1,
        error_code="gemini_timeout",
        latency_ms=10000,
    )
    assert resp.result is None and resp.usage is None


# --- Language detection tests ---
@pytest.mark.parametrize(
    ("text", "expected_lang", "expected_ambiguous", "expected_fail_closed"),
    [
        ("Please deliver my parcel tomorrow evening", DetectedLanguage.EN, False, False),
        ("I do not want this order please cancel", DetectedLanguage.EN, False, False),
        ("कृपया कल शाम को डिलीवरी करें", DetectedLanguage.HI, False, False),
        ("कल evening को delivery भेज देना", DetectedLanguage.HI, False, False),
        ("kal subah bhejo bhaiya mera parcel", DetectedLanguage.HINGLISH, False, False),
        ("aaj cash nahi hai prepaid link bhejiye", DetectedLanguage.HINGLISH, False, False),
        ("நாளைய மாலை டெலிவரி செய்யுங்கள்", DetectedLanguage.TA, True, True),
        ("naalaiku morning delivery pannunga", DetectedLanguage.TA, True, True),
        ("vanakkam vendam anuppunga", DetectedLanguage.TA, True, True),
        ("নমস্কার দয়া করে পাঠান", DetectedLanguage.UNKNOWN, True, True),
        ("مرحبا يرجى التوصيل", DetectedLanguage.UNKNOWN, True, True),
        ("γεια σας παρακαλώ", DetectedLanguage.UNKNOWN, True, True),  # Greek
        ("שלום בבקשה לשלוח", DetectedLanguage.UNKNOWN, True, True),  # Hebrew
        ("สวัสดีครับ กรุณาส่งพรุ่งนี้", DetectedLanguage.UNKNOWN, True, True),  # Thai
        ("မင်္ဂလာပါ မနက်ဖြန် ပို့ပေးပါ", DetectedLanguage.UNKNOWN, True, True),  # Myanmar
        ("Please deliver tomorrow γεια", DetectedLanguage.UNKNOWN, True, True),  # Mixed EN + Greek
        ("Please deliver tomorrow שלום", DetectedLanguage.UNKNOWN, True, True),  # Mixed EN + Hebrew
        ("Please deliver tomorrow สวัสดี", DetectedLanguage.UNKNOWN, True, True),  # Mixed EN + Thai
        ("kal bhejo please မင်္ဂလာပါ", DetectedLanguage.UNKNOWN, True, True),  # Mixed Hinglish + Myanmar
        ("ok", DetectedLanguage.UNKNOWN, True, True),
        ("kal", DetectedLanguage.HINGLISH, True, True),
        ("blorp zing flurb", DetectedLanguage.UNKNOWN, True, True),
        ("   ", DetectedLanguage.UNKNOWN, True, True),
        ("123456 !!!", DetectedLanguage.UNKNOWN, True, True),
        (None, DetectedLanguage.UNKNOWN, True, True),
    ],
)
def test_detect_language_matrix(
    text: str | None,
    expected_lang: DetectedLanguage,
    expected_ambiguous: bool,
    expected_fail_closed: bool,
) -> None:
    result = detect_language(text)
    assert result.language == expected_lang
    assert result.is_ambiguous is expected_ambiguous
    assert result.fail_closed is expected_fail_closed
    assert 0.0 <= result.confidence <= 1.0
    if isinstance(text, str) and text.strip():
        assert text.strip() not in result.reason_code


def test_detect_language_mixed_script_low_devanagari_fails_closed() -> None:
    result = detect_language("hello please deliver tomorrow morning क")
    assert result.language == DetectedLanguage.HI
    assert result.is_mixed is True
    assert result.is_ambiguous is True
    assert result.fail_closed is True


def test_detect_language_never_accepts_metadata_and_stop_classifier_unchanged() -> None:
    from app.services.rules.policy import classify_stop_intent
    from app.services.rules.models import StopDetectionOutcome

    # Tamil text remains AMBIGUOUS in Phase 2 STOP detector (not weakened).
    stop_res = classify_stop_intent("நாளைய மாலை")
    assert stop_res.outcome == StopDetectionOutcome.AMBIGUOUS
    assert stop_res.can_proceed_without_review is False

    # English STOP still explicit.
    assert classify_stop_intent("STOP").outcome == StopDetectionOutcome.EXPLICIT_OPT_OUT
