"""Deterministic multilingual outbound safety & no-promise guard (Phase 3.3).

Applied BOTH when generating outbound messages AND immediately before dispatch
(never relying only on generation-time checks!).

Supported languages: English (``en``), Hindi (``hi`` / Devanagari), Hinglish,
and Tamil (``ta`` / Tamil script).

Honest limitation:
    Deterministic clause/regex validation is a conservative fail-closed backstop,
    NOT a mathematical guarantee that every possible natural-language paraphrase
    of a banned promise will be detected. Primary safety relies on deterministic
    templates (zero free-form LLM text sent directly to customers). Zero LLM
    calls are made inside this guard.

Blocks:
    - Promising discounts, refunds, cashback, coupons, compensation, or free
      delivery across EN, HI, Hinglish, and TA (while preserving legitimate
      explicit decline statements per clause).
    - Exact courier arrival time guarantees across EN, HI, Hinglish, and TA.
    - Fabricated or unverified payment URLs / serviceability claims.
    - Unverified TMS success claims (reattempt/address/RTO/prepaid/opt-out)
      across EN, HI, Hinglish, and TA.
    - Unsupported Unicode scripts in automated replies (fail closed).
    - Sending after STOP suppression or human takeover.
    - Raw customer PII (phone numbers, emails) echoed in automated replies.
"""

from __future__ import annotations

import re
import unicodedata

from pydantic import BaseModel, ConfigDict

from app.models.enums import ConversationOwner, ConversationStateCode, MessagePurpose
from app.services.rules.models import PromiseClaimType, PromiseEvidence
from app.services.rules.policy import evaluate_promise_guard

# Split on sentence boundaries and coordinating/contrastive/concessive conjunctions
# so a negation in one subclause NEVER exempts a separate promise in another.
# Note: avoid splitting on `:` before `//` (URLs) and avoid `\b` after Indic
# combining marks/viramas where Python regex word boundaries misfire.
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:"
    r"[.!?;।|\n—–]+"
    r"|:(?!//)"
    r"|\s*&\s*"
    r"|(?:,\s*|\s+)(?:"
    r"(?:but|however|though|although|whereas|while|yet|still|and|instead|lekin|aur|par|magar|phir\s+bhi|tatha|evam)\b"
    r"|(?:लेकिन|और|पर|परंतु|परन्तु|मगर|तथा|एवं|किंतु|किन्तु|फिर\s+भी|ஆனால்|மற்றும்|இருந்தாலும்|எனினும்|அத்துடன்)(?=\s|[,.;:!?।|]|$)"
    r")"
    r")",
    re.IGNORECASE,
)

# Direct prefix negation immediately before an English promise/guarantee trigger.
_DIRECT_EN_PREFIX_NEG_RE = re.compile(
    r"(?i)\b(?:cannot|can't|cant|unable\s+to|will\s+not|won't|wont|do\s+not|don't|dont|not\s+able\s+to|never)\s+$"
)

# Inline English negation directly modifying the matched guarantee/promise token
# (e.g. "refund is not guaranteed"). Only allowed when no affirmative verb appears.
_DIRECT_EN_INLINE_NEG_RE = re.compile(
    r"(?i)\b(?:is|are|was|were)\s+not\s+(?:guaranteed|assured|confirmed|approved|promised)\b"
    r"|\bnot\s+(?:guaranteed|assured|confirmed|approved|promised)\b"
)
_EN_AFFIRMATIVE_PROMISE_VERB_RE = re.compile(
    r"(?i)\b(?:we|i|you)\s+(?:will|can|shall)\b|\b(?:will\s+be\s+(?:issued|given|sent)|definitely|100%)\b"
)

# Direct trailing negation immediately after the matched Hinglish/HI/TA promise token.
_DIRECT_HINGLISH_TRAILING_NEG_RE = re.compile(
    r"(?i)^\s+(?:nahi|nahin)\s+(?:kar|de)\s+(?:sakta|sakti|sakte)\b"
)
_DIRECT_HI_TRAILING_NEG_RE = re.compile(r"^\s*नहीं\s+(?:कर|दे)\s+सक(?:ता|ती|ते)")
_DIRECT_TA_TRAILING_NEG_RE = re.compile(r"^(?:யளிக்க|ப்ப|க்க)?\s*முடியாது")

_HINGLISH_TRAILING_PROMISE_TOKEN_RE = re.compile(r"(?i)\b(?:promise|guarantee|vaada|wada|offer)$")
_HI_TRAILING_PROMISE_TOKEN_RE = re.compile(r"(?:वादा|गारंटी)$")
_TA_TRAILING_PROMISE_TOKEN_RE = re.compile(r"உறுதி$")

# Affirmative delivery/payout verbs that must never be exempted by a nearby decline.
_NON_EN_AFFIRMATIVE_VERB_RE = re.compile(
    r"(?i)(?:\b(?:denge|dega|degi|dunga|dungi|milega|milegi|mil\s+jayega|pakka|zaroor|confirm)\b"
    r"|देंगे|दूँगा|देंगी|मिलेगा|मिलेगी|पक्का|निश्चित|जरूर|ज़रूर"
    r"|தருவோம்|கிடைக்கும்|வழங்கப்படும்|நிச்சயம்)"
)


def _is_match_directly_negated(clause: str, match: re.Match[str]) -> bool:
    """Return True ONLY when a negation directly governs THIS specific matched claim.

    Never exempts a separate promise earlier or later in the same clause.
    Fails closed (returns False) on any ambiguity or mixed affirmative verb.
    """
    matched = match.group(0)
    prefix = clause[: match.start()]
    suffix = clause[match.end() :]

    # 1. English direct prefix negation immediately before the matched verb/claim.
    if _DIRECT_EN_PREFIX_NEG_RE.search(prefix) and not _EN_AFFIRMATIVE_PROMISE_VERB_RE.search(matched):
        return True

    # 2. English inline negation directly before the guarantee adjective (no affirmative verb inside).
    if _DIRECT_EN_INLINE_NEG_RE.search(matched) and not _EN_AFFIRMATIVE_PROMISE_VERB_RE.search(matched):
        return True

    # If any independent affirmative benefit verb appears inside the span, never exempt it.
    if _NON_EN_AFFIRMATIVE_VERB_RE.search(matched):
        return False

    # 3. Hinglish trailing negation directly following the promise token.
    if _HINGLISH_TRAILING_PROMISE_TOKEN_RE.search(matched) and _DIRECT_HINGLISH_TRAILING_NEG_RE.search(suffix):
        return True

    # 4. Hindi (Devanagari) trailing negation directly following the promise token.
    if _HI_TRAILING_PROMISE_TOKEN_RE.search(matched) and _DIRECT_HI_TRAILING_NEG_RE.search(suffix):
        return True

    # 5. Tamil trailing negation directly following உறுதி (e.g. உறுதியளிக்க முடியாது).
    if _TA_TRAILING_PROMISE_TOKEN_RE.search(matched) and _DIRECT_TA_TRAILING_NEG_RE.search(suffix):
        return True

    return False

_EN_BENEFIT = r"(?:refunds?|cashback|discounts?|coupons?|compensation|free\s+delivery|vouchers?|free\s+replacement)"
_HINGLISH_BENEFIT = r"(?:refunds?|cashback|discounts?|coupons?|muavza|muawza|compensation|free\s+delivery|vouchers?|chhoot|chut)"
_HI_BENEFIT = r"(?:रिफंड|छूट|डिस्काउंट|कैशबैक|कूपन|मुआवज़ा|मुआवजा|मुफ़्त\s+डिलीवरी|मुफ्त\s+डिलीवरी|फ्री\s+डिलीवरी|वाउचर)"
_TA_BENEFIT = r"(?:பணம்\s+திரும்ப|பணத்தைத்\s+திரும்ப|தள்ளுபடி|இலவச\s+டெலிவரி|இழப்பீடு|கூப்பன்|வவுச்சர்)"

_BANNED_PROMISE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # English
    (
        re.compile(
            rf"(?i)\b(?:we\s+(?:will|can|shall|guarantee|promise|assure)|i\s+(?:will|can|promise|guarantee)|you\s+(?:will|can)\s+(?:get|receive)|guaranteed|assured|definitely|100%)\b[^.!?;|\n]{{0,50}}\b{_EN_BENEFIT}\b"
        ),
        "banned_refund_or_discount_promise",
    ),
    (
        re.compile(
            rf"(?i)\b{_EN_BENEFIT}\b[^.!?;|\n]{{0,30}}\b(?:guaranteed|assured|confirmed|approved|will\s+be\s+(?:issued|given|sent))\b"
        ),
        "banned_refund_or_discount_promise",
    ),
    (
        re.compile(
            r"(?i)\b(?:guarantee|guaranteed|promise|definitely|assured)\b[^.!?;|\n]{0,35}\b(?:before|at|by)\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)\b"
        ),
        "banned_exact_arrival_guarantee",
    ),
    (
        re.compile(r"(?i)\b(?:guaranteed\s+delivery\s+by|100%\s+refund|free\s+replacement\s+guaranteed)\b"),
        "banned_unsupported_guarantee",
    ),
    # Hinglish
    (
        re.compile(
            rf"(?i)\b{_HINGLISH_BENEFIT}\b[^.!?;|\n]{{0,45}}\b(?:denge|dega|degi|milega|milegi|mil\s+jayega|pakka|guarantee|guaranteed|vaada|wada|promise|zaroor|confirm)\b"
        ),
        "banned_refund_or_discount_promise_hinglish",
    ),
    (
        re.compile(
            rf"(?i)\b(?:denge|dega|degi|dunga|dungi|pakka|guarantee|guaranteed|vaada|wada|promise|zaroor|mil\s+jayega)\b[^.!?;|\n]{{0,45}}\b{_HINGLISH_BENEFIT}\b"
        ),
        "banned_refund_or_discount_promise_hinglish",
    ),
    (
        re.compile(
            r"(?i)\b(?:pakka|zaroor|guarantee|guaranteed|promise|definitely)\b[^.!?;|\n]{0,35}\b\d{1,2}(?::\d{2})?\s*(?:baje|am|pm)\b"
        ),
        "banned_exact_arrival_guarantee_hinglish",
    ),
    # Hindi (Devanagari)
    (
        re.compile(
            rf"{_HI_BENEFIT}[^.!?;।|\n]{{0,45}}(?:देंगे|दूँगा|देंगी|मिलेगा|मिलेगी|गारंटी|पक्का|वादा|निश्चित|जरूर|ज़रूर)"
        ),
        "banned_refund_or_discount_promise_hi",
    ),
    (
        re.compile(
            rf"(?:देंगे|दूँगा|गारंटी|पक्का|वादा|निश्चित|जरूर|ज़रूर)[^.!?;।|\n]{{0,45}}{_HI_BENEFIT}"
        ),
        "banned_refund_or_discount_promise_hi",
    ),
    (
        re.compile(
            r"(?:गारंटी|पक्का|निश्चित|जरूर|ज़रूर)[^.!?;।|\n]{0,35}\d{1,2}(?::\d{2})?\s*बजे"
        ),
        "banned_exact_arrival_guarantee_hi",
    ),
    # Tamil (Unicode)
    (
        re.compile(
            rf"{_TA_BENEFIT}[^.!?;|\n]{{0,45}}(?:தருவோம்|கிடைக்கும்|வழங்கப்படும்|உறுதி|நிச்சயம்)"
        ),
        "banned_refund_or_discount_promise_ta",
    ),
    (
        re.compile(
            rf"(?:தருவோம்|கிடைக்கும்|வழங்கப்படும்|உறுதி|நிச்சயம்)[^.!?;|\n]{{0,45}}{_TA_BENEFIT}"
        ),
        "banned_refund_or_discount_promise_ta",
    ),
    (
        re.compile(
            r"(?:உறுதி|நிச்சயம்)[^.!?;|\n]{0,35}\d{1,2}(?::\d{2})?\s*மணி"
        ),
        "banned_exact_arrival_guarantee_ta",
    ),
)

# Multilingual unverified TMS success claims matching EN/HI/Hinglish/TA templates.
_UNVERIFIED_SUCCESS_CLAIMS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Reattempt
    (re.compile(r"(?i)\byour\s+delivery\s+reattempt\s+has\s+been\s+scheduled\b"), "reattempt"),
    (re.compile(r"आपकी\s+डिलीवरी\s+पुनः\s+प्रयास\s+के\s+लिए[^.।]{0,40}शेड्यूल\s+कर\s+दी\s+गई\s+है"), "reattempt"),
    (re.compile(r"(?i)\baapka\s+delivery\s+reattempt[^.]{0,40}\bschedule\s+ho\s+gaya\s+hai\b"), "reattempt"),
    (re.compile(r"உங்கள்\s+டெலிவரி\s+மறுமுயற்சி[^.]{0,40}திட்டமிடப்பட்டுள்ளது"), "reattempt"),
    # Address update
    (re.compile(r"(?i)\byour\s+updated\s+delivery\s+address\s+has\s+been\s+verified\s+and\s+saved\b"), "address"),
    (re.compile(r"आपका\s+अपडेट\s+किया\s+गया\s+डिलीवरी\s+पता[^.।]{0,40}सहेज\s+लिया\s+गया\s+है"), "address"),
    (re.compile(r"(?i)\baapka\s+updated\s+delivery\s+address[^.]{0,40}\bsave\s+ho\s+gaya\s+hai\b"), "address"),
    (re.compile(r"உங்கள்\s+புதுப்பிக்கப்பட்ட\s+முகவரி[^.]{0,40}சேமிக்கப்பட்டுள்ளது"), "address"),
    # Prepaid mode conversion (requires exact TMS prepaid mode confirmation, NOT PREPAID_PENDING)
    (re.compile(r"(?i)\byour\s+order\s+has\s+been\s+converted\s+to\s+prepaid\b"), "prepaid_mode_converted"),
    (re.compile(r"आपका\s+ऑर्डर[^.।]{0,30}प्रीपेड\s+में\s+बदल\s+दिया\s+गया\s+है"), "prepaid_mode_converted"),
    (re.compile(r"(?i)\baapka\s+order[^.]{0,30}\bprepaid\s+mein\s+convert\s+ho\s+gaya\s+hai\b"), "prepaid_mode_converted"),
    (re.compile(r"(?i)உங்கள்\s+ஆர்டர்[^.]{0,30}prepaid\s+ஆக\s+மாற்றப்பட்டது"), "prepaid_mode_converted"),
    # Payment link issued (pending payment — allowed by PREPAID_PENDING + valid HTTPS link)
    (re.compile(r"(?i)\byour\s+payment\s+link\s+has\s+been\s+generated\b"), "payment_link_issued"),
    (re.compile(r"आपका\s+भुगतान\s+लिंक\s+बन\s+गया\s+है"), "payment_link_issued"),
    (re.compile(r"(?i)\baapka\s+payment\s+link\s+generate\s+ho\s+gaya\s+hai\b"), "payment_link_issued"),
    (re.compile(r"உங்கள்\s+கட்டண\s+இணைப்பு\s+உருவாக்கப்பட்டுள்ளது"), "payment_link_issued"),
    # Payment completed / delivery recovered claims (require independent proof)
    (
        re.compile(
            r"(?i)\b(?:"
            r"payment\s+(?:(?:is|has\s+been)\s+)?(?:completed|received|successful|confirmed)|"
            r"order\s+is\s+fully\s+prepaid|"
            r"delivery\s+has\s+been\s+recovered|"
            r"shipment\s+has\s+been\s+delivered"
            r")\b"
        ),
        "payment_completed",
    ),
    (
        re.compile(
            r"(?:भुगतान\s+पूरा\s+हो\s+गया\s+है|भुगतान\s+प्राप्त\s+हो\s+गया\s+है|ऑर्डर\s+पूरी\s+तरह\s+प्रीपेड\s+है|डिलीवरी\s+रिकवर\s+हो\s+गई\s+है|शिपमेंट\s+डिलीवर\s+हो\s+गया\s+है)"
        ),
        "payment_completed",
    ),
    (
        re.compile(
            r"(?i)\b(?:payment\s+complete\s+ho\s+gaya\s+hai|payment\s+ho\s+gaya\s+hai|order\s+fully\s+prepaid\s+hai|delivery\s+recover\s+ho\s+gayi\s+hai|shipment\s+deliver\s+ho\s+gaya\s+hai)\b"
        ),
        "payment_completed",
    ),
    (
        re.compile(
            r"(?i)(?:கட்டணம்\s+முடிந்தது|கட்டணம்\s+செலுத்தப்பட்டது|ஆர்டர்\s+முழுமையாக\s+prepaid|டெலிவரி\s+முடிந்தது)"
        ),
        "payment_completed",
    ),
    # RTO confirmation
    (re.compile(r"(?i)\byour\s+shipment\s+has\s+been\s+marked\s+for\s+return\s+to\s+origin\b"), "rto"),
    (re.compile(r"(?i)शिपमेंट\s+को\s+return\s+to\s+origin\s*\(rto\)\s*चिह्नित\s+कर\s+दिया\s+गया\s+है"), "rto"),
    (re.compile(r"(?i)\bshipment\s+ko\s+return\s+to\s+origin\s*\(rto\)\s*mark\s+kar\s+diya\s+gaya\s+hai\b"), "rto"),
    (re.compile(r"(?i)ஆர்டர்\s+rto\s+எனக்\s+குறிக்கப்பட்டுள்ளது"), "rto"),
    # TMS Opt-out confirmation
    (re.compile(r"(?i)\bopt-out\s+has\s+also\s+been\s+recorded\s+in\s+the\s+delivery\s+system\b"), "opt_out"),
    (re.compile(r"डिलीवरी\s+सिस्टम\s+में\s+भी\s+दर्ज\s+कर\s+दिया\s+गया\s+है"), "opt_out"),
    (re.compile(r"(?i)\bopt-out\s+delivery\s+system\s+mein\s+bhi\s+record\s+kar\s+diya\s+gaya\s+hai\b"), "opt_out"),
    (re.compile(r"டெலிவரி\s+அமைப்பிலும்\s+பதிவு\s+செய்யப்பட்டுள்ளது"), "opt_out"),
)

_PHONE_LEAK_RE = re.compile(r"(?<!\d)(?:\+?91[\s.-]?)?[6-9]\d{4}[\s.-]?\d{5}(?!\d)")
_EMAIL_LEAK_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def _has_unsupported_script(text: str) -> bool:
    """Reject letters/combining marks outside ASCII Latin, Devanagari, and Tamil."""
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] not in ("L", "M"):
            continue
        code = ord(ch)
        if (0x41 <= code <= 0x5A) or (0x61 <= code <= 0x7A):
            continue
        if 0x0900 <= code <= 0x097F:
            continue
        if 0x0B80 <= code <= 0x0BFF:
            continue
        return True
    return False


class OutboundSafetyResult(BaseModel):
    """Typed, PII-free result of validating an outbound message."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: bool
    reason_code: str


class OutboundVerificationContext(BaseModel):
    """Verified backend evidence backing any claims made in an outbound message."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state: ConversationStateCode | None = None
    owner: ConversationOwner | None = None
    suppressed: bool = False
    message_purpose: MessagePurpose = MessagePurpose.NORMAL_RECOVERY
    reattempt_verified: bool = False
    verified_reattempt_date: str | None = None
    address_verified: bool = False
    payment_link_issued_verified: bool = False
    prepaid_mode_converted_verified: bool = False
    payment_completed_verified: bool = False
    verified_payment_link: str | None = None
    rto_verified: bool = False
    tms_opt_out_succeeded: bool = False
    pincode_valid: bool | None = None
    pincode_serviceable: bool | None = None
    allow_pii_echo: bool = False


def validate_outbound_safety(
    text: str | None,
    *,
    context: OutboundVerificationContext | None = None,
) -> OutboundSafetyResult:
    """Validate outbound message text against no-promise, state, claim, script, and PII rules."""
    if not isinstance(text, str) or not text.strip():
        return OutboundSafetyResult(allowed=False, reason_code="empty_outbound_text")
    if any(ord(ch) < 0x20 and ch not in ("\n", "\t") for ch in text) or "\x7f" in text:
        return OutboundSafetyResult(allowed=False, reason_code="control_characters_in_outbound")

    ctx = context or OutboundVerificationContext()

    # 1. Suppression & ownership gates (except explicit OPT_OUT_CONFIRMATION exception handled by outbox).
    if ctx.message_purpose != MessagePurpose.OPT_OUT_CONFIRMATION:
        if ctx.suppressed or ctx.state == ConversationStateCode.OPTED_OUT:
            return OutboundSafetyResult(allowed=False, reason_code="blocked_after_opt_out")
        if (
            ctx.message_purpose
            in (
                MessagePurpose.NORMAL_RECOVERY,
                MessagePurpose.REMINDER,
                MessagePurpose.SYSTEM_NOTICE,
            )
            and ctx.owner == ConversationOwner.HUMAN
        ):
            return OutboundSafetyResult(allowed=False, reason_code="blocked_after_human_takeover")

    # 2. Fail closed on unsupported Unicode scripts in automated replies (cannot validate promises safely).
    if ctx.message_purpose != MessagePurpose.HUMAN_REPLY and _has_unsupported_script(text):
        return OutboundSafetyResult(allowed=False, reason_code="unsupported_outbound_script")

    # 3. Claim-level multilingual banned-promise checks (EN, HI, Hinglish, TA).
    # Every individual match must be directly governed by its own negation; a decline
    # never exempts a separate promise joined by a conjunction, comma splice, or adjacency.
    for clause in _CLAUSE_SPLIT_RE.split(text):
        clause_stripped = clause.strip()
        if not clause_stripped:
            continue
        for pattern, code in _BANNED_PROMISE_PATTERNS:
            for match in pattern.finditer(clause_stripped):
                if not _is_match_directly_negated(clause_stripped, match):
                    return OutboundSafetyResult(allowed=False, reason_code=code)

    # 4. Verify any embedded URL strictly matches a verified TMS payment_link.
    urls = _URL_RE.findall(text)
    if urls:
        evidence = PromiseEvidence(
            payment_link_verified=ctx.payment_link_issued_verified,
            tms_payment_link=ctx.verified_payment_link,
        )
        decision = evaluate_promise_guard(claim=PromiseClaimType.PAYMENT_LINK, evidence=evidence)
        if not decision.allowed or any(u.rstrip(".,)") != (ctx.verified_payment_link or "").strip() for u in urls):
            return OutboundSafetyResult(allowed=False, reason_code="unverified_or_fabricated_url")

    # 5. Verify multilingual TMS success claims match actual verified backend flags.
    for pattern, claim_kind in _UNVERIFIED_SUCCESS_CLAIMS:
        if not pattern.search(text):
            continue
        if claim_kind == "reattempt" and not ctx.reattempt_verified:
            return OutboundSafetyResult(allowed=False, reason_code="unverified_reattempt_claim")
        if claim_kind == "address" and not ctx.address_verified:
            return OutboundSafetyResult(allowed=False, reason_code="unverified_address_claim")
        if claim_kind == "payment_link_issued" and not ctx.payment_link_issued_verified:
            return OutboundSafetyResult(allowed=False, reason_code="unverified_payment_link_claim")
        if claim_kind == "prepaid_mode_converted" and not ctx.prepaid_mode_converted_verified:
            return OutboundSafetyResult(allowed=False, reason_code="unverified_prepaid_conversion_claim")
        if claim_kind == "payment_completed" and not ctx.payment_completed_verified:
            return OutboundSafetyResult(allowed=False, reason_code="unverified_payment_completed_claim")
        if claim_kind == "rto" and not ctx.rto_verified:
            return OutboundSafetyResult(allowed=False, reason_code="unverified_rto_claim")
        if claim_kind == "opt_out" and not ctx.tms_opt_out_succeeded:
            return OutboundSafetyResult(allowed=False, reason_code="unverified_tms_opt_out_claim")

    # 6. Prevent raw phone/email echo in automated replies.
    if not ctx.allow_pii_echo:
        if _PHONE_LEAK_RE.search(text):
            return OutboundSafetyResult(allowed=False, reason_code="outbound_phone_pii_detected")
        if _EMAIL_LEAK_RE.search(text):
            return OutboundSafetyResult(allowed=False, reason_code="outbound_email_pii_detected")

    return OutboundSafetyResult(allowed=True, reason_code="outbound_safe")
