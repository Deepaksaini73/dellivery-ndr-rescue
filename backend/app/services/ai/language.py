"""Conservative per-turn language detector (Phase 3.2 Checkpoint A).

Design & safety guarantees:
    - Detects strictly from the current turn text — NEVER infers language from
      city, customer name, or shipment metadata.
    - Hindi (Devanagari) and Hinglish (curated Latin markers) + conservative
      English heuristics are supported.
    - Tamil Unicode (``U+0B80–U+0BFF``), Romanized Tamil markers, unsupported
      non-Latin scripts, empty/non-lexical, very short, and ambiguous mixed
      inputs ALWAYS return ``fail_closed=True`` and ``is_ambiguous=True``.
    - Does NOT replace or weaken Phase 2 ``classify_stop_intent()``.
    - Zero logging of raw customer text.
"""

from __future__ import annotations

import re
import unicodedata

from app.services.ai.contracts import DetectedLanguage, LanguageDetectionResult

_LATIN_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")


def _classify_scripts(text: str) -> tuple[int, int, int, int]:
    """Count (tamil, devanagari, unsupported, ascii_latin) letters & combining marks.

    Using ``unicodedata.category()`` guarantees that ANY Unicode script outside
    ASCII Latin, Devanagari (Hindi), and Tamil (e.g., Greek, Hebrew, Thai,
    Myanmar, Bengali, Telugu, Arabic, Cyrillic, CJK, Georgian, Armenian, etc.)
    is caught and fails closed even when mixed with English/Latin text.
    """
    tamil = 0
    devanagari = 0
    unsupported = 0
    ascii_latin = 0
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] not in ("L", "M"):
            continue
        code = ord(ch)
        if 0x0B80 <= code <= 0x0BFF:
            tamil += 1
        elif 0x0900 <= code <= 0x097F:
            devanagari += 1
        elif (0x41 <= code <= 0x5A) or (0x61 <= code <= 0x7A):
            ascii_latin += 1
        else:
            unsupported += 1
    return tamil, devanagari, unsupported, ascii_latin

# Curated Romanized Tamil markers -> conservatively classified as TA + fail_closed=True.
_ROMANIZED_TAMIL_MARKERS: frozenset[str] = frozenset(
    {
        "vanakkam",
        "vendaam",
        "vendam",
        "venam",
        "anuppunga",
        "anuppu",
        "kudunga",
        "kodunga",
        "naalaiku",
        "nalaiku",
        "naalai",
        "inniku",
        "iniku",
        "seri",
        "illai",
        "illa",
        "mudiyadhu",
        "mudiyathu",
        "varala",
        "veetla",
        "veedu",
        "irukku",
        "iruku",
        "unga",
        "ungal",
        "yenna",
        "enna",
        "thaanga",
        "pogum",
        "podhum",
        "panren",
        "pannunga",
        "sollunga",
    }
)

# Unambiguous Hinglish lexical markers (deliberately excludes English words like "do", "pass", "de", "na").
_HINGLISH_MARKERS: frozenset[str] = frozenset(
    {
        "kal",
        "aaj",
        "parso",
        "subah",
        "shaam",
        "sham",
        "dopahar",
        "bhejo",
        "bhejiye",
        "bhej",
        "bhejna",
        "karo",
        "kariye",
        "kijiye",
        "karna",
        "nahi",
        "nhi",
        "mat",
        "mera",
        "mere",
        "meri",
        "mujhe",
        "mujhko",
        "aap",
        "aapka",
        "aapke",
        "aapki",
        "ghar",
        "gali",
        "paas",
        "samne",
        "piche",
        "peeche",
        "paisa",
        "paise",
        "abhi",
        "baad",
        "chahiye",
        "chaiye",
        "lena",
        "dunga",
        "dungi",
        "hoga",
        "hogi",
        "hoon",
        "hun",
        "hai",
        "hain",
        "kya",
        "kyu",
        "kyon",
        "band",
        "ruko",
        "bhaiya",
        "bhai",
        "wala",
        "wali",
        "batao",
        "btao",
        "thik",
        "theek",
        "haan",
        "han",
        "yaar",
        "sirf",
        "pehle",
        "wapas",
        "laao",
        "lao",
        "mila",
        "milega",
        "rakh",
        "rakho",
        "baje",
        "ghante",
        "raat",
        "idhar",
        "udhar",
        "sampark",
        "dijiye",
        "mangaya",
        "mangwaya",
        "mangwaaya",
        "ke",
        "ka",
        "ki",
        "ko",
        "se",
        "mein",
    }
)

# Common English words (with domain vocabulary) for conservative English classification.
_ENGLISH_MARKERS: frozenset[str] = frozenset(
    {
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "am",
        "i",
        "you",
        "your",
        "my",
        "me",
        "we",
        "us",
        "it",
        "this",
        "that",
        "please",
        "pls",
        "plz",
        "can",
        "could",
        "would",
        "will",
        "shall",
        "have",
        "has",
        "had",
        "not",
        "dont",
        "don't",
        "do",
        "does",
        "did",
        "send",
        "come",
        "bring",
        "deliver",
        "delivery",
        "delivered",
        "reattempt",
        "reschedule",
        "schedule",
        "tomorrow",
        "today",
        "morning",
        "afternoon",
        "evening",
        "night",
        "later",
        "slot",
        "date",
        "address",
        "house",
        "flat",
        "apartment",
        "road",
        "street",
        "lane",
        "near",
        "opposite",
        "landmark",
        "pincode",
        "city",
        "prepaid",
        "pay",
        "payment",
        "link",
        "online",
        "cash",
        "cod",
        "ready",
        "available",
        "unavailable",
        "order",
        "ordered",
        "parcel",
        "package",
        "shipment",
        "item",
        "never",
        "wrong",
        "refuse",
        "refused",
        "cancel",
        "return",
        "rto",
        "refund",
        "discount",
        "free",
        "stop",
        "unsubscribe",
        "messages",
        "message",
        "call",
        "contact",
        "thank",
        "thanks",
        "hello",
        "sorry",
        "help",
        "agent",
        "human",
        "at",
        "in",
        "on",
        "to",
        "for",
        "from",
        "with",
        "of",
        "and",
        "or",
        "not",
    }
)


def _fail_closed_result(
    language: DetectedLanguage,
    reason_code: str,
    *,
    confidence: float = 0.0,
    is_mixed: bool = False,
) -> LanguageDetectionResult:
    return LanguageDetectionResult(
        language=language,
        confidence=confidence,
        is_ambiguous=True,
        is_mixed=is_mixed,
        fail_closed=True,
        reason_code=reason_code,
    )


def detect_language(text: str | None) -> LanguageDetectionResult:
    """Detect language conservatively from the current turn text alone.

    Safety invariants:
        - Tamil Unicode & Romanized Tamil always return ``fail_closed=True``.
        - Unsupported non-Latin scripts always return ``fail_closed=True``.
        - Empty, numeric-only, very short, or ambiguous mixed inputs always
          return ``is_ambiguous=True`` and ``fail_closed=True``.
    """
    if not isinstance(text, str):
        return _fail_closed_result(DetectedLanguage.UNKNOWN, "empty_or_non_string")

    cleaned = text.strip()
    if not cleaned:
        return _fail_closed_result(DetectedLanguage.UNKNOWN, "empty_or_whitespace")

    tamil_chars, devanagari_chars, unsupported_chars, latin_chars = _classify_scripts(cleaned)
    latin_words = [w.lower() for w in _LATIN_WORD_RE.findall(cleaned)]
    total_alpha = tamil_chars + devanagari_chars + unsupported_chars + latin_chars

    if total_alpha == 0:
        return _fail_closed_result(DetectedLanguage.UNKNOWN, "non_lexical_text")

    # 1. Tamil Unicode -> conservatively fail closed (no unverified Tamil understanding claim).
    if tamil_chars > 0:
        is_mixed = (devanagari_chars + unsupported_chars + latin_chars) > 0
        ratio = round(tamil_chars / total_alpha, 2)
        return _fail_closed_result(
            DetectedLanguage.TA,
            "tamil_script_mixed" if is_mixed else "tamil_script_detected",
            confidence=min(1.0, max(0.5, ratio)),
            is_mixed=is_mixed,
        )

    # 2. Other unsupported non-Latin scripts -> fail closed.
    if unsupported_chars > 0:
        return _fail_closed_result(
            DetectedLanguage.UNKNOWN,
            "unsupported_script_detected",
            confidence=0.0,
            is_mixed=(devanagari_chars + latin_chars) > 0,
        )

    # 3. Devanagari (Hindi) script.
    if devanagari_chars > 0:
        dev_ratio = devanagari_chars / total_alpha
        is_mixed = latin_chars > 0
        if dev_ratio < 0.4:
            return _fail_closed_result(
                DetectedLanguage.HI,
                "mixed_script_ambiguous",
                confidence=round(dev_ratio, 2),
                is_mixed=True,
            )
        confidence = 0.8 if is_mixed else 0.95
        return LanguageDetectionResult(
            language=DetectedLanguage.HI,
            confidence=confidence,
            is_ambiguous=False,
            is_mixed=is_mixed,
            fail_closed=False,
            reason_code="hindi_devanagari_mixed_latin" if is_mixed else "hindi_devanagari_detected",
        )

    # 4. Latin-script analysis: check Romanized Tamil FIRST (fail closed!).
    if not latin_words:
        return _fail_closed_result(DetectedLanguage.UNKNOWN, "non_lexical_text")

    ta_hits = sum(1 for w in latin_words if w in _ROMANIZED_TAMIL_MARKERS)
    hi_hits = sum(1 for w in latin_words if w in _HINGLISH_MARKERS)
    en_hits = sum(1 for w in latin_words if w in _ENGLISH_MARKERS)

    if ta_hits > 0:
        is_mixed = (hi_hits + en_hits) > 0 or len(latin_words) > ta_hits
        return _fail_closed_result(
            DetectedLanguage.TA,
            "romanized_tamil_detected",
            confidence=0.6 if ta_hits >= 2 else 0.45,
            is_mixed=is_mixed,
        )

    # 5. Hinglish detection (curated unambiguous lexical markers).
    if hi_hits > 0:
        # Very short single-token text (e.g. just "kal") stays flagged ambiguous if only 1 word total.
        if len(latin_words) == 1:
            return _fail_closed_result(
                DetectedLanguage.HINGLISH,
                "short_hinglish_ambiguous",
                confidence=0.5,
                is_mixed=False,
            )
        is_mixed = en_hits > 0
        ratio = hi_hits / len(latin_words)
        confidence = min(0.92, round(0.65 + 0.25 * min(1.0, ratio * 2), 2))
        return LanguageDetectionResult(
            language=DetectedLanguage.HINGLISH,
            confidence=confidence,
            is_ambiguous=False,
            is_mixed=is_mixed,
            fail_closed=False,
            reason_code="hinglish_markers_detected",
        )

    # 6. Conservative English detection.
    if len(latin_words) == 1:
        # Single-word Latin replies (e.g. "ok", "yes", "stop", "hi") stay ambiguous here.
        return _fail_closed_result(
            DetectedLanguage.UNKNOWN,
            "too_short_or_ambiguous",
            confidence=0.35,
            is_mixed=False,
        )

    en_ratio = en_hits / len(latin_words)
    if en_hits >= 2 and en_ratio >= 0.35:
        confidence = min(0.95, round(0.65 + 0.3 * en_ratio, 2))
        return LanguageDetectionResult(
            language=DetectedLanguage.EN,
            confidence=confidence,
            is_ambiguous=False,
            is_mixed=False,
            fail_closed=False,
            reason_code="english_heuristics_detected",
        )

    return _fail_closed_result(
        DetectedLanguage.UNKNOWN,
        "ambiguous_latin_text",
        confidence=0.2,
        is_mixed=False,
    )
