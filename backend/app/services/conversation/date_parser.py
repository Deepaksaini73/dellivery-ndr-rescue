"""Pure deterministic EN/HI/Hinglish date, slot, reschedule & info-question parser.

Phase 5.3C (Phase 1 — Persistent Conversation Engine):
    - Zero database access, zero HTTP calls, zero LLM calls, zero PII logging.
    - Uses ``Asia/Kolkata`` (IST) derived from the caller-supplied ``now_utc`` clock
      (never hardcodes today's date).
    - Detects calendar-date vs weekday mismatches (e.g., ``"monday 29 december"``
      when 29 Dec 2026 is Tuesday) so callers clarify instead of silently guessing.
    - Handles common typos observed in real localhost testing
      (``tommro``, ``moring``, ``rechdhule``, ``confiram``, ``sift``).
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.services.tms.write_models import IST_TZ

SlotLiteral = Literal["morning", "afternoon", "evening"]
InfoQuestionKind = Literal["product", "name", "language", "details", "capabilities", "pincode_availability"]

_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1, "जनवरी": 1,
    "feb": 2, "february": 2, "फरवरी": 2,
    "mar": 3, "march": 3, "मार्च": 3,
    "apr": 4, "april": 4, "अप्रैल": 4,
    "may": 5, "मई": 5,
    "jun": 6, "june": 6, "जून": 6,
    "jul": 7, "july": 7, "जुलाई": 7,
    "aug": 8, "august": 8, "अगस्त": 8,
    "sep": 9, "sept": 9, "september": 9, "सितंबर": 9,
    "oct": 10, "october": 10, "अक्टूबर": 10,
    "nov": 11, "november": 11, "नवंबर": 11,
    "dec": 12, "december": 12, "दिसंबर": 12,
}

_WEEKDAY_MAP: dict[str, int] = {
    "monday": 0, "mon": 0, "somwar": 0, "somvaar": 0, "सोमवार": 0,
    "tuesday": 1, "tue": 1, "tues": 1, "mangalwar": 1, "mangalvaar": 1, "मंगलवार": 1,
    "wednesday": 2, "wed": 2, "budhwar": 2, "budhvaar": 2, "बुधवार": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "guruwar": 3, "guruvaar": 3, "गुरुवार": 3,
    "friday": 4, "fri": 4, "shukrawar": 4, "shukravaar": 4, "शुक्रवार": 4,
    "saturday": 5, "sat": 5, "shaniwar": 5, "shanivaar": 5, "शनिवार": 5,
    "sunday": 6, "sun": 6, "ravivar": 6, "raviwar": 6, "itwaar": 6, "itwar": 6, "रविवार": 6,
}
_WEEKDAY_NAMES: tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

_NUMBER_WORDS: dict[str, int] = {
    "one": 1, "ek": 1, "1": 1,
    "two": 2, "do": 2, "2": 2,
    "three": 3, "teen": 3, "3": 3,
    "four": 4, "char": 4, "chaar": 4, "4": 4,
    "five": 5, "paanch": 5, "panch": 5, "5": 5,
    "six": 6, "chhe": 6, "6": 6,
    "seven": 7, "saat": 7, "7": 7,
}

# --- Slot patterns (typo-tolerant) ---
_MORNING_RE = re.compile(
    r"(?i)(?:\b(?:morning|moring|mornig|morng|mrng|morn|subah|subh|suba|svera|savera|savere)\b|सुबह|सवेरे)"
)
_AFTERNOON_RE = re.compile(
    r"(?i)(?:\b(?:afternoon|afternon|aftrnoon|aftnoon|dopahar|dopaher|dopher|duphar)\b|दोपहर)"
)
_EVENING_RE = re.compile(
    r"(?i)(?:\b(?:evening|evning|evng|eve|shaam|sham|shyam)\b|शाम)"
)

# --- Relative date patterns ---
_NEXT_DAY_FOLLOWUP_RE = re.compile(
    r"(?i)(?:\b(?:usse\s+agle\s+din|uske\s+agle\s+din|agle\s+din|agla\s+din|next\s+day|the\s+day\s+after|day\s+after\s+that)\b|उससे\s+अगले\s+दिन|उसके\s+अगले\s+दिन|अगले\s+दिन)"
)
_AFTER_N_DAYS_RE = re.compile(
    r"(?i)\b(?:after\s+(\d+|one|two|three|four|five|six|seven)\s+days?|(\d+|one|two|three|four|five|six|seven)\s+days?\s+(?:later|from\s+now)|(\d+|ek|do|teen|char|chaar|paanch|panch)\s+din\s+(?:baad|bad|ke\s+baad|ke\s+bad))\b"
)
_PARSO_RE = re.compile(
    r"(?i)(?:\b(?:day\s+after\s+tomorrow|day\s+after\s+tommro|parso|parson|parsoon)\b|परसों)"
)
_TOMORROW_RE = re.compile(
    r"(?i)(?:\b(?:tomorrow|tommorrow|tommorow|tomorow|tommro|tommrw|tmrw|tmr|kal)\b|कल)"
)
_TODAY_RE = re.compile(r"(?i)(?:\b(?:today|tonight|aaj|aj)\b|आज)")

# --- Explicit calendar dates ---
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_MONTH_ALT = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_DAY_MONTH_RE = re.compile(
    rf"(?i)\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_ALT})\b"
)
_MONTH_DAY_RE = re.compile(
    rf"(?i)\b({_MONTH_ALT})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b"
)
_DAY_KO_RE = re.compile(
    r"(?i)(?:\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:ko|tareekh|tarikh|date)\b|(\d{1,2})\s+तारीख)"
)

_WEEKDAY_ALT = "|".join(sorted(_WEEKDAY_MAP.keys(), key=len, reverse=True))
_WEEKDAY_RE = re.compile(rf"(?i)(?<!\w)(?:next\s+|this\s+|coming\s+)?({_WEEKDAY_ALT})(?!\w)")

# --- Reschedule / timing intent cue (typo-tolerant) ---
_RESCHEDULE_CUE_RE = re.compile(
    r"(?i)\b(?:"
    r"resched\w*|reshd\w*|rechdh?\w*|reattempt|redeliver\w*|re-?schedule|re-?attempt|"
    r"timing\s*(?:change|badl\w*)?|time\s*(?:change|badl\w*|shift|sift)|"
    r"badl(?:w?ani|na|wa|o|a)|change\s+(?:the\s+)?(?:time|timing|date|slot|delivery)|"
    r"delivery\s+date|date\s+(?:change|badl\w*)|slot\s+(?:change|badl\w*)|"
    r"(?:shift|sift)\s+(?:my\s+)?(?:product|order|parcel|delivery)|"
    r"deliver\s+(?:it\s+|my\s+(?:order|parcel|product)\s+)?(?:later|tomorrow|tommro|kal|parso|on|this|next|after|today|evening|morning|afternoon)|"
    r"want\s+(?:my\s+)?(?:product|order|parcel)\s+(?:tomorrow|tommro|kal|parso|on|next|this|after|today)|"
    r"(?:mera|meri|my)\s+(?:product|order|parcel)\s+(?:tomorrow|tommro|kal|parso|on|next|this|after|today|subah|subh|shaam|evening|morning|afternoon)"
    r")\b"
)

# --- Explicit non-reschedule intent cues (avoid hijacking STOP / address / prepaid / RTO / abuse / human) ---
_PREPAID_CUE_RE = re.compile(
    r"(?i)\b(?:prepaid|pay\s*online|online\s*pay(?:ment)?|pay(?:e?m|me)nt\s*link|upi(?:\s*link|\s*pay(?:ment)?)?|cod\s+to\s+prepaid|card\s+pay(?:ment)?)\b"
)
_ADDRESS_CUE_RE = re.compile(
    r"(?i)\b(?:(?:update|change|edit|fix|modify|correct|badal\w*)\s+(?:my\s+|the\s+|mera\s+|apna\s+)?(?:delivery\s+)?(?:address|addresh|addres|adress|addrss)|new\s+(?:address|addresh|adress)|wrong\s+(?:address|addresh|adress)|galat\s+(?:address|addresh|adress)|(?:address|addresh|addres|adress|addrss)\s+(?:update|change|edit|fix|modify|badl\w*|galat)|(?:mera|apna|my)\s+(?:address|addresh|addres|adress|addrss)\b.{0,30}\b(?:change|update|edit|fix|modify|badl\w*))\b"
)
_HUMAN_REQUEST_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:talk|speak|connect|transfer|route|escalate|arrange)\s+(?:to\s+|with\s+)?(?:a\s+|the\s+|an?\s+)?(?:human|real\s+person|agent|specialist|representative|support|executive|operator|manager)\b|"
    r"\b(?:need|want)\s+(?:a\s+|the\s+|to\s+talk\s+(?:to\s+)?(?:a\s+|the\s+)?)?(?:human|real\s+person|agent|customer\s+care|live\s+agent|human\s+support|operator)\b|"
    r"\b(?:human\s+agent|live\s+agent|customer\s+care|real\s+person|call\s+me\s+back|human\s+please|please\s+arrange\s+(?:a\s+|the\s+)?human)\b|"
    r"\b(?:agent|insaan|insan|team|executive|kisi)\s+se\s+baat\b|"
    r"इंसान\s+से\s+बात|एजेंट\s+से\s+बात|कस्टमर\s+केयर"
    r")"
)
_NON_RESCHEDULE_INTENT_RE = re.compile(
    r"(?i)\b(?:"
    r"address|addresh|addres|adress|addrss|pincode|pinode|pincod|pin\s*code|landmark|flat|house\s*no|"
    r"prepaid|pay\s*online|payment\s*link|upi|"
    r"cancel|rto|return|refuse|never\s+ordered|"
    r"discount|refund|coupon|cashback|free\s+delivery|"
    r"stop|unsubscribe|opt[\s-]?out|"
    r"talk\s+(?:to\s+|the\s+)?(?:a\s+)?human|human\s+agent|customer\s+care|operator|real\s+person"
    r")\b"
)

# --- Safe verified info questions ---
_Q_PINCODE_LIST_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:which|what|list(?:\s+of)?|show|tell|give|konse|konshe|kaunse|kaun\s*sa|kaun\s*se|kon\s*sa|kon\s*se|kis|kahan)\b.{0,30}\b(?:pin\s*codes?|pincodes?|pinodes?|pincods?)\b.{0,25}\b(?:available|avalible|availble|avaiable|serviceable|servicible|work|works|working|valid|allowed|chal(?:ega|enge|ta|ti)?|hai|h|hain)\b"
    r"|\b(?:available|avalible|availble|serviceable|servicible)\s+(?:pin\s*codes?|pincodes?|pinodes?|pincods?)(?:\s+list)?\b"
    r"|\b(?:pin\s*codes?|pincodes?|pinodes?|pincods?)\s+(?:list|kaun\s*se|konse|konshe|kaunse|available|avalible|serviceable)\b"
    r"|(?:कौन[\s-]*से|कौन[\s-]*सा)\s*(?:पिन\s*कोड|पिनकोड).{0,20}(?:उपलब्ध|सेवा|सही|हैं|है)"
    r")"
)
_Q_CAPABILITIES_RE = re.compile(
    r"(?i)\b(?:(?:what|waht|wht)\s+(?:things?\s+)?(?:you\s+can|can\s+you|do\s+you|you\s+do)|how\s+can\s+you\s+help|kya\s+kar\s+sakte\s+ho|options?)\b"
)
_Q_NAME_RE = re.compile(
    r"(?i)\b(?:what(?:'s|\s+is)?\s+my\s+name|who\s+am\s+i|mera\s+naam\s+kya)\b"
)
_Q_LANGUAGE_RE = re.compile(
    r"(?i)\b(?:what(?:'s|\s+is)?\s+my\s+language|tell\s+me\s+my\s+language|which\s+language|meri\s+language\s+kya|bhasha\s+kya)\b"
)
_Q_PRODUCT_RE = re.compile(
    r"(?i)\b(?:what(?:'s|\s+is)?\s+my\s+(?:product|item|order)|tell\s+me\s+about\s+my\s+(?:product|item|order)|mera\s+(?:product|order|item)\s+kya|product\s+(?:details?|info|name)|order\s+details?)\b"
)
_Q_DETAILS_RE = re.compile(
    r"(?i)\b(?:what\s+delivery\s+details|my\s+delivery\s+details|what\s+do\s+you\s+know|delivery\s+info|details?\s+batao|mera\s+address\s+kya|my\s+address)\b"
)

_SLOT_CONFIRM_CUE_RE = re.compile(
    r"(?i)(?:\b(?:confirm|confiram|confrim|ok|okk|okay|thik|theek|kar\s*do|kardo|karo|haan|han|yes|please|pls|plz|phir)\b|कर\s*दो|कन्फर्म|ठीक)"
)


class ParsedDeliveryTurn(BaseModel):
    """Structured deterministic extraction of date, slot, reschedule cue & info question."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    date_iso: str | None = None
    slot: SlotLiteral | None = None
    has_reschedule_cue: bool = False
    is_date_or_slot_reply: bool = False
    has_day_date_mismatch: bool = False
    stated_weekday: str | None = None
    actual_weekday: str | None = None
    mismatch_date_iso: str | None = None
    date_ambiguous: bool = False
    info_question_kind: InfoQuestionKind | None = None
    requests_human: bool = False
    has_prepaid_cue: bool = False
    has_address_cue: bool = False
    explicit_other_intent: bool = False


def _resolve_day_month(day: int, month: int, today_ist: date) -> date | None:
    """Resolve day/month to the closest upcoming calendar year relative to ``today_ist``."""
    for year in (today_ist.year, today_ist.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        delta = (candidate - today_ist).days
        if -7 <= delta <= 350:
            return candidate
    try:
        return date(today_ist.year, month, day)
    except ValueError:
        return None


def _resolve_day_only(day: int, today_ist: date) -> date | None:
    """Resolve ``"28 ko"`` to this month or next month when valid."""
    if not (1 <= day <= 31):
        return None
    for month_offset in (0, 1):
        year = today_ist.year + ((today_ist.month - 1 + month_offset) // 12)
        month = ((today_ist.month - 1 + month_offset) % 12) + 1
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        delta = (candidate - today_ist).days
        if -3 <= delta <= 35:
            return candidate
    return None


def _resolve_next_weekday(target_wd: int, today_ist: date) -> date:
    """Return nearest upcoming date matching ``target_wd`` (today..+6 days)."""
    delta = (target_wd - today_ist.weekday()) % 7
    return today_ist + timedelta(days=delta)


def _extract_slot(text: str) -> SlotLiteral | None:
    found: list[SlotLiteral] = []
    if _MORNING_RE.search(text):
        found.append("morning")
    if _AFTERNOON_RE.search(text):
        found.append("afternoon")
    if _EVENING_RE.search(text):
        found.append("evening")
    # Fail closed (None) if contradictory slots appear in one turn.
    return found[0] if len(found) == 1 else None


def classify_info_question(text: str) -> InfoQuestionKind | None:
    """Detect factual customer questions answerable strictly from verified DB/TMS context."""
    cleaned = text.strip()
    if not cleaned:
        return None
    if _Q_CAPABILITIES_RE.search(cleaned):
        return "capabilities"
    if _Q_PINCODE_LIST_RE.search(cleaned) and not re.search(r"\b\d{5,6}\b", cleaned):
        return "pincode_availability"
    if _Q_NAME_RE.search(cleaned):
        return "name"
    if _Q_LANGUAGE_RE.search(cleaned):
        return "language"
    if _Q_PRODUCT_RE.search(cleaned):
        return "product"
    if _Q_DETAILS_RE.search(cleaned):
        return "details"
    return None


def parse_delivery_turn(
    raw_text: str | None,
    *,
    now_utc: datetime,
    last_rejected_date_iso: str | None = None,
) -> ParsedDeliveryTurn:
    """Parse date, slot, day/date mismatch, reschedule cue, and info questions deterministically."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return ParsedDeliveryTurn()

    text = raw_text.strip()
    current_utc = now_utc if now_utc.tzinfo is not None else now_utc.replace(tzinfo=timezone.utc)
    today_ist = current_utc.astimezone(IST_TZ).date()

    info_kind = classify_info_question(text)
    requests_human = bool(_HUMAN_REQUEST_RE.search(text))
    has_prepaid_cue = bool(_PREPAID_CUE_RE.search(text))
    has_address_cue = bool(_ADDRESS_CUE_RE.search(text))
    explicit_other = bool(_NON_RESCHEDULE_INTENT_RE.search(text)) or requests_human or has_prepaid_cue or has_address_cue
    slot = _extract_slot(text)
    has_reschedule_cue = bool(_RESCHEDULE_CUE_RE.search(text))

    # Detect explicit weekday (e.g., "monday", "tuesday", "sunday").
    wd_match = _WEEKDAY_RE.search(text)
    stated_wd_idx: int | None = None
    stated_wd_name: str | None = None
    if wd_match:
        key = wd_match.group(1).lower()
        if key in _WEEKDAY_MAP:
            stated_wd_idx = _WEEKDAY_MAP[key]
            stated_wd_name = _WEEKDAY_NAMES[stated_wd_idx]

    # Detect explicit or relative date (priority: ISO -> day+month -> month+day -> relative -> day_ko -> weekday).
    explicit_or_rel_date: date | None = None
    date_ambiguous = False

    iso_m = _ISO_DATE_RE.search(text)
    dm_m = _DAY_MONTH_RE.search(text) if not iso_m else None
    md_m = _MONTH_DAY_RE.search(text) if not (iso_m or dm_m) else None

    if iso_m:
        try:
            explicit_or_rel_date = date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        except ValueError:
            date_ambiguous = True
    elif dm_m:
        day_val = int(dm_m.group(1))
        month_val = _MONTH_MAP.get(dm_m.group(2).lower())
        if month_val is not None:
            resolved = _resolve_day_month(day_val, month_val, today_ist)
            if resolved is None:
                date_ambiguous = True
            else:
                explicit_or_rel_date = resolved
    elif md_m:
        month_val = _MONTH_MAP.get(md_m.group(1).lower())
        day_val = int(md_m.group(2))
        if month_val is not None:
            resolved = _resolve_day_month(day_val, month_val, today_ist)
            if resolved is None:
                date_ambiguous = True
            else:
                explicit_or_rel_date = resolved
    elif _NEXT_DAY_FOLLOWUP_RE.search(text):
        if last_rejected_date_iso:
            try:
                explicit_or_rel_date = date.fromisoformat(last_rejected_date_iso) + timedelta(days=1)
            except ValueError:
                explicit_or_rel_date = today_ist + timedelta(days=1)
        else:
            explicit_or_rel_date = today_ist + timedelta(days=1)
    elif (n_m := _AFTER_N_DAYS_RE.search(text)) is not None:
        raw_num = (n_m.group(1) or n_m.group(2) or n_m.group(3) or "").lower()
        n_days = _NUMBER_WORDS.get(raw_num)
        if n_days is None and raw_num.isdigit():
            n_days = int(raw_num)
        if n_days is not None and 0 <= n_days <= 30:
            explicit_or_rel_date = today_ist + timedelta(days=n_days)
        else:
            date_ambiguous = True
    elif _PARSO_RE.search(text):
        explicit_or_rel_date = today_ist + timedelta(days=2)
    elif _TOMORROW_RE.search(text):
        explicit_or_rel_date = today_ist + timedelta(days=1)
    elif _TODAY_RE.search(text):
        explicit_or_rel_date = today_ist
    elif (dk_m := _DAY_KO_RE.search(text)) is not None:
        raw_day = dk_m.group(1) or dk_m.group(2)
        if raw_day and raw_day.isdigit():
            resolved = _resolve_day_only(int(raw_day), today_ist)
            if resolved is None:
                date_ambiguous = True
            else:
                explicit_or_rel_date = resolved

    # Validate weekday vs explicit/relative date consistency!
    has_day_date_mismatch = False
    actual_wd_name: str | None = None
    mismatch_date_iso: str | None = None
    chosen_date: date | None = explicit_or_rel_date

    if explicit_or_rel_date is not None and stated_wd_idx is not None:
        if explicit_or_rel_date.weekday() != stated_wd_idx:
            has_day_date_mismatch = True
            actual_wd_name = _WEEKDAY_NAMES[explicit_or_rel_date.weekday()]
            mismatch_date_iso = explicit_or_rel_date.isoformat()
            chosen_date = None
    elif explicit_or_rel_date is None and stated_wd_idx is not None:
        chosen_date = _resolve_next_weekday(stated_wd_idx, today_ist)

    # Note: treat standalone date/slot/confirm turns as date_or_slot replies when in RESCHEDULE workflow.
    is_date_or_slot_reply = (
        chosen_date is not None
        or slot is not None
        or has_day_date_mismatch
        or date_ambiguous
        or bool(_SLOT_CONFIRM_CUE_RE.search(text))
    )

    return ParsedDeliveryTurn(
        date_iso=chosen_date.isoformat() if chosen_date is not None else None,
        slot=slot,
        has_reschedule_cue=has_reschedule_cue,
        is_date_or_slot_reply=is_date_or_slot_reply,
        has_day_date_mismatch=has_day_date_mismatch,
        stated_weekday=stated_wd_name,
        actual_weekday=actual_wd_name,
        mismatch_date_iso=mismatch_date_iso,
        date_ambiguous=date_ambiguous,
        info_question_kind=info_kind,
        requests_human=requests_human,
        has_prepaid_cue=has_prepaid_cue,
        has_address_cue=has_address_cue,
        explicit_other_intent=explicit_other,
    )
