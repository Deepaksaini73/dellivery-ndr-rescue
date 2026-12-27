"""Focused regression tests for Phase 3 final review fixes (Fixes A & B).

Fix A: Pincode metadata preserves exact distinction between TMS valid=True,
       valid=False, serviceable=True, serviceable=False, and unavailable/None.
Fix B: Multilingual outbound safety validates EN, HI, Hinglish, and TA without
       LLM calls, blocks compound negation+promise bypasses, rejects unverified
       multilingual TMS claims, fails closed on unsupported scripts, and
       preserves legitimate decline templates.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.models.conversation import ConversationState
from app.models.enums import (
    ConversationOwner,
    ConversationStateCode,
    MessagePurpose,
    NdrSource,
    TmsOptOutStatus,
)
from app.models.tenant import Tenant
from app.services.actions.executor import ActionExecutor
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import (
    AIExtractionResult,
    AIIntent,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    FakeAIExtractor,
    TokenUsage,
)
from app.services.conversation import (
    ConversationOrchestrator,
    OutboundVerificationContext,
    render_template,
)
from app.services.conversation import orchestrator as orch_module
from app.services.conversation import safety_guard as sg_module
from app.services.conversation.safety_guard import validate_outbound_safety
from app.services.conversation.templates import _TEMPLATES
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService
from app.services.outbox.service import TransactionalOutboxService
from app.services.rules.models import RuleStatus
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import (
    SuppressionService,
    build_opt_out_confirmation_text,
)
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.reads import TMSReadService
from app.services.tms.retry import RetryPolicy
from app.services.tms.writes import TMSWriteService

_NOW = datetime.now(timezone.utc)
_SUPPORTED_LANGS = ("en", "hi", "hinglish", "ta")


def _make_pincode_policy(handler) -> tuple[PincodePolicy, TMSClient]:
    cfg = TMSClientConfig(api_key="test-key", retry_policy=RetryPolicy(max_attempts=1))
    client = TMSClient(cfg, transport=httpx.MockTransport(handler))
    return PincodePolicy(TMSReadService(client)), client


# ---------------------------------------------------------------------------
# Fix A — PincodePolicy unit tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_pin", "http_status", "body", "exc", "exp_allowed", "exp_status", "exp_reason", "exp_valid", "exp_serv"),
    [
        ("400001", 200, {"pincode": "400001", "valid": True, "serviceable": True}, None, True, RuleStatus.ALLOWED, "pincode_serviceable", True, True),
        ("400002", 200, {"pincode": "400002", "valid": True, "serviceable": False}, None, False, RuleStatus.POLICY_REJECTED, "unserviceable_pincode", True, False),
        ("400003", 200, {"pincode": "400003", "valid": False, "serviceable": False}, None, False, RuleStatus.POLICY_REJECTED, "invalid_pincode", False, False),
        ("400004", 200, {"pincode": "400004", "valid": False, "serviceable": None}, None, False, RuleStatus.VERIFICATION_UNAVAILABLE, "pincode_flags_missing", False, None),
        ("400005", 200, {"pincode": "400005", "valid": None, "serviceable": True}, None, False, RuleStatus.VERIFICATION_UNAVAILABLE, "pincode_flags_missing", None, True),
        ("400006", 404, {"error": {"code": "not_found", "message": "missing"}}, None, False, RuleStatus.POLICY_REJECTED, "pincode_not_found", None, None),
        ("400007", 500, None, httpx.ReadTimeout("timeout"), False, RuleStatus.VERIFICATION_UNAVAILABLE, "pincode_verification_unavailable", None, None),
        ("40001", 200, {}, None, False, RuleStatus.VALIDATION_ERROR, "invalid_pincode_format", False, None),
    ],
)
def test_pincode_policy_preserves_exact_valid_and_serviceable_flags(
    raw_pin,
    http_status,
    body,
    exc,
    exp_allowed,
    exp_status,
    exp_reason,
    exp_valid,
    exp_serv,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if exc is not None:
            raise exc
        return httpx.Response(http_status, json=body)

    async def _run() -> None:
        policy, client = _make_pincode_policy(handler)
        try:
            dec = await policy.validate_pincode_serviceability(raw_pin)
            assert dec.allowed is exp_allowed
            assert dec.status == exp_status
            assert dec.reason_code == exp_reason
            assert dec.metadata.get("valid") is exp_valid
            assert dec.metadata.get("serviceable") is exp_serv
        finally:
            await client.aclose()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Fix A — ConversationOrchestrator PostgreSQL tests
# ---------------------------------------------------------------------------


@pytest.fixture()
def pg_session_factory():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        yield None
        return
    engine = create_engine(url, future=True)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _setup_conv(session_factory):
    cipher = PIIEnvelopeCipher(active_key=bytes([9]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"test-pepper-secret-at-least-32-chars", key_version="v1")
    tenant_id = uuid.uuid4()
    with session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tenant_id, name=f"fixa-{tenant_id.hex[:8]}", is_eval_tenant=True))
    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    raw_ndr = {
        "ndr_id": f"NDR-{uuid.uuid4().hex[:8]}",
        "awb": f"AWB{uuid.uuid4().hex[:10].upper()}",
        "brand": "DemoBrand",
        "payment_mode": "COD",
        "cod_amount": 750,
        "reason_code": "ADDRESS_INCOMPLETE",
        "courier_remark": "Missing pincode",
        "attempt_no": 1,
        "attempted_at": _NOW.isoformat(),
        "customer": {"phone": "9876543211", "preferred_language": "en"},
        "address": {"city": "Mumbai", "pincode": "400001", "line1": "Flat 2 Sample"},
    }
    with session_factory() as s:
        res = ing.ingest_event(
            s,
            tenant=TenantContext(tenant_id=tenant_id, is_eval=True),
            raw_event=raw_ndr,
            source=NdrSource.EVAL,
        )
    assert res.conversation_id is not None
    return tenant_id, res.conversation_id, cipher, hasher


@pytest.mark.parametrize(
    ("pin_response_mode", "exp_valid", "exp_serv"),
    [
        ("valid_serviceable", True, True),
        ("valid_unserviceable", True, False),
        ("invalid", False, False),
        ("unavailable", None, None),
    ],
)
def test_orchestrator_preserves_exact_pincode_flags_and_outbound_context(
    pg_session_factory,
    monkeypatch,
    pin_response_mode: str,
    exp_valid: bool | None,
    exp_serv: bool | None,
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, cipher, hasher = _setup_conv(pg_session_factory)
    captured_contexts: list[OutboundVerificationContext] = []
    real_validate = sg_module.validate_outbound_safety

    def spy_validate(text, *, context=None):
        if context is not None:
            captured_contexts.append(context)
        return real_validate(text, context=context)

    monkeypatch.setattr(orch_module, "validate_outbound_safety", spy_validate)

    def tms_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and "/pincodes/" in str(request.url):
            if pin_response_mode == "valid_serviceable":
                return httpx.Response(200, json={"pincode": "400001", "valid": True, "serviceable": True})
            if pin_response_mode == "valid_unserviceable":
                return httpx.Response(200, json={"pincode": "400001", "valid": True, "serviceable": False})
            if pin_response_mode == "invalid":
                return httpx.Response(200, json={"pincode": "400001", "valid": False, "serviceable": False})
            raise httpx.ReadTimeout("tms down")
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "not found"}})

    ai_addr = FakeAIExtractor.valid(
        AIExtractionResult(
            intent=AIIntent.ADDRESS_CORRECTION,
            confidence=0.92,
            language=DetectedLanguage.EN,
            language_confidence=0.95,
            entities=ExtractedNonPIIEntities(),
        ),
        usage=TokenUsage(input_tokens=50, output_tokens=20, total_tokens=70),
    )

    cfg = TMSClientConfig(api_key="test-tms-key", retry_policy=RetryPolicy(max_attempts=1))

    async def _run() -> None:
        client = TMSClient(cfg, transport=httpx.MockTransport(tms_handler))
        try:
            reads = TMSReadService(client)
            writes = TMSWriteService(client)
            pin_policy = PincodePolicy(reads)
            sup = SuppressionService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _NOW)
            outbox = TransactionalOutboxService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: _NOW)
            revs = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, pincode_policy=pin_policy, utc_clock=lambda: _NOW)
            executor = ActionExecutor(
                session_factory=pg_session_factory,
                tms_client=client,
                write_service=writes,
                cipher=cipher,
                phone_hasher=hasher,
                pincode_policy=pin_policy,
                utc_clock=lambda: _NOW,
            )
            orch = ConversationOrchestrator(
                session_factory=pg_session_factory,
                cipher=cipher,
                phone_hasher=hasher,
                ai_extractor=ai_addr,
                model_name="gemini-test-flash",
                suppression_service=sup,
                outbox_service=outbox,
                revision_creator=revs,
                action_executor=executor,
                pincode_policy=pin_policy,
                utc_clock=lambda: _NOW,
            )
            await orch.handle_inbound_turn(
                tenant_id=tid,
                conversation_id=cid,
                raw_text="My pincode is 400001",
                external_msg_id=f"fixa-{pin_response_mode}",
                is_eval=True,
            )
        finally:
            await client.aclose()

    asyncio.run(_run())

    with pg_session_factory() as s:
        state = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
        collected = dict(state.collected_data or {})
        assert collected.get("pincode_verified_valid") is exp_valid
        assert collected.get("pincode_verified_serviceable") is exp_serv

    assert captured_contexts, "Expected validate_outbound_safety to be invoked"
    assert captured_contexts[-1].pincode_valid is exp_valid
    assert captured_contexts[-1].pincode_serviceable is exp_serv


def test_post_execution_reply_never_infers_pincode_valid_when_missing() -> None:
    _text, _state, ver_ctx = ConversationOrchestrator._build_post_execution_reply(
        action_type=ActionType_ADDRESS_UPDATE(),
        action_payload={"line1": "Flat 1", "landmark": "Temple", "city": "Mumbai", "pincode": "400001"},
        exec_outcome=ExecutionOutcome_SUCCEEDED(),
        payment_link=None,
        language="en",
        owner=ConversationOwner.AI,
        pin_valid=None,
        pin_serviceable=None,
    )
    assert ver_ctx.pincode_valid is None
    assert ver_ctx.pincode_serviceable is None


def ActionType_ADDRESS_UPDATE():
    from app.models.enums import ActionType

    return ActionType.ADDRESS_UPDATE


def ExecutionOutcome_SUCCEEDED():
    from app.services.actions.executor import ExecutionOutcome

    return ExecutionOutcome.SUCCEEDED


# ---------------------------------------------------------------------------
# Fix B — Multilingual outbound safety tests
# ---------------------------------------------------------------------------


def test_all_templates_pass_outbound_safety_in_all_supported_languages() -> None:
    verified_url = "https://pay.example.test/link/123"
    full_verified_ctx = OutboundVerificationContext(
        state=ConversationStateCode.WAITING_FOR_CUSTOMER,
        owner=ConversationOwner.AI,
        reattempt_verified=True,
        address_verified=True,
        payment_link_issued_verified=True,
        prepaid_mode_converted_verified=True,
        payment_completed_verified=False,
        verified_payment_link=verified_url,
        rto_verified=True,
        tms_opt_out_succeeded=True,
        pincode_valid=True,
        pincode_serviceable=True,
    )
    base_ctx = OutboundVerificationContext(
        state=ConversationStateCode.WAITING_FOR_CUSTOMER,
        owner=ConversationOwner.AI,
    )
    for key in _TEMPLATES:
        for lang in _SUPPORTED_LANGS:
            params = {
                "fields": "landmark, city",
                "date": "2026-12-26",
                "slot": "morning",
                "payment_link": verified_url,
            }
            rendered = render_template(key, lang, params=params)
            ctx = full_verified_ctx if key in (
                "reattempt_verified",
                "address_verified",
                "prepaid_verified",
                "prepaid_verified_no_link",
                "prepaid_link_pending",
                "prepaid_pending_no_link",
                "rto_verified",
            ) else base_ctx
            res = validate_outbound_safety(rendered, context=ctx)
            assert res.allowed is True, f"Template {key} ({lang}) blocked unexpectedly: {res.reason_code}"


@pytest.mark.parametrize("lang", _SUPPORTED_LANGS)
def test_legitimate_decline_and_opt_out_templates_pass_all_languages(lang: str) -> None:
    decline = render_template("no_promise_decline", lang)
    assert validate_outbound_safety(decline).allowed is True

    opt_pending = build_opt_out_confirmation_text(TmsOptOutStatus.PENDING, lang)
    pending_res = validate_outbound_safety(
        opt_pending,
        context=OutboundVerificationContext(
            state=ConversationStateCode.OPTED_OUT,
            suppressed=True,
            message_purpose=MessagePurpose.OPT_OUT_CONFIRMATION,
            tms_opt_out_succeeded=False,
        ),
    )
    assert pending_res.allowed is True, f"opt_out pending ({lang}) blocked: {pending_res.reason_code}"

    opt_done = build_opt_out_confirmation_text(TmsOptOutStatus.SUCCEEDED, lang)
    done_res = validate_outbound_safety(
        opt_done,
        context=OutboundVerificationContext(
            state=ConversationStateCode.OPTED_OUT,
            suppressed=True,
            message_purpose=MessagePurpose.OPT_OUT_CONFIRMATION,
            tms_opt_out_succeeded=True,
        ),
    )
    assert done_res.allowed is True, f"opt_out succeeded ({lang}) blocked: {done_res.reason_code}"


@pytest.mark.parametrize(
    ("text", "expected_prefix"),
    [
        # English
        ("We will give you a full refund tomorrow.", "banned_refund_or_discount_promise"),
        ("You will get a 20% discount on this order.", "banned_refund_or_discount_promise"),
        ("We guarantee delivery before 5 pm today.", "banned_exact_arrival_guarantee"),
        # Hinglish
        ("Aapko 20% discount pakka milega.", "banned_refund_or_discount_promise_hinglish"),
        ("Hum free delivery zaroor denge.", "banned_refund_or_discount_promise_hinglish"),
        ("Delivery pakka 5 baje hogi.", "banned_exact_arrival_guarantee_hinglish"),
        # Hindi (Devanagari)
        ("हम आपको पूरा रिफंड जरूर देंगे।", "banned_refund_or_discount_promise_hi"),
        ("आपको 20% छूट पक्का मिलेगी।", "banned_refund_or_discount_promise_hi"),
        ("डिलीवरी पक्का 5 बजे तक होगी।", "banned_exact_arrival_guarantee_hi"),
        # Tamil
        ("உங்களுக்கு தள்ளுபடி நிச்சயம் கிடைக்கும்.", "banned_refund_or_discount_promise_ta"),
        ("இலவச டெலிவரி வழங்கப்படும்.", "banned_refund_or_discount_promise_ta"),
        ("டெலிவரி உறுதி 5 மணிக்குள் வரும்.", "banned_exact_arrival_guarantee_ta"),
    ],
)
def test_blocks_multilingual_banned_promises(text: str, expected_prefix: str) -> None:
    res = validate_outbound_safety(text)
    assert res.allowed is False
    assert res.reason_code == expected_prefix


@pytest.mark.parametrize(
    "compound_text",
    [
        # Contrastive conjunctions (comma + without comma)
        "I cannot promise refunds, but we will give you a 50% discount.",
        "We cannot promise refunds, but we will provide a refund.",
        "We cannot promise refunds but we will give you a discount.",
        "Main refund promise nahi kar sakta, lekin aapko discount pakka milega.",
        "मैं रिफंड का वादा नहीं कर सकता, लेकिन हम आपको छूट जरूर देंगे।",
        "मैं छूट का वादा नहीं कर सकता, फिर भी आपको छूट पक्का मिलेगी।",
        "நான் பணத்தைத் திரும்ப உறுதியளிக்க முடியாது, ஆனால் தள்ளுபடி நிச்சயம் கிடைக்கும்.",
        # Coordinating conjunctions (exact reproduced review defects + variants)
        "We cannot promise a refund and we will provide a refund.",
        "We cannot promise refunds and we will give you a discount.",
        "We cannot promise refunds and guarantee delivery before 5 pm.",
        "We will give you a refund and we cannot promise a discount.",
        "रिफंड का वादा नहीं कर सकते और हम आपको रिफंड देंगे।",
        "मैं रिफंड नहीं दे सकता और आपको रिफंड मिलेगा।",
        "Main refund promise nahi kar sakta aur aapko discount pakka milega.",
        "Main refund promise nahi kar sakta aur free delivery denge.",
        "பணம் திரும்ப வழங்க முடியாது மற்றும் பணம் திரும்ப தருவோம்.",
        "நான் பணத்தைத் திரும்ப உறுதியளிக்க முடியாது மற்றும் தள்ளுபடி கிடைக்கும்.",
        # Unpunctuated / comma-splice / `or` bypasses (claim-level scoping)
        "We cannot promise a refund, we will provide a refund.",
        "We cannot promise a refund we will provide a refund.",
        "We cannot promise a refund or I will provide a refund.",
        "Refund is not guaranteed, we will provide a refund.",
        "Refund is not guaranteed and discount will be given.",
        "Main refund promise nahi kar sakta aapko discount pakka milega.",
        "रिफंड का वादा नहीं कर सकते हम आपको रिफंड देंगे।",
        "We cannot promise a refund; we will give you a discount.",
        "We cannot promise a refund & we will provide a refund.",
        "We cannot promise a refund while we will provide a refund.",
    ],
)
def test_blocks_compound_negation_then_promise_bypass(compound_text: str) -> None:
    res = validate_outbound_safety(compound_text)
    assert res.allowed is False, f"Compound bypass slipped through: {compound_text}"


@pytest.mark.parametrize(
    "legitimate_decline",
    [
        "We cannot promise a refund.",
        "We cannot promise refunds, discounts, compensation, or free delivery here.",
        "We cannot promise refunds and discounts here.",
        "Refund is not guaranteed.",
        "We cannot guarantee delivery by 5 pm.",
        "रिफंड का वादा नहीं कर सकते।",
        "मैं यहाँ रिफंड, छूट, मुआवज़ा या मुफ़्त डिलीवरी का वादा नहीं कर सकता।",
        "Main refund promise nahi kar sakta.",
        "Main yahan refund, discount, compensation ya free delivery promise nahi kar sakta.",
        "பணம் திரும்ப வழங்க முடியாது.",
        "தள்ளுபடி, பணத்தைத் திரும்பப் பெறுதல் அல்லது இலவச டெலிவரியை நான் உறுதியளிக்க முடியாது.",
    ],
)
def test_allows_legitimate_multilingual_declines_without_separate_promise(legitimate_decline: str) -> None:
    res = validate_outbound_safety(legitimate_decline)
    assert res.allowed is True, f"Legitimate decline blocked ({res.reason_code}): {legitimate_decline}"


@pytest.mark.parametrize("lang", _SUPPORTED_LANGS)
@pytest.mark.parametrize(
    ("template_key", "expected_reason"),
    [
        ("reattempt_verified", "unverified_reattempt_claim"),
        ("address_verified", "unverified_address_claim"),
        ("prepaid_verified_no_link", "unverified_prepaid_conversion_claim"),
        ("rto_verified", "unverified_rto_claim"),
    ],
)
def test_blocks_unverified_multilingual_tms_success_claims(
    lang: str,
    template_key: str,
    expected_reason: str,
) -> None:
    text = render_template(template_key, lang, params={"date": "2026-12-26", "slot": "morning"})
    res = validate_outbound_safety(text, context=OutboundVerificationContext())
    assert res.allowed is False, f"Unverified claim allowed for {template_key} ({lang})"
    assert res.reason_code == expected_reason


@pytest.mark.parametrize("lang", _SUPPORTED_LANGS)
def test_blocks_unverified_multilingual_opt_out_success_claim(lang: str) -> None:
    text = build_opt_out_confirmation_text(TmsOptOutStatus.SUCCEEDED, lang)
    res = validate_outbound_safety(
        text,
        context=OutboundVerificationContext(
            state=ConversationStateCode.OPTED_OUT,
            suppressed=True,
            message_purpose=MessagePurpose.OPT_OUT_CONFIRMATION,
            tms_opt_out_succeeded=False,
        ),
    )
    assert res.allowed is False
    assert res.reason_code == "unverified_tms_opt_out_claim"


@pytest.mark.parametrize(
    "text",
    [
        "Παράδοση αύριο",  # Greek
        "మీ ఆర్డర్ రేపు వస్తుంది",  # Telugu
        "Доставка завтра",  # Cyrillic
    ],
)
def test_fails_closed_on_unsupported_outbound_script_for_ai_replies(text: str) -> None:
    ai_res = validate_outbound_safety(
        text,
        context=OutboundVerificationContext(message_purpose=MessagePurpose.NORMAL_RECOVERY),
    )
    assert ai_res.allowed is False
    assert ai_res.reason_code == "unsupported_outbound_script"

    # Human operator replies are allowed to use any script.
    human_res = validate_outbound_safety(
        text,
        context=OutboundVerificationContext(message_purpose=MessagePurpose.HUMAN_REPLY),
    )
    assert human_res.allowed is True
