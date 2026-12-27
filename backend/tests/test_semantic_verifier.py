"""Offline deterministic truth-table tests for Subphase 2.4B.2 semantic verifier.

Zero DB access, zero HTTP calls, zero real PII.
"""

from __future__ import annotations

import pytest

from app.models.enums import ActionType, ActionVerificationStatus
from app.services.actions import (
    EvidenceSource,
    verify_action_evidence,
    verify_single_evidence,
)

SYN_AWB = "SYNAWB123456789"


# --- 1. Reattempt truth table ---
@pytest.mark.parametrize(
    ("evidence", "expected_status", "expected_verified", "expected_reason"),
    [
        (
            {"awb": SYN_AWB, "next_attempt": {"date": "2026-12-23", "slot": "evening"}},
            ActionVerificationStatus.VERIFIED,
            True,
            "reattempt_confirmed",
        ),
        # Silent cached HTTP 200 idempotency mismatch on slot!
        (
            {"awb": SYN_AWB, "next_attempt": {"date": "2026-12-23", "slot": "morning"}},
            ActionVerificationStatus.MISMATCH,
            False,
            "reattempt_details_mismatch",
        ),
        # Wrong date!
        (
            {"awb": SYN_AWB, "next_attempt": {"date": "2026-12-24", "slot": "evening"}},
            ActionVerificationStatus.MISMATCH,
            False,
            "reattempt_details_mismatch",
        ),
        # Missing sibling date while slot actively mismatches -> MISMATCH takes priority.
        (
            {"awb": SYN_AWB, "next_attempt": {"date": None, "slot": "morning"}},
            ActionVerificationStatus.MISMATCH,
            False,
            "reattempt_details_mismatch",
        ),
        # Missing or null next_attempt -> UNVERIFIED.
        (
            {"awb": SYN_AWB, "status": "RESCHEDULED"},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "missing_next_attempt",
        ),
        (
            {"awb": SYN_AWB, "next_attempt": None},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "missing_next_attempt",
        ),
        (
            {"awb": SYN_AWB, "next_attempt": "tomorrow"},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "invalid_next_attempt_shape",
        ),
        (
            {"awb": SYN_AWB, "next_attempt": {"date": "2026-12-23", "slot": None}},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "incomplete_next_attempt",
        ),
    ],
)
def test_reattempt_truth_table(
    evidence: dict[str, object],
    expected_status: ActionVerificationStatus,
    expected_verified: bool,
    expected_reason: str,
) -> None:
    res = verify_single_evidence(
        action_type=ActionType.REATTEMPT,
        requested_payload={"date": "2026-12-23", "slot": "evening"},
        evidence=evidence,
        evidence_source=EvidenceSource.WRITE_RESPONSE,
        http_status=200,
        expected_awb=SYN_AWB,
    )
    assert res.status == expected_status
    assert res.verified is expected_verified
    assert res.requires_reconciliation is (not expected_verified)
    assert res.reason_code == expected_reason
    assert SYN_AWB not in res.reason_code
    assert "2026-12-23" not in res.reason_code


# --- 2. Address update truth table ---
_ADDR_REQ = {
    "line1": "Flat 12B Sample Tower",
    "landmark": "Near Demo Park",
    "city": "Mumbai",
    "pincode": "400001",
}


@pytest.mark.parametrize(
    ("evidence", "expected_status", "expected_verified", "expected_reason"),
    [
        (
            {"address": dict(_ADDR_REQ)},
            ActionVerificationStatus.VERIFIED,
            True,
            "address_update_confirmed",
        ),
        (
            {"address": {**_ADDR_REQ, "landmark": "Near Wrong Park"}},
            ActionVerificationStatus.MISMATCH,
            False,
            "address_fields_mismatch",
        ),
        (
            {"address": {**_ADDR_REQ, "pincode": "560001"}},
            ActionVerificationStatus.MISMATCH,
            False,
            "address_fields_mismatch",
        ),
        (
            {"address": {"line1": _ADDR_REQ["line1"], "city": "Mumbai", "pincode": "400001"}},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "incomplete_address_fields",
        ),
        (
            {"address": None},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "missing_address",
        ),
        (
            {"address": "Flat 12B"},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "invalid_address_shape",
        ),
    ],
)
def test_address_update_truth_table(
    evidence: dict[str, object],
    expected_status: ActionVerificationStatus,
    expected_verified: bool,
    expected_reason: str,
) -> None:
    res = verify_single_evidence(
        action_type=ActionType.ADDRESS_UPDATE,
        requested_payload=_ADDR_REQ,
        evidence=evidence,
        evidence_source=EvidenceSource.WRITE_RESPONSE,
        http_status=200,
    )
    assert res.status == expected_status
    assert res.verified is expected_verified
    assert res.reason_code == expected_reason
    for pii in ["Sample Tower", "Demo Park", "Mumbai", "400001"]:
        assert pii not in res.reason_code


# --- 3. Prepaid truth table ---
@pytest.mark.parametrize(
    ("evidence", "expected_status", "expected_verified", "expected_link"),
    [
        (
            {"payment_mode": "prepaid", "payment_link": "https://pay.example/real"},
            ActionVerificationStatus.VERIFIED,
            True,
            "https://pay.example/real",
        ),
        # No payment_link returned -> still verified prepaid, NEVER fabricated!
        (
            {"payment_mode": "prepaid", "payment_link": None},
            ActionVerificationStatus.VERIFIED,
            True,
            None,
        ),
        # Non-URL string under payment_link ignored safely.
        (
            {"payment_mode": "prepaid", "payment_link": "not-a-url"},
            ActionVerificationStatus.VERIFIED,
            True,
            None,
        ),
        (
            {"payment_mode": "COD"},
            ActionVerificationStatus.MISMATCH,
            False,
            None,
        ),
        (
            {"payment_mode": None},
            ActionVerificationStatus.UNVERIFIED,
            False,
            None,
        ),
        (
            {"status": "ok"},
            ActionVerificationStatus.UNVERIFIED,
            False,
            None,
        ),
        (
            {"payment_mode": 123},
            ActionVerificationStatus.UNVERIFIED,
            False,
            None,
        ),
    ],
)
def test_prepaid_truth_table(
    evidence: dict[str, object],
    expected_status: ActionVerificationStatus,
    expected_verified: bool,
    expected_link: str | None,
) -> None:
    res = verify_single_evidence(
        action_type=ActionType.PREPAID,
        requested_payload={"mode": "prepaid"},
        evidence=evidence,
        evidence_source=EvidenceSource.WRITE_RESPONSE,
        http_status=200,
    )
    assert res.status == expected_status
    assert res.verified is expected_verified
    assert res.payment_link == expected_link
    if expected_link is not None:
        assert expected_link not in repr(res)


# --- 3b. Phase 5.2B-R1: Live PREPAID_PENDING contract regression tests ---
_SYN_HTTPS_PAY_LINK = "https://pay.example.test/checkout/syn-001"


@pytest.mark.parametrize(
    ("requested", "evidence", "source", "expected_status", "expected_verified", "expected_reason", "expected_link"),
    [
        # 2. PREPAID_PENDING with valid HTTPS payment link (WRITE_RESPONSE — no timeline field).
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_PENDING", "payment_link": _SYN_HTTPS_PAY_LINK},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.VERIFIED,
            True,
            "prepaid_pending_link_issued",
            _SYN_HTTPS_PAY_LINK,
        ),
        # 3. PREPAID_PENDING without payment_link -> UNVERIFIED (requires reconciliation).
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_PENDING"},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.UNVERIFIED,
            False,
            "missing_payment_link",
            None,
        ),
        # 4. PREPAID_PENDING with malformed URL -> UNVERIFIED.
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_PENDING", "payment_link": "https://"},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.UNVERIFIED,
            False,
            "invalid_payment_link_url",
            None,
        ),
        # 4b. PREPAID_PENDING with whitespace / embedded credentials -> UNVERIFIED.
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_PENDING", "payment_link": "https://user:pass@pay.example.test/x"},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.UNVERIFIED,
            False,
            "invalid_payment_link_url",
            None,
        ),
        # 5. PREPAID_PENDING with HTTP (non-HTTPS) URL -> UNVERIFIED.
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_PENDING", "payment_link": "http://pay.example.test/checkout/syn-001"},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.UNVERIFIED,
            False,
            "invalid_payment_link_url",
            None,
        ),
        # 6. PREPAID_PENDING with non-string payment_link -> UNVERIFIED.
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_PENDING", "payment_link": 12345},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.UNVERIFIED,
            False,
            "invalid_payment_link_type",
            None,
        ),
        # 7. Unknown payment_mode -> MISMATCH.
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_MAYBE", "payment_link": _SYN_HTTPS_PAY_LINK},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.MISMATCH,
            False,
            "payment_mode_mismatch",
            None,
        ),
        # 8. COD response -> MISMATCH.
        (
            {"mode": "prepaid"},
            {"awb": SYN_AWB, "payment_mode": "COD", "payment_link": _SYN_HTTPS_PAY_LINK},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.MISMATCH,
            False,
            "payment_mode_mismatch",
            None,
        ),
        # 9. Incorrect requested mode -> UNVERIFIED.
        (
            {"mode": "cod"},
            {"awb": SYN_AWB, "payment_mode": "PREPAID_PENDING", "payment_link": _SYN_HTTPS_PAY_LINK},
            EvidenceSource.WRITE_RESPONSE,
            ActionVerificationStatus.UNVERIFIED,
            False,
            "invalid_requested_payload",
            None,
        ),
        # 10a. Contradictory timeline evidence -> MISMATCH.
        (
            {"mode": "prepaid"},
            {
                "awb": SYN_AWB,
                "payment_mode": "PREPAID_PENDING",
                "payment_link": _SYN_HTTPS_PAY_LINK,
                "timeline": [{"event": "DELIVERY_FAILED"}, {"event": "RTO_CONFIRMED"}],
            },
            EvidenceSource.SHIPMENT_SNAPSHOT,
            ActionVerificationStatus.MISMATCH,
            False,
            "contradictory_prepaid_timeline",
            None,
        ),
        # 10b. Non-empty timeline missing PAYMENT_LINK_SENT -> UNVERIFIED.
        (
            {"mode": "prepaid"},
            {
                "awb": SYN_AWB,
                "payment_mode": "PREPAID_PENDING",
                "payment_link": _SYN_HTTPS_PAY_LINK,
                "timeline": [{"event": "DELIVERY_FAILED"}],
            },
            EvidenceSource.SHIPMENT_SNAPSHOT,
            ActionVerificationStatus.UNVERIFIED,
            False,
            "missing_payment_link_sent_event",
            None,
        ),
        # 12. Valid SHIPMENT_SNAPSHOT reconciliation -> RECONCILED_FROM_READ (distinct from payment completed!).
        (
            {"mode": "prepaid"},
            {
                "awb": SYN_AWB,
                "payment_mode": "PREPAID_PENDING",
                "payment_link": _SYN_HTTPS_PAY_LINK,
                "timeline": [{"event": "DELIVERY_FAILED"}, {"event": "PAYMENT_LINK_SENT"}],
            },
            EvidenceSource.SHIPMENT_SNAPSHOT,
            ActionVerificationStatus.RECONCILED_FROM_READ,
            True,
            "prepaid_pending_link_issued",
            _SYN_HTTPS_PAY_LINK,
        ),
    ],
)
def test_prepaid_pending_contract_and_security(
    requested: dict[str, object],
    evidence: dict[str, object],
    source: EvidenceSource,
    expected_status: ActionVerificationStatus,
    expected_verified: bool,
    expected_reason: str,
    expected_link: str | None,
) -> None:
    res = verify_single_evidence(
        action_type=ActionType.PREPAID,
        requested_payload=requested,
        evidence=evidence,
        evidence_source=source,
        http_status=200,
        expected_awb=SYN_AWB,
    )
    assert res.status == expected_status
    assert res.verified is expected_verified
    assert res.requires_reconciliation is (not expected_verified)
    assert res.reason_code == expected_reason
    assert res.payment_link == expected_link
    # Reason code explicitly distinguishes pending/link-issued from completed payment.
    assert "completed" not in res.reason_code
    assert "settled" not in res.reason_code
    assert "payment_confirmed" not in res.reason_code
    # Payment URL must never leak into repr or reason_code.
    assert _SYN_HTTPS_PAY_LINK not in repr(res)
    assert _SYN_HTTPS_PAY_LINK not in res.reason_code
    assert "http://" not in repr(res) and "https://" not in repr(res)


def test_prepaid_pending_combined_write_and_snapshot_evidence() -> None:
    res = verify_action_evidence(
        action_type=ActionType.PREPAID,
        requested_payload={"mode": "prepaid"},
        write_response={
            "awb": SYN_AWB,
            "payment_mode": "PREPAID_PENDING",
            "payment_link": _SYN_HTTPS_PAY_LINK,
        },
        write_http_status=200,
        shipment_snapshot={
            "awb": SYN_AWB,
            "payment_mode": "PREPAID_PENDING",
            "payment_link": _SYN_HTTPS_PAY_LINK,
            "timeline": [{"event": "DELIVERY_FAILED"}, {"event": "PAYMENT_LINK_SENT"}],
        },
        snapshot_http_status=200,
        expected_awb=SYN_AWB,
    )
    assert res.status == ActionVerificationStatus.RECONCILED_FROM_READ
    assert res.verified is True
    assert res.evidence_source == EvidenceSource.WRITE_AND_SNAPSHOT
    assert res.payment_link == _SYN_HTTPS_PAY_LINK
    assert _SYN_HTTPS_PAY_LINK not in repr(res)


# --- 4. RTO truth table ---
@pytest.mark.parametrize(
    ("evidence", "expected_status", "expected_verified", "expected_reason"),
    [
        (
            {"status": "RTO_CONFIRMED", "next_attempt": None},
            ActionVerificationStatus.VERIFIED,
            True,
            "rto_confirmed",
        ),
        (
            {"status": "RTO_CONFIRMED"},
            ActionVerificationStatus.UNVERIFIED,
            False,
            "missing_rto_next_attempt",
        ),
        (
            {"status": "RTO_CONFIRMED", "next_attempt": {"date": "2026-12-23", "slot": "morning"}},
            ActionVerificationStatus.MISMATCH,
            False,
            "rto_next_attempt_not_null",
        ),
        (
            {"status": "NDR", "next_attempt": None},
            ActionVerificationStatus.MISMATCH,
            False,
            "rto_status_mismatch",
        ),
        ({"status": "NDR"}, ActionVerificationStatus.MISMATCH, False, "rto_status_mismatch"),
        ({"status": "RTO"}, ActionVerificationStatus.MISMATCH, False, "rto_status_mismatch"),
        ({"status": None}, ActionVerificationStatus.UNVERIFIED, False, "missing_rto_status"),
        ({}, ActionVerificationStatus.UNVERIFIED, False, "empty_or_invalid_evidence"),
        ({"awb": SYN_AWB}, ActionVerificationStatus.UNVERIFIED, False, "missing_rto_status"),
        ({"status": 500}, ActionVerificationStatus.UNVERIFIED, False, "invalid_rto_status_type"),
    ],
)
def test_rto_truth_table(
    evidence: dict[str, object],
    expected_status: ActionVerificationStatus,
    expected_verified: bool,
    expected_reason: str,
) -> None:
    res = verify_single_evidence(
        action_type=ActionType.RTO,
        requested_payload={"reason": "Customer refused"},
        evidence=evidence,
        evidence_source=EvidenceSource.WRITE_RESPONSE,
        http_status=200,
    )
    assert res.status == expected_status
    assert res.verified is expected_verified
    assert res.requires_reconciliation is (not expected_verified)
    assert res.reason_code == expected_reason


# --- 5. Opt-out truth table (strict boolean identity) ---
@pytest.mark.parametrize(
    ("evidence", "expected_status", "expected_verified", "expected_reason"),
    [
        ({"opted_out": True}, ActionVerificationStatus.VERIFIED, True, "opt_out_confirmed"),
        ({"opted_out": False}, ActionVerificationStatus.MISMATCH, False, "opt_out_flag_false"),
        ({"opted_out": None}, ActionVerificationStatus.UNVERIFIED, False, "missing_opt_out_flag"),
        ({"opted_out": "true"}, ActionVerificationStatus.UNVERIFIED, False, "invalid_opt_out_flag_type"),
        ({"opted_out": 1}, ActionVerificationStatus.UNVERIFIED, False, "invalid_opt_out_flag_type"),
        ({"status": "ok"}, ActionVerificationStatus.UNVERIFIED, False, "missing_opt_out_flag"),
    ],
)
def test_opt_out_truth_table(
    evidence: dict[str, object],
    expected_status: ActionVerificationStatus,
    expected_verified: bool,
    expected_reason: str,
) -> None:
    res = verify_single_evidence(
        action_type=ActionType.OPT_OUT,
        requested_payload={},
        evidence=evidence,
        evidence_source=EvidenceSource.WRITE_RESPONSE,
        http_status=200,
    )
    assert res.status == expected_status
    assert res.verified is expected_verified
    assert res.reason_code == expected_reason


# --- 6. HTTP status alone NEVER establishes success; AWB mismatch caught ---
def test_http_200_empty_204_non_2xx_and_awb_mismatch() -> None:
    for status, body in [(200, {}), (200, None), (204, {"opted_out": True}), (201, {}), (500, {"opted_out": True})]:
        res = verify_single_evidence(
            action_type=ActionType.OPT_OUT,
            requested_payload={},
            evidence=body,
            evidence_source=EvidenceSource.WRITE_RESPONSE,
            http_status=status,
        )
        assert res.verified is False
        assert res.requires_reconciliation is True
        assert res.status == ActionVerificationStatus.UNVERIFIED

    # Cross-shipment AWB mismatch rejected even if business flag looks true.
    awb_res = verify_single_evidence(
        action_type=ActionType.OPT_OUT,
        requested_payload={},
        evidence={"awb": "OTHERAWB999", "opted_out": True},
        evidence_source=EvidenceSource.SHIPMENT_SNAPSHOT,
        http_status=200,
        expected_awb=SYN_AWB,
    )
    assert awb_res.status == ActionVerificationStatus.MISMATCH
    assert awb_res.reason_code == "awb_mismatch"
    assert "OTHERAWB999" not in awb_res.reason_code


# --- 7. Combined write + snapshot evidence cases ---
def test_combined_write_and_snapshot_evidence_scenarios() -> None:
    # Snapshot proves success after ambiguous 204 write -> RECONCILED_FROM_READ!
    reconciled = verify_action_evidence(
        action_type=ActionType.REATTEMPT,
        requested_payload={"date": "2026-12-23", "slot": "afternoon"},
        write_response=None,
        write_http_status=204,
        shipment_snapshot={"next_attempt": {"date": "2026-12-23", "slot": "afternoon"}},
        snapshot_http_status=200,
    )
    assert reconciled.status == ActionVerificationStatus.RECONCILED_FROM_READ
    assert reconciled.verified is True
    assert reconciled.requires_reconciliation is False

    # Contradictory write vs snapshot -> MISMATCH!
    contradictory = verify_action_evidence(
        action_type=ActionType.REATTEMPT,
        requested_payload={"date": "2026-12-23", "slot": "afternoon"},
        write_response={"next_attempt": {"date": "2026-12-23", "slot": "afternoon"}},
        write_http_status=200,
        shipment_snapshot={"next_attempt": {"date": "2026-12-23", "slot": "morning"}},
        snapshot_http_status=200,
    )
    assert contradictory.status == ActionVerificationStatus.MISMATCH
    assert contradictory.verified is False
    assert contradictory.reason_code == "contradictory_write_and_snapshot"

    # Both verify -> RECONCILED_FROM_READ.
    both_ok = verify_action_evidence(
        action_type=ActionType.RTO,
        requested_payload={"reason": "Refused"},
        write_response={"status": "RTO_CONFIRMED", "next_attempt": None},
        write_http_status=200,
        shipment_snapshot={"status": "RTO_CONFIRMED", "next_attempt": None},
        snapshot_http_status=200,
    )
    assert both_ok.status == ActionVerificationStatus.RECONCILED_FROM_READ
    assert both_ok.verified is True
    assert both_ok.reason_code == "verified_by_response_and_snapshot"

    # Write verifies but snapshot incomplete -> fail closed UNVERIFIED.
    inconclusive = verify_action_evidence(
        action_type=ActionType.OPT_OUT,
        requested_payload={},
        write_response={"opted_out": True},
        write_http_status=200,
        shipment_snapshot={"status": "NDR"},
        snapshot_http_status=200,
    )
    assert inconclusive.status == ActionVerificationStatus.UNVERIFIED
    assert inconclusive.verified is False
    assert inconclusive.requires_reconciliation is True
    assert inconclusive.reason_code == "snapshot_inconclusive_after_write"

    # Neither provided -> UNVERIFIED.
    none_res = verify_action_evidence(
        action_type=ActionType.OPT_OUT,
        requested_payload={},
    )
    assert none_res.status == ActionVerificationStatus.UNVERIFIED
    assert none_res.evidence_source is None
    assert none_res.reason_code == "no_evidence_provided"


# --- 8. AWB identity verification regression tests ---
@pytest.mark.parametrize(
    ("evidence", "expected_status", "expected_verified", "expected_reason"),
    [
        # Missing AWB with otherwise-valid action evidence -> UNVERIFIED.
        ({"opted_out": True}, ActionVerificationStatus.UNVERIFIED, False, "missing_awb_field"),
        # Null AWB with otherwise-valid action evidence -> UNVERIFIED.
        ({"awb": None, "opted_out": True}, ActionVerificationStatus.UNVERIFIED, False, "missing_awb_field"),
        # Blank / whitespace-only AWB -> UNVERIFIED.
        ({"awb": "   ", "opted_out": True}, ActionVerificationStatus.UNVERIFIED, False, "invalid_awb_field"),
        # Non-string AWB -> UNVERIFIED.
        ({"awb": 123456, "opted_out": True}, ActionVerificationStatus.UNVERIFIED, False, "invalid_awb_field"),
        # Different valid AWB -> MISMATCH.
        ({"awb": "OTHERAWB999", "opted_out": True}, ActionVerificationStatus.MISMATCH, False, "awb_mismatch"),
        # Matching valid AWB -> continues verification -> RECONCILED_FROM_READ.
        ({"awb": SYN_AWB, "opted_out": True}, ActionVerificationStatus.RECONCILED_FROM_READ, True, "opt_out_confirmed"),
    ],
)
def test_awb_identity_when_expected_awb_provided(
    evidence: dict[str, object],
    expected_status: ActionVerificationStatus,
    expected_verified: bool,
    expected_reason: str,
) -> None:
    res = verify_single_evidence(
        action_type=ActionType.OPT_OUT,
        requested_payload={},
        evidence=evidence,
        evidence_source=EvidenceSource.SHIPMENT_SNAPSHOT,
        http_status=200,
        expected_awb=SYN_AWB,
    )
    assert res.status == expected_status
    assert res.verified is expected_verified
    assert res.requires_reconciliation is (not expected_verified)
    assert res.reason_code == expected_reason
    assert SYN_AWB not in res.reason_code
    assert "OTHERAWB999" not in res.reason_code
    assert "123456" not in res.reason_code


def test_awb_check_skipped_when_expected_awb_not_provided() -> None:
    res = verify_single_evidence(
        action_type=ActionType.OPT_OUT,
        requested_payload={},
        evidence={"opted_out": True},
        evidence_source=EvidenceSource.WRITE_RESPONSE,
        http_status=200,
        expected_awb=None,
    )
    assert res.status == ActionVerificationStatus.VERIFIED
    assert res.verified is True
    assert res.requires_reconciliation is False
    assert res.reason_code == "opt_out_confirmed"
