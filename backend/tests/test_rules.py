"""Comprehensive unit tests for Subphase 2.3 deterministic business rules.

Zero live TMS calls, zero LLM calls, zero real PII.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import date, datetime, timezone

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from app.core.crypto import PhoneHasher
from app.core.logging import JsonLogFormatter
from app.services.rules import (
    MAX_CITY_LENGTH,
    MAX_LANDMARK_LENGTH,
    MAX_LINE1_LENGTH,
    PincodePolicy,
    PromiseClaimType,
    PromiseEvidence,
    RuleStatus,
    StopDetectionOutcome,
    classify_stop_intent,
    detect_stop_keyword,
    evaluate_contact_eligibility,
    evaluate_promise_guard,
    validate_address_fields,
    validate_address_with_serviceability,
    validate_reattempt_policy,
)
from app.services.tms import (
    DEFAULT_TMS_BASE_URL,
    KeyedRateLimiterRegistry,
    RetryPolicy,
    TMSClient,
    TMSClientConfig,
    TMSReadService,
)

# 2026-12-22 06:00 UTC == 2026-12-22 11:30 IST (Tuesday).
TUE_UTC = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
# 2026-12-19 19:00 UTC == 2026-12-20 00:30 IST (SUNDAY!).
SAT_UTC_IS_SUN_IST = datetime(2026, 12, 19, 19, 0, tzinfo=timezone.utc)
# 2026-12-20 19:00 UTC == 2026-12-21 00:30 IST (Monday).
SUN_UTC_IS_MON_IST = datetime(2026, 12, 20, 19, 0, tzinfo=timezone.utc)


def _make_pincode_policy(handler: object) -> PincodePolicy:
    cfg = TMSClientConfig(
        base_url=DEFAULT_TMS_BASE_URL,
        api_key="syn-rules-key-001",
        retry_policy=RetryPolicy(max_attempts=1),
    )
    client = TMSClient(
        cfg,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        rate_limiter_registry=KeyedRateLimiterRegistry(),
    )
    return PincodePolicy(TMSReadService(client))


# --- Reattempt policy ---
@pytest.mark.parametrize("slot", ["morning", "afternoon", "evening", " MORNING "])
def test_reattempt_valid_today_through_plus_3_and_slots(slot: str) -> None:
    for d in [date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 25)]:
        res = validate_reattempt_policy(target_date=d, slot=slot, now_utc=TUE_UTC)
        assert res.allowed is True
        assert res.status == RuleStatus.ALLOWED
        assert res.metadata["timezone"] == "Asia/Kolkata"
        assert res.metadata["date"] == d.isoformat()


def test_reattempt_string_date_boundaries_and_rejections() -> None:
    # String YYYY-MM-DD accepted.
    assert validate_reattempt_policy(target_date="2026-12-25", slot="evening", now_utc=TUE_UTC).allowed is True

    # +4 days rejected.
    r4 = validate_reattempt_policy(target_date="2026-12-26", slot="morning", now_utc=TUE_UTC)
    assert r4.allowed is False
    assert r4.status == RuleStatus.POLICY_REJECTED
    assert r4.reason_code == "reattempt_date_out_of_window"

    # Past date rejected.
    rp = validate_reattempt_policy(target_date="2026-12-21", slot="morning", now_utc=TUE_UTC)
    assert rp.status == RuleStatus.POLICY_REJECTED
    assert rp.reason_code == "reattempt_date_past"

    # Sunday rejected (timezone crossover: Sat 19:00 UTC is Sunday 00:30 IST!).
    rs = validate_reattempt_policy(target_date="2026-12-20", slot="afternoon", now_utc=SAT_UTC_IS_SUN_IST)
    assert rs.status == RuleStatus.POLICY_REJECTED
    assert rs.reason_code == "reattempt_date_sunday"

    # Timezone crossover: Sun 19:00 UTC is Monday 00:30 IST -> Monday IS allowed, Sunday is past!
    assert validate_reattempt_policy(target_date="2026-12-21", slot="morning", now_utc=SUN_UTC_IS_MON_IST).allowed is True
    assert validate_reattempt_policy(target_date="2026-12-20", slot="morning", now_utc=SUN_UTC_IS_MON_IST).reason_code == "reattempt_date_past"

    # Naive UTC timestamp treated as UTC.
    naive_sat = datetime(2026, 12, 19, 19, 0)
    assert validate_reattempt_policy(target_date="2026-12-20", slot="morning", now_utc=naive_sat).reason_code == "reattempt_date_sunday"

    # Invalid slot & date formats -> VALIDATION_ERROR.
    assert validate_reattempt_policy(target_date="2026-12-23", slot="night", now_utc=TUE_UTC).status == RuleStatus.VALIDATION_ERROR
    assert validate_reattempt_policy(target_date="23-12-2026", slot="morning", now_utc=TUE_UTC).status == RuleStatus.VALIDATION_ERROR
    assert validate_reattempt_policy(target_date="2026-02-30", slot="morning", now_utc=TUE_UTC).status == RuleStatus.VALIDATION_ERROR
    assert validate_reattempt_policy(target_date=TUE_UTC, slot="morning", now_utc=TUE_UTC).status == RuleStatus.VALIDATION_ERROR  # type: ignore[arg-type]
    assert validate_reattempt_policy(target_date=None, slot="morning", now_utc=TUE_UTC).status == RuleStatus.VALIDATION_ERROR


# --- Full Pincode matrix ---
@pytest.mark.parametrize(
    ("body", "expected_allowed", "expected_status", "expected_code"),
    [
        ({"pincode": "400001", "valid": True, "serviceable": True}, True, RuleStatus.ALLOWED, "pincode_serviceable"),
        ({"pincode": "400001", "valid": True, "serviceable": False}, False, RuleStatus.POLICY_REJECTED, "unserviceable_pincode"),
        ({"pincode": "400001", "valid": False, "serviceable": True}, False, RuleStatus.POLICY_REJECTED, "invalid_pincode"),
        ({"pincode": "400001", "valid": False, "serviceable": False}, False, RuleStatus.POLICY_REJECTED, "invalid_pincode"),
        ({"pincode": "400001", "valid": None, "serviceable": True}, False, RuleStatus.VERIFICATION_UNAVAILABLE, "pincode_flags_missing"),
        ({"pincode": "400001", "valid": True, "serviceable": None}, False, RuleStatus.VERIFICATION_UNAVAILABLE, "pincode_flags_missing"),
        ({"pincode": "400001"}, False, RuleStatus.VERIFICATION_UNAVAILABLE, "pincode_flags_missing"),
    ],
)
def test_pincode_policy_full_truth_table(
    body: dict[str, object],
    expected_allowed: bool,
    expected_status: RuleStatus,
    expected_code: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    async def run() -> None:
        policy = _make_pincode_policy(handler)
        decision = await policy.validate_pincode_serviceability("400001")
        assert decision.allowed is expected_allowed
        assert decision.status == expected_status
        assert decision.reason_code == expected_code

    asyncio.run(run())


def test_pincode_policy_local_invalid_and_tms_unavailable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    formatter = JsonLogFormatter()
    caplog.set_level(logging.WARNING, logger="app.services.rules.pincode")

    def boom_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Must not call TMS for invalid local format")

    def outage_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="secret outage body")

    def not_found_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    async def run() -> None:
        local_pol = _make_pincode_policy(boom_handler)
        for bad in [None, "", "40002", "4000012", "40000A", "४००००१"]:
            d = await local_pol.validate_pincode_serviceability(bad)  # type: ignore[arg-type]
            assert d.allowed is False
            assert d.status == RuleStatus.VALIDATION_ERROR
            assert d.reason_code == "invalid_pincode_format"

        outage_pol = _make_pincode_policy(outage_handler)
        d_out = await outage_pol.validate_pincode_serviceability("560034")
        assert d_out.allowed is False
        assert d_out.status == RuleStatus.VERIFICATION_UNAVAILABLE
        assert d_out.reason_code == "pincode_verification_unavailable"

        nf_pol = _make_pincode_policy(not_found_handler)
        d_nf = await nf_pol.validate_pincode_serviceability("999999")
        assert d_nf.allowed is False
        assert d_nf.status == RuleStatus.POLICY_REJECTED
        assert d_nf.reason_code == "pincode_not_found"

    asyncio.run(run())
    logs = "\n".join(formatter.format(r) for r in caplog.records)
    assert "560034" not in logs
    assert "secret outage body" not in logs


# --- Address validation ---
def test_address_validation_fields_and_serviceability_separation() -> None:
    dec, addr = validate_address_fields(
        line1="  Flat   12B,  Demo Tower ",
        landmark=" Near   Park  ",
        city="  Mumbai ",
        pincode=" 400001 ",
    )
    assert dec.allowed is True
    assert dec.reason_code == "address_fields_valid_pending_serviceability"
    assert addr is not None
    assert addr.line1 == "Flat 12B, Demo Tower"
    assert addr.landmark == "Near Park"
    assert addr.city == "Mumbai"
    assert addr.pincode == "400001"
    # Never claims serviceable solely from field completeness!
    assert addr.serviceability_verified is False
    assert dec.metadata["serviceability_verified"] is False
    assert "Demo Tower" not in repr(addr)

    # Missing, blank, control chars, max lengths, bad pincode.
    assert validate_address_fields(line1=None, landmark="L", city="C", pincode="400001")[0].reason_code == "missing_line1"
    assert validate_address_fields(line1="F", landmark="   ", city="C", pincode="400001")[0].reason_code == "blank_landmark"
    assert validate_address_fields(line1="F", landmark="L", city="C\nX", pincode="400001")[0].reason_code == "invalid_city_chars"
    assert validate_address_fields(line1="A" * (MAX_LINE1_LENGTH + 1), landmark="L", city="C", pincode="400001")[0].reason_code == "line1_too_long"
    assert validate_address_fields(line1="F", landmark="B" * (MAX_LANDMARK_LENGTH + 1), city="C", pincode="400001")[0].reason_code == "landmark_too_long"
    assert validate_address_fields(line1="F", landmark="L", city="C" * (MAX_CITY_LENGTH + 1), pincode="400001")[0].reason_code == "city_too_long"
    assert validate_address_fields(line1="F", landmark="L", city="C", pincode="40002")[0].reason_code == "invalid_pincode_format"

    # Max length exact boundaries succeed.
    assert validate_address_fields(
        line1="A" * MAX_LINE1_LENGTH,
        landmark="B" * MAX_LANDMARK_LENGTH,
        city="C" * MAX_CITY_LENGTH,
        pincode="400001",
    )[0].allowed is True

    # Combined check rejects valid-format unserviceable pincode and accepts valid+serviceable.
    def unserv_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"pincode": "400001", "valid": True, "serviceable": False})

    def serv_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"pincode": "560034", "valid": True, "serviceable": True})

    async def run() -> None:
        d1, a1 = await validate_address_with_serviceability(
            _make_pincode_policy(unserv_handler),
            line1="Flat 1",
            landmark="Near Park",
            city="Mumbai",
            pincode="400001",
        )
        assert d1.allowed is False and d1.reason_code == "unserviceable_pincode" and a1 is None

        d2, a2 = await validate_address_with_serviceability(
            _make_pincode_policy(serv_handler),
            line1="Flat 1",
            landmark="Near Park",
            city="Bengaluru",
            pincode="560034",
        )
        assert d2.allowed is True and a2 is not None and a2.serviceability_verified is True

    asyncio.run(run())


# --- STOP structured fast-path detector ---
@pytest.mark.parametrize(
    "text",
    [
        "STOP",
        "  stop  ",
        "Stop!",
        "STOP.",
        "Stop messages",
        "stop sending all reminders",
        "stop whatsapp",
        "stop calls",
        "Unsubscribe",
        "unsubscribe me",
        "opt-out",
        "opt out please",
        "Do not contact me",
        "Don't message me",
        "don\u2019t call me",
        "dont text me again",
        "remove me from your list",
        "message mat bhejo",
        "mujhe msg mat bhejo",
        "call mat karo",
        "messages band karo",
        "sampark mat karo",
        "मैसेज मत भेजो",
        "मैसेज मत भेजो।",
        "मुझे मैसेज मत करो",
        "कॉल मत करो",
        "संपर्क मत करो",
        "मैसेज बंद करो",
    ],
)
def test_stop_detector_explicit_opt_out(text: str) -> None:
    res = classify_stop_intent(text)
    assert res.outcome == StopDetectionOutcome.EXPLICIT_OPT_OUT
    assert res.is_explicit_opt_out is True
    assert res.can_proceed_without_review is False
    assert detect_stop_keyword(text) is True


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "   ",
        "Please stop at the gate.",
        "Stop near my house",
        "Stop outside the building",
        "Call when you stop by the shop",
        "Near the bus stop",
        "Don't stop delivering my parcel.",
        "Do not stop sending me updates",
        "Never stop trying",
        "Deliver tomorrow evening",
        "nonstop",
    ],
)
def test_stop_detector_no_opt_out(text: str | None) -> None:
    res = classify_stop_intent(text)
    assert res.outcome == StopDetectionOutcome.NO_OPT_OUT
    assert res.is_explicit_opt_out is False
    assert res.can_proceed_without_review is True
    assert detect_stop_keyword(text) is False


@pytest.mark.parametrize(
    ("text", "expected_reason"),
    [
        ("Please stop", "ambiguous_stop_language"),
        ("stop it", "ambiguous_stop_language"),
        ("Enough, stop now", "ambiguous_stop_language"),
        ("STOP! Deliver tomorrow instead", "ambiguous_stop_language"),
        ("Stop messages and reschedule for tomorrow morning", "contradictory_opt_out_signal"),
        ("band karo", "ambiguous_stop_language"),
        ("mat bhejo", "ambiguous_stop_language"),
        ("बंद करो", "ambiguous_stop_language"),
        ("मत भेजो", "ambiguous_stop_language"),
        # Tamil opt-out detection is NOT implemented -> must fail closed as AMBIGUOUS!
        ("தயவு செய்து அனுப்ப வேண்டாம்", "unsupported_language_tamil"),
        ("நாளை டெலிவரி செய்யுங்கள்", "unsupported_language_tamil"),
        # Other unsupported non-Latin scripts also fail closed as AMBIGUOUS.
        ("দয়া করে মেসেজ পাঠাবেন না", "unsupported_script"),
        ("దయచేసి పంపవద్దు", "unsupported_script"),
    ],
)
def test_stop_detector_ambiguous_and_unsupported_fail_closed(
    text: str,
    expected_reason: str,
) -> None:
    res = classify_stop_intent(text)
    assert res.outcome == StopDetectionOutcome.AMBIGUOUS
    assert res.is_explicit_opt_out is False
    assert res.can_proceed_without_review is False
    assert res.reason_code == expected_reason
    assert detect_stop_keyword(text) is False


def test_suppression_policy_fail_closed_without_db_or_identity() -> None:
    hasher = PhoneHasher(pepper=b"k" * 32, key_version="v1")
    tid = uuid.uuid4()

    class BrokenSession:
        def execute(self, stmt):
            raise OperationalError("SELECT 1", {}, Exception("db down"))

    # Missing session -> fail closed VERIFICATION_UNAVAILABLE.
    d_sess = evaluate_contact_eligibility(None, tenant_id=tid, raw_phone="9876543210", phone_hasher=hasher)
    assert d_sess.allowed is False and d_sess.status == RuleStatus.VERIFICATION_UNAVAILABLE

    # Missing tenant / phone / invalid phone -> fail closed VALIDATION_ERROR.
    assert evaluate_contact_eligibility(BrokenSession(), tenant_id=None, raw_phone="9876543210", phone_hasher=hasher).allowed is False  # type: ignore[arg-type]
    assert evaluate_contact_eligibility(BrokenSession(), tenant_id=tid, raw_phone="", phone_hasher=hasher).reason_code == "missing_customer_identity"  # type: ignore[arg-type]
    assert evaluate_contact_eligibility(BrokenSession(), tenant_id=tid, raw_phone="bad", phone_hasher=hasher).reason_code == "invalid_customer_phone"  # type: ignore[arg-type]

    # DB failure -> fail closed VERIFICATION_UNAVAILABLE.
    d_err = evaluate_contact_eligibility(BrokenSession(), tenant_id=tid, raw_phone="9876543210", phone_hasher=hasher)  # type: ignore[arg-type]
    assert d_err.allowed is False
    assert d_err.status == RuleStatus.VERIFICATION_UNAVAILABLE
    assert d_err.reason_code == "suppression_lookup_unavailable"


# --- No-promise guard ---
def test_no_promise_guard_matrix() -> None:
    d_ok = date(2026, 12, 23)
    d_other = date(2026, 12, 24)

    # Refunds, compensation, exact arrival times ALWAYS rejected.
    assert evaluate_promise_guard(claim=PromiseClaimType.REFUND, evidence=PromiseEvidence()).allowed is False
    assert evaluate_promise_guard(claim=PromiseClaimType.COMPENSATION, evidence=PromiseEvidence()).allowed is False
    assert evaluate_promise_guard(claim=PromiseClaimType.COURIER_ARRIVAL_TIME, evidence=PromiseEvidence()).allowed is False

    # Delivery date requires verified matching date.
    assert evaluate_promise_guard(
        claim=PromiseClaimType.DELIVERY_DATE,
        evidence=PromiseEvidence(reattempt_verified=False, verified_reattempt_date=d_ok, claimed_date=d_ok),
    ).allowed is False
    assert evaluate_promise_guard(
        claim=PromiseClaimType.DELIVERY_DATE,
        evidence=PromiseEvidence(reattempt_verified=True, verified_reattempt_date=d_ok, claimed_date=d_other),
    ).allowed is False
    assert evaluate_promise_guard(
        claim=PromiseClaimType.DELIVERY_DATE,
        evidence=PromiseEvidence(reattempt_verified=True, verified_reattempt_date=d_ok, claimed_date=d_ok),
    ).allowed is True

    # Payment link requires verified real URL.
    assert evaluate_promise_guard(
        claim=PromiseClaimType.PAYMENT_LINK,
        evidence=PromiseEvidence(payment_link_verified=False, tms_payment_link="https://pay.example/x"),
    ).allowed is False
    assert evaluate_promise_guard(
        claim=PromiseClaimType.PAYMENT_LINK,
        evidence=PromiseEvidence(payment_link_verified=True, tms_payment_link="not-a-url"),
    ).allowed is False
    assert evaluate_promise_guard(
        claim=PromiseClaimType.PAYMENT_LINK,
        evidence=PromiseEvidence(payment_link_verified=True, tms_payment_link="https://pay.example/x"),
    ).allowed is True

    # Serviceability requires BOTH valid=True AND serviceable=True.
    assert evaluate_promise_guard(
        claim=PromiseClaimType.SERVICEABILITY,
        evidence=PromiseEvidence(pincode_valid=True, pincode_serviceable=False),
    ).allowed is False
    assert evaluate_promise_guard(
        claim=PromiseClaimType.SERVICEABILITY,
        evidence=PromiseEvidence(pincode_valid=None, pincode_serviceable=True),
    ).allowed is False
    assert evaluate_promise_guard(
        claim=PromiseClaimType.SERVICEABILITY,
        evidence=PromiseEvidence(pincode_valid=True, pincode_serviceable=True),
    ).allowed is True
