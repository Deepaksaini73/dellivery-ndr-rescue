"""Fail-closed PII gate, redactor & AES-256-GCM encrypted draft helper (Phase 3.2 Checkpoint B).

Security contract:
    - Regex and deterministic heuristics are HELPERS, NOT a guarantee of complete
      PII detection. Whenever masking is uncertain, this gate MUST return
      ``PIIGateOutcome.AMBIGUOUS_FAIL_CLOSED`` so Gemini is skipped completely.
    - Only ``SAFE_TO_SEND`` results carry ``redacted_text``, and ``build_safe_ai_input()``
      runs ``evaluate_pii_gate()`` internally on original ``text`` and every prior
      turn (never trusts caller-supplied ``PIIGateResult`` objects).
    - ``city`` and ``pincode`` (including 5-digit traps) are ALWAYS excluded from
      Gemini input by default (replaced with ``[CITY]`` / ``[PINCODE]``).
    - Tamil Unicode, Romanized Tamil, all unsupported Unicode scripts, non-ASCII
      numerals (e.g., Devanagari/Tamil digits), spelled-out digit runs, obfuscated
      digit sequences, control characters, and empty inputs ALWAYS fail closed.
    - Reuses Phase 2 ``PIIEnvelopeCipher`` with exact AAD:
      ``f"{tenant_id}:collected_data.<field>"`` — zero second cipher implementation.
    - Never logs raw text, redacted prompts, plaintext PII, ciphertexts, or keys.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.crypto import CryptoError, PIIEnvelopeCipher
from app.services.ai.contracts import (
    CollectedFieldFlags,
    DetectedLanguage,
    LanguageDetectionResult,
    PIIGateOutcome,
    SafeAIInput,
)
from app.services.ai.extractor import (
    DEFAULT_KNOWN_CITIES,
    DeterministicExtractionResult,
    extract_deterministic_fields,
)
from app.services.ai.language import detect_language

ALLOWED_ENCRYPTED_DRAFT_FIELDS: frozenset[str] = frozenset({"line1_enc", "landmark_enc"})

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SPELLED_NUMBER_WORD = (
    r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|double|triple|"
    r"ek|do|teen|char|chaar|paanch|panch|chhe|che|saat|aath|nau|shunya)"
)
_SPELLED_DIGITS_RUN_RE = re.compile(
    rf"(?i)\b{_SPELLED_NUMBER_WORD}(?:[\s,.-]+{_SPELLED_NUMBER_WORD}){{2,}}\b"
)
# Obfuscated/separated digit sequences (e.g. "9 8 7 6 5", "98-76-54-32-10", "400 001", "4.0.0.0.0.1").
_OBFUSCATED_DIGITS_RE = re.compile(r"\d+(?:[\s._*\-/,]+\d+)+")
_RESIDUAL_DIGITS_RE = re.compile(r"\d{5,}")
_NAME_INTRO_RE = re.compile(
    r"(?i)\b(?:"
    r"(?:my\s+name\s+is|i\s+am|this\s+is|mera\s+naam|naam\s+hai)\s+([A-Za-z][A-Za-z' -]{1,40})"
    r"|call\s+me\s+(?!(?:on|at|in|by|to|for|back|later|soon|today|tomorrow|morning|afternoon|evening|night|before|after|again|pls|please|when|once)\b)([A-Za-z][A-Za-z' -]{1,40})"
    r")"
)
_UNREDACTED_ADDRESS_CUE_RE = re.compile(
    r"(?i)\b(?:road|rd|street|st|lane|gali|nagar|colony|sector|block|flat|house|h\.?\s*no|apt|apartment|plot|villa|tower|marg|chowk|bazaar|layout|enclave|phase|floor|society|bldg|building|near|opp|opposite|behind|beside)\b"
)
# Only used when scanning the post-redaction remainder: ignores label words directly bound to placeholders.
_LABELED_PLACEHOLDER_STRIP_RE = re.compile(
    r"(?i)\b(?:address|addr|landmark|near|opp\.?(?:\s+to)?|opposite(?:\s+to)?|behind|beside|next\s+to|in\s+front\s+of|city|town|shehar|pin\s*code|pincode|pin)\s*[:=-]?\s*\[(?:ADDRESS|CITY|PINCODE)\]"
)
_PLACEHOLDER_STRIP_RE = re.compile(r"\[(?:PHONE|EMAIL|NAME|ADDRESS|PINCODE|CITY)\]")


def _has_obfuscated_digits(text: str) -> bool:
    for match in _OBFUSCATED_DIGITS_RE.finditer(text):
        digit_count = sum(1 for ch in match.group(0) if ch.isdigit())
        if digit_count >= 5:
            return True
    return False


class PIIGateResult(BaseModel):
    """Typed, PII-free gate outcome (``redacted_text`` excluded from ``repr()``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: PIIGateOutcome
    safe_to_send: bool
    redacted_text: str | None = Field(default=None, repr=False)
    reason_codes: tuple[str, ...] = ()
    redacted_categories: tuple[str, ...] = ()
    language: LanguageDetectionResult | None = None


def _fail_closed(
    reasons: list[str],
    *,
    redacted_categories: list[str] | None = None,
    language: LanguageDetectionResult | None = None,
) -> PIIGateResult:
    return PIIGateResult(
        outcome=PIIGateOutcome.AMBIGUOUS_FAIL_CLOSED,
        safe_to_send=False,
        redacted_text=None,
        reason_codes=tuple(dict.fromkeys(reasons)),
        redacted_categories=tuple(dict.fromkeys(redacted_categories or ())),
        language=language,
    )


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def _has_non_ascii_numerals(text: str) -> bool:
    for ch in text:
        if unicodedata.category(ch) == "Nd" and not ("0" <= ch <= "9"):
            return True
    return False


def _replace_literal_span(text: str, span: str, placeholder: str) -> tuple[str, bool]:
    if not span or not span.strip():
        return text, False
    pattern = re.compile(re.escape(span.strip()), re.IGNORECASE)
    updated, count = pattern.subn(placeholder, text)
    return updated, count > 0


def _redact_customer_name(
    text: str,
    known_customer_name: str | None,
) -> tuple[str, bool, bool]:
    """Return (text, was_redacted, has_uncertain_name_intro)."""
    redacted = False
    working = text

    if known_customer_name and known_customer_name.strip():
        full = known_customer_name.strip()
        working, hit = _replace_literal_span(working, full, "[NAME]")
        redacted = redacted or hit
        # Also redact individual name parts (>= 3 chars) to prevent partial leakage.
        for part in sorted(
            {p for p in re.findall(r"[A-Za-z]{3,}", full)},
            key=len,
            reverse=True,
        ):
            pat = re.compile(rf"(?<![A-Za-z]){re.escape(part)}(?![A-Za-z])", re.IGNORECASE)
            working, cnt = pat.subn("[NAME]", working)
            redacted = redacted or (cnt > 0)

    # Check self-introduction patterns ("my name is ...").
    # If an unredacted alphabetic name follows, fail closed instead of guessing span boundaries!
    uncertain = False
    for m in _NAME_INTRO_RE.finditer(working):
        tail = (m.group(1) or m.group(2) or "").strip()
        if tail and not tail.startswith("[NAME]"):
            uncertain = True
            break

    return working, redacted, uncertain


def evaluate_pii_gate(
    text: str | None,
    *,
    known_customer_name: str | None = None,
    known_cities: frozenset[str] | None = None,
) -> PIIGateResult:
    """Classify and redact customer text with strict fail-closed PII enforcement.

    Only ``PIIGateOutcome.SAFE_TO_SEND`` permits constructing a ``SafeAIInput``.
    """
    if not isinstance(text, str) or not text.strip():
        return _fail_closed(["empty_or_non_string"])
    if _has_control_chars(text):
        return _fail_closed(["control_characters_detected"])

    # 1. Language gate for Tamil Unicode & unsupported scripts first (preserves exact reason codes).
    lang_res = detect_language(text)
    if lang_res.language == DetectedLanguage.TA or lang_res.reason_code == "unsupported_script_detected":
        return _fail_closed([lang_res.reason_code], language=lang_res)

    # 2. Non-ASCII numerals (Devanagari, Tamil, Arabic-Indic, etc.) & spelled-out digit runs.
    if _has_non_ascii_numerals(text):
        return _fail_closed(["non_ascii_numerals_detected"], language=lang_res)
    if _SPELLED_DIGITS_RUN_RE.search(text):
        return _fail_closed(["spelled_out_digits_detected"], language=lang_res)

    # 3. Remaining language fail-closed outcomes (short/ambiguous Latin, mixed scripts).
    if lang_res.fail_closed:
        return _fail_closed([lang_res.reason_code], language=lang_res)

    # 3. Always run local deterministic extraction internally (never trust caller-supplied extraction).
    ext = extract_deterministic_fields(text, known_cities=known_cities)
    allowlist = (
        frozenset(c.strip().lower() for c in known_cities if c.strip())
        if known_cities is not None
        else DEFAULT_KNOWN_CITIES
    )

    working = text
    categories: list[str] = []

    # 4. Mask phones and emails.
    for phone in sorted(ext.phone_candidates, key=len, reverse=True):
        working, hit = _replace_literal_span(working, phone, "[PHONE]")
        if hit:
            categories.append("PHONE")
    working, email_hits = _EMAIL_RE.subn("[EMAIL]", working)
    if email_hits > 0:
        categories.append("EMAIL")

    # 5. Mask customer name (known full/partial tokens); fail closed on unknown self-intro names.
    working, name_hit, uncertain_name = _redact_customer_name(working, known_customer_name)
    if name_hit:
        categories.append("NAME")
    if uncertain_name:
        return _fail_closed(["uncertain_name_span"], redacted_categories=categories, language=lang_res)

    # 6. Mask address line & landmark.
    for addr_span in (ext.line1, ext.landmark):
        if addr_span:
            working, hit = _replace_literal_span(working, addr_span, "[ADDRESS]")
            if hit:
                categories.append("ADDRESS")

    # 7. ALWAYS exclude city names (extracted + allowlist sweep).
    city_spans = list(ext.city_candidates)
    if ext.city and ext.city not in city_spans:
        city_spans.append(ext.city)
    for city in sorted(city_spans, key=len, reverse=True):
        working, hit = _replace_literal_span(working, city, "[CITY]")
        if hit:
            categories.append("CITY")
    for city in sorted(allowlist, key=len, reverse=True):
        pat = re.compile(rf"(?<![A-Za-z]){re.escape(city)}(?![A-Za-z])", re.IGNORECASE)
        working, cnt = pat.subn("[CITY]", working)
        if cnt > 0:
            categories.append("CITY")

    # 8. ALWAYS exclude pincodes (valid 6-digit + 5-digit traps).
    pin_spans = list(ext.pincode_candidates) + list(ext.invalid_pincode_candidates)
    for pin in sorted(set(pin_spans), key=len, reverse=True):
        pat = re.compile(rf"(?<!\d){re.escape(pin)}(?!\d)")
        working, cnt = pat.subn("[PINCODE]", working)
        if cnt > 0:
            categories.append("PINCODE")

    # 9. Fail closed on ambiguous, incomplete, uncertain-boundary, invalid-pincode, or conflicting extraction.
    if (
        ext.has_conflicting_values
        or ext.is_ambiguous
        or ext.has_incomplete_address
        or ext.has_uncertain_address_boundary
        or ext.invalid_pincode_candidates
    ):
        fail_reasons = list(ext.ambiguity_reason_codes)
        if ext.has_conflicting_values and not fail_reasons:
            fail_reasons.append("conflicting_extraction_values")
        if ext.has_incomplete_address and "incomplete_address_details" not in fail_reasons:
            fail_reasons.append("incomplete_address_details")
        if ext.has_uncertain_address_boundary and "uncertain_address_boundary" not in fail_reasons:
            fail_reasons.append("uncertain_address_boundary")
        if ext.invalid_pincode_candidates and "invalid_five_digit_pincode" not in fail_reasons:
            fail_reasons.append("invalid_five_digit_pincode")
        if not fail_reasons:
            fail_reasons.append("ambiguous_extraction")
        return _fail_closed(
            fail_reasons,
            redacted_categories=categories,
            language=lang_res,
        )

    # 10. Post-redaction residual safety scan (catch obfuscated digits & unextracted addresses).
    # Only ignore label words adjacent to placeholders when extraction is complete and unambiguous.
    remainder = (
        _LABELED_PLACEHOLDER_STRIP_RE.sub(" ", working)
        if (
            not ext.has_incomplete_address
            and not ext.is_ambiguous
            and not ext.has_uncertain_address_boundary
        )
        else working
    )
    remainder = _PLACEHOLDER_STRIP_RE.sub(" ", remainder)
    if _has_obfuscated_digits(remainder):
        return _fail_closed(["obfuscated_digits_detected"], redacted_categories=categories, language=lang_res)
    if _RESIDUAL_DIGITS_RE.search(remainder):
        return _fail_closed(["unclassified_digit_sequence"], redacted_categories=categories, language=lang_res)

    # If address-like cue words remain unredacted (e.g. unextracted "MG Road, Indiranagar"), fail closed!
    if _UNREDACTED_ADDRESS_CUE_RE.search(remainder):
        return _fail_closed(
            ["unclassified_address_like_text"],
            redacted_categories=categories,
            language=lang_res,
        )

    # Collapse redundant whitespace created during masking.
    cleaned_redacted = re.sub(r" {2,}", " ", working).strip()
    if not cleaned_redacted:
        return _fail_closed(["empty_after_redaction"], redacted_categories=categories, language=lang_res)

    return PIIGateResult(
        outcome=PIIGateOutcome.SAFE_TO_SEND,
        safe_to_send=True,
        redacted_text=cleaned_redacted,
        reason_codes=("redacted_safe_to_send",),
        redacted_categories=tuple(dict.fromkeys(categories)),
        language=lang_res,
    )


def build_safe_ai_input(
    *,
    text: str | None,
    ndr_reason_code: str,
    attempt_no: int,
    payment_mode: str,
    collected_flags: CollectedFieldFlags | None = None,
    recent_redacted_turns: tuple[str, ...] = (),
    known_customer_name: str | None = None,
    known_cities: frozenset[str] | None = None,
) -> SafeAIInput:
    """Construct a validated ``SafeAIInput`` by running the PII gate internally.

    Never accepts a caller-supplied ``PIIGateResult``. Evaluates ``text`` and
    every entry in ``recent_redacted_turns`` through ``evaluate_pii_gate()``
    using ``known_customer_name`` and ``known_cities``. Raises ``ValueError``
    with a static PII-free message if any turn fails closed, and never silently
    discards unsafe turns.
    """
    gate_result = evaluate_pii_gate(
        text,
        known_customer_name=known_customer_name,
        known_cities=known_cities,
    )
    if (
        gate_result.outcome != PIIGateOutcome.SAFE_TO_SEND
        or not gate_result.safe_to_send
        or not gate_result.redacted_text
        or gate_result.language is None
    ):
        raise ValueError("Cannot build SafeAIInput: input failed the PII gate.")

    validated_turns: list[str] = []
    for turn in recent_redacted_turns:
        if not isinstance(turn, str) or not turn.strip() or _has_control_chars(turn):
            raise ValueError("recent_redacted_turns contains an invalid or unsafe turn.")
        turn_gate = evaluate_pii_gate(
            turn,
            known_customer_name=known_customer_name,
            known_cities=known_cities,
        )
        if (
            turn_gate.outcome != PIIGateOutcome.SAFE_TO_SEND
            or not turn_gate.safe_to_send
            or not turn_gate.redacted_text
        ):
            raise ValueError("Cannot build SafeAIInput: a previous turn failed the PII gate.")
        validated_turns.append(turn_gate.redacted_text)

    return SafeAIInput(
        redacted_text=gate_result.redacted_text,
        detected_language=gate_result.language.language,
        ndr_reason_code=ndr_reason_code,
        attempt_no=attempt_no,
        payment_mode=payment_mode,
        collected_flags=collected_flags or CollectedFieldFlags(),
        recent_redacted_turns=tuple(validated_turns),
    )


# --- Encrypted draft helpers (reuses Phase 2 PIIEnvelopeCipher verbatim) ---
def _draft_aad(tenant_id: UUID, field_name: str) -> str:
    if not isinstance(tenant_id, UUID):
        raise CryptoError("tenant_id must be a UUID.")
    if field_name not in ALLOWED_ENCRYPTED_DRAFT_FIELDS:
        raise CryptoError("Unsupported encrypted draft field name.")
    return f"{tenant_id}:collected_data.{field_name}"


def encrypt_draft_field(
    *,
    cipher: PIIEnvelopeCipher,
    tenant_id: UUID,
    field_name: str,
    plaintext: str,
) -> str:
    """Encrypt one address draft field using ``{tenant_id}:collected_data.<field>`` AAD."""
    if not isinstance(plaintext, str) or not plaintext.strip():
        raise CryptoError("Draft plaintext must be a non-empty string.")
    aad = _draft_aad(tenant_id, field_name)
    return cipher.encrypt(plaintext.strip(), aad=aad)


def decrypt_draft_field(
    *,
    cipher: PIIEnvelopeCipher,
    tenant_id: UUID,
    field_name: str,
    envelope: str,
) -> str:
    """Decrypt one address draft field, enforcing matching tenant and field AAD."""
    aad = _draft_aad(tenant_id, field_name)
    return cipher.decrypt(envelope, aad=aad)


def build_encrypted_draft_updates(
    *,
    cipher: PIIEnvelopeCipher,
    tenant_id: UUID,
    extraction: DeterministicExtractionResult,
) -> dict[str, Any]:
    """Produce encrypted-only ``collected_data`` updates (zero plaintext address/landmark).

    City and pincode presence are tracked as non-PII booleans; sensitive street
    address and landmark values are stored strictly as AES-256-GCM envelopes.
    """
    updates: dict[str, Any] = {
        "has_line1": bool(extraction.line1),
        "has_landmark": bool(extraction.landmark),
        "has_pincode": bool(extraction.pincode),
        "has_city": bool(extraction.city),
    }
    if extraction.line1:
        updates["line1_enc"] = encrypt_draft_field(
            cipher=cipher,
            tenant_id=tenant_id,
            field_name="line1_enc",
            plaintext=extraction.line1,
        )
    if extraction.landmark:
        updates["landmark_enc"] = encrypt_draft_field(
            cipher=cipher,
            tenant_id=tenant_id,
            field_name="landmark_enc",
            plaintext=extraction.landmark,
        )
    return updates
