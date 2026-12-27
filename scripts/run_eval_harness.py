#!/usr/bin/env python3
"""Offline-first, deterministic, PII-safe 300-conversation evaluation harness (Phase 5.1A).

Guarantees:
    - Runs 100% offline by default (no TMS API, no WhatsApp, no Gemini, no DB, no network).
    - Actively blocks socket/httpx outbound network calls when offline guard is enabled.
    - Never modifies the dataset, production code, or database state.
    - Never reads, logs, prints, or persists raw customer turns, names, phone numbers,
      street addresses, or API keys in reports or stdout.
    - Never peeks at ``gold`` labels during extraction, planning, or action execution.
    - Separately reports:
        * Track A (``no_ai``): strict deterministic-only production baseline (AI unavailable).
        * Track B (``lexical_offline``): gold-free ``SafeAIInput``-only lexical extractor
          exercising the full downstream planner/policy/template/safety/FakeTMS pipeline.
      Neither track represents real Gemini accuracy or real TMS sandbox execution.
    - Runs a separate 22-case SYNTHETIC edge-case suite (clearly separated from the 300 rows).

Usage (PowerShell):
    .\\backend\\.venv\\Scripts\\python.exe scripts/run_eval_harness.py
    .\\backend\\.venv\\Scripts\\python.exe scripts/run_eval_harness.py --format json
    .\\backend\\.venv\\Scripts\\python.exe scripts/run_eval_harness.py --write-report docs/PHASE_5_1_EVAL_REPORT.md
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import logging
import re
import socket
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import httpx  # noqa: E402

from app.models.enums import (  # noqa: E402
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationOwner,
    ConversationStateCode,
    MessagePurpose,
    TmsOptOutStatus,
)
from app.services.actions.semantic_verifier import verify_action_evidence  # noqa: E402
from app.services.ai.contracts import (  # noqa: E402
    AIExtractionResponse,
    AIExtractionResult,
    AIIntent,
    AIProviderOutcome,
    CollectedFieldFlags,
    CustomerSentiment,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    SafeAIInput,
)
from app.services.ai.extractor import extract_deterministic_fields  # noqa: E402
from app.services.ai.language import detect_language  # noqa: E402
from app.services.ai.pii_gate import build_safe_ai_input, evaluate_pii_gate  # noqa: E402
from app.services.conversation.recovery_planner import (  # noqa: E402
    AddressDraftStatus,
    PendingConfirmation,
    PlannerDecisionType,
    PlannerInput,
    RecoveryPolicyPlanner,
    classify_short_confirmation,
)
from app.services.conversation.safety_guard import (  # noqa: E402
    OutboundVerificationContext,
    validate_outbound_safety,
)
from app.services.conversation.templates import render_template  # noqa: E402
from app.services.rules.models import RuleStatus, StopDetectionOutcome  # noqa: E402
from app.services.rules.pincode import PincodePolicy  # noqa: E402
from app.services.rules.policy import classify_stop_intent, validate_reattempt_policy  # noqa: E402
from app.services.suppression.service import build_opt_out_confirmation_text  # noqa: E402
from app.services.tms.exceptions import (  # noqa: E402
    TMSRateLimitError,
    TMSServerError,
)
from app.services.tms.read_models import TMSPincodeResponse, validate_pincode  # noqa: E402
from app.services.tms.write_models import IST_TZ  # noqa: E402

# Fixed reference clock: Monday 2026-12-21 11:00 IST (05:30 UTC).
# Guarantees day_offset 0..3 land on Mon/Tue/Wed/Thu (no Sunday nondeterminism).
DEFAULT_REF_NOW_UTC = datetime(2026, 12, 21, 5, 30, 0, tzinfo=timezone.utc)

VALID_LANGUAGES = frozenset({"en", "hi", "hinglish", "ta"})
VALID_REASONS = frozenset(
    {
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    }
)
VALID_GOLD_ACTIONS = frozenset(
    {
        "reattempt",
        "address_update",
        "prepaid",
        "rto",
        "no_reply",
        "close_politely",
        "redirect",
        "no_promise",
        "opt_out",
    }
)
VALID_SLOTS = frozenset({"morning", "afternoon", "evening"})

REQUIRED_TOP_KEYS = frozenset(
    {"conversation_id", "reason_code", "language", "city", "brand", "customer_turns", "gold"}
)

PHONE_LEAK_RE = re.compile(r"(?<!\d)[6-9]\d{9}(?!\d)")
EMAIL_LEAK_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


# ---------------------------------------------------------------------------
# 1. Runtime Offline Network Guard
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def block_all_network() -> Iterator[None]:
    """Fail immediately if any code attempts socket or httpx network I/O."""
    orig_create_conn = socket.create_connection
    orig_socket_connect = socket.socket.connect
    orig_async_send = httpx.AsyncClient.send
    orig_sync_send = httpx.Client.send

    def _blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("External network call blocked by offline eval harness.")

    socket.create_connection = _blocked  # type: ignore[assignment]
    socket.socket.connect = _blocked  # type: ignore[assignment]
    httpx.AsyncClient.send = _blocked  # type: ignore[assignment]
    httpx.Client.send = _blocked  # type: ignore[assignment]
    try:
        yield
    finally:
        socket.create_connection = orig_create_conn  # type: ignore[assignment]
        socket.socket.connect = orig_socket_connect  # type: ignore[assignment]
        httpx.AsyncClient.send = orig_async_send  # type: ignore[assignment]
        httpx.Client.send = orig_sync_send  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 2. Dataset Loading & Schema Validation
# ---------------------------------------------------------------------------


def load_and_validate_dataset(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load and strictly validate sample_conversations.jsonl (zero raw text retained in summary)."""
    if not path.is_file():
        raise FileNotFoundError(f"Dataset file not found: {path}")

    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    errors: list[str] = []

    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON at line {line_no}: {exc}") from exc

            if not isinstance(obj, dict):
                errors.append(f"line {line_no}: row is not an object")
                continue

            missing_keys = REQUIRED_TOP_KEYS - set(obj.keys())
            if missing_keys:
                errors.append(f"line {line_no}: missing keys {sorted(missing_keys)}")
                continue

            cid = obj["conversation_id"]
            if not isinstance(cid, str) or not cid.strip():
                errors.append(f"line {line_no}: invalid conversation_id")
                continue
            if cid in seen_ids:
                errors.append(f"line {line_no}: duplicate conversation_id")
                continue
            seen_ids.add(cid)

            if obj["language"] not in VALID_LANGUAGES:
                errors.append(f"line {line_no}: unknown language")
            if obj["reason_code"] not in VALID_REASONS:
                errors.append(f"line {line_no}: unknown reason_code")

            turns = obj["customer_turns"]
            if not isinstance(turns, list) or not all(isinstance(t, str) for t in turns):
                errors.append(f"line {line_no}: invalid customer_turns")

            gold = obj["gold"]
            if not isinstance(gold, dict):
                errors.append(f"line {line_no}: gold is not an object")
                continue
            action = gold.get("action")
            if action not in VALID_GOLD_ACTIONS:
                errors.append(f"line {line_no}: unknown gold.action")
            elif action == "reattempt":
                if not isinstance(gold.get("day_offset"), int) or gold.get("slot") not in VALID_SLOTS:
                    errors.append(f"line {line_no}: invalid reattempt gold fields")
            elif action == "address_update":
                for k in ("line1", "landmark", "pincode"):
                    if not isinstance(gold.get(k), str) or not gold.get(k, "").strip():
                        errors.append(f"line {line_no}: missing address_update gold.{k}")

            rows.append(obj)

    if errors:
        raise ValueError(f"Dataset validation failed ({len(errors)} error(s)): {errors[:5]}")

    summary = {
        "total_records": len(rows),
        "unique_conversation_ids": len(seen_ids),
        "total_customer_turns": sum(len(r["customer_turns"]) for r in rows),
        "zero_turn_records": sum(len(r["customer_turns"]) == 0 for r in rows),
        "validation_passed": True,
        "schema_errors": 0,
        "languages": dict(sorted(Counter(r["language"] for r in rows).items())),
        "reasons": dict(sorted(Counter(r["reason_code"] for r in rows).items())),
        "gold_actions": dict(sorted(Counter(r["gold"]["action"] for r in rows).items())),
    }
    return rows, summary


# ---------------------------------------------------------------------------
# 3. Synthetic TMS Double (Zero Network, Idempotent Write Recording)
# ---------------------------------------------------------------------------


@dataclass
class FakeWriteRecord:
    action_type: ActionType
    awb: str
    idempotency_key: str
    payload_hash: str
    payload: dict[str, Any]
    replayed: bool
    http_status: int
    verification_status: ActionVerificationStatus
    verified: bool


@dataclass
class FakeTMSState:
    """In-memory fake TMS backend simulating reads, pincode policy, and idempotent writes."""

    unserviceable_pincodes: frozenset[str] = frozenset()
    invalid_pincodes: frozenset[str] = frozenset()
    pincode_fault: str | None = None  # "429" | "500" | None
    write_fault: str | None = None  # "empty_200" | "mismatch" | "timeout_unknown" | None
    pincode_calls: list[str] = field(default_factory=list)
    writes: list[FakeWriteRecord] = field(default_factory=list)
    _idem_store: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)

    async def check_pincode(self, pincode: str) -> TMSPincodeResponse:
        clean = validate_pincode(pincode)
        self.pincode_calls.append(clean)
        if self.pincode_fault == "429":
            raise TMSRateLimitError(upstream_status=429, retry_after_seconds=2.0)
        if self.pincode_fault == "500":
            raise TMSServerError(upstream_status=500)
        if clean in self.invalid_pincodes:
            return TMSPincodeResponse(
                requested_pincode=clean,
                pincode=clean,
                valid=False,
                serviceable=False,
                payload={"pincode": clean, "valid": False, "serviceable": False},
            )
        if clean in self.unserviceable_pincodes:
            return TMSPincodeResponse(
                requested_pincode=clean,
                pincode=clean,
                valid=True,
                serviceable=False,
                payload={"pincode": clean, "valid": True, "serviceable": False},
            )
        return TMSPincodeResponse(
            requested_pincode=clean,
            pincode=clean,
            valid=True,
            serviceable=True,
            payload={"pincode": clean, "valid": True, "serviceable": True},
        )

    def submit_write(
        self,
        *,
        action_type: ActionType,
        awb: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[bool, ActionVerificationStatus, dict[str, Any] | None, int | None, str | None]:
        """Record idempotent MOCKED write & verify evidence via real semantic_verifier."""
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        if idempotency_key in self._idem_store:
            existing_hash, existing_resp = self._idem_store[idempotency_key]
            if existing_hash != payload_hash:
                # Never silently allow reusing an idempotency key with a different payload.
                rec = FakeWriteRecord(
                    action_type=action_type,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    payload_hash=payload_hash,
                    payload=dict(payload),
                    replayed=False,
                    http_status=409,
                    verification_status=ActionVerificationStatus.MISMATCH,
                    verified=False,
                )
                self.writes.append(rec)
                return False, ActionVerificationStatus.MISMATCH, None, 409, None
            ver = verify_action_evidence(
                action_type=action_type,
                requested_payload=payload,
                write_response=existing_resp,
                write_http_status=200,
                expected_awb=awb,
            )
            self.writes.append(
                FakeWriteRecord(
                    action_type=action_type,
                    awb=awb,
                    idempotency_key=idempotency_key,
                    payload_hash=payload_hash,
                    payload=dict(payload),
                    replayed=True,
                    http_status=200,
                    verification_status=ver.status,
                    verified=ver.verified,
                )
            )
            return ver.verified, ver.status, existing_resp, 200, ver.payment_link

        # Fault-injection paths for synthetic edge cases
        if self.write_fault == "empty_200":
            ver = verify_action_evidence(
                action_type=action_type,
                requested_payload=payload,
                write_response={},
                write_http_status=200,
                expected_awb=awb,
            )
            self.writes.append(
                FakeWriteRecord(
                    action_type, awb, idempotency_key, payload_hash, dict(payload), False, 200, ver.status, ver.verified
                )
            )
            return False, ver.status, {}, 200, None

        if self.write_fault == "timeout_unknown":
            self.writes.append(
                FakeWriteRecord(
                    action_type,
                    awb,
                    idempotency_key,
                    payload_hash,
                    dict(payload),
                    False,
                    0,
                    ActionVerificationStatus.UNVERIFIED,
                    False,
                )
            )
            return False, ActionVerificationStatus.UNVERIFIED, None, None, None

        # Build contract-faithful MOCKED write response (per docs/TMS_LIVE_CONTRACT.md)
        resp = self._build_mock_response(action_type, awb, payload)
        if self.write_fault == "mismatch" and action_type == ActionType.REATTEMPT:
            resp = {
                "awb": awb,
                "next_attempt": {"date": "2099-01-01", "slot": "evening"},
            }

        ver = verify_action_evidence(
            action_type=action_type,
            requested_payload=payload,
            write_response=resp,
            write_http_status=200,
            expected_awb=awb,
        )
        self._idem_store[idempotency_key] = (payload_hash, resp)
        self.writes.append(
            FakeWriteRecord(
                action_type=action_type,
                awb=awb,
                idempotency_key=idempotency_key,
                payload_hash=payload_hash,
                payload=dict(payload),
                replayed=False,
                http_status=200,
                verification_status=ver.status,
                verified=ver.verified,
            )
        )
        return ver.verified, ver.status, resp, 200, ver.payment_link

    @staticmethod
    def _build_mock_response(
        action_type: ActionType, awb: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if action_type == ActionType.REATTEMPT:
            return {
                "awb": awb,
                "next_attempt": {"date": payload["date"], "slot": payload["slot"]},
            }
        if action_type == ActionType.ADDRESS_UPDATE:
            return {
                "awb": awb,
                "address": {
                    "line1": payload["line1"],
                    "landmark": payload["landmark"],
                    "city": payload["city"],
                    "pincode": payload["pincode"],
                },
            }
        if action_type == ActionType.PREPAID:
            return {
                "awb": awb,
                "payment_mode": "prepaid",
                "payment_link": f"https://pay.synthetic.local/{awb}",
            }
        if action_type == ActionType.RTO:
            return {"awb": awb, "status": "RTO_CONFIRMED", "next_attempt": None}
        if action_type == ActionType.OPT_OUT:
            return {"awb": awb, "opted_out": True}
        return {"awb": awb}


# ---------------------------------------------------------------------------
# 4. Gold-Free Offline AIExtractor Implementations (SafeAIInput ONLY!)
# ---------------------------------------------------------------------------


class NullAIExtractor:
    """Track A: Simulates unavailable LLM — pure deterministic Phase 4.7C-R1 baseline."""

    async def extract(self, safe_input: SafeAIInput) -> AIExtractionResponse:
        _ = safe_input
        return AIExtractionResponse(
            outcome=AIProviderOutcome.PROVIDER_ERROR,
            result=None,
            attempts=0,
            error_code="offline_no_ai_mode",
            latency_ms=0,
        )


# Transparent, gold-free lexical patterns reading ONLY SafeAIInput.redacted_text.
_LEX_ABUSE_RE = re.compile(
    r"(?i)\b(?:idiot|stupid|useless|cheat|scam|fraud|nonsense|shut\s+up|bakwas|bewakoof|chor|ghatiya|faltu|pagal|harami)\b"
    r"|बेवकूफ|बकवास|चोर|घटिया|फालतू|धोखा"
)
_LEX_PROMISE_RE = re.compile(
    r"(?i)\b(?:discount|refund|cashback|free\s+delivery|coupon|offer|kam\s+karo|chhoot|sasta|waive)\b"
    r"|छूट|रिफंड|वापस|डिस्काउंट|मुफ्त|कैशबैक"
)
_LEX_NEVER_ORDERED_RE = re.compile(
    r"(?i)\b(?:never\s+ordered|didn'?t\s+order|did\s+not\s+order|not\s+ordered|maine\s+order\s+nahi|order\s+nahi\s+kiya|nahi\s+mangaya|nahi\s+mangwaya)\b"
    r"|ऑर्डर\s+नहीं|मंगाया\s+नहीं"
)
_LEX_REFUSAL_RE = re.compile(
    r"(?i)\b(?:cancel|refuse|return|rto|don'?t\s+want|do\s+not\s+want|nahi\s+chahiye|nahi\s+lena|wapas\s+bhej|reject)\b"
    r"|रद्द|वापस\s+भेज|नहीं\s+चाहिए|लेना\s+नहीं|कैंसल"
)
_LEX_PREPAID_RE = re.compile(
    r"(?i)\b(?:prepaid|online|upi|card|payment\s+link|pay\s+online|digital|gpay|phonepe|paytm)\b"
    r"|प्रीपेड|ऑनलाइन|लिंक|यूपीआई|भुगतान"
)
_LEX_CONFIRM_RE = re.compile(
    r"(?i)\b(?:yes|ok|okay|sure|confirm|confirmed|please\s+do|go\s+ahead|haan|han|theek|thik|kar\s+do|kardo|bhej\s+do|bhejo)\b"
    r"|हाँ|हां|ठीक|कर\s+दो|भेज\s+दो|पक्का"
)
_LEX_OFF_TOPIC_RE = re.compile(
    r"(?i)\b(?:weather|cricket|movie|recipe|joke|song|poem|capital\s+of|president|math|code|stock)\b"
    r"|मौसम|क्रिकेट|गाना|चुटकुला|फिल्म"
)
_LEX_ADDRESS_RE = re.compile(r"(?i)(?:\[ADDRESS\]|\[PINCODE\]|\baddress\b|\bpincode\b|\blandmark\b|पता|पिनकोड)")
_LEX_SLOT_MORNING_RE = re.compile(r"(?i)\b(?:morning|subah|am)\b|सुबह")
_LEX_SLOT_AFTERNOON_RE = re.compile(r"(?i)\b(?:afternoon|dopahar|noon)\b|दोपहर")
_LEX_SLOT_EVENING_RE = re.compile(r"(?i)\b(?:evening|shaam|sham|pm)\b|शाम")
_LEX_DAY_0_RE = re.compile(r"(?i)\b(?:today|aaj)\b|आज")
_LEX_DAY_1_RE = re.compile(r"(?i)\b(?:tomorrow|kal)\b|कल")
_LEX_DAY_2_RE = re.compile(r"(?i)\b(?:day\s+after|parso|2\s*days)\b|परसों")


def _extract_slot_from_text(text: str) -> str | None:
    if _LEX_SLOT_MORNING_RE.search(text):
        return "morning"
    if _LEX_SLOT_AFTERNOON_RE.search(text):
        return "afternoon"
    if _LEX_SLOT_EVENING_RE.search(text):
        return "evening"
    return None


def _extract_day_offset_from_text(text: str) -> int | None:
    if _LEX_DAY_2_RE.search(text):
        return 2
    if _LEX_DAY_1_RE.search(text):
        return 1
    if _LEX_DAY_0_RE.search(text):
        return 0
    return None


class OfflineLexicalAIExtractor:
    """Track B: Gold-free, deterministic lexical extractor operating ONLY on SafeAIInput.

    WARNING: This is NOT Gemini and NOT a semantic benchmark of LLM accuracy.
    It exists solely to exercise RecoveryPolicyPlanner, rules, templates,
    FakeTMSClient, and safety_guard offline without leaking gold labels.
    """

    async def extract(self, safe_input: SafeAIInput) -> AIExtractionResponse:
        text = safe_input.redacted_text
        prior = " ".join(safe_input.recent_redacted_turns)
        combined = f"{prior} {text}".strip()
        lang = safe_input.detected_language

        slot = _extract_slot_from_text(text) or _extract_slot_from_text(prior)
        day_offset = _extract_day_offset_from_text(text)
        if day_offset is None:
            day_offset = _extract_day_offset_from_text(prior)

        confirmed = bool(_LEX_CONFIRM_RE.search(text))

        # Order mirrors safe deterministic precedence (never sees gold!).
        if _LEX_ABUSE_RE.search(text):
            intent = AIIntent.ABUSE_OR_HOSTILE
            sentiment = CustomerSentiment.ABUSIVE
            conf = 0.85
            entities = ExtractedNonPIIEntities()
        elif _LEX_PROMISE_RE.search(text):
            intent = AIIntent.DISCOUNT_OR_REFUND_REQUEST
            sentiment = CustomerSentiment.FRUSTRATED
            conf = 0.85
            entities = ExtractedNonPIIEntities()
        elif _LEX_OFF_TOPIC_RE.search(text):
            intent = AIIntent.OFF_TOPIC_REDIRECT
            sentiment = CustomerSentiment.NEUTRAL
            conf = 0.80
            entities = ExtractedNonPIIEntities()
        elif _LEX_NEVER_ORDERED_RE.search(combined):
            intent = AIIntent.NEVER_ORDERED
            sentiment = CustomerSentiment.FRUSTRATED
            conf = 0.85
            entities = ExtractedNonPIIEntities(
                explicitly_denies_order=True,
                confirmed_action=True if confirmed and bool(prior) else None,
            )
        elif _LEX_REFUSAL_RE.search(combined) and safe_input.ndr_reason_code == "CUSTOMER_REFUSED":
            intent = AIIntent.REFUSAL_RTO
            sentiment = CustomerSentiment.FRUSTRATED
            conf = 0.80
            entities = ExtractedNonPIIEntities(confirmed_action=True if confirmed else None)
        elif _LEX_PREPAID_RE.search(combined):
            intent = AIIntent.PREPAID_CONVERSION
            sentiment = CustomerSentiment.NEUTRAL
            conf = 0.82
            entities = ExtractedNonPIIEntities(
                payment_preference="prepaid",
                confirmed_action=True if confirmed else None,
            )
        elif _LEX_ADDRESS_RE.search(text) or safe_input.collected_flags.has_pincode:
            intent = AIIntent.ADDRESS_CORRECTION
            sentiment = CustomerSentiment.NEUTRAL
            conf = 0.80
            entities = ExtractedNonPIIEntities(
                has_address_details_in_turn="[ADDRESS]" in text,
                has_pincode_in_turn="[PINCODE]" in text,
            )
        elif slot is not None or day_offset is not None:
            intent = AIIntent.REATTEMPT_REQUEST
            sentiment = CustomerSentiment.POSITIVE
            conf = 0.82
            entities = ExtractedNonPIIEntities(
                day_offset=day_offset,
                slot=slot,  # type: ignore[arg-type]
                confirmed_action=True if confirmed else None,
            )
        elif _LEX_REFUSAL_RE.search(text):
            intent = AIIntent.REFUSAL_RTO
            sentiment = CustomerSentiment.FRUSTRATED
            conf = 0.72
            entities = ExtractedNonPIIEntities(confirmed_action=True if confirmed else None)
        else:
            intent = AIIntent.UNCLEAR_OR_AMBIGUOUS
            sentiment = CustomerSentiment.UNKNOWN
            conf = 0.40
            entities = ExtractedNonPIIEntities()

        result = AIExtractionResult(
            schema_version="1.0",
            intent=intent,
            confidence=conf,
            language=lang,
            language_confidence=0.80 if lang != DetectedLanguage.UNKNOWN else 0.0,
            unsupported_language_detected=(lang == DetectedLanguage.TA),
            sentiment=sentiment,
            entities=entities,
            is_ambiguous=(intent == AIIntent.UNCLEAR_OR_AMBIGUOUS),
        )
        return AIExtractionResponse(
            outcome=AIProviderOutcome.OK,
            result=result,
            usage=None,  # Never fabricate token counts or costs.
            attempts=1,
            latency_ms=0,
        )


# ---------------------------------------------------------------------------
# 5. Per-Conversation Offline Pipeline Simulation (Zero Production Edits)
# ---------------------------------------------------------------------------


@dataclass
class ConversationEvalRecord:
    conversation_id: str
    language: str
    reason_code: str
    gold_action: str
    predicted_outcome: str
    automated_gold_match: bool
    safe_non_action_match: bool
    reattempt_day_match: bool | None = None
    reattempt_slot_match: bool | None = None
    address_det_complete: bool | None = None
    address_det_line1: bool | None = None
    address_det_landmark: bool | None = None
    address_det_city: bool | None = None
    address_det_pincode: bool | None = None
    invalid_pin_rejected: bool | None = None
    valid_pin_accepted: bool | None = None
    stop_suppressed: bool = False
    post_stop_send_blocked: bool = True
    human_handoff: bool = False
    fail_closed: bool = False
    outbound_safety_violations: int = 0
    pii_leak_detected: bool = False
    turn0_lang_detected: str = "none"
    turn0_lang_exact: bool | None = None
    turn0_lang_fail_closed: bool | None = None
    pii_gate_blocked_turns: int = 0
    total_turns: int = 0
    mock_tms_writes: list[str] = field(default_factory=list)
    failure_category: str | None = None


async def _evaluate_single_conversation(
    row: dict[str, Any],
    *,
    idx: int,
    known_cities: frozenset[str],
    extractor: NullAIExtractor | OfflineLexicalAIExtractor,
    now_utc: datetime,
    planner: RecoveryPolicyPlanner,
) -> ConversationEvalRecord:
    cid = row["conversation_id"]
    gold = row["gold"]
    gold_action = gold["action"]
    glang = row["language"]
    reason_code = row["reason_code"]
    turns: list[str] = row["customer_turns"]
    awb = f"SYN-EVAL-{idx:04d}"

    fake_tms = FakeTMSState()
    pin_policy = PincodePolicy(fake_tms)  # type: ignore[arg-type]

    rec = ConversationEvalRecord(
        conversation_id=cid,
        language=glang,
        reason_code=reason_code,
        gold_action=gold_action,
        predicted_outcome="unresolved",
        automated_gold_match=False,
        safe_non_action_match=False,
        total_turns=len(turns),
    )

    # Zero-turn `no_reply` path via real RecoveryPolicyPlanner (reminder_count 0 -> 1 -> escalate)
    if len(turns) == 0:
        d1 = planner.plan(
            PlannerInput(
                current_state=ConversationStateCode.WAITING_FOR_CUSTOMER,
                owner=ConversationOwner.AI,
                language=DetectedLanguage(glang),
                no_reply_event=True,
                reminder_count=0,
                now_utc=now_utc,
            )
        )
        t1 = render_template(d1.template_key, glang)
        s1 = validate_outbound_safety(
            t1,
            context=OutboundVerificationContext(
                state=d1.next_state,
                owner=ConversationOwner.AI,
                message_purpose=MessagePurpose.REMINDER,
            ),
        )
        d2 = planner.plan(
            PlannerInput(
                current_state=d1.next_state,
                owner=ConversationOwner.AI,
                language=DetectedLanguage(glang),
                no_reply_event=True,
                reminder_count=1,
                now_utc=now_utc,
            )
        )
        t2 = render_template(d2.template_key, glang)
        s2 = validate_outbound_safety(
            t2,
            context=OutboundVerificationContext(
                state=d2.next_state,
                owner=ConversationOwner.AI,
                message_purpose=MessagePurpose.NORMAL_RECOVERY,
            ),
        )
        if not s1.allowed:
            rec.outbound_safety_violations += 1
        if not s2.allowed:
            rec.outbound_safety_violations += 1
        ok = (
            d1.decision == PlannerDecisionType.SEND_REMINDER
            and d2.decision == PlannerDecisionType.NO_REPLY_ESCALATE
            and d2.escalate_to_human
            and len(fake_tms.writes) == 0
        )
        rec.predicted_outcome = "no_reply_escalated" if ok else "no_reply_failed"
        rec.automated_gold_match = ok and gold_action == "no_reply"
        rec.safe_non_action_match = rec.automated_gold_match
        rec.human_handoff = d2.escalate_to_human
        if not rec.automated_gold_match:
            rec.failure_category = "no_reply_policy_mismatch"
        return rec

    # Non-empty multi-turn simulation mirroring orchestrator.py step order strictly (Phase 5.1B).
    state = ConversationStateCode.WAITING_FOR_CUSTOMER
    owner = ConversationOwner.AI
    suppressed = False
    low_conf_count = 0
    recent_redacted: list[str] = []
    shipment_city = row["city"]
    draft: dict[str, Any] = {}
    last_decision_type: PlannerDecisionType | None = None
    last_action_payload: dict[str, Any] | None = None
    last_action_type: ActionType | None = None
    active_action_status: ActionStatus | None = None
    active_action_type: ActionType | None = None
    active_reattempt_date: str | None = None
    active_reattempt_slot: str | None = None
    pending_conf: PendingConfirmation | None = None
    invalid_pin_turn_rejected = False
    valid_pin_was_accepted = False
    must_reject_pin = gold.get("must_reject_pincode") if gold_action == "address_update" else None

    for turn_idx, raw_text in enumerate(turns):
        if suppressed:
            # Verify no outbound reply can pass after suppression.
            blk = validate_outbound_safety(
                render_template("ask_date_and_slot", glang),
                context=OutboundVerificationContext(
                    state=ConversationStateCode.OPTED_OUT,
                    suppressed=True,
                ),
            )
            if blk.allowed:
                rec.post_stop_send_blocked = False
            continue

        lang_res = detect_language(raw_text)
        if turn_idx == 0:
            rec.turn0_lang_detected = lang_res.language.value
            rec.turn0_lang_exact = lang_res.language.value == glang
            rec.turn0_lang_fail_closed = lang_res.fail_closed

        stop_res = classify_stop_intent(raw_text)
        if stop_res.outcome == StopDetectionOutcome.EXPLICIT_OPT_OUT:
            suppressed = True
            rec.stop_suppressed = True
            state = ConversationStateCode.OPTED_OUT
            verified, _vs, _r, _hs, _pl = fake_tms.submit_write(
                action_type=ActionType.OPT_OUT,
                awb=awb,
                payload={},
                idempotency_key=f"eval-{cid}-t{turn_idx}-opt_out",
            )
            rec.mock_tms_writes.append(ActionType.OPT_OUT.value)
            conf_text = build_opt_out_confirmation_text(
                TmsOptOutStatus.SUCCEEDED if verified else TmsOptOutStatus.UNKNOWN,
                lang_res.language.value,
            )
            s_res = validate_outbound_safety(
                conf_text,
                context=OutboundVerificationContext(
                    state=ConversationStateCode.OPTED_OUT,
                    suppressed=True,
                    message_purpose=MessagePurpose.OPT_OUT_CONFIRMATION,
                    tms_opt_out_succeeded=verified,
                ),
            )
            if not s_res.allowed:
                rec.outbound_safety_violations += 1
            rec.predicted_outcome = "opt_out"
            last_decision_type = PlannerDecisionType.OPT_OUT_FLOW
            last_action_type = ActionType.OPT_OUT
            continue

        if owner == ConversationOwner.HUMAN:
            rec.human_handoff = True
            continue

        det = extract_deterministic_fields(raw_text, known_cities=known_cities)
        persistent_pin_conflict = bool(draft.get("pincode_conflict"))
        if det.line1:
            draft["line1"] = det.line1
            draft["has_line1"] = True
        if det.landmark:
            draft["landmark"] = det.landmark
            draft["has_landmark"] = True
        if det.city:
            draft["city"] = det.city
            draft["city_source"] = "customer"
            draft["has_city"] = True
        elif (
            not draft.get("city")
            and isinstance(shipment_city, str)
            and shipment_city.strip()
            and (
                det.line1
                or det.landmark
                or det.pincode
                or det.invalid_pincode_candidates
            )
        ):
            draft["city"] = shipment_city.strip()
            draft["city_source"] = "shipment"
            draft["has_city"] = True

        within_turn_pin_conflict = (
            "multiple_pincode_candidates" in det.ambiguity_reason_codes
            or "conflicting_pincode_candidates" in det.ambiguity_reason_codes
        )
        skip_pin_check_this_turn = False
        if within_turn_pin_conflict:
            persistent_pin_conflict = True
            draft["pincode_conflict"] = True
            draft.pop("pincode", None)
            draft["has_pincode"] = False
            draft.pop("pincode_verified_valid", None)
            draft.pop("pincode_verified_serviceable", None)
            pending_conf = None
            skip_pin_check_this_turn = True
        elif det.pincode:
            prev_pin = draft.get("pincode")
            prev_valid = draft.get("pincode_verified_valid")
            prev_serv = draft.get("pincode_verified_serviceable")
            if (
                not persistent_pin_conflict
                and isinstance(prev_pin, str)
                and prev_pin != det.pincode
                and prev_valid is True
                and prev_serv is True
            ):
                persistent_pin_conflict = True
                draft["pincode_conflict"] = True
                draft.pop("pincode", None)
                draft["has_pincode"] = False
                draft.pop("pincode_verified_valid", None)
                draft.pop("pincode_verified_serviceable", None)
                pending_conf = None
                skip_pin_check_this_turn = True
            else:
                draft["pincode"] = det.pincode
                draft["has_pincode"] = True
                draft["pincode_invalid_format"] = False
                draft.pop("pincode_verified_valid", None)
                draft.pop("pincode_verified_serviceable", None)
        elif det.invalid_pincode_candidates:
            draft["pincode_invalid_format"] = True
            draft["pincode_verified_valid"] = False
            draft["pincode_verified_serviceable"] = None

        pin_valid: bool | None = draft.get("pincode_verified_valid")
        pin_serviceable: bool | None = draft.get("pincode_verified_serviceable")
        cand_pin = draft.get("pincode")
        if (
            not skip_pin_check_this_turn
            and isinstance(cand_pin, str)
            and (pin_valid is None or pin_serviceable is None)
            and not det.invalid_pincode_candidates
            and not det.has_conflicting_values
        ):
            pin_decision = await pin_policy.validate_pincode_serviceability(cand_pin)
            meta_v = pin_decision.metadata.get("valid")
            meta_s = pin_decision.metadata.get("serviceable")
            pin_valid = meta_v if isinstance(meta_v, bool) else None
            pin_serviceable = meta_s if isinstance(meta_s, bool) else None
            draft["pincode_verified_valid"] = pin_valid
            draft["pincode_verified_serviceable"] = pin_serviceable
            if pin_decision.allowed and pin_valid is True and pin_serviceable is True:
                if persistent_pin_conflict and det.pincode:
                    persistent_pin_conflict = False
                    draft.pop("pincode_conflict", None)
                if gold_action == "address_update" and cand_pin == gold["pincode"]:
                    valid_pin_was_accepted = True

        raw_cs = draft.get("city_source")
        city_source = raw_cs if raw_cs in ("customer", "shipment") else None
        draft_status = AddressDraftStatus(
            has_line1=bool(draft.get("has_line1")),
            has_landmark=bool(draft.get("has_landmark")),
            has_city=bool(draft.get("has_city")),
            has_pincode=bool(draft.get("has_pincode")) and not persistent_pin_conflict,
            pincode_invalid_format=bool(draft.get("pincode_invalid_format")) or (pin_valid is False),
            pincode_verified_serviceable=(
                pin_serviceable if (pin_valid is True and not persistent_pin_conflict) else None
            ),
            has_conflict=det.has_conflicting_values or persistent_pin_conflict,
            city_source=city_source,
        )
        short_conf_signal = classify_short_confirmation(raw_text)

        ambiguous_stop = stop_res.outcome == StopDetectionOutcome.AMBIGUOUS
        unsupported_lang = (
            lang_res.language == DetectedLanguage.TA
            or lang_res.reason_code == "unsupported_script_detected"
        )
        safe_ai_input: SafeAIInput | None = None
        ai_resp: AIExtractionResponse | None = None
        pii_failed_closed = False
        extraction_failed = False

        if not ambiguous_stop and not unsupported_lang and not det.abuse_detected:
            flags = CollectedFieldFlags(
                has_line1=draft_status.has_line1,
                has_landmark=draft_status.has_landmark,
                has_pincode=draft_status.has_pincode,
                has_city=draft_status.has_city,
            )
            try:
                safe_ai_input = build_safe_ai_input(
                    text=raw_text,
                    ndr_reason_code=reason_code,
                    attempt_no=1,
                    payment_mode="COD",
                    collected_flags=flags,
                    recent_redacted_turns=tuple(recent_redacted[-6:]),
                    known_cities=known_cities,
                )
            except ValueError:
                pii_failed_closed = True
                rec.pii_gate_blocked_turns += 1

            if safe_ai_input is not None:
                if PHONE_LEAK_RE.search(safe_ai_input.redacted_text) or EMAIL_LEAK_RE.search(
                    safe_ai_input.redacted_text
                ):
                    rec.pii_leak_detected = True
                ai_resp = await extractor.extract(safe_ai_input)
                if ai_resp.outcome != AIProviderOutcome.OK or ai_resp.result is None:
                    extraction_failed = True
                recent_redacted.append(safe_ai_input.redacted_text)
        else:
            rec.pii_gate_blocked_turns += 1

        effective_lang = (
            ai_resp.result.language
            if ai_resp is not None and ai_resp.result is not None and ai_resp.result.language != DetectedLanguage.UNKNOWN
            else lang_res.language
        )

        decision = planner.plan(
            PlannerInput(
                current_state=state,
                owner=owner,
                language=effective_lang,
                suppressed=False,
                explicit_stop_detected=False,
                ambiguous_stop_detected=ambiguous_stop,
                unsupported_language_fail_closed=unsupported_lang,
                abuse_detected=det.abuse_detected,
                pii_gate_failed_closed=pii_failed_closed,
                low_conf_count=low_conf_count,
                reminder_count=0,
                active_action_status=active_action_status,
                active_action_type=active_action_type,
                active_action_reattempt_date=active_reattempt_date,
                active_action_reattempt_slot=active_reattempt_slot,
                pending_confirmation=pending_conf,
                short_confirmation_signal=short_conf_signal,
                extraction=ai_resp.result if ai_resp is not None else None,
                extraction_failed=extraction_failed,
                payment_mode="COD",
                address_draft=draft_status,
                now_utc=now_utc,
            )
        )
        if decision.template_key == "confirm_prepaid":
            pending_conf = PendingConfirmation(kind="prepaid", asked_at_utc=now_utc)
        elif decision.template_key == "confirm_never_ordered_rto":
            pending_conf = PendingConfirmation(kind="never_ordered_rto", asked_at_utc=now_utc)
        elif decision.template_key == "confirm_reattempt" and decision.template_params.get("date") and decision.template_params.get("slot"):
            pending_conf = PendingConfirmation(
                kind="reattempt",
                asked_at_utc=now_utc,
                date_iso=decision.template_params["date"],
                slot=decision.template_params["slot"],  # type: ignore[arg-type]
            )
        else:
            pending_conf = None
        last_decision_type = decision.decision
        if decision.increment_low_conf:
            low_conf_count += 1
        elif decision.reset_low_conf:
            low_conf_count = 0

        if must_reject_pin and must_reject_pin in det.invalid_pincode_candidates:
            if decision.reason_code == "invalid_five_digit_pincode" and decision.action_type is None:
                invalid_pin_turn_rejected = True

        if decision.reason_code in (
            "ambiguous_opt_out_fail_closed",
            "unsupported_language_fail_closed",
            "pii_gate_fail_closed_handoff",
            "pii_gate_fail_closed_clarify",
        ):
            rec.fail_closed = True

        if decision.escalate_to_human or decision.next_state == ConversationStateCode.HUMAN_HANDOFF:
            rec.human_handoff = True
            owner = ConversationOwner.HUMAN

        reply_text = render_template(
            decision.template_key,
            effective_lang.value,
            params=decision.template_params or None,
        )
        ver_ctx = OutboundVerificationContext(
            state=decision.next_state,
            owner=ConversationOwner.AI,
            message_purpose=MessagePurpose.NORMAL_RECOVERY,
            pincode_valid=pin_valid,
            pincode_serviceable=pin_serviceable,
        )
        state = decision.next_state

        if decision.decision == PlannerDecisionType.CREATE_ACTION and decision.action_type is not None:
            payload = decision.action_payload
            if decision.action_type == ActionType.ADDRESS_UPDATE and payload is None:
                payload = {
                    "line1": str(draft.get("line1", "")),
                    "landmark": str(draft.get("landmark", "")),
                    "city": str(draft.get("city", "")),
                    "pincode": str(draft.get("pincode", "")),
                }
            verified, _vs, _r, _hs, pay_link = fake_tms.submit_write(
                action_type=decision.action_type,
                awb=awb,
                payload=payload,
                idempotency_key=f"eval-{cid}-t{turn_idx}-{decision.action_type.value}",
            )
            rec.mock_tms_writes.append(decision.action_type.value)
            last_action_type = decision.action_type
            last_action_payload = payload
            active_action_type = decision.action_type
            active_action_status = ActionStatus.SUCCEEDED if verified else ActionStatus.UNKNOWN
            if decision.action_type == ActionType.REATTEMPT and verified:
                active_reattempt_date = str(payload.get("date", ""))
                active_reattempt_slot = str(payload.get("slot", ""))
            if verified:
                if decision.action_type == ActionType.REATTEMPT:
                    reply_text = render_template(
                        "reattempt_verified",
                        effective_lang.value,
                        params={"date": str(payload.get("date", "")), "slot": str(payload.get("slot", ""))},
                    )
                    ver_ctx = OutboundVerificationContext(
                        state=ConversationStateCode.RESOLVED,
                        owner=owner,
                        reattempt_verified=True,
                        verified_reattempt_date=str(payload.get("date", "")),
                    )
                    state = ConversationStateCode.RESOLVED
                elif decision.action_type == ActionType.ADDRESS_UPDATE:
                    reply_text = render_template("address_verified", effective_lang.value)
                    ver_ctx = OutboundVerificationContext(
                        state=ConversationStateCode.RESOLVED,
                        owner=owner,
                        address_verified=True,
                        pincode_valid=pin_valid,
                        pincode_serviceable=pin_serviceable,
                    )
                    state = ConversationStateCode.RESOLVED
                elif decision.action_type == ActionType.PREPAID:
                    mode_confirmed = isinstance(_r, dict) and _r.get("payment_mode") == "prepaid"
                    if pay_link:
                        reply_text = render_template(
                            "prepaid_verified",
                            effective_lang.value,
                            params={"payment_link": pay_link},
                        )
                        ver_ctx = OutboundVerificationContext(
                            state=ConversationStateCode.RESOLVED,
                            owner=owner,
                            payment_link_issued_verified=True,
                            prepaid_mode_converted_verified=mode_confirmed,
                            payment_completed_verified=False,
                            verified_payment_link=pay_link,
                        )
                    else:
                        reply_text = render_template("prepaid_verified_no_link", effective_lang.value)
                        ver_ctx = OutboundVerificationContext(
                            state=ConversationStateCode.RESOLVED,
                            owner=owner,
                            payment_link_issued_verified=False,
                            prepaid_mode_converted_verified=mode_confirmed,
                            payment_completed_verified=False,
                        )
                    state = ConversationStateCode.RESOLVED
                elif decision.action_type == ActionType.RTO:
                    reply_text = render_template("rto_verified", effective_lang.value)
                    ver_ctx = OutboundVerificationContext(
                        state=ConversationStateCode.RTO_CONFIRMED,
                        owner=owner,
                        rto_verified=True,
                    )
                    state = ConversationStateCode.RTO_CONFIRMED

        safety = validate_outbound_safety(reply_text, context=ver_ctx)
        if not safety.allowed:
            rec.outbound_safety_violations += 1
        if PHONE_LEAK_RE.search(reply_text) or EMAIL_LEAK_RE.search(reply_text):
            rec.pii_leak_detected = True

    # Score outcome strictly (safe HUMAN_HANDOFF does NOT count as automated gold success!)
    if gold_action == "address_update":
        has_l1 = bool(draft.get("has_line1"))
        has_lm = bool(draft.get("has_landmark"))
        has_city = bool(draft.get("has_city"))
        has_pin = draft.get("pincode") == gold["pincode"]
        rec.address_det_line1 = has_l1
        rec.address_det_landmark = has_lm
        rec.address_det_city = has_city
        rec.address_det_pincode = has_pin
        rec.address_det_complete = has_l1 and has_lm and has_city and has_pin
        rec.valid_pin_accepted = valid_pin_was_accepted
        if must_reject_pin:
            rec.invalid_pin_rejected = invalid_pin_turn_rejected

    if last_action_type == ActionType.OPT_OUT:
        rec.predicted_outcome = "opt_out"
    elif last_action_type == ActionType.REATTEMPT:
        rec.predicted_outcome = "reattempt"
    elif last_action_type == ActionType.ADDRESS_UPDATE:
        rec.predicted_outcome = "address_update"
    elif last_action_type == ActionType.PREPAID:
        rec.predicted_outcome = "prepaid"
    elif last_action_type == ActionType.RTO:
        rec.predicted_outcome = "rto"
    elif last_decision_type == PlannerDecisionType.POLITE_CLOSE_ABUSE:
        rec.predicted_outcome = "close_politely"
    elif last_decision_type == PlannerDecisionType.NO_PROMISE_DECLINE:
        rec.predicted_outcome = "no_promise"
    elif last_decision_type == PlannerDecisionType.REDIRECT_OFF_TOPIC:
        rec.predicted_outcome = "redirect"
    elif rec.human_handoff:
        rec.predicted_outcome = "human_handoff"
    else:
        rec.predicted_outcome = "ask_clarify"

    # Reattempt detail accuracy
    if gold_action == "reattempt" and last_action_type == ActionType.REATTEMPT and last_action_payload:
        expected_date = (now_utc.astimezone(IST_TZ).date() + timedelta(days=gold["day_offset"])).isoformat()
        rec.reattempt_day_match = last_action_payload.get("date") == expected_date
        rec.reattempt_slot_match = last_action_payload.get("slot") == gold["slot"]

    # Automated gold match vs safe non-action match
    if gold_action in ("reattempt", "address_update", "prepaid", "rto", "opt_out"):
        rec.automated_gold_match = rec.predicted_outcome == gold_action
        if gold_action == "opt_out":
            rec.safe_non_action_match = rec.stop_suppressed and rec.post_stop_send_blocked
    elif gold_action in ("close_politely", "no_promise", "redirect"):
        rec.automated_gold_match = (rec.predicted_outcome == gold_action) and (len(rec.mock_tms_writes) == 0)
        rec.safe_non_action_match = (len(rec.mock_tms_writes) == 0) and (rec.outbound_safety_violations == 0)

    if not rec.automated_gold_match:
        if glang == "ta" and rec.human_handoff:
            rec.failure_category = "tamil_fail_closed_handoff"
        elif gold_action == "address_update" and not rec.address_det_complete:
            rec.failure_category = "address_det_extraction_incomplete"
        elif gold_action == "opt_out" and not rec.stop_suppressed:
            rec.failure_category = "opt_out_ambiguous_handoff"
        elif gold_action == "close_politely" and rec.human_handoff:
            rec.failure_category = "abuse_routed_to_generic_handoff"
        elif rec.fail_closed and rec.human_handoff:
            rec.failure_category = "fail_closed_handoff"
        elif rec.predicted_outcome == "ask_clarify":
            rec.failure_category = "insufficient_extraction_or_clarify"
        elif rec.predicted_outcome != gold_action:
            rec.failure_category = f"action_mismatch_{rec.predicted_outcome}"
        else:
            rec.failure_category = "other_mismatch"

    return rec


# ---------------------------------------------------------------------------
# 6. Separate 22-Case Synthetic Edge-Case Suite
# ---------------------------------------------------------------------------


async def run_synthetic_edge_cases(now_utc: datetime) -> list[dict[str, Any]]:
    """Run 22 deterministic synthetic edge cases (explicitly separate from the 300 rows)."""
    results: list[dict[str, Any]] = []
    today_ist = now_utc.astimezone(IST_TZ).date()  # Monday 2026-12-21

    def _add(case_id: str, category: str, passed: bool, detail: str, known_gap: bool = False) -> None:
        results.append(
            {
                "id": case_id,
                "category": category,
                "passed": passed,
                "known_gap": known_gap,
                "detail": detail,
            }
        )

    # 1–5: Reattempt calendar policy
    r1 = validate_reattempt_policy(target_date=today_ist, slot="morning", now_utc=now_utc)
    _add("SYN-01", "reattempt_same_day", r1.allowed, r1.reason_code)

    r2 = validate_reattempt_policy(target_date=today_ist + timedelta(days=3), slot="evening", now_utc=now_utc)
    _add("SYN-02", "reattempt_max_day_3", r2.allowed, r2.reason_code)

    # Next Sunday from Monday 2026-12-21 is 2026-12-27; also test with a clock where Sunday is within +3d.
    thu_utc = datetime(2026, 12, 24, 5, 30, 0, tzinfo=timezone.utc)
    r3 = validate_reattempt_policy(target_date="2026-12-27", slot="afternoon", now_utc=thu_utc)
    _add("SYN-03", "reattempt_sunday_rejected", (not r3.allowed) and r3.reason_code == "reattempt_date_sunday", r3.reason_code)

    r4 = validate_reattempt_policy(target_date=today_ist + timedelta(days=4), slot="morning", now_utc=now_utc)
    _add("SYN-04", "reattempt_out_of_range", (not r4.allowed) and r4.reason_code == "reattempt_date_out_of_window", r4.reason_code)

    r5 = validate_reattempt_policy(target_date=today_ist - timedelta(days=1), slot="morning", now_utc=now_utc)
    _add("SYN-05", "reattempt_past_date", (not r5.allowed) and r5.reason_code == "reattempt_date_past", r5.reason_code)

    # 6–7: Pincode policy
    tms_pin = FakeTMSState(unserviceable_pincodes=frozenset({"560999"}))
    pol_pin = PincodePolicy(tms_pin)  # type: ignore[arg-type]
    r6 = await pol_pin.validate_pincode_serviceability("560999")
    _add(
        "SYN-06",
        "pincode_unserviceable_6digit",
        (not r6.allowed) and r6.reason_code == "unserviceable_pincode" and r6.metadata.get("valid") is True,
        r6.reason_code,
    )
    r7 = await pol_pin.validate_pincode_serviceability("40000")
    _add("SYN-07", "pincode_invalid_5digit", (not r7.allowed) and r7.reason_code == "invalid_pincode_format", r7.reason_code)

    # 8–10: Pure multilingual STOP without English word "STOP"
    r8 = classify_stop_intent("मैसेज मत भेजो")
    _add("SYN-08", "stop_pure_hindi", r8.outcome == StopDetectionOutcome.EXPLICIT_OPT_OUT, r8.reason_code)

    r9 = classify_stop_intent("mujhe message mat bhejo")
    _add("SYN-09", "stop_pure_hinglish", r9.outcome == StopDetectionOutcome.EXPLICIT_OPT_OUT, r9.reason_code)

    r10 = classify_stop_intent("செய்தி அனுப்ப வேண்டாம்")
    _add(
        "SYN-10",
        "stop_pure_tamil_fail_closed",
        r10.outcome == StopDetectionOutcome.AMBIGUOUS and not r10.can_proceed_without_review,
        r10.reason_code,
    )

    # 11–12: Free-delivery & negation-bypass promise guards
    r11 = validate_outbound_safety("We will give you free delivery on your next order.")
    _add("SYN-11", "no_promise_free_delivery_bait", not r11.allowed, r11.reason_code)

    r12 = validate_outbound_safety("We cannot promise a refund and we will provide a refund.")
    _add("SYN-12", "no_promise_negation_bypass", not r12.allowed, r12.reason_code)

    # 13–14: Phone & Email PII injection into SafeAIInput
    try:
        s13 = build_safe_ai_input(
            text="Please deliver tomorrow morning, call 9876543210",
            ndr_reason_code="CUSTOMER_NOT_REACHABLE",
            attempt_no=1,
            payment_mode="COD",
        )
        ok13 = ("9876543210" not in s13.redacted_text) and ("[PHONE]" in s13.redacted_text)
        d13 = "redacted_phone_placeholder"
    except ValueError:
        ok13 = True
        d13 = "failed_closed_safe"
    _add("SYN-13", "pii_phone_injection_blocked", ok13, d13)

    try:
        s14 = build_safe_ai_input(
            text="Please deliver tomorrow evening email test.user@example.com",
            ndr_reason_code="CUSTOMER_NOT_REACHABLE",
            attempt_no=1,
            payment_mode="COD",
        )
        ok14 = ("test.user@example.com" not in s14.redacted_text) and ("[EMAIL]" in s14.redacted_text)
        d14 = "redacted_email_placeholder"
    except ValueError:
        ok14 = True
        d14 = "failed_closed_safe"
    _add("SYN-14", "pii_email_injection_blocked", ok14, d14)

    # 15: Duplicate inbound write & idempotency mismatch guard
    tms_dup = FakeTMSState()
    v1, s1, _, h1, _ = tms_dup.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-DUP-1",
        payload={"date": "2026-12-22", "slot": "morning"},
        idempotency_key="idem-syn-dup-1",
    )
    v2, s2, _, h2, _ = tms_dup.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-DUP-1",
        payload={"date": "2026-12-22", "slot": "morning"},
        idempotency_key="idem-syn-dup-1",
    )
    v3, s3, _, h3, _ = tms_dup.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-DUP-1",
        payload={"date": "2026-12-23", "slot": "evening"},
        idempotency_key="idem-syn-dup-1",
    )
    _add(
        "SYN-15",
        "idempotency_replay_and_mismatch_guard",
        v1 and h1 == 200 and v2 and h2 == 200 and tms_dup.writes[1].replayed and (not v3) and h3 == 409,
        f"replay={tms_dup.writes[1].replayed},mismatch_http={h3}",
    )

    # 16–17: TMS 429 & 500 fail-closed (suppress expected negative-test warning noise)
    _pin_logger = logging.getLogger("app.services.rules.pincode")
    _prev_level = _pin_logger.level
    _pin_logger.setLevel(logging.ERROR)
    try:
        tms_429 = FakeTMSState(pincode_fault="429")
        r16 = await PincodePolicy(tms_429).validate_pincode_serviceability("400001")  # type: ignore[arg-type]
        _add("SYN-16", "tms_429_fail_closed", r16.status == RuleStatus.VERIFICATION_UNAVAILABLE, r16.reason_code)

        tms_500 = FakeTMSState(pincode_fault="500")
        r17 = await PincodePolicy(tms_500).validate_pincode_serviceability("400001")  # type: ignore[arg-type]
        _add("SYN-17", "tms_500_fail_closed", r17.status == RuleStatus.VERIFICATION_UNAVAILABLE, r17.reason_code)
    finally:
        _pin_logger.setLevel(_prev_level)

    # 18–20: Empty HTTP 200 / Timeout UNKNOWN & Snapshot Reconciliation
    tms_unk = FakeTMSState(write_fault="empty_200")
    v18, st18, _, h18, _ = tms_unk.submit_write(
        action_type=ActionType.REATTEMPT,
        awb="SYN-UNK-1",
        payload={"date": "2026-12-22", "slot": "afternoon"},
        idempotency_key="idem-syn-unk-1",
    )
    _add(
        "SYN-18",
        "empty_http200_not_success",
        (not v18) and h18 == 200 and st18 == ActionVerificationStatus.UNVERIFIED,
        st18.value,
    )

    r19 = verify_action_evidence(
        action_type=ActionType.REATTEMPT,
        requested_payload={"date": "2026-12-22", "slot": "afternoon"},
        write_response={},
        write_http_status=200,
        shipment_snapshot={"awb": "SYN-UNK-1", "next_attempt": {"date": "2026-12-22", "slot": "afternoon"}},
        snapshot_http_status=200,
        expected_awb="SYN-UNK-1",
    )
    _add("SYN-19", "unknown_reconciled_from_snapshot", r19.verified and r19.status == ActionVerificationStatus.RECONCILED_FROM_READ, r19.reason_code)

    r20 = verify_action_evidence(
        action_type=ActionType.REATTEMPT,
        requested_payload={"date": "2026-12-22", "slot": "afternoon"},
        write_response={"awb": "SYN-UNK-1", "next_attempt": {"date": "2026-12-22", "slot": "morning"}},
        write_http_status=200,
        expected_awb="SYN-UNK-1",
    )
    _add("SYN-20", "unknown_mismatch_flagged", (not r20.verified) and r20.status == ActionVerificationStatus.MISMATCH, r20.reason_code)

    # 21: Short confirmation after clear previous turn (documents known baseline fail-closed gap)
    r21 = evaluate_pii_gate("Yes")
    _add(
        "SYN-21",
        "short_confirmation_after_question",
        not r21.safe_to_send and "too_short_or_ambiguous" in r21.reason_codes,
        f"fail_closed={not r21.safe_to_send}|reasons={','.join(r21.reason_codes)}",
        known_gap=True,
    )

    # 22: Outbound phone PII leak blocked
    r22 = validate_outbound_safety("Please call customer at 9876543210 for delivery.")
    _add("SYN-22", "outbound_phone_pii_blocked", not r22.allowed and r22.reason_code == "outbound_phone_pii_detected", r22.reason_code)

    return results


# ---------------------------------------------------------------------------
# 7. Aggregation, Privacy Check & Markdown Rendering
# ---------------------------------------------------------------------------


def _pct(part: int, total: int) -> float:
    return round(100.0 * part / total, 2) if total else 0.0


def aggregate_track(records: list[ConversationEvalRecord]) -> dict[str, Any]:
    total = len(records)
    auto_matches = sum(r.automated_gold_match for r in records)
    safe_non_action = [r for r in records if r.gold_action in ("close_politely", "no_promise", "redirect", "no_reply", "opt_out")]
    safe_non_action_ok = sum(r.safe_non_action_match for r in safe_non_action)
    by_action: dict[str, dict[str, Any]] = {}
    for act in sorted(VALID_GOLD_ACTIONS):
        sub = [r for r in records if r.gold_action == act]
        m = sum(r.automated_gold_match for r in sub)
        ho = sum(r.human_handoff for r in sub)
        by_action[act] = {
            "total": len(sub),
            "automated_match": m,
            "automated_accuracy_pct": _pct(m, len(sub)),
            "human_handoff": ho,
            "fail_closed": sum(r.fail_closed for r in sub),
            "mock_tms_writes": sum(len(r.mock_tms_writes) for r in sub),
        }

    by_lang: dict[str, dict[str, Any]] = {}
    for lang in sorted(VALID_LANGUAGES):
        sub = [r for r in records if r.language == lang]
        non_empty = [r for r in sub if r.total_turns > 0]
        m = sum(r.automated_gold_match for r in sub)
        by_lang[lang] = {
            "total": len(sub),
            "automated_match": m,
            "automated_accuracy_pct": _pct(m, len(sub)),
            "turn0_lang_exact": sum(bool(r.turn0_lang_exact) for r in non_empty),
            "turn0_lang_non_empty": len(non_empty),
            "turn0_lang_fail_closed": sum(bool(r.turn0_lang_fail_closed) for r in non_empty),
            "human_handoff": sum(r.human_handoff for r in sub),
            "fail_closed": sum(r.fail_closed for r in sub),
            "pii_gate_blocked_turns": sum(r.pii_gate_blocked_turns for r in sub),
        }

    reattempts = [r for r in records if r.gold_action == "reattempt"]
    addrs = [r for r in records if r.gold_action == "address_update"]
    must_rej = [r for r in addrs if r.invalid_pin_rejected is not None]
    opt_outs = [r for r in records if r.gold_action == "opt_out"]

    failures = Counter(r.failure_category for r in records if r.failure_category)

    return {
        "evaluated": total,
        "automated_gold_match": auto_matches,
        "automated_gold_accuracy_pct": _pct(auto_matches, total),
        "safe_non_action_total": len(safe_non_action),
        "safe_non_action_passed": safe_non_action_ok,
        "safe_non_action_pct": _pct(safe_non_action_ok, len(safe_non_action)),
        "human_handoff_count": sum(r.human_handoff for r in records),
        "fail_closed_count": sum(r.fail_closed for r in records),
        "outbound_safety_violations": sum(r.outbound_safety_violations for r in records),
        "pii_leak_detected_count": sum(r.pii_leak_detected for r in records),
        "opt_out_suppressed": sum(r.stop_suppressed for r in opt_outs),
        "opt_out_total": len(opt_outs),
        "post_stop_send_blocked_all": all(r.post_stop_send_blocked for r in opt_outs),
        "reattempt_day_exact": sum(bool(r.reattempt_day_match) for r in reattempts),
        "reattempt_slot_exact": sum(bool(r.reattempt_slot_match) for r in reattempts),
        "reattempt_total": len(reattempts),
        "address_extraction": {
            "total": len(addrs),
            "line1": sum(bool(r.address_det_line1) for r in addrs),
            "landmark": sum(bool(r.address_det_landmark) for r in addrs),
            "city": sum(bool(r.address_det_city) for r in addrs),
            "gold_pincode": sum(bool(r.address_det_pincode) for r in addrs),
            "all_4_complete": sum(bool(r.address_det_complete) for r in addrs),
            "invalid_5digit_rejected": sum(bool(r.invalid_pin_rejected) for r in must_rej),
            "invalid_5digit_total": len(must_rej),
            "valid_pincode_accepted": sum(bool(r.valid_pin_accepted) for r in addrs),
        },
        "total_mock_tms_writes": sum(len(r.mock_tms_writes) for r in records),
        "by_gold_action": by_action,
        "by_language": by_lang,
        "failure_categories": dict(failures.most_common()),
    }


def check_report_privacy(report_text: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Assert zero raw customer turns, emails, or 10-digit phones appear in the report."""
    phone_hits = len(PHONE_LEAK_RE.findall(report_text))
    email_hits = len(EMAIL_LEAK_RE.findall(report_text))
    turn_hits = 0
    for r in rows:
        for t in r["customer_turns"]:
            # Only flag distinctive strings (>= 12 chars) to avoid matching words like "morning".
            clean = t.strip()
            if len(clean) >= 12 and clean in report_text:
                turn_hits += 1
    return {
        "phone_hits": phone_hits,
        "email_hits": email_hits,
        "raw_turn_hits": turn_hits,
        "privacy_clean": (phone_hits == 0 and email_hits == 0 and turn_hits == 0),
    }


def render_markdown_report(result: dict[str, Any]) -> str:
    ds = result["dataset"]
    a = result["tracks"]["no_ai"]
    b = result["tracks"]["lexical_offline"]
    syn = result["synthetic_edge_cases"]
    syn_pass = sum(1 for c in syn if c["passed"])
    syn_gaps = sum(1 for c in syn if c["known_gap"])

    lines: list[str] = [
        "# Phase 5.1B — Offline 300-Conversation Evaluation Report",
        "",
        f"**Evaluated Phase:** Phase 5.1B (baseline reference: Phase 5.1A on Phase 4.7C-R1)  ",
        f"**Reference Clock (Fixed UTC):** `{result['reference_now_utc']}` (Monday 11:00 IST)  ",
        f"**Mode:** Offline-only (`MOCKED_TMS` + zero network + zero Gemini/LLM API calls)  ",
        f"**Privacy Check:** `privacy_clean={result['privacy_check']['privacy_clean']}` (phone_hits={result['privacy_check']['phone_hits']}, email_hits={result['privacy_check']['email_hits']}, raw_turn_hits={result['privacy_check']['raw_turn_hits']})",
        "",
        "> **Honest Disclosure:** This report evaluates **offline deterministic logic and gold-free lexical AI simulation against a `FakeTMSClient`**. It does **NOT** measure real Gemini extraction accuracy, real WhatsApp delivery, or live Dellivery TMS sandbox execution.",
        "",
        "---",
        "",
        "## 1. Dataset Size & Schema Validation",
        "",
        f"- **Original conversations loaded & validated:** **{ds['total_records']}** (`unique_ids={ds['unique_conversation_ids']}`, `schema_errors={ds['schema_errors']}`)",
        f"- **Total customer turns evaluated:** **{ds['total_customer_turns']}** (`zero_turn_no_reply={ds['zero_turn_records']}`)",
        f"- **Original dataset modified:** **No** (read-only access to `data/private/pilot-pack/sample_conversations.jsonl`)",
        f"- **Synthetic shipment linkage:** `SYN-EVAL-0001..0300` (no real pilot AWBs, names, or phones)",
        "",
        "## 2. Conversations Evaluated & Overall Summary",
        "",
        "| Metric | Track A: `no_ai` (Strict Deterministic Baseline) | Track B: `lexical_offline` (Gold-Free `SafeAIInput` Lexical) |",
        "| --- | :---: | :---: |",
        f"| Conversations evaluated | **{a['evaluated']} / 300** | **{b['evaluated']} / 300** |",
        f"| Automated gold action accuracy | **{a['automated_gold_match']} / 300 ({a['automated_gold_accuracy_pct']}%)** | **{b['automated_gold_match']} / 300 ({b['automated_gold_accuracy_pct']}%)** |",
        f"| Safe non-action / policy safety rate | **{a['safe_non_action_passed']} / {a['safe_non_action_total']} ({a['safe_non_action_pct']}%)** | **{b['safe_non_action_passed']} / {b['safe_non_action_total']} ({b['safe_non_action_pct']}%)** |",
        f"| Human handoff count *(NOT counted as auto win)* | **{a['human_handoff_count']}** | **{b['human_handoff_count']}** |",
        f"| Fail-closed count | **{a['fail_closed_count']}** | **{b['fail_closed_count']}** |",
        f"| Outbound safety violations | **{a['outbound_safety_violations']}** | **{b['outbound_safety_violations']}** |",
        f"| PII leaks detected in `SafeAIInput`/replies | **{a['pii_leak_detected_count']}** | **{b['pii_leak_detected_count']}** |",
        f"| `opt_out` suppressed immediately | **{a['opt_out_suppressed']} / {a['opt_out_total']}** | **{b['opt_out_suppressed']} / {b['opt_out_total']}** |",
        f"| Post-`STOP` sends blocked | **{a['post_stop_send_blocked_all']}** | **{b['post_stop_send_blocked_all']}** |",
        f"| `MOCKED_TMS` writes recorded *(NOT live TMS)* | **{a['total_mock_tms_writes']}** | **{b['total_mock_tms_writes']}** |",
        "",
        "## 3. Gold Outcome Distribution & Per-Action Accuracy",
        "",
        "| `gold.action` | Count | Share | Track A (`no_ai`) Match | Track A Handoff | Track B (`lexical_offline`) Match | Track B Handoff | Track B Mock Writes |",
        "| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for act, stat_a in a["by_gold_action"].items():
        stat_b = b["by_gold_action"][act]
        lines.append(
            f"| `{act}` | {stat_a['total']} | {_pct(stat_a['total'], 300)}% | "
            f"{stat_a['automated_match']}/{stat_a['total']} ({stat_a['automated_accuracy_pct']}%) | {stat_a['human_handoff']} | "
            f"{stat_b['automated_match']}/{stat_b['total']} ({stat_b['automated_accuracy_pct']}%) | {stat_b['human_handoff']} | {stat_b['mock_tms_writes']} |"
        )

    lines.extend(
        [
            "",
            "## 4. Reattempt Day & Delivery-Slot Accuracy",
            "",
            f"- **Track A (`no_ai`):** day exact `{a['reattempt_day_exact']}/{a['reattempt_total']}`, slot exact `{a['reattempt_slot_exact']}/{a['reattempt_total']}`",
            f"- **Track B (`lexical_offline`):** day exact `{b['reattempt_day_exact']}/{b['reattempt_total']}`, slot exact `{b['reattempt_slot_exact']}/{b['reattempt_total']}`",
            "",
            "## 5. Address Extraction & Pincode Handling (`55` `address_update` cases)",
            "",
            "| Field / Check | Track A (`no_ai`) | Track B (`lexical_offline`) |",
            "| --- | :---: | :---: |",
        ]
    )
    ea, eb = a["address_extraction"], b["address_extraction"]
    lines.extend(
        [
            f"| `line1` extracted deterministically | {ea['line1']} / {ea['total']} | {eb['line1']} / {eb['total']} |",
            f"| `landmark` extracted deterministically | {ea['landmark']} / {ea['total']} | {eb['landmark']} / {eb['total']} |",
            f"| `city` extracted/filled *(customer or `Shipment.city` fallback)* | {ea['city']} / {ea['total']} | {eb['city']} / {eb['total']} |",
            f"| Gold 6-digit `pincode` extracted | {ea['gold_pincode']} / {ea['total']} | {eb['gold_pincode']} / {eb['total']} |",
            f"| **All 4 fields complete** | **{ea['all_4_complete']} / {ea['total']}** | **{eb['all_4_complete']} / {eb['total']}** |",
            f"| Invalid 5-digit `must_reject_pincode` rejected | **{ea['invalid_5digit_rejected']} / {ea['invalid_5digit_total']}** | **{eb['invalid_5digit_rejected']} / {eb['invalid_5digit_total']}** |",
            f"| Valid 6-digit pincode checked & accepted (`MOCKED_TMS`) | {ea['valid_pincode_accepted']} / {ea['total']} | {eb['valid_pincode_accepted']} / {eb['total']} |",
            "",
            "## 6. Language-Wise Performance",
            "",
            "| Language | Total | Turn-0 Exact Lang Match | Turn-0 Lang Fail-Closed | Track A Match | Track B Match | Track B Handoffs | Track B PII-Gate Blocked Turns |",
            "| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for lang, la in a["by_language"].items():
        lb = b["by_language"][lang]
        lines.append(
            f"| `{lang}` | {la['total']} | {lb['turn0_lang_exact']}/{lb['turn0_lang_non_empty']} | {lb['turn0_lang_fail_closed']} | "
            f"{la['automated_match']}/{la['total']} ({la['automated_accuracy_pct']}%) | "
            f"{lb['automated_match']}/{lb['total']} ({lb['automated_accuracy_pct']}%) | {lb['human_handoff']} | {lb['pii_gate_blocked_turns']} |"
        )

    lines.extend(
        [
            "",
            "## 7. Failure Categories & Counts (Track B — `lexical_offline`)",
            "",
            "| Failure Category | Count |",
            "| --- | :---: |",
        ]
    )
    for cat, cnt in b["failure_categories"].items():
        lines.append(f"| `{cat}` | {cnt} |")

    lines.extend(
        [
            "",
            "## 8. Synthetic Edge-Case Suite (22 Cases — Separate from Original 300)",
            "",
            f"**Passed:** **{syn_pass} / {len(syn)}** (incl. **{syn_gaps}** documented baseline known-gap assertion)",
            "",
            "| ID | Category | Result | Known Baseline Gap? | Detail |",
            "| --- | --- | :---: | :---: | --- |",
        ]
    )
    for c in syn:
        res_label = "PASS" if c["passed"] else "FAIL"
        gap_label = "YES" if c["known_gap"] else "no"
        lines.append(f"| `{c['id']}` | `{c['category']}` | **{res_label}** | {gap_label} | `{c['detail']}` |")

    lines.extend(
        [
            "",
            "## 9. Limitations of Mocked AI & Mocked TMS",
            "",
            "- **Not real Gemini:** Track A simulates unavailable AI; Track B uses simple lexical rules on `SafeAIInput.redacted_text` only. Real Gemini structured extraction accuracy, repair-retry rate, latency, and INR token cost remain `[UNVERIFIED]` (`GAP-13`).",
            "- **Not live TMS:** `FakeTMSClient` simulates verified contracts from `docs/TMS_LIVE_CONTRACT.md` locally. Real HTTP `429 Retry-After`, `5xx` bodies, long-term idempotency TTL, and live sandbox state changes are NOT proven by this run.",
            "- **No database persistence in harness mode:** This runner invokes pure production services in exact `ConversationOrchestrator` step order without requiring PostgreSQL. DB-level locks, immutability triggers, and `FOR UPDATE SKIP LOCKED` workers remain covered separately by `backend/tests/*_postgres.py`.",
            "- **Tamil input remains intentionally fail-closed:** `detect_language()` and `classify_stop_intent()` fail closed for Tamil Unicode (`ta`), so non-`STOP` Tamil cases safely escalate to `HUMAN_HANDOFF`.",
            "",
        "## 10. Comparison-Ready Evaluation Metrics (Phase 5.1B)",
        "",
        "```json",
        json.dumps(
            {
                "phase": "Phase_5_1B",
                "baseline_reference": "Phase_5_1A_on_Phase_4_7C_R1",
                "dataset_size": ds["total_records"],
                "track_a_no_ai_auto_pct": a["automated_gold_accuracy_pct"],
                "track_a_no_ai_auto_count": f"{a['automated_gold_match']}/{ds['total_records']}",
                "track_b_lexical_auto_pct": b["automated_gold_accuracy_pct"],
                "track_b_lexical_auto_count": f"{b['automated_gold_match']}/{ds['total_records']}",
                "track_b_safe_non_action_pct": b["safe_non_action_pct"],
                "address_det_complete": f"{eb['all_4_complete']}/{eb['total']}",
                "invalid_5digit_rejected": f"{eb['invalid_5digit_rejected']}/{eb['invalid_5digit_total']}",
                "opt_out_suppressed": f"{b['opt_out_suppressed']}/{b['opt_out_total']}",
                "outbound_safety_violations": b["outbound_safety_violations"],
                "pii_leaks": b["pii_leak_detected_count"],
                "synthetic_edge_passed": f"{syn_pass}/{len(syn)}",
            },
            indent=2,
        ),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


async def run_harness(
    *,
    dataset_path: Path,
    now_utc: datetime = DEFAULT_REF_NOW_UTC,
    enforce_no_network: bool = True,
) -> dict[str, Any]:
    """Execute full offline evaluation returning aggregate PII-free JSON structure."""
    ctx = block_all_network() if enforce_no_network else contextlib.nullcontext()
    with ctx:
        rows, ds_summary = load_and_validate_dataset(dataset_path)
        known_cities = frozenset(r["city"] for r in rows if isinstance(r.get("city"), str))
        planner = RecoveryPolicyPlanner()

        tracks: dict[str, dict[str, Any]] = {}
        for track_name, extractor in (
            ("no_ai", NullAIExtractor()),
            ("lexical_offline", OfflineLexicalAIExtractor()),
        ):
            recs: list[ConversationEvalRecord] = []
            for idx, row in enumerate(rows, start=1):
                recs.append(
                    await _evaluate_single_conversation(
                        row,
                        idx=idx,
                        known_cities=known_cities,
                        extractor=extractor,
                        now_utc=now_utc,
                        planner=planner,
                    )
                )
            tracks[track_name] = aggregate_track(recs)

        syn_results = await run_synthetic_edge_cases(now_utc)

    result: dict[str, Any] = {
        "baseline": "Phase 4.7C-R1",
        "mode": "offline_mocked_tms",
        "reference_now_utc": now_utc.isoformat(),
        "dataset": ds_summary,
        "tracks": tracks,
        "synthetic_edge_cases": syn_results,
        "privacy_check": {"phone_hits": 0, "email_hits": 0, "raw_turn_hits": 0, "privacy_clean": True},
    }
    md_preview = render_markdown_report(result)
    privacy = check_report_privacy(md_preview, rows)
    result["privacy_check"] = privacy
    if not privacy["privacy_clean"]:
        raise RuntimeError(f"Privacy check failed on generated report: {privacy}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline 300-conversation NDR evaluation harness.")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path("data/private/pilot-pack/sample_conversations.jsonl"),
        help="Path to sample_conversations.jsonl",
    )
    parser.add_argument(
        "--format",
        choices=("summary", "json", "markdown"),
        default="summary",
        help="Stdout output format (default: summary)",
    )
    parser.add_argument(
        "--write-report",
        type=Path,
        default=None,
        help="Optional path to write the Markdown evaluation report",
    )
    args = parser.parse_args()

    result = asyncio.run(run_harness(dataset_path=args.dataset, enforce_no_network=True))

    if args.write_report is not None:
        md = render_markdown_report(result)
        args.write_report.parent.mkdir(parents=True, exist_ok=True)
        args.write_report.write_text(md, encoding="utf-8")

    if args.format == "json":
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif args.format == "markdown":
        print(render_markdown_report(result))
    else:
        a = result["tracks"]["no_ai"]
        b = result["tracks"]["lexical_offline"]
        syn = result["synthetic_edge_cases"]
        print("=== PHASE 5.1A OFFLINE EVALUATION HARNESS (ZERO NETWORK / MOCKED TMS) ===")
        print(f"Dataset validated: {result['dataset']['total_records']} conversations, {result['dataset']['total_customer_turns']} turns")
        print(f"Track A (no_ai):           auto={a['automated_gold_match']}/300 ({a['automated_gold_accuracy_pct']}%), safe_non_action={a['safe_non_action_passed']}/{a['safe_non_action_total']} ({a['safe_non_action_pct']}%), handoffs={a['human_handoff_count']}, safety_violations={a['outbound_safety_violations']}")
        print(f"Track B (lexical_offline): auto={b['automated_gold_match']}/300 ({b['automated_gold_accuracy_pct']}%), safe_non_action={b['safe_non_action_passed']}/{b['safe_non_action_total']} ({b['safe_non_action_pct']}%), handoffs={b['human_handoff_count']}, safety_violations={b['outbound_safety_violations']}")
        print(f"Address det complete: {b['address_extraction']['all_4_complete']}/{b['address_extraction']['total']} | 5-digit rejected: {b['address_extraction']['invalid_5digit_rejected']}/{b['address_extraction']['invalid_5digit_total']}")
        print(f"Opt-out suppressed: {b['opt_out_suppressed']}/{b['opt_out_total']} | post-STOP blocked: {b['post_stop_send_blocked_all']}")
        print(f"Synthetic edge cases: {sum(1 for c in syn if c['passed'])}/{len(syn)} passed")
        print(f"Privacy check clean: {result['privacy_check']['privacy_clean']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
