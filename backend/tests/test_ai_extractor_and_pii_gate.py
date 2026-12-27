"""Offline unit tests for Phase 3.2 Checkpoint B (extractor, PII gate, encrypted drafts)."""

from __future__ import annotations

import logging
import uuid

import pytest

from app.core.crypto import CryptoError, PIIEnvelopeCipher
from app.core.logging import JsonLogFormatter
from app.services.ai import (
    DetectedLanguage,
    DeterministicExtractionResult,
    LanguageDetectionResult,
    PIIGateOutcome,
    PIIGateResult,
    build_encrypted_draft_updates,
    build_safe_ai_input,
    decrypt_draft_field,
    encrypt_draft_field,
    evaluate_pii_gate,
    extract_deterministic_fields,
)


def _make_cipher() -> PIIEnvelopeCipher:
    return PIIEnvelopeCipher(active_key=bytes([5]) * 32, key_version="v1")


# --- 1. Deterministic extraction tests ---
def test_pincode_valid_vs_five_digit_phone_order_id_and_amount_traps() -> None:
    # Single valid 6-digit candidate (never marks serviceability_verified=True).
    ok = extract_deterministic_fields("My pincode is 560001 please deliver tomorrow")
    assert ok.pincode == "560001"
    assert ok.pincode_candidates == ("560001",)
    assert ok.invalid_pincode_candidates == ()
    assert ok.serviceability_verified is False

    # 5-digit trap rejected cleanly into invalid_pincode_candidates.
    trap = extract_deterministic_fields("Please update pincode to 40002")
    assert trap.pincode is None
    assert trap.invalid_pincode_candidates == ("40002",)
    assert trap.is_ambiguous is True
    assert "invalid_five_digit_pincode" in trap.ambiguity_reason_codes

    # 10-digit phone, order ID, and currency amount are NOT treated as pincodes!
    noise = extract_deterministic_fields(
        "Call 9876543210 for order ORD-123456 amount Rs 12345 tomorrow please"
    )
    assert noise.pincode is None
    assert noise.pincode_candidates == ()
    assert noise.invalid_pincode_candidates == ()
    assert noise.phone_candidates == ("9876543210",)

    # Multiple competing 6-digit pincodes -> ambiguous conflict.
    multi = extract_deterministic_fields("Try pincode 400001 or 560001 tomorrow")
    assert multi.pincode is None
    assert multi.has_conflicting_values is True
    assert multi.is_ambiguous is True
    assert "multiple_pincode_candidates" in multi.ambiguity_reason_codes


def test_address_landmark_city_abuse_and_repr_protection() -> None:
    text = "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, pincode 400001"
    ext = extract_deterministic_fields(text)
    assert ext.line1 == "Flat 12B Sample Tower"
    assert ext.landmark == "Demo Park"
    assert ext.city == "Mumbai"
    assert ext.pincode == "400001"
    assert ext.serviceability_verified is False
    assert ext.has_incomplete_address is False
    assert "Sample Tower" not in repr(ext)
    assert "Demo Park" not in repr(ext)
    assert "Mumbai" not in repr(ext)
    assert "400001" not in repr(ext)

    # Incomplete address with trailing instruction: bounded cleanly AND flagged ambiguous/uncertain.
    inc = extract_deterministic_fields("House no 14B Green Lane please deliver tomorrow")
    assert inc.line1 == "House no 14B Green Lane"
    assert "please" not in inc.line1.lower()
    assert "tomorrow" not in inc.line1.lower()
    assert inc.has_incomplete_address is True
    assert inc.has_uncertain_address_boundary is True
    assert inc.is_ambiguous is True
    assert "uncertain_address_boundary" in inc.ambiguity_reason_codes
    assert "incomplete_address_details" in inc.ambiguity_reason_codes

    # Multiple cities -> conflict.
    cities = extract_deterministic_fields("Deliver in Mumbai or Pune tomorrow")
    assert cities.city is None
    assert cities.has_conflicting_values is True
    assert "multiple_city_candidates" in cities.ambiguity_reason_codes

    # Arbitrary number alone is NOT treated as an address.
    num_only = extract_deterministic_fields("Please deliver at 500 tomorrow")
    assert num_only.line1 is None
    assert num_only.pincode is None

    # Abuse cue produces static reason code without echoing offensive word.
    abuse = extract_deterministic_fields("You useless scam service cancel it")
    assert abuse.abuse_detected is True
    assert abuse.abuse_reason_code == "abusive_language_detected"
    assert "scam" not in abuse.abuse_reason_code


# --- 2. PII gate & SafeAIInput content tests ---
def test_pii_gate_redacts_phone_name_address_city_pincode_and_checks_safe_ai_input(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    formatter = JsonLogFormatter()
    raw = (
        "Please deliver my parcel tomorrow evening, "
        "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, pincode 400001, "
        "call 9876543210, contact Rohan Mehta"
    )
    gate = evaluate_pii_gate(raw, known_customer_name="Rohan Mehta")
    assert gate.outcome == PIIGateOutcome.SAFE_TO_SEND
    assert gate.safe_to_send is True
    assert gate.redacted_text is not None

    safe_input = build_safe_ai_input(
        text=raw,
        ndr_reason_code="ADDRESS_ISSUE",
        attempt_no=1,
        payment_mode="COD",
        known_customer_name="Rohan Mehta",
    )
    for forbidden in (
        "9876543210",
        "Rohan",
        "Mehta",
        "Flat 12B",
        "Sample Tower",
        "Demo Park",
        "Mumbai",
        "400001",
    ):
        assert forbidden not in safe_input.redacted_text
        assert forbidden not in repr(safe_input)
        assert forbidden not in repr(gate)

    assert "[PHONE]" in safe_input.redacted_text
    assert "[NAME]" in safe_input.redacted_text
    assert "[ADDRESS]" in safe_input.redacted_text
    assert "[CITY]" in safe_input.redacted_text
    assert "[PINCODE]" in safe_input.redacted_text

    logs = "\n".join(formatter.format(r) for r in caplog.records)
    assert "9876543210" not in logs
    assert "Rohan" not in logs
    assert "Sample Tower" not in logs


def test_pii_gate_partial_city_and_pincode_fail_closed() -> None:
    gate = evaluate_pii_gate("Please deliver tomorrow evening in Pune pincode 411001")
    assert gate.outcome == PIIGateOutcome.AMBIGUOUS_FAIL_CLOSED
    assert gate.safe_to_send is False
    assert gate.redacted_text is None
    assert "incomplete_address_details" in gate.reason_codes

    with pytest.raises(ValueError, match="input failed the PII gate") as exc_info:
        build_safe_ai_input(
            text="Please deliver tomorrow evening in Pune pincode 411001",
            ndr_reason_code="FUTURE_DELIVERY_REQUESTED",
            attempt_no=1,
            payment_mode="COD",
        )
    assert "Pune" not in str(exc_info.value)
    assert "411001" not in str(exc_info.value)


def test_build_safe_ai_input_rejects_fabricated_gate_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    formatter = JsonLogFormatter()
    raw_pii = (
        "Please deliver to Flat 12B Sample Tower, near Demo Park, city: Mumbai, "
        "pincode 400001, call 9876543210, contact Rohan Mehta"
    )
    fabricated_gate = PIIGateResult(
        outcome=PIIGateOutcome.SAFE_TO_SEND,
        safe_to_send=True,
        redacted_text=raw_pii,
        reason_codes=("fabricated",),
        redacted_categories=(),
        language=LanguageDetectionResult(
            language=DetectedLanguage.EN,
            confidence=1.0,
            is_ambiguous=False,
            is_mixed=False,
            fail_closed=False,
            reason_code="english_heuristics_detected",
        ),
    )

    # Caller cannot inject a fabricated PIIGateResult carrying unredacted PII.
    with pytest.raises(TypeError, match="unexpected keyword argument 'gate_result'") as exc_info:
        build_safe_ai_input(
            gate_result=fabricated_gate,  # type: ignore[call-arg]
            ndr_reason_code="ADDRESS_ISSUE",
            attempt_no=1,
            payment_mode="COD",
        )
    for forbidden in ("9876543210", "Sample Tower", "Mumbai", "400001", "Rohan"):
        assert forbidden not in str(exc_info.value)

    # Ordinary safe message builds cleanly via internal gate evaluation.
    ok_input = build_safe_ai_input(
        text="Please deliver my parcel tomorrow evening",
        ndr_reason_code="FUTURE_DELIVERY_REQUESTED",
        attempt_no=1,
        payment_mode="COD",
    )
    assert ok_input.detected_language == DetectedLanguage.EN
    assert ok_input.redacted_text == "Please deliver my parcel tomorrow evening"

    # Ambiguous input is rejected internally without leaking text.
    ambiguous = "Please deliver tomorrow, my name is Vikram Singh"
    with pytest.raises(ValueError, match="input failed the PII gate") as amb_exc:
        build_safe_ai_input(
            text=ambiguous,
            ndr_reason_code="ADDRESS_ISSUE",
            attempt_no=1,
            payment_mode="COD",
        )
    assert "Vikram" not in str(amb_exc.value)
    assert "Singh" not in str(amb_exc.value)

    logs = "\n".join(formatter.format(r) for r in caplog.records)
    for forbidden in ("9876543210", "Sample Tower", "Mumbai", "400001", "Rohan", "Vikram"):
        assert forbidden not in logs


def test_pii_gate_rejects_caller_supplied_extraction_override(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    formatter = JsonLogFormatter()
    conflicting_text = "Please update pincode to 400001 or 560001 tomorrow"
    fabricated = DeterministicExtractionResult(
        pincode=None,
        pincode_candidates=(),
        invalid_pincode_candidates=(),
        phone_candidates=(),
        line1=None,
        landmark=None,
        city=None,
        city_candidates=(),
        serviceability_verified=False,
        abuse_detected=False,
        is_ambiguous=False,
        has_incomplete_address=False,
        has_uncertain_address_boundary=False,
        has_conflicting_values=False,
        ambiguity_reason_codes=(),
    )

    # Caller cannot inject a fabricated DeterministicExtractionResult.
    with pytest.raises(TypeError, match="unexpected keyword argument 'extraction'") as exc_info:
        evaluate_pii_gate(conflicting_text, extraction=fabricated)  # type: ignore[call-arg]
    assert "400001" not in str(exc_info.value)
    assert "560001" not in str(exc_info.value)

    # Conflicting pincode candidates always fail closed via internal extraction.
    gate = evaluate_pii_gate(conflicting_text)
    assert gate.outcome == PIIGateOutcome.AMBIGUOUS_FAIL_CLOSED
    assert gate.safe_to_send is False
    assert gate.redacted_text is None
    assert "multiple_pincode_candidates" in gate.reason_codes
    assert "400001" not in repr(gate)
    assert "560001" not in repr(gate)

    # Ordinary safe message still passes cleanly.
    ok_gate = evaluate_pii_gate("Please deliver my parcel tomorrow evening")
    assert ok_gate.outcome == PIIGateOutcome.SAFE_TO_SEND
    assert ok_gate.safe_to_send is True
    assert ok_gate.redacted_text is not None

    logs = "\n".join(formatter.format(r) for r in caplog.records)
    assert "400001" not in logs
    assert "560001" not in logs


def test_pii_gate_allows_ordinary_messages_without_address() -> None:
    for msg in (
        "Please deliver my parcel tomorrow evening",
        "I want to pay online via prepaid link",
        "Kal subah bhejo please, order confirm hai",
    ):
        gate = evaluate_pii_gate(msg)
        assert gate.outcome == PIIGateOutcome.SAFE_TO_SEND
        assert gate.safe_to_send is True
        assert gate.redacted_text is not None

    # Phone number in ordinary non-address message is redacted safely.
    phone_gate = evaluate_pii_gate("Please call me on 9876543210 tomorrow morning")
    assert phone_gate.outcome == PIIGateOutcome.SAFE_TO_SEND
    assert phone_gate.redacted_text is not None
    assert "9876543210" not in phone_gate.redacted_text
    assert "[PHONE]" in phone_gate.redacted_text


def test_address_extraction_boundaries_and_uncertain_cases() -> None:
    # 1. Valid labelled address followed by comma/sentence delivery instruction.
    comma_inst = extract_deterministic_fields(
        "Address: Flat 12B Sample Tower, please deliver tomorrow morning"
    )
    assert comma_inst.line1 == "Flat 12B Sample Tower"
    assert comma_inst.has_uncertain_address_boundary is False

    dot_inst = extract_deterministic_fields(
        "Address: Flat 12B Sample Tower. Please deliver tomorrow morning."
    )
    assert dot_inst.line1 == "Flat 12B Sample Tower"
    assert dot_inst.has_uncertain_address_boundary is False

    # 2. Address followed by landmark, city, pincode, and trailing instruction separates cleanly.
    full = extract_deterministic_fields(
        "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, pincode 400001. "
        "Please deliver tomorrow morning."
    )
    assert full.line1 == "Flat 12B Sample Tower"
    assert full.landmark == "Demo Park"
    assert full.city == "Mumbai"
    assert full.pincode == "400001"
    assert full.has_incomplete_address is False
    assert full.has_uncertain_address_boundary is False
    assert full.is_ambiguous is False
    full_gate = evaluate_pii_gate(
        "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, pincode 400001. "
        "Please deliver tomorrow morning."
    )
    assert full_gate.outcome == PIIGateOutcome.SAFE_TO_SEND

    # 3. Uncertain boundary (missing delimiter before prose instruction) fails closed.
    no_delim = (
        "Address: Flat 12B Sample Tower please deliver tomorrow, "
        "near Demo Park, city: Mumbai, pincode 400001"
    )
    nd_ext = extract_deterministic_fields(no_delim)
    assert nd_ext.line1 == "Flat 12B Sample Tower"
    assert nd_ext.has_uncertain_address_boundary is True
    assert nd_ext.is_ambiguous is True
    nd_gate = evaluate_pii_gate(no_delim)
    assert nd_gate.outcome == PIIGateOutcome.AMBIGUOUS_FAIL_CLOSED
    assert "uncertain_address_boundary" in nd_gate.reason_codes

    # 4. Overlong address exceeding MAX_LINE1_LENGTH is not silently dropped; fails closed.
    long_addr = "Address: " + ("AlphaBlock " * 25) + ", near Demo Park, city: Mumbai, pincode 400001"
    long_ext = extract_deterministic_fields(long_addr)
    assert long_ext.has_uncertain_address_boundary is True
    assert long_ext.is_ambiguous is True
    assert evaluate_pii_gate(long_addr).outcome == PIIGateOutcome.AMBIGUOUS_FAIL_CLOSED


def test_recent_redacted_turns_revalidated_and_fail_closed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    formatter = JsonLogFormatter()
    current_text = "Please deliver my parcel tomorrow evening"

    # 1. Raw phone number in a previous turn cannot reach SafeAIInput.
    with_phone = build_safe_ai_input(
        text=current_text,
        ndr_reason_code="ADDRESS_ISSUE",
        attempt_no=1,
        payment_mode="COD",
        recent_redacted_turns=("Please call me on 9876543210 tomorrow morning",),
    )
    assert "9876543210" not in with_phone.recent_redacted_turns[0]
    assert "[PHONE]" in with_phone.recent_redacted_turns[0]
    assert "9876543210" not in repr(with_phone)

    # 2. Raw address, known customer name, city, and pincode cannot reach SafeAIInput.
    raw_prev = (
        "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, pincode 400001, "
        "contact Rohan Mehta"
    )
    with_addr = build_safe_ai_input(
        text=current_text,
        ndr_reason_code="ADDRESS_ISSUE",
        attempt_no=1,
        payment_mode="COD",
        recent_redacted_turns=(raw_prev,),
        known_customer_name="Rohan Mehta",
    )
    for forbidden in ("Flat 12B", "Sample Tower", "Demo Park", "Mumbai", "400001", "Rohan", "Mehta"):
        assert forbidden not in with_addr.recent_redacted_turns[0]
        assert forbidden not in repr(with_addr)
    assert "[ADDRESS]" in with_addr.recent_redacted_turns[0]
    assert "[CITY]" in with_addr.recent_redacted_turns[0]
    assert "[PINCODE]" in with_addr.recent_redacted_turns[0]
    assert "[NAME]" in with_addr.recent_redacted_turns[0]

    # 3. Genuinely redacted previous turn is accepted verbatim.
    prev_gate = evaluate_pii_gate(raw_prev, known_customer_name="Rohan Mehta")
    assert prev_gate.outcome == PIIGateOutcome.SAFE_TO_SEND
    assert prev_gate.redacted_text is not None
    accepted = build_safe_ai_input(
        text=current_text,
        ndr_reason_code="ADDRESS_ISSUE",
        attempt_no=1,
        payment_mode="COD",
        recent_redacted_turns=(prev_gate.redacted_text,),
        known_customer_name="Rohan Mehta",
    )
    assert accepted.recent_redacted_turns == (prev_gate.redacted_text,)

    # 4. Ambiguous previous turn blocks construction (never silently dropped).
    for unsafe_turn in (
        "House no 14B Green Lane please deliver tomorrow",
        "Please update pincode to 40002",
        "Please deliver tomorrow, my name is Vikram Singh",
        "naalaiku morning delivery pannunga",
        "ok",
    ):
        with pytest.raises(ValueError, match="previous turn failed the PII gate") as exc_info:
            build_safe_ai_input(
                text=current_text,
                ndr_reason_code="ADDRESS_ISSUE",
                attempt_no=1,
                payment_mode="COD",
                recent_redacted_turns=(unsafe_turn,),
                known_customer_name="Rohan Mehta",
            )
        assert unsafe_turn not in str(exc_info.value)

    logs = "\n".join(formatter.format(r) for r in caplog.records)
    for forbidden in ("9876543210", "Sample Tower", "Rohan", "Vikram", "400001"):
        assert forbidden not in logs


@pytest.mark.parametrize(
    ("raw_text", "expected_reason"),
    [
        ("", "empty_or_non_string"),
        ("   ", "empty_or_non_string"),
        ("Please deliver\x00tomorrow", "control_characters_detected"),
        ("Please call 9 8 7 6 5 4 3 2 1 0 tomorrow", "obfuscated_digits_detected"),
        ("Please deliver my order 98-76-54-32-10 tomorrow", "obfuscated_digits_detected"),
        ("My number is nine eight seven six five four", "spelled_out_digits_detected"),
        ("Mera number ek do teen char paanch hai", "spelled_out_digits_detected"),
        ("मेरा पिनकोड ४००००१ है कृपया कल भेजें", "non_ascii_numerals_detected"),
        ("நாளைய மாலை டெலிவரி செய்யுங்கள்", "tamil_script_detected"),
        ("naalaiku morning delivery pannunga", "romanized_tamil_detected"),
        ("Please deliver tomorrow γεια", "unsupported_script_detected"),
        ("Please deliver tomorrow, my name is Vikram Singh", "uncertain_name_span"),
        ("Please deliver tomorrow, call me Vikram Singh", "uncertain_name_span"),
        ("Please deliver tomorrow near big red building", "incomplete_address_details"),
        ("Please deliver tomorrow at corner building", "unclassified_address_like_text"),
        ("House no 14B Green Lane please deliver tomorrow", "incomplete_address_details"),
        ("House no 14B Green Lane please deliver tomorrow", "uncertain_address_boundary"),
        ("Please update pincode to 40002", "invalid_five_digit_pincode"),
        ("Please deliver near Demo Park tomorrow", "incomplete_address_details"),
        ("Please update pincode to 400001 or 560001 tomorrow", "multiple_pincode_candidates"),
        ("Address: Flat 12B Sample Tower; Address: Flat 99 Other Tower", "multiple_address_candidates"),
    ],
)
def test_pii_gate_fail_closed_cases_block_safe_ai_input(
    raw_text: str,
    expected_reason: str,
) -> None:
    gate = evaluate_pii_gate(raw_text)
    assert gate.outcome == PIIGateOutcome.AMBIGUOUS_FAIL_CLOSED
    assert gate.safe_to_send is False
    assert gate.redacted_text is None
    assert expected_reason in gate.reason_codes

    with pytest.raises(ValueError, match="input failed the PII gate") as exc_info:
        build_safe_ai_input(
            text=raw_text,
            ndr_reason_code="ADDRESS_ISSUE",
            attempt_no=1,
            payment_mode="COD",
        )
    if raw_text.strip():
        assert raw_text not in str(exc_info.value)


# --- 3. Encrypted draft helper tests ---
def test_encrypted_draft_round_trip_aad_binding_and_no_plaintext() -> None:
    cipher = _make_cipher()
    tid = uuid.uuid4()
    other_tid = uuid.uuid4()
    ext = extract_deterministic_fields(
        "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, pincode 400001"
    )
    updates = build_encrypted_draft_updates(cipher=cipher, tenant_id=tid, extraction=ext)
    # Zero plaintext address or landmark keys or values in updates!
    assert "line1" not in updates
    assert "landmark" not in updates
    assert "pincode" not in updates
    assert "city" not in updates
    assert updates["has_line1"] is True
    assert updates["has_landmark"] is True
    assert updates["has_pincode"] is True
    assert updates["has_city"] is True
    assert "Sample Tower" not in updates["line1_enc"]
    assert "Demo Park" not in updates["landmark_enc"]

    assert (
        decrypt_draft_field(
            cipher=cipher,
            tenant_id=tid,
            field_name="line1_enc",
            envelope=updates["line1_enc"],
        )
        == "Flat 12B Sample Tower"
    )
    assert (
        decrypt_draft_field(
            cipher=cipher,
            tenant_id=tid,
            field_name="landmark_enc",
            envelope=updates["landmark_enc"],
        )
        == "Demo Park"
    )

    # Wrong tenant AAD rejected.
    with pytest.raises(CryptoError):
        decrypt_draft_field(
            cipher=cipher,
            tenant_id=other_tid,
            field_name="line1_enc",
            envelope=updates["line1_enc"],
        )

    # Wrong field AAD rejected (cannot swap landmark ciphertext into line1_enc).
    with pytest.raises(CryptoError):
        decrypt_draft_field(
            cipher=cipher,
            tenant_id=tid,
            field_name="line1_enc",
            envelope=updates["landmark_enc"],
        )

    # Tampered ciphertext rejected safely without echoing payload.
    tampered = updates["line1_enc"][:-4] + ("AAAA" if not updates["line1_enc"].endswith("AAAA") else "BBBB")
    with pytest.raises(CryptoError) as exc_info:
        decrypt_draft_field(
            cipher=cipher,
            tenant_id=tid,
            field_name="line1_enc",
            envelope=tampered,
        )
    assert "Sample Tower" not in str(exc_info.value)

    # Unsupported draft field name rejected.
    with pytest.raises(CryptoError):
        encrypt_draft_field(
            cipher=cipher,
            tenant_id=tid,
            field_name="raw_line1",
            plaintext="Flat 1",
        )
