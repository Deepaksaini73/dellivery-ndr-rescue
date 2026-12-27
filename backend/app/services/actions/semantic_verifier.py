"""Deterministic, pure semantic verification engine for TMS writes (Subphase 2.4B.2).

Design invariants:
    - Pure & side-effect-free: NO database access, NO HTTP calls, NO logging of
      customer PII or raw TMS payloads, NO mutation of ActionRequest/ActionAttempt.
    - HTTP 200/201/204 alone NEVER establishes semantic success.
    - Missing, null, empty, or malformed evidence returns ``UNVERIFIED`` with
      ``requires_reconciliation=True``.
    - Explicit contradictions (including silent cached HTTP 200 idempotency
      mismatches) return ``MISMATCH`` with ``requires_reconciliation=True``.
    - Reuses ``ActionType`` and ``ActionVerificationStatus`` from ``app.models.enums``.

Verified contract basis (docs/TMS_LIVE_CONTRACT.md + Phase 2.1 RTO probe + Phase 5.2B live probe):
    - ``reattempt``: ``next_attempt.date`` & ``next_attempt.slot`` equal requested.
    - ``address_update``: ``address.{line1, landmark, city, pincode}`` equal requested.
    - ``prepaid``: ``payment_mode == "prepaid"`` (optional real URL) OR verified live
      ``payment_mode == "PREPAID_PENDING"`` with a valid **HTTPS** ``payment_link`` URL
      (means payment link issued / payment pending — NOT payment completed).
    - ``rto``: ``status == "RTO_CONFIRMED"`` and explicit ``next_attempt is None``.
    - ``opt_out``: ``opted_out is True`` (strict boolean identity).
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import ActionType, ActionVerificationStatus


class EvidenceSource(StrEnum):
    """Origin of the shipment evidence evaluated by the semantic verifier."""

    WRITE_RESPONSE = "WRITE_RESPONSE"
    SHIPMENT_SNAPSHOT = "SHIPMENT_SNAPSHOT"
    WRITE_AND_SNAPSHOT = "WRITE_AND_SNAPSHOT"


class SemanticVerificationResult(BaseModel):
    """Typed, PII-free outcome produced by semantic verification."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_type: ActionType
    status: ActionVerificationStatus
    verified: bool
    requires_reconciliation: bool
    evidence_source: EvidenceSource | None = None
    reason_code: str
    payment_link: str | None = Field(default=None, repr=False)


def _unverified(
    action_type: ActionType,
    reason_code: str,
    evidence_source: EvidenceSource | None,
) -> SemanticVerificationResult:
    return SemanticVerificationResult(
        action_type=action_type,
        status=ActionVerificationStatus.UNVERIFIED,
        verified=False,
        requires_reconciliation=True,
        evidence_source=evidence_source,
        reason_code=reason_code,
    )


def _mismatch(
    action_type: ActionType,
    reason_code: str,
    evidence_source: EvidenceSource | None,
) -> SemanticVerificationResult:
    return SemanticVerificationResult(
        action_type=action_type,
        status=ActionVerificationStatus.MISMATCH,
        verified=False,
        requires_reconciliation=True,
        evidence_source=evidence_source,
        reason_code=reason_code,
    )


def _verified(
    action_type: ActionType,
    evidence_source: EvidenceSource,
    reason_code: str,
    *,
    payment_link: str | None = None,
) -> SemanticVerificationResult:
    status = (
        ActionVerificationStatus.VERIFIED
        if evidence_source == EvidenceSource.WRITE_RESPONSE
        else ActionVerificationStatus.RECONCILED_FROM_READ
    )
    return SemanticVerificationResult(
        action_type=action_type,
        status=status,
        verified=True,
        requires_reconciliation=False,
        evidence_source=evidence_source,
        reason_code=reason_code,
        payment_link=payment_link,
    )


_CONTRADICTORY_PREPAID_TIMELINE_EVENTS: frozenset[str] = frozenset(
    {"RTO_CONFIRMED", "PAYMENT_FAILED", "PAYMENT_CANCELLED", "CANCELLED"}
)


def _extract_valid_url(value: Any) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.startswith(("http://", "https://")):
            return cleaned
    return None


def _extract_valid_https_url(value: Any) -> str | None:
    """Strictly parse and validate an HTTPS payment link URL without echoing it."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        return None
    if port is not None and port <= 0:
        return None
    if parsed.scheme != "https":
        return None
    if not parsed.netloc or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    return cleaned


def _check_awb_if_present(
    action_type: ActionType,
    evidence: Mapping[str, Any],
    expected_awb: str | None,
    evidence_source: EvidenceSource,
) -> SemanticVerificationResult | None:
    """Enforce shipment AWB identity whenever expected_awb is supplied."""
    if expected_awb is None:
        return None
    if "awb" not in evidence or evidence["awb"] is None:
        return _unverified(action_type, "missing_awb_field", evidence_source)
    actual_awb = evidence["awb"]
    if not isinstance(actual_awb, str) or not actual_awb.strip():
        return _unverified(action_type, "invalid_awb_field", evidence_source)
    if actual_awb.strip() != expected_awb.strip():
        return _mismatch(action_type, "awb_mismatch", evidence_source)
    return None


def _verify_reattempt(
    requested_payload: Mapping[str, Any],
    evidence: Mapping[str, Any],
    evidence_source: EvidenceSource,
) -> SemanticVerificationResult:
    req_date = requested_payload.get("date")
    req_slot = requested_payload.get("slot")
    if not isinstance(req_date, str) or not req_date.strip() or not isinstance(req_slot, str) or not req_slot.strip():
        return _unverified(ActionType.REATTEMPT, "invalid_requested_payload", evidence_source)

    if "next_attempt" not in evidence or evidence["next_attempt"] is None:
        return _unverified(ActionType.REATTEMPT, "missing_next_attempt", evidence_source)
    next_attempt = evidence["next_attempt"]
    if not isinstance(next_attempt, Mapping):
        return _unverified(ActionType.REATTEMPT, "invalid_next_attempt_shape", evidence_source)

    actual_date = next_attempt.get("date")
    actual_slot = next_attempt.get("slot")

    # Prefer flagging explicit contradiction over missing sibling field.
    has_mismatch = False
    has_missing = False
    if actual_date is None:
        has_missing = True
    elif not isinstance(actual_date, str) or not actual_date.strip():
        has_missing = True
    elif actual_date.strip() != req_date.strip():
        has_mismatch = True

    if actual_slot is None:
        has_missing = True
    elif not isinstance(actual_slot, str) or not actual_slot.strip():
        has_missing = True
    elif actual_slot.strip() != req_slot.strip():
        has_mismatch = True

    if has_mismatch:
        return _mismatch(ActionType.REATTEMPT, "reattempt_details_mismatch", evidence_source)
    if has_missing:
        return _unverified(ActionType.REATTEMPT, "incomplete_next_attempt", evidence_source)

    return _verified(ActionType.REATTEMPT, evidence_source, "reattempt_confirmed")


def _verify_address_update(
    requested_payload: Mapping[str, Any],
    evidence: Mapping[str, Any],
    evidence_source: EvidenceSource,
) -> SemanticVerificationResult:
    required_keys = ("line1", "landmark", "city", "pincode")
    for key in required_keys:
        req_val = requested_payload.get(key)
        if not isinstance(req_val, str) or not req_val.strip():
            return _unverified(ActionType.ADDRESS_UPDATE, "invalid_requested_payload", evidence_source)

    if "address" not in evidence or evidence["address"] is None:
        return _unverified(ActionType.ADDRESS_UPDATE, "missing_address", evidence_source)
    address = evidence["address"]
    if not isinstance(address, Mapping):
        return _unverified(ActionType.ADDRESS_UPDATE, "invalid_address_shape", evidence_source)

    has_mismatch = False
    has_missing = False
    for key in required_keys:
        req_clean = requested_payload[key].strip()
        actual_val = address.get(key)
        if actual_val is None or not isinstance(actual_val, str) or not actual_val.strip():
            has_missing = True
        elif actual_val.strip() != req_clean:
            has_mismatch = True

    if has_mismatch:
        return _mismatch(ActionType.ADDRESS_UPDATE, "address_fields_mismatch", evidence_source)
    if has_missing:
        return _unverified(ActionType.ADDRESS_UPDATE, "incomplete_address_fields", evidence_source)

    return _verified(ActionType.ADDRESS_UPDATE, evidence_source, "address_update_confirmed")


def _verify_prepaid(
    requested_payload: Mapping[str, Any],
    evidence: Mapping[str, Any],
    evidence_source: EvidenceSource,
) -> SemanticVerificationResult:
    if requested_payload.get("mode") != "prepaid":
        return _unverified(ActionType.PREPAID, "invalid_requested_payload", evidence_source)

    if "payment_mode" not in evidence or evidence["payment_mode"] is None:
        return _unverified(ActionType.PREPAID, "missing_payment_mode", evidence_source)
    actual_mode = evidence["payment_mode"]
    if not isinstance(actual_mode, str) or not actual_mode.strip():
        return _unverified(ActionType.PREPAID, "invalid_payment_mode_type", evidence_source)
    mode_clean = actual_mode.strip()

    # Path A: Existing verified "prepaid" behavior preserved.
    if mode_clean == "prepaid":
        real_link = _extract_valid_url(evidence.get("payment_link"))
        return _verified(
            ActionType.PREPAID,
            evidence_source,
            "prepaid_mode_confirmed",
            payment_link=real_link,
        )

    # Path B: Verified live Phase 5.2B contract:
    # "PREPAID_PENDING" means payment link issued / payment PENDING (NOT payment completed).
    if mode_clean == "PREPAID_PENDING":
        raw_link = evidence.get("payment_link")
        if raw_link is None:
            return _unverified(ActionType.PREPAID, "missing_payment_link", evidence_source)
        if not isinstance(raw_link, str):
            return _unverified(ActionType.PREPAID, "invalid_payment_link_type", evidence_source)
        https_link = _extract_valid_https_url(raw_link)
        if https_link is None:
            return _unverified(ActionType.PREPAID, "invalid_payment_link_url", evidence_source)

        # If timeline evidence is supplied and non-empty, validate PAYMENT_LINK_SENT & no contradictions.
        if "timeline" in evidence and evidence["timeline"] is not None:
            timeline = evidence["timeline"]
            if not isinstance(timeline, list):
                return _unverified(ActionType.PREPAID, "invalid_timeline_shape", evidence_source)
            if len(timeline) > 0:
                events: set[str] = set()
                for entry in timeline:
                    if not isinstance(entry, Mapping):
                        return _unverified(ActionType.PREPAID, "invalid_timeline_shape", evidence_source)
                    ev = entry.get("event")
                    if isinstance(ev, str) and ev.strip():
                        events.add(ev.strip())
                if events & _CONTRADICTORY_PREPAID_TIMELINE_EVENTS:
                    return _mismatch(ActionType.PREPAID, "contradictory_prepaid_timeline", evidence_source)
                if "PAYMENT_LINK_SENT" not in events:
                    return _unverified(ActionType.PREPAID, "missing_payment_link_sent_event", evidence_source)

        return _verified(
            ActionType.PREPAID,
            evidence_source,
            "prepaid_pending_link_issued",
            payment_link=https_link,
        )

    return _mismatch(ActionType.PREPAID, "payment_mode_mismatch", evidence_source)


def _verify_rto(
    evidence: Mapping[str, Any],
    evidence_source: EvidenceSource,
) -> SemanticVerificationResult:
    if "status" not in evidence or evidence["status"] is None:
        return _unverified(ActionType.RTO, "missing_rto_status", evidence_source)
    actual_status = evidence["status"]
    if not isinstance(actual_status, str) or not actual_status.strip():
        return _unverified(ActionType.RTO, "invalid_rto_status_type", evidence_source)
    if actual_status.strip() != "RTO_CONFIRMED":
        return _mismatch(ActionType.RTO, "rto_status_mismatch", evidence_source)

    if "next_attempt" not in evidence:
        return _unverified(ActionType.RTO, "missing_rto_next_attempt", evidence_source)
    if evidence["next_attempt"] is not None:
        return _mismatch(ActionType.RTO, "rto_next_attempt_not_null", evidence_source)

    return _verified(ActionType.RTO, evidence_source, "rto_confirmed")


def _verify_opt_out(
    evidence: Mapping[str, Any],
    evidence_source: EvidenceSource,
) -> SemanticVerificationResult:
    if "opted_out" not in evidence or evidence["opted_out"] is None:
        return _unverified(ActionType.OPT_OUT, "missing_opt_out_flag", evidence_source)
    actual_flag = evidence["opted_out"]
    if not isinstance(actual_flag, bool):
        return _unverified(ActionType.OPT_OUT, "invalid_opt_out_flag_type", evidence_source)
    if actual_flag is False:
        return _mismatch(ActionType.OPT_OUT, "opt_out_flag_false", evidence_source)

    return _verified(ActionType.OPT_OUT, evidence_source, "opt_out_confirmed")


def verify_single_evidence(
    *,
    action_type: ActionType,
    requested_payload: Mapping[str, Any],
    evidence: Mapping[str, Any] | None,
    evidence_source: EvidenceSource,
    http_status: int | None = None,
    expected_awb: str | None = None,
) -> SemanticVerificationResult:
    """Verify one evidence payload (write response OR shipment snapshot).

    HTTP 200/201/204 alone never yields ``verified=True``; missing, empty, null,
    or malformed payloads always return ``UNVERIFIED`` requiring reconciliation.
    """
    if http_status is not None and not (200 <= http_status < 300):
        return _unverified(action_type, "non_2xx_http_status", evidence_source)
    if http_status == 204 or evidence is None:
        code = (
            "missing_write_snapshot"
            if evidence_source == EvidenceSource.WRITE_RESPONSE
            else "missing_shipment_snapshot"
        )
        return _unverified(action_type, code, evidence_source)
    if not isinstance(evidence, Mapping) or len(evidence) == 0:
        return _unverified(action_type, "empty_or_invalid_evidence", evidence_source)

    awb_check = _check_awb_if_present(action_type, evidence, expected_awb, evidence_source)
    if awb_check is not None:
        return awb_check

    if action_type == ActionType.REATTEMPT:
        return _verify_reattempt(requested_payload, evidence, evidence_source)
    if action_type == ActionType.ADDRESS_UPDATE:
        return _verify_address_update(requested_payload, evidence, evidence_source)
    if action_type == ActionType.PREPAID:
        return _verify_prepaid(requested_payload, evidence, evidence_source)
    if action_type == ActionType.RTO:
        return _verify_rto(evidence, evidence_source)
    if action_type == ActionType.OPT_OUT:
        return _verify_opt_out(evidence, evidence_source)

    return _unverified(action_type, "unsupported_action_type", evidence_source)


def verify_action_evidence(
    *,
    action_type: ActionType,
    requested_payload: Mapping[str, Any],
    write_response: Mapping[str, Any] | None = None,
    write_http_status: int | None = None,
    shipment_snapshot: Mapping[str, Any] | None = None,
    snapshot_http_status: int | None = None,
    expected_awb: str | None = None,
) -> SemanticVerificationResult:
    """Evaluate write-response evidence, snapshot evidence, or both together.

    When both are provided:
      - If either contradicts the other (one verified, one mismatch) -> ``MISMATCH``.
      - If both verify -> ``RECONCILED_FROM_READ``.
      - If write response is unverified/204 and snapshot verifies -> ``RECONCILED_FROM_READ``.
      - If write response verifies but snapshot is unverified/incomplete -> ``UNVERIFIED``
        (fail closed; requires reconciliation).
    """
    has_write = write_response is not None or write_http_status is not None
    has_snapshot = shipment_snapshot is not None or snapshot_http_status is not None

    if not has_write and not has_snapshot:
        return _unverified(action_type, "no_evidence_provided", None)

    write_res = (
        verify_single_evidence(
            action_type=action_type,
            requested_payload=requested_payload,
            evidence=write_response,
            evidence_source=EvidenceSource.WRITE_RESPONSE,
            http_status=write_http_status,
            expected_awb=expected_awb,
        )
        if has_write
        else None
    )
    snap_res = (
        verify_single_evidence(
            action_type=action_type,
            requested_payload=requested_payload,
            evidence=shipment_snapshot,
            evidence_source=EvidenceSource.SHIPMENT_SNAPSHOT,
            http_status=snapshot_http_status,
            expected_awb=expected_awb,
        )
        if has_snapshot
        else None
    )

    if write_res is not None and snap_res is None:
        return write_res
    if snap_res is not None and write_res is None:
        return snap_res

    assert write_res is not None and snap_res is not None
    # Contradictory evidence between write response and shipment snapshot MUST fail closed.
    if write_res.status == ActionVerificationStatus.MISMATCH or snap_res.status == ActionVerificationStatus.MISMATCH:
        if write_res.verified != snap_res.verified:
            return _mismatch(
                action_type,
                "contradictory_write_and_snapshot",
                EvidenceSource.WRITE_AND_SNAPSHOT,
            )
        return _mismatch(
            action_type,
            snap_res.reason_code if snap_res.status == ActionVerificationStatus.MISMATCH else write_res.reason_code,
            EvidenceSource.WRITE_AND_SNAPSHOT,
        )

    if write_res.verified and snap_res.verified:
        return _verified(
            action_type,
            EvidenceSource.WRITE_AND_SNAPSHOT,
            "verified_by_response_and_snapshot",
            payment_link=snap_res.payment_link or write_res.payment_link,
        )
    if not write_res.verified and snap_res.verified:
        return _verified(
            action_type,
            EvidenceSource.SHIPMENT_SNAPSHOT,
            snap_res.reason_code,
            payment_link=snap_res.payment_link,
        )
    if write_res.verified and not snap_res.verified:
        return _unverified(
            action_type,
            "snapshot_inconclusive_after_write",
            EvidenceSource.WRITE_AND_SNAPSHOT,
        )

    return _unverified(
        action_type,
        snap_res.reason_code,
        EvidenceSource.WRITE_AND_SNAPSHOT,
    )
