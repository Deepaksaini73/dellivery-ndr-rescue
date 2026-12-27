"""Deterministic reattempt, STOP/suppression eligibility, and no-promise policies (Subphase 2.3)."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.crypto import CryptoError, PhoneHasher
from app.models.tenant import CustomerSuppression
from app.services.rules.models import (
    PromiseClaimType,
    PromiseEvidence,
    RuleDecision,
    RuleStatus,
    StopDetectionOutcome,
    StopDetectionResult,
    allow,
    deny,
)
from app.services.tms.write_models import IST_TZ, MAX_REATTEMPT_DAYS_AHEAD

logger = logging.getLogger(__name__)

ALLOWED_REATTEMPT_SLOTS: frozenset[str] = frozenset({"morning", "afternoon", "evening"})
_ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", re.ASCII)

# Outer punctuation stripped when checking standalone commands (preserves internal chars).
_EDGE_PUNCT_RE = re.compile(r"^[\s.,!?;:\"'`()\[\]{}।-]+|[\s.,!?;:\"'`()\[\]{}।-]+$")
_SPACE_COLLAPSE_RE = re.compile(r"\s+")

_NEGATED_STOP_RE = re.compile(
    r"(?i)\b(?:don'?t|do\s+not|never|not\s+to)\s+stop\b"
)
_INCIDENTAL_STOP_RE = re.compile(
    r"(?i)\b(?:bus|auto|metro|train|pit|full)\s+stop\b"
    r"|\bstop\s+(?:at|near|outside|by|beside|behind|in\s+front\s+of|opposite|before|after|the\s+(?:gate|door|building|shop|house|lane|road|corner|signal|bike|van|truck))\b"
)
_ENGLISH_EXPLICIT_OPT_OUT_RE = re.compile(
    r"(?i)\b(?:"
    r"unsubscribe(?:\s+me)?"
    r"|opt[\s-]?out(?:\s+(?:me|please))?"
    r"|stop\s+(?:sending\s+)?(?:all\s+)?(?:these\s+|the\s+|your\s+)?(?:messages?|msgs?|texts?|sms|whatsapp|calls?|reminders?|notifications?|updates?|alerts?|contacting\s+me|messaging\s+me|texting\s+me|calling\s+me)"
    r"|(?:do\s+not|don'?t|dont)\s+(?:contact|message|msg|text|call|sms|whatsapp)\s*(?:me|again|anymore)?"
    r"|remove\s+(?:me|my\s+number)(?:\s+from\s+(?:this\s+|the\s+|your\s+)?list)?"
    r")\b"
)
_HINGLISH_EXPLICIT_OPT_OUT_RE = re.compile(
    r"(?i)\b(?:"
    r"(?:mujhe\s+)?(?:message|msg|messages|sms|whatsapp|call|calls|reminder|reminders)\s+(?:mat\s+(?:bhejo|bhejiye|karo|kariye|kijiye)|band\s+(?:karo|kariye|kijiye))"
    r"|sampark\s+mat\s+(?:karo|kariye|kijiye)"
    r"|band\s+(?:karo|kariye|kijiye)\s+(?:message|msg|messages|sms|whatsapp|call|calls|reminder|reminders)"
    r"|(?:(?:message|msg|messages|sms|whatsapp|call|calls|reminder|reminders|stop)\s+)?bhejna\s+band\s+(?:karo|kariye|kijiye)"
    r")\b"
)
# Ordinary physical shipment/order words that prevent "bhejna band karo" from false-positiving on refusals.
_PARCEL_REFUSAL_OBJECT_RE = re.compile(
    r"(?i)\b(?:parcel|order|item|product|shipment|samaan|saaman)\b"
)
# Explicit Hindi (Devanagari) phrases — avoid ASCII \b around Indic combining marks.
_HINDI_EXPLICIT_PHRASES: tuple[str, ...] = (
    "मैसेज मत भेजो",
    "मैसेज मत भेजना",
    "मैसेज मत भेजिये",
    "मैसेज मत करो",
    "मैसेज बंद करो",
    "संदेश मत भेजो",
    "संदेश मत भेजना",
    "कॉल मत करो",
    "कॉल बंद करो",
    "संपर्क मत करो",
    "संपर्क न करें",
    "मुझे मैसेज मत",
    "मुझे कॉल मत",
)
_CONTRADICTORY_DELIVERY_RE = re.compile(
    r"(?i)\b(?:deliver(?:y|ing)?|reattempt|reschedule|tomorrow|kal|morning|afternoon|evening|slot|address|prepaid)\b"
)
_AMBIGUOUS_STOP_RE = re.compile(
    r"(?i)\b(?:stop|band\s+karo|mat\s+bhejo)\b"
)
_AMBIGUOUS_HINDI_MARKERS: tuple[str, ...] = ("बंद करो", "मत भेजो", "रोक दो")

# Reliable Unicode script ranges outside English/Hinglish (Latin) & Hindi (Devanagari).
# Tamil opt-out detection is NOT implemented here; Tamil text fails closed as AMBIGUOUS.
_TAMIL_SCRIPT_RE = re.compile(r"[\u0B80-\u0BFF]")
_OTHER_UNSUPPORTED_SCRIPT_RE = re.compile(
    r"[\u0980-\u0B7F\u0C00-\u0DFF\u0600-\u06FF\u0400-\u04FF\u4E00-\u9FFF]"
)


def classify_stop_intent(text: str | None) -> StopDetectionResult:
    """Classify deterministic opt-out intent into explicit, none, or ambiguous.

    Language scope:
        - English and Hindi/Hinglish explicit commands ONLY.
        - Tamil opt-out detection is NOT implemented in this deterministic
          fast-path helper (handled later by multilingual intent handling).
    Safety boundary:
        - Fast-path helper only; NEVER replaces persistent ``customer_suppressions``
          lookup or the atomic 7-step opt-out workflow (Subphase 2.5).
    """
    if not isinstance(text, str):
        return StopDetectionResult(
            outcome=StopDetectionOutcome.NO_OPT_OUT,
            is_explicit_opt_out=False,
            can_proceed_without_review=True,
            reason_code="empty_input",
        )

    normalized = _SPACE_COLLAPSE_RE.sub(" ", text.replace("\u2019", "'")).strip()
    if not normalized:
        return StopDetectionResult(
            outcome=StopDetectionOutcome.NO_OPT_OUT,
            is_explicit_opt_out=False,
            can_proceed_without_review=True,
            reason_code="empty_input",
        )

    core = _EDGE_PUNCT_RE.sub("", normalized).strip()
    lower_core = core.lower()

    # 1. Exact standalone STOP command (e.g. "STOP", "  stop! ", "STOP.").
    if lower_core == "stop":
        return StopDetectionResult(
            outcome=StopDetectionOutcome.EXPLICIT_OPT_OUT,
            is_explicit_opt_out=True,
            can_proceed_without_review=False,
            reason_code="standalone_stop",
        )

    # 2. Negated stop phrases ("Don't stop delivering my parcel", "never stop updates").
    if _NEGATED_STOP_RE.search(normalized):
        return StopDetectionResult(
            outcome=StopDetectionOutcome.NO_OPT_OUT,
            is_explicit_opt_out=False,
            can_proceed_without_review=True,
            reason_code="negated_stop",
        )

    # 3. Check explicit opt-out commands (English, Hinglish, Hindi Devanagari).
    explicit_reason: str | None = None
    if _ENGLISH_EXPLICIT_OPT_OUT_RE.search(normalized):
        explicit_reason = "english_explicit_opt_out"
    elif _HINGLISH_EXPLICIT_OPT_OUT_RE.search(normalized):
        # Guard against "parcel/order bhejna band karo" ordinary refusals.
        if (
            re.search(r"(?i)\bbhejna\s+band\s+(?:karo|kariye|kijiye)\b", normalized)
            and _PARCEL_REFUSAL_OBJECT_RE.search(normalized)
            and not re.search(
                r"(?i)\b(?:message|msg|messages|sms|whatsapp|call|calls|reminder|reminders)\b",
                normalized,
            )
        ):
            explicit_reason = None
        else:
            explicit_reason = "hinglish_explicit_opt_out"
    elif any(phrase in normalized for phrase in _HINDI_EXPLICIT_PHRASES):
        explicit_reason = "hindi_explicit_opt_out"

    if explicit_reason is not None:
        # Flag mixed/contradictory instructions (e.g. "Stop messages, deliver tomorrow") as ambiguous.
        if _CONTRADICTORY_DELIVERY_RE.search(normalized):
            return StopDetectionResult(
                outcome=StopDetectionOutcome.AMBIGUOUS,
                is_explicit_opt_out=False,
                can_proceed_without_review=False,
                reason_code="contradictory_opt_out_signal",
            )
        return StopDetectionResult(
            outcome=StopDetectionOutcome.EXPLICIT_OPT_OUT,
            is_explicit_opt_out=True,
            can_proceed_without_review=False,
            reason_code=explicit_reason,
        )

    # 4. Unsupported non-Latin scripts (Tamil, other Indic/Arabic/Cyrillic/CJK) fail closed.
    if _TAMIL_SCRIPT_RE.search(normalized):
        return StopDetectionResult(
            outcome=StopDetectionOutcome.AMBIGUOUS,
            is_explicit_opt_out=False,
            can_proceed_without_review=False,
            reason_code="unsupported_language_tamil",
        )
    if _OTHER_UNSUPPORTED_SCRIPT_RE.search(normalized):
        return StopDetectionResult(
            outcome=StopDetectionOutcome.AMBIGUOUS,
            is_explicit_opt_out=False,
            can_proceed_without_review=False,
            reason_code="unsupported_script",
        )

    # 5. Clear incidental contextual uses ("stop at the gate", "stop near my house", "bus stop").
    if _INCIDENTAL_STOP_RE.search(normalized):
        return StopDetectionResult(
            outcome=StopDetectionOutcome.NO_OPT_OUT,
            is_explicit_opt_out=False,
            can_proceed_without_review=True,
            reason_code="incidental_stop_context",
        )

    # 6. Remaining contextual/bare stop language (e.g. "please stop", "stop it", "STOP! Deliver tomorrow").
    if (
        lower_core.startswith("stop ")
        or _AMBIGUOUS_STOP_RE.search(normalized)
        or any(marker in normalized for marker in _AMBIGUOUS_HINDI_MARKERS)
    ):
        return StopDetectionResult(
            outcome=StopDetectionOutcome.AMBIGUOUS,
            is_explicit_opt_out=False,
            can_proceed_without_review=False,
            reason_code="ambiguous_stop_language",
        )

    return StopDetectionResult(
        outcome=StopDetectionOutcome.NO_OPT_OUT,
        is_explicit_opt_out=False,
        can_proceed_without_review=True,
        reason_code="no_opt_out_signal",
    )


def detect_stop_keyword(text: str | None) -> bool:
    """Boolean convenience wrapper returning True ONLY for explicit opt-out commands."""
    return classify_stop_intent(text).is_explicit_opt_out


def validate_reattempt_policy(
    *,
    target_date: date | str | None,
    slot: str | None,
    now_utc: datetime | None = None,
) -> RuleDecision:
    """Validate reattempt slot and IST calendar window (today..+3 days, no Sunday)."""
    rule_name = "reattempt_policy"

    # 1. Validate slot first.
    if not isinstance(slot, str) or not slot.strip():
        return deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=rule_name,
            reason_code="invalid_slot",
            message="Reattempt slot must be morning, afternoon, or evening.",
        )
    clean_slot = slot.strip().lower()
    if clean_slot not in ALLOWED_REATTEMPT_SLOTS:
        return deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=rule_name,
            reason_code="invalid_slot",
            message="Reattempt slot must be morning, afternoon, or evening.",
        )

    # 2. Parse calendar date strictly (reject datetime objects, bools, malformed strings).
    parsed_date: date | None = None
    if isinstance(target_date, datetime) or isinstance(target_date, bool) or target_date is None:
        parsed_date = None
    elif isinstance(target_date, date):
        parsed_date = target_date
    elif isinstance(target_date, str):
        cleaned = target_date.strip()
        if _ISO_DATE_RE.fullmatch(cleaned):
            try:
                parsed_date = date.fromisoformat(cleaned)
            except ValueError:
                parsed_date = None

    if parsed_date is None:
        return deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=rule_name,
            reason_code="invalid_date_format",
            message="Reattempt date must use valid YYYY-MM-DD format.",
        )

    # 3. Convert explicit/current UTC clock to Asia/Kolkata (never rely on server local tz).
    current_utc = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=timezone.utc)
    today_ist = current_utc.astimezone(IST_TZ).date()
    max_date = today_ist + timedelta(days=MAX_REATTEMPT_DAYS_AHEAD)

    if parsed_date < today_ist:
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="reattempt_date_past",
            message="Reattempt date cannot be in the past (IST).",
        )
    if parsed_date > max_date:
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="reattempt_date_out_of_window",
            message=f"Reattempt date must be within {MAX_REATTEMPT_DAYS_AHEAD} days from today (IST).",
        )
    if parsed_date.weekday() == 6:
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="reattempt_date_sunday",
            message="Reattempt cannot be scheduled on Sunday (IST).",
        )

    return allow(
        rule_name=rule_name,
        reason_code="reattempt_allowed",
        message="Reattempt date and slot satisfy delivery window policy.",
        metadata={
            "date": parsed_date.isoformat(),
            "slot": clean_slot,
            "timezone": "Asia/Kolkata",
        },
    )


def evaluate_contact_eligibility(
    session: Session | None,
    *,
    tenant_id: UUID | None,
    raw_phone: str | None,
    phone_hasher: PhoneHasher,
) -> RuleDecision:
    """Fail-closed suppression eligibility check supporting rotated HMAC peppers."""
    rule_name = "suppression_policy"

    if session is None:
        return deny(
            status=RuleStatus.VERIFICATION_UNAVAILABLE,
            rule_name=rule_name,
            reason_code="suppression_lookup_unavailable",
            message="Suppression database session is unavailable.",
        )
    if not isinstance(tenant_id, UUID) or not isinstance(raw_phone, str) or not raw_phone.strip():
        return deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=rule_name,
            reason_code="missing_customer_identity",
            message="Customer identity is required before checking suppression eligibility.",
            metadata={"fail_closed": True},
        )

    try:
        candidate_hashes = phone_hasher.hash_phone_candidates(raw_phone)
    except CryptoError:
        return deny(
            status=RuleStatus.VALIDATION_ERROR,
            rule_name=rule_name,
            reason_code="invalid_customer_phone",
            message="Customer phone format is invalid; failing closed.",
            metadata={"fail_closed": True},
        )

    try:
        matched_id = session.execute(
            select(CustomerSuppression.id)
            .where(
                CustomerSuppression.tenant_id == tenant_id,
                CustomerSuppression.phone_hash.in_(candidate_hashes),
            )
            .limit(1)
        ).scalar_one_or_none()
    except SQLAlchemyError as exc:
        logger.warning(
            "Suppression lookup failed; failing closed",
            extra={
                "context": {
                    "rule": rule_name,
                    "outcome": RuleStatus.VERIFICATION_UNAVAILABLE.value,
                    "error_type": type(exc).__name__,
                }
            },
        )
        return deny(
            status=RuleStatus.VERIFICATION_UNAVAILABLE,
            rule_name=rule_name,
            reason_code="suppression_lookup_unavailable",
            message="Unable to verify customer opt-out status; blocking contact.",
            metadata={"fail_closed": True},
        )

    if matched_id is not None:
        return deny(
            status=RuleStatus.SUPPRESSED,
            rule_name=rule_name,
            reason_code="customer_suppressed",
            message="Customer is permanently opted out and cannot be contacted.",
        )

    return allow(
        rule_name=rule_name,
        reason_code="contact_eligible",
        message="No active opt-out suppression found for this customer in this tenant.",
    )


def evaluate_promise_guard(
    *,
    claim: PromiseClaimType,
    evidence: PromiseEvidence,
) -> RuleDecision:
    """Prevent unsupported promises unless backed by explicit verified TMS evidence."""
    rule_name = "no_promise_guard"

    if claim == PromiseClaimType.REFUND:
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="unsupported_refund_promise",
            message="Refunds cannot be promised.",
        )
    if claim == PromiseClaimType.COMPENSATION:
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="unsupported_compensation_promise",
            message="Discounts, compensation, or free delivery cannot be promised.",
        )
    if claim == PromiseClaimType.COURIER_ARRIVAL_TIME:
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="unsupported_arrival_time_promise",
            message="Exact courier arrival times cannot be guaranteed.",
        )
    if claim == PromiseClaimType.DELIVERY_DATE:
        if (
            evidence.reattempt_verified is True
            and evidence.verified_reattempt_date is not None
            and evidence.claimed_date == evidence.verified_reattempt_date
        ):
            return allow(
                rule_name=rule_name,
                reason_code="delivery_date_supported",
                message="Claimed reattempt date matches verified TMS evidence.",
            )
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="unsupported_delivery_date_promise",
            message="Delivery date cannot be promised without matching verified TMS confirmation.",
        )
    if claim == PromiseClaimType.PAYMENT_LINK:
        link = evidence.tms_payment_link
        if (
            evidence.payment_link_verified is True
            and isinstance(link, str)
            and link.strip().startswith(("http://", "https://"))
        ):
            return allow(
                rule_name=rule_name,
                reason_code="payment_link_supported",
                message="Payment link is backed by verified TMS response.",
            )
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="missing_verified_payment_link",
            message="A payment link cannot be promised or fabricated without a verified TMS URL.",
        )
    if claim == PromiseClaimType.SERVICEABILITY:
        if evidence.pincode_valid is True and evidence.pincode_serviceable is True:
            return allow(
                rule_name=rule_name,
                reason_code="serviceability_supported",
                message="Serviceability claim is backed by verified pincode flags.",
            )
        return deny(
            status=RuleStatus.POLICY_REJECTED,
            rule_name=rule_name,
            reason_code="unverified_serviceability_promise",
            message="Serviceability cannot be promised without valid=true and serviceable=true.",
        )

    return deny(
        status=RuleStatus.POLICY_REJECTED,
        rule_name=rule_name,
        reason_code="unsupported_promise",
        message="Claim is not permitted without verified evidence.",
    )
