"""Deterministic local field extractor (Phase 3.2 Checkpoint B).

Design & safety invariants:
    - Strictly local, pure, and side-effect-free: NO TMS calls, NO Gemini calls,
      NO database access, and NO logging of raw customer text or extracted PII.
    - Reuses ``validate_pincode()`` from ``app.services.tms.read_models`` and
      length bounds from ``app.services.rules.address`` without duplicating
      business rules or serviceability checks.
    - Always sets ``serviceability_verified=False`` — an extracted value NEVER
      authorizes a TMS action or overwrites previously verified DB state.
    - Returns ambiguity rather than guessing when candidates conflict or are
      incomplete.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from app.services.rules.address import (
    MAX_CITY_LENGTH,
    MAX_LANDMARK_LENGTH,
    MAX_LINE1_LENGTH,
)
from app.services.tms.read_models import validate_pincode

# Curated allowlist of pilot + major Indian cities (case-insensitive matching).
DEFAULT_KNOWN_CITIES: frozenset[str] = frozenset(
    {
        "hyderabad",
        "delhi",
        "new delhi",
        "bengaluru",
        "bangalore",
        "pune",
        "lucknow",
        "patna",
        "mumbai",
        "bombay",
        "chennai",
        "madras",
        "coimbatore",
        "jaipur",
        "kolkata",
        "ahmedabad",
        "surat",
        "noida",
        "gurgaon",
        "gurugram",
        "ghaziabad",
        "faridabad",
        "thane",
        "navi mumbai",
        "indore",
        "bhopal",
        "nagpur",
        "kanpur",
        "varanasi",
        "chandigarh",
        "kochi",
        "visakhapatnam",
        "vadodara",
        "ludhiana",
        "agra",
        "nashik",
    }
)

_PHONE_RE = re.compile(
    r"(?<!\d)(?:(?:\+?91[\s.-]?)[6-9]\d{4}[\s.-]?\d{5}|0[6-9]\d{9}|[6-9]\d{4}[\s.-]?\d{5})(?!\d)"
)
_ORDER_ID_RE = re.compile(
    r"(?i)\b(?:order|awb|tracking|ref|invoice|shipment)\s*(?:no\.?|number|id|#|:|-)?\s*[A-Za-z0-9_-]*\d{4,}[A-Za-z0-9_-]*"
)
_AMOUNT_RE = re.compile(
    r"(?i)(?:₹|rs\.?|inr)\s*\d[\d,]*(?:\.\d+)?"
)
_LABELED_PINCODE_RE = re.compile(
    r"(?i)\b(?:pin\s*code|pincode|pin|postal(?:\s*code)?|zip)\s*(?:no\.?|is|[:=-]+)?\s*(\d{5,7})(?!\d)"
)
_SIX_DIGIT_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?!\d)")
_FIVE_DIGIT_RE = re.compile(r"(?<!\d)[1-9]\d{4}(?!\d)")

# Labeled landmark extraction (English + Hinglish + Devanagari forms).
_LABELED_LANDMARK_RE = re.compile(
    r"(?i)\b(?:landmark\s*(?:[:=-]|\bis\b)?\s*|near\s+|opp\.?\s+(?:to\s+)?|opposite\s+(?:to\s+)?|behind\s+|beside\s+|next\s+to\s+|in\s+front\s+of\s+)"
    r"([^,.;\n]+)"
)
_HINGLISH_LANDMARK_RE = re.compile(
    r"(?i)\b([A-Za-z0-9][A-Za-z0-9\s/-]{1,60}?)\s+ke\s+(?:paas|samne|saamne|piche|peeche|bagal\s+mein)\b"
)
_HINDI_LANDMARK_RE = re.compile(
    r"(?:लैंडमार्क\s*(?:[:=-]|है)?\s*([^\s,.;।|\n][^,.;।|\n]{0,60})|([^\s,.;।|\n][^,.;।|\n]{0,45}?)\s+के\s+(?:पास|सामने|पीछे|निकट))"
)

# Labeled/structured address line extraction (allows internal commas like "Flat 12, Tower B").
_LABELED_ADDRESS_RE = re.compile(
    r"(?i)\b("
    r"(?:address|addr)\s*(?:[:=-]|\bis\b)\s*[^;\n]+"
    r"|(?:h\.?\s*(?:no\.?|number|#)\s*[:=-]?\s*|h\.\s+|(?:house|flat|apt\.?|apartment|plot|door|room|shop)(?=\s|[:=-])\s*(?:no\.?|number|#)?\s*[:=-]?\s*)[A-Za-z0-9/-]+[A-Za-z0-9\s,/-]*"
    r"|(?:building|bldg|tower|villa|block|sector|phase|floor|street|road|rd\.?|lane|gali|colony|nagar|society|enclave|marg|layout)(?=\s|[:=-])\s*[:=-]?\s*[A-Za-z0-9][A-Za-z0-9\s,/-]*"
    r")"
)
_ADDRESS_PREFIX_RE = re.compile(r"(?i)^(?:address|addr)\s*(?:[:=-]|\bis\b)\s*")
_PLACEHOLDER_ONLY_RE = re.compile(r"^\[(?:ADDRESS|CITY|PINCODE|PHONE|EMAIL|NAME)\]$")

_ADDRESS_LABEL_STOP_PATTERN = (
    r"\b(?:landmark|near|opp\.?|opposite|behind|beside|next\s+to|in\s+front\s+of|"
    r"pin\s*code|pincode|postal(?:\s*code)?|pin\s*[:=-]|city\s*[:=-]|town\s*[:=-]|"
    r"shehar\s*[:=-]|zip\s*[:=-]|"
    r"ke\s+(?:paas|samne|saamne|piche|peeche|bagal\s+mein))"
)
# Reliable address-component label stops (do not mark boundary uncertain on their own).
_ADDRESS_LABEL_STOP_RE = re.compile(_ADDRESS_LABEL_STOP_PATTERN, re.IGNORECASE)
# Sentence boundary (fixed-width negative lookbehinds skip common address abbreviations).
_ADDRESS_SENTENCE_BREAK_RE = re.compile(
    r"(?<!\bno)(?<!\brd)(?<!\bst)(?<!\bh)(?<!\bapt)(?<!\bopp)(?<!\bdr)(?<!\bmr)(?<!\bms)\.\s+",
    re.IGNORECASE,
)
# Non-address trailing instructions, scheduling, dates, greetings, contact cues, or prose verbs.
_ADDRESS_PROSE_STOP_PATTERN = (
    r"(?:"
    r"\b\d{4}-\d{2}-\d{2}\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r"|\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b"
    r"|\b(?:please|pls|plz|kindly|deliver|delivery|redeliver|reattempt|reschedule|schedule|"
    r"bring|send|come|drop|leave|hand\s+over|before|after|between|tomorrow|today|tonight|"
    r"yesterday|morning|afternoon|evening|night|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|thank\s*you|thanks|thank|hello|hi|hey|regards|sorry|call|phone|"
    r"mobile|mob|contact|whatsapp|email|if|when|keep|tell|ask|give|ring|pay|money|cash|"
    r"cod|prepaid|cancel|return|refuse|watchman|doorbell|bell|instruction|instructions|"
    r"kal|aaj|parso|subah|shaam|sham|dopahar|bhejo|bhejiye|karo|kariye|kijiye|karna|"
    r"sampark|dhanyawad|shukriya|namaste|mein|par|pe)\b"
    r")"
)
_ADDRESS_PROSE_STOP_RE = re.compile(_ADDRESS_PROSE_STOP_PATTERN, re.IGNORECASE)
_ADDRESS_STOP_RE = re.compile(
    rf"(?:{_ADDRESS_LABEL_STOP_PATTERN}|{_ADDRESS_PROSE_STOP_PATTERN})",
    re.IGNORECASE,
)
_MAX_UNLABELLED_ADDRESS_WORDS = 8

_LABELED_CITY_RE = re.compile(
    r"(?i)\b(?:city|town|shehar)\s*[:=-]\s*([A-Za-z][A-Za-z\s]{1,50})"
)

# Conservative abuse/hostility markers -> static reason codes ONLY (never echo matched text).
_THREAT_RE = re.compile(
    r"(?i)\b(?:kill\s+you|beat\s+you|smash\s+your|police\s+case|sue\s+you|destroy\s+your|maardunga|maar\s+dunga)\b"
)
_ABUSE_RE = re.compile(
    r"(?i)\b(?:idiot|idiots|stupid|useless|scam|scammers|fraud|fraudsters|cheater|cheaters|bastard|asshole|bloody|shit|fuck|fucking|bitch|nonsense|harami|kamina|bewakoof|bakwas|ghatiya)\b"
)


class DeterministicExtractionResult(BaseModel):
    """Typed local extraction output (sensitive fields excluded from ``repr()``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pincode: str | None = Field(default=None, repr=False)
    pincode_candidates: tuple[str, ...] = Field(default=(), repr=False)
    invalid_pincode_candidates: tuple[str, ...] = Field(default=(), repr=False)
    phone_candidates: tuple[str, ...] = Field(default=(), repr=False)
    line1: str | None = Field(default=None, repr=False)
    landmark: str | None = Field(default=None, repr=False)
    city: str | None = Field(default=None, repr=False)
    city_candidates: tuple[str, ...] = Field(default=(), repr=False)
    serviceability_verified: bool = False
    abuse_detected: bool = False
    abuse_reason_code: str | None = None
    is_ambiguous: bool = False
    has_incomplete_address: bool = False
    has_uncertain_address_boundary: bool = False
    has_conflicting_values: bool = False
    ambiguity_reason_codes: tuple[str, ...] = ()


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _blank_spaces(match: re.Match[str]) -> str:
    return " " * len(match.group(0))


def _trim_segment(raw: str, max_length: int) -> str | None:
    cleaned = re.sub(r"\s+", " ", raw).strip(" ,.;:-")
    if not cleaned or _has_control_chars(cleaned) or len(cleaned) > max_length:
        return None
    return cleaned


def _extract_cities(text: str, allowlist: frozenset[str]) -> list[str]:
    found: list[str] = []
    seen_lower: set[str] = set()

    for m in _LABELED_CITY_RE.finditer(text):
        seg = m.group(1)
        stop = _ADDRESS_STOP_RE.search(seg)
        if stop:
            seg = seg[: stop.start()]
        cleaned = _trim_segment(seg, MAX_CITY_LENGTH)
        if cleaned and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            found.append(cleaned)

    # Match multi-word cities before single-word cities to avoid double hits (e.g., "new delhi" vs "delhi").
    lower_text = text.lower()
    masked_lower = lower_text
    for city in sorted(allowlist, key=len, reverse=True):
        pattern = re.compile(rf"(?<![A-Za-z]){re.escape(city)}(?![A-Za-z])")
        match = pattern.search(masked_lower)
        if match:
            canonical_lower = city.lower()
            if canonical_lower not in seen_lower:
                seen_lower.add(canonical_lower)
                found.append(text[match.start() : match.end()].strip())
            masked_lower = pattern.sub(_blank_spaces, masked_lower)

    return found


_LANDMARK_NON_VALUE_RE = re.compile(
    r"(?i)^(?:missing|needed|required|none|na|n/a|unknown|not\s+(?:available|known|sure)|nothing|pending|tbd|blank)$"
)
_PRIMARY_LINE1_START_RE = re.compile(
    r"(?i)\b(?:h\.?\s*(?:no\.?|number|#)|house|flat|apt\.?|apartment|plot|door|room|shop)\b"
)
_UNLABELED_LANDMARK_NOUN_RE = re.compile(
    r"(?i)\b(?:"
    r"hospital|clinic|medical|pharmacy|temple|mandir|mosque|masjid|church|gurudwara|"
    r"school|college|university|railway\s+station|metro\s+station|bus\s+stand|bus\s+stop|"
    r"station|metro|mall|market|bazaar|bank|atm|park|garden|petrol\s+pump|petrol\s+bunk|"
    r"chowk|circle|square|cinema|theatre|hotel|bridge|flyover|post\s+office|"
    r"police\s+station|chowki|stadium|library|museum|ashram|dargah|airport"
    r")\b"
)
_SEGMENT_LABEL_PREFIX_RE = re.compile(
    r"(?i)^(?:pin\s*code|pincode|pin|postal(?:\s*code)?|zip|city|town|shehar)\b"
)


def _extract_comma_landmark_fallback(
    text: str,
    *,
    allowlist: frozenset[str],
) -> list[str]:
    """Conservatively pick a comma-separated landmark noun only after a primary line1 segment."""
    parts = [p.strip() for p in re.split(r"[,;\n]+", text) if p.strip()]
    if len(parts) < 2:
        return []
    line1_idx = next(
        (idx for idx, part in enumerate(parts) if _PRIMARY_LINE1_START_RE.search(part)),
        None,
    )
    if line1_idx is None:
        return []

    candidates: list[str] = []
    seen_lower: set[str] = set()
    for part in parts[line1_idx + 1 :]:
        if _SEGMENT_LABEL_PREFIX_RE.match(part):
            continue
        if _ADDRESS_LABEL_STOP_RE.search(part) or _ADDRESS_PROSE_STOP_RE.search(part):
            continue
        if _SIX_DIGIT_RE.fullmatch(part) or _FIVE_DIGIT_RE.fullmatch(part):
            continue
        cleaned = _trim_segment(part, MAX_LANDMARK_LENGTH)
        if (
            not cleaned
            or len(cleaned.split()) > _MAX_UNLABELLED_ADDRESS_WORDS
            or not any(ch.isalpha() for ch in cleaned)
            or cleaned.lower() in allowlist
            or _PLACEHOLDER_ONLY_RE.fullmatch(cleaned)
            or _LANDMARK_NON_VALUE_RE.fullmatch(cleaned)
        ):
            continue
        if _UNLABELED_LANDMARK_NOUN_RE.search(cleaned) and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            candidates.append(cleaned)
    return candidates


def _extract_landmarks(
    text: str,
    *,
    allowlist: frozenset[str] | None = None,
) -> list[str]:
    found: list[str] = []
    seen_lower: set[str] = set()

    for m in _LABELED_LANDMARK_RE.finditer(text):
        seg = m.group(1)
        pin_stop = re.search(r"(?i)\b(?:pin\s*code|pincode|pin\s*:|city\s*:|town\s*:)", seg)
        if pin_stop:
            seg = seg[: pin_stop.start()]
        cleaned = _trim_segment(seg, MAX_LANDMARK_LENGTH)
        if (
            cleaned
            and not _PLACEHOLDER_ONLY_RE.fullmatch(cleaned)
            and not _LANDMARK_NON_VALUE_RE.fullmatch(cleaned)
            and cleaned.lower() not in seen_lower
        ):
            seen_lower.add(cleaned.lower())
            found.append(cleaned)

    for m in _HINGLISH_LANDMARK_RE.finditer(text):
        cleaned = _trim_segment(m.group(1), MAX_LANDMARK_LENGTH)
        if cleaned and not _PLACEHOLDER_ONLY_RE.fullmatch(cleaned) and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            found.append(cleaned)

    for m in _HINDI_LANDMARK_RE.finditer(text):
        raw_seg = m.group(1) or m.group(2) or ""
        pin_stop = re.search(r"(?:पिनकोड|पिन\s*कोड|पिन\s*:|शहर\s*:)", raw_seg)
        if pin_stop:
            raw_seg = raw_seg[: pin_stop.start()]
        cleaned = _trim_segment(raw_seg, MAX_LANDMARK_LENGTH)
        if cleaned and not _PLACEHOLDER_ONLY_RE.fullmatch(cleaned) and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            found.append(cleaned)

    if not found and allowlist is not None:
        found.extend(_extract_comma_landmark_fallback(text, allowlist=allowlist))

    return found


def _extract_addresses(
    text: str,
    *,
    allowlist: frozenset[str],
    exclude_landmarks: frozenset[str] = frozenset(),
) -> tuple[list[str], bool]:
    found: list[str] = []
    seen_lower: set[str] = set()
    uncertain_boundary = False

    for m in _LABELED_ADDRESS_RE.finditer(text):
        raw_match = m.group(1)
        is_explicit_label = bool(_ADDRESS_PREFIX_RE.match(raw_match))
        seg = _ADDRESS_PREFIX_RE.sub("", raw_match)

        # 1. Stop at sentence breaks first (preserving abbreviations like H., No., Rd., Apt.).
        sent_stop = _ADDRESS_SENTENCE_BREAK_RE.search(seg)
        if sent_stop:
            seg = seg[: sent_stop.start()]

        # 2. Stop at reliable address-component labels (landmark, near, city:, pincode, etc.).
        label_stop = _ADDRESS_LABEL_STOP_RE.search(seg)
        if label_stop:
            seg = seg[: label_stop.start()]

        # 3. Stop at non-address trailing instructions, dates, greetings, or contact prose.
        prose_stop = _ADDRESS_PROSE_STOP_RE.search(seg)
        if prose_stop:
            before_stop = seg[: prose_stop.start()]
            # Truncating without a punctuation delimiter signals an uncertain boundary.
            if not re.search(r"[,.;:\n]\s*$", before_stop):
                uncertain_boundary = True
            seg = before_stop

        # Split on comma to drop trailing pure city/pincode segments or an extracted landmark segment.
        parts = [p.strip() for p in seg.split(",") if p.strip()]
        kept: list[str] = []
        for part in parts:
            if _SIX_DIGIT_RE.fullmatch(part) or _FIVE_DIGIT_RE.fullmatch(part):
                break
            part_lower = part.lower()
            if part_lower in allowlist or (kept and part_lower in exclude_landmarks):
                break
            kept.append(part)
        # Also trim a trailing allowlisted city appended without a comma on the final kept segment
        # (e.g. "Girls UG hostel ajmer" -> "Girls UG hostel").
        if kept:
            last_seg = kept[-1]
            for city_tok in sorted(allowlist, key=len, reverse=True):
                trimmed = re.sub(
                    rf"\s+{re.escape(city_tok)}$",
                    "",
                    last_seg,
                    flags=re.IGNORECASE,
                ).strip(" ,.;:-")
                if trimmed != last_seg and trimmed and any(ch.isalpha() for ch in trimmed):
                    kept[-1] = trimmed
                    break
        candidate = ", ".join(kept) if kept else seg

        stripped = re.sub(r"\s+", " ", candidate).strip(" ,.;:-")
        if not stripped:
            if is_explicit_label:
                uncertain_boundary = True
            continue
        if _PLACEHOLDER_ONLY_RE.fullmatch(stripped):
            continue
        if _has_control_chars(stripped) or len(stripped) > MAX_LINE1_LENGTH:
            uncertain_boundary = True
            continue
        # Reject purely numeric fragments (never treat arbitrary numbers as addresses).
        if not any(ch.isalpha() for ch in stripped):
            if is_explicit_label:
                uncertain_boundary = True
            continue
        # Overlong unlabelled spans without comma delimiters have uncertain boundaries.
        if not is_explicit_label and "," not in stripped and len(stripped.split()) > _MAX_UNLABELLED_ADDRESS_WORDS:
            uncertain_boundary = True

        if stripped.lower() not in seen_lower:
            seen_lower.add(stripped.lower())
            found.append(stripped)

    return found, uncertain_boundary


def extract_deterministic_fields(
    text: str | None,
    *,
    known_cities: frozenset[str] | None = None,
) -> DeterministicExtractionResult:
    """Extract pincode, address, landmark, city, phone, and abuse cues locally.

    Never calls TMS or Gemini, never sets ``serviceability_verified=True``, and
    never treats extracted values as authorization for a business action.
    """
    if not isinstance(text, str) or not text.strip():
        return DeterministicExtractionResult(
            is_ambiguous=True,
            ambiguity_reason_codes=("empty_or_non_string",),
        )
    if _has_control_chars(text):
        return DeterministicExtractionResult(
            is_ambiguous=True,
            ambiguity_reason_codes=("control_characters_detected",),
        )

    allowlist = (
        frozenset(c.strip().lower() for c in known_cities if c.strip())
        if known_cities is not None
        else DEFAULT_KNOWN_CITIES
    )
    reasons: list[str] = []
    has_conflict = False

    # 1. Detect phone candidates FIRST and mask them before numeric scanning.
    phone_candidates: list[str] = []
    for m in _PHONE_RE.finditer(text):
        val = m.group(0).strip()
        if val not in phone_candidates:
            phone_candidates.append(val)
    work = _PHONE_RE.sub(_blank_spaces, text)

    # 2. Mask order/AWB IDs and currency amounts so they are never mistaken for pincodes.
    work = _ORDER_ID_RE.sub(_blank_spaces, work)
    work = _AMOUNT_RE.sub(_blank_spaces, work)

    # 3. Pincode candidates vs 5-digit traps (validated strictly via Phase 1/2 validate_pincode).
    valid_pins: list[str] = []
    invalid_pins: list[str] = []

    def _record_pin_candidate(raw_digits: str) -> None:
        if len(raw_digits) == 6:
            try:
                clean = validate_pincode(raw_digits)
            except ValueError:
                return
            if clean not in valid_pins:
                valid_pins.append(clean)
        elif len(raw_digits) == 5:
            if raw_digits not in invalid_pins:
                invalid_pins.append(raw_digits)

    for m in _LABELED_PINCODE_RE.finditer(work):
        raw = m.group(1)
        if len(raw) in (5, 6):
            _record_pin_candidate(raw)
        elif len(raw) >= 7 and raw not in invalid_pins:
            invalid_pins.append(raw)
    work_no_labeled_pin = _LABELED_PINCODE_RE.sub(_blank_spaces, work)

    for m in _SIX_DIGIT_RE.finditer(work_no_labeled_pin):
        _record_pin_candidate(m.group(0))
    work_no_six = _SIX_DIGIT_RE.sub(_blank_spaces, work_no_labeled_pin)

    for m in _FIVE_DIGIT_RE.finditer(work_no_six):
        _record_pin_candidate(m.group(0))

    pincode: str | None = None
    if len(valid_pins) > 1:
        has_conflict = True
        reasons.append("multiple_pincode_candidates")
    elif valid_pins and invalid_pins:
        has_conflict = True
        reasons.append("conflicting_pincode_candidates")
    elif len(valid_pins) == 1:
        pincode = valid_pins[0]
    elif invalid_pins:
        reasons.append("invalid_five_digit_pincode")

    # 4. City extraction (explicit label or curated allowlist only).
    city_candidates = _extract_cities(text, allowlist)
    city: str | None = None
    if len(city_candidates) > 1:
        has_conflict = True
        reasons.append("multiple_city_candidates")
    elif len(city_candidates) == 1:
        city = city_candidates[0]

    # 5. Landmark extraction.
    landmark_candidates = _extract_landmarks(text, allowlist=allowlist)
    landmark: str | None = None
    if len(landmark_candidates) > 1:
        has_conflict = True
        reasons.append("multiple_landmark_candidates")
    elif len(landmark_candidates) == 1:
        landmark = landmark_candidates[0]

    # 6. Address line extraction.
    address_candidates, uncertain_address_boundary = _extract_addresses(
        text,
        allowlist=allowlist,
        exclude_landmarks=frozenset(c.lower() for c in landmark_candidates),
    )
    line1: str | None = None
    if len(address_candidates) > 1:
        has_conflict = True
        reasons.append("multiple_address_candidates")
    elif len(address_candidates) == 1:
        line1 = address_candidates[0]
    if uncertain_address_boundary:
        reasons.append("uncertain_address_boundary")

    # 7. Incomplete address flag.
    any_addr_signal = bool(
        address_candidates
        or landmark_candidates
        or city_candidates
        or valid_pins
        or invalid_pins
        or uncertain_address_boundary
    )
    all_addr_present = bool(line1 and landmark and city and pincode)
    has_incomplete = any_addr_signal and not all_addr_present
    if has_incomplete:
        reasons.append("incomplete_address_details")

    # 8. Abuse / hostility cues (static reason code only — never echo customer text).
    abuse_detected = False
    abuse_code: str | None = None
    if _THREAT_RE.search(text):
        abuse_detected = True
        abuse_code = "hostile_threat_detected"
    elif _ABUSE_RE.search(text):
        abuse_detected = True
        abuse_code = "abusive_language_detected"

    is_ambiguous = bool(
        has_conflict or has_incomplete or invalid_pins or uncertain_address_boundary
    )

    return DeterministicExtractionResult(
        pincode=pincode,
        pincode_candidates=tuple(valid_pins),
        invalid_pincode_candidates=tuple(invalid_pins),
        phone_candidates=tuple(phone_candidates),
        line1=line1,
        landmark=landmark,
        city=city,
        city_candidates=tuple(city_candidates),
        serviceability_verified=False,
        abuse_detected=abuse_detected,
        abuse_reason_code=abuse_code,
        is_ambiguous=is_ambiguous,
        has_incomplete_address=has_incomplete,
        has_uncertain_address_boundary=uncertain_address_boundary,
        has_conflicting_values=has_conflict,
        ambiguity_reason_codes=tuple(reasons),
    )
