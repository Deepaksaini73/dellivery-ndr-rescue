"""Privacy-safe transcript redaction & release-reason helpers (Phase 4.6D).

Design invariants:
    - Outbound customer message text (``messages.body_raw``) is NEVER modified
      by transcript redaction so intended operator replies reach customers intact.
    - Persisted transcript display text (``messages.body_redacted``) reuses
      ``app.core.logging.scrub_text()`` plus conservative masking for:
        * international / separated phone numbers
        * email addresses (via ``scrub_text``)
        * OTP / PIN / passcode / CVV codes
        * long card / Aadhaar-like numeric identifiers
        * Bearer / JWT / API key / inline secret pairs
        * control characters & private-key / high-risk credential markers (fail-closed)
    - Release reason classification never persists arbitrary free-form customer
      text in ``audit_logs`` or ``shipment_timeline``.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from app.core.logging import scrub_text

_RELEASE_REASON_MAX_LEN = 500
_REDACTED_FAIL_CLOSED_TEXT = "[REDACTED_SENSITIVE_CONTENT]"

# International or separated phone numbers (>=10 digits total including optional country/area code).
_INTL_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?(?:\d[\s.-]?){6,12}|(?:\d[\s.-]?){10,14})(?!\d)"
)
# Card / Aadhaar-like long numeric IDs: grouped (4-4-4 or 4-4-4-4) or contiguous 12..19 digits.
_GROUPED_ID_RE = re.compile(r"(?<!\d)\d{4}[\s-]\d{4}[\s-]\d{4}(?:[\s-]\d{4})?(?!\d)")
_CONTIGUOUS_LONG_ID_RE = re.compile(r"(?<!\d)\d{12,19}(?!\d)")
# OTP / PIN / passcode / CVV / verification code followed closely by 4-8 digits.
_OTP_RE = re.compile(
    r"(?i)\b(otp|one[\s-]?time[\s-]?password|pin|passcode|pass[\s-]?code|cvv|cvc|verification\s+code|auth\s+code|security\s+code|2fa\s+code|mfa\s+code)"
    r"(\s*(?:is|:|=|-)?\s*)(\d{4,8})\b"
)
# Reversed OTP wording: "482910 is your OTP / verification code / PIN".
_OTP_REVERSED_RE = re.compile(
    r"(?i)\b(\d{4,8})(\s+is\s+(?:your|the|my|a)\s+(?:otp|one[\s-]?time[\s-]?password|pin|passcode|verification\s+code|auth\s+code|security\s+code|code))\b"
)
# Conservative unlabelled OTP-like context: "enter/share/use 482910" (6 digits in auth-like phrasing).
_UNLABELLED_OTP_CTX_RE = re.compile(
    r"(?i)\b((?:enter|share|use|type|confirm|verify\s+with)\s+(?:code\s+)?)(\d{6})\b"
)
# JWT-like three-segment base64url token.
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
# Known prefixed API keys & cloud/access tokens (labelled or unlabelled).
_API_TOKEN_RE = re.compile(
    r"\b(?:"
    r"(?:sk|pk)_(?:live|test)_[A-Za-z0-9]{10,}|"
    r"AIza[0-9A-Za-z_-]{20,}|"
    r"AKIA[0-9A-Z]{16}|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|"
    r"glpat-[A-Za-z0-9_-]{16,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}"
    r")\b"
)
# High-entropy unlabelled secret/token strings (>=32 chars containing BOTH letters and digits).
_UNLABELLED_HIGH_ENTROPY_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9/_:-])(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{32,}(?![A-Za-z0-9/_-])"
)
# High-risk credential / private key markers -> fail closed completely.
_HIGH_RISK_MARKER_RE = re.compile(
    r"(?i)(?:-----BEGIN\s+[A-Z0-9\s]*PRIVATE\s+KEY-----|\baws_secret_access_key\b|\bdatabase_url\s*=)"
)
# Residual suspicious secret assignments remaining after scrubbing.
_RESIDUAL_SECRET_RE = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|bearer[_-]?token)\s*[:=]\s*(?!\[REDACTED\])\S+"
)

# Allowlisted neutral release-reason keywords mapped strictly to static tokens.
_RELEASE_REASON_CATEGORIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("customer_requested_ai", re.compile(r"(?i)\b(?:customer|user)\s+(?:asked|requested)\s+ai\b")),
    ("resolved", re.compile(r"(?i)^(?:resolved|done|completed|issue\s+resolved|handled)$")),
    ("shift_handover", re.compile(r"(?i)\b(?:shift|handover|hand\s*over|handoff|end\s+of\s+shift)\b")),
    ("escalated", re.compile(r"(?i)\b(?:escalat(?:ed|ing|ion)|manager\s+review|transferred)\b")),
    ("false_alarm", re.compile(r"(?i)\b(?:false\s+alarm|mistake|accidental|no\s+action\s+needed)\b")),
)


def _has_unsafe_control_chars(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if code == 0x7F:
            return True
        if code < 0x20 and ch not in ("\n", "\r", "\t"):
            return True
    return False


def redact_operator_message_for_transcript(
    text: str,
) -> tuple[str, bool, tuple[str, ...]]:
    """Redact PII and secrets from an operator reply strictly for transcript storage.

    Returns ``(redacted_text, was_redacted, redacted_categories)``.
    The caller MUST keep ``body_raw`` separate for outbound customer delivery.
    """
    if not isinstance(text, str):
        return _REDACTED_FAIL_CLOSED_TEXT, True, ("INVALID_INPUT",)

    if _has_unsafe_control_chars(text) or _HIGH_RISK_MARKER_RE.search(text):
        return _REDACTED_FAIL_CLOSED_TEXT, True, ("FAIL_CLOSED_SENSITIVE",)

    categories: list[str] = []
    # Reuse centralized logging scrubber first (Bearer, inline secrets, emails, IN phones).
    working = scrub_text(text)
    if "[REDACTED_EMAIL]" in working:
        categories.append("EMAIL")
    if "[REDACTED_PHONE]" in working:
        categories.append("PHONE")
    if "Bearer [REDACTED]" in working or "=[REDACTED]" in working:
        categories.append("SECRET")

    # Mask JWTs, prefixed API keys, and unlabelled high-entropy token-like strings.
    working, jwt_hits = _JWT_RE.subn("[REDACTED_TOKEN]", working)
    if jwt_hits:
        categories.append("SECRET")
    working, api_hits = _API_TOKEN_RE.subn("[REDACTED_TOKEN]", working)
    if api_hits:
        categories.append("SECRET")

    # Mask OTP/PIN/CVV numeric codes (labelled, reversed, or unlabelled 6-digit auth phrasing).
    def _mask_otp(match: re.Match[str]) -> str:
        categories.append("OTP_OR_CODE")
        return f"{match.group(1)}{match.group(2)}[REDACTED_CODE]"

    def _mask_otp_reversed(match: re.Match[str]) -> str:
        categories.append("OTP_OR_CODE")
        return f"[REDACTED_CODE]{match.group(2)}"

    def _mask_unlabelled_otp(match: re.Match[str]) -> str:
        categories.append("OTP_OR_CODE")
        return f"{match.group(1)}[REDACTED_CODE]"

    working = _OTP_RE.sub(_mask_otp, working)
    working = _OTP_REVERSED_RE.sub(_mask_otp_reversed, working)
    working = _UNLABELLED_OTP_CTX_RE.sub(_mask_unlabelled_otp, working)

    # Mask grouped 12/16-digit and contiguous 12..19-digit identifiers (card/Aadhaar-like).
    working, id_hits = _GROUPED_ID_RE.subn("[REDACTED_ID]", working)
    if id_hits:
        categories.append("SENSITIVE_ID")
    working, long_id_hits = _CONTIGUOUS_LONG_ID_RE.subn("[REDACTED_ID]", working)
    if long_id_hits:
        categories.append("SENSITIVE_ID")

    # Mask remaining international / separated phone numbers (>=10 digits).
    def _mask_intl_phone(match: re.Match[str]) -> str:
        digits = sum(1 for ch in match.group(0) if ch.isdigit())
        if digits >= 10:
            categories.append("PHONE")
            return "[REDACTED_PHONE]"
        return match.group(0)

    working = _INTL_PHONE_RE.sub(_mask_intl_phone, working)

    # Mask remaining key: value secret assignments (`password: foo`, `api_key: bar`).
    if _RESIDUAL_SECRET_RE.search(working):
        working = _RESIDUAL_SECRET_RE.sub("[REDACTED_SECRET]", working)
        categories.append("SECRET")

    # Mask unlabelled high-entropy token-like strings (avoiding ordinary words & REDACTED tags).
    def _mask_entropy(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith("REDACTED_"):
            return token
        categories.append("SECRET")
        return "[REDACTED_TOKEN]"

    working = _UNLABELLED_HIGH_ENTROPY_TOKEN_RE.sub(_mask_entropy, working)

    # Fail closed if any high-risk secret assignment survived somehow.
    if _RESIDUAL_SECRET_RE.search(working):
        return _REDACTED_FAIL_CLOSED_TEXT, True, ("FAIL_CLOSED_SENSITIVE",)

    unique_cats = tuple(dict.fromkeys(categories))
    was_redacted = bool(unique_cats) or (working != text)
    return working, was_redacted, unique_cats


def normalize_release_reason(reason: str | None) -> str | None:
    """Validate and normalize an optional release reason (<= 500 chars, blank -> None)."""
    if reason is None:
        return None
    if not isinstance(reason, str):
        raise ValueError("Release reason must be a string.")
    trimmed = reason.strip()
    if not trimmed:
        return None
    if _has_unsafe_control_chars(trimmed):
        raise ValueError("Release reason contains invalid control characters.")
    if len(trimmed) > _RELEASE_REASON_MAX_LEN:
        raise ValueError(f"Release reason must be {_RELEASE_REASON_MAX_LEN} characters or fewer.")
    return trimmed


def build_safe_release_reason_metadata(reason: str | None) -> dict[str, Any]:
    """Produce zero-PII audit metadata for a release reason (never stores free-form text)."""
    normalized = normalize_release_reason(reason)
    if normalized is None:
        return {
            "reason_provided": False,
            "reason_length": 0,
            "reason_category": None,
            "reason_sha256": None,
        }

    category = "other_redacted"
    for candidate_cat, pattern in _RELEASE_REASON_CATEGORIES:
        if pattern.search(normalized):
            category = candidate_cat
            break

    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return {
        "reason_provided": True,
        "reason_length": len(normalized),
        "reason_category": category,
        "reason_sha256": digest,
    }
