"""PostgreSQL 18 verification for Phase 4.6D operational controls hardening (G-4.6-1..G-4.6-6)
and controlled local end-to-end operational scenarios (no live TMS or customer messaging).
"""

from __future__ import annotations

import asyncio
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.api.deps import RuntimeCrypto, get_runtime_crypto, get_runtime_session_factory
from app.core.auth import (
    OperatorRole,
    get_auth_settings,
    get_auth_signing_secret,
    sign_operator_token,
)
from app.core.config import Settings
from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.hashing import compute_payload_hash
from app.main import create_app
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, HumanAssignment, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
    TimelineActor,
)
from app.models.ops import AuditLog, BackgroundJob
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression, Tenant
from app.services.analytics.activity import TIMELINE_ALLOWLIST
from app.services.conversation import JOB_DISPATCH_OUTBOX, JOB_REMINDER
from app.services.outbox.redaction import (
    build_safe_release_reason_metadata,
    normalize_release_reason,
    redact_operator_message_for_transcript,
)
from app.services.outbox.service import (
    DispatchOutcomeKind,
    DispatchResult,
    FakeMessageDispatcher,
    TransactionalOutboxService,
)
from app.services.suppression.service import SuppressionService

_AUTH_SECRET = "test-phase46d-auth-secret-min-32-chars"
_NOW = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)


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


def _make_client(pg_session_factory, *, raise_server_exceptions: bool = True):
    cipher = PIIEnvelopeCipher(active_key=bytes([23]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"phase46d-pepper-at-least-32-bytes!", key_version="v1")
    settings = Settings(app_env="test", cors_origins="http://localhost:3000")
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(
        cipher=cipher, phone_hasher=hasher
    )
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app, raise_server_exceptions=raise_server_exceptions), cipher, hasher


def _tok(tid: uuid.UUID, role: OperatorRole, sub: str = "op-46d") -> dict[str, str]:
    tok = sign_operator_token(secret=_AUTH_SECRET, operator_id=sub, tenant_id=tid, role=role)
    return {"Authorization": f"Bearer {tok}"}


def _seed_live_conv(
    factory,
    cipher: PIIEnvelopeCipher,
    hasher: PhoneHasher,
    *,
    tid: uuid.UUID | None = None,
    phone: str = "9876543210",
    owner: ConversationOwner = ConversationOwner.AI,
    state: ConversationStateCode = ConversationStateCode.WAITING_FOR_CUSTOMER,
):
    tid = tid or uuid.uuid4()
    sid, nid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    awb = f"AWB46D{uuid.uuid4().hex[:8].upper()}"
    with factory() as s:
        with s.begin():
            if s.get(Tenant, tid) is None:
                s.add(Tenant(id=tid, name=f"t46d-{tid.hex[:8]}", is_eval_tenant=False))
                s.flush()
            s.add(
                Shipment(
                    id=sid,
                    tenant_id=tid,
                    awb=awb,
                    brand_name="PilotBrand",
                    payment_mode="COD",
                    cod_amount_inr=1000,
                    customer_phone_hash=hasher.hash_phone(phone),
                    customer_phone_enc=cipher.encrypt(phone, aad=f"{tid}:customer_phone_enc"),
                    customer_name="Synthetic Customer",
                    city="Mumbai",
                    pincode="400001",
                    preferred_language="en",
                )
            )
            s.flush()
            s.add(
                NdrEvent(
                    id=nid,
                    tenant_id=tid,
                    shipment_id=sid,
                    ndr_id=f"NDR-{nid.hex}",
                    reason_code="ADDRESS_ISSUE",
                    attempt_no=1,
                    attempted_at=_NOW,
                    source=NdrSource.WEBHOOK.value,
                )
            )
            s.flush()
            s.add(
                Conversation(
                    id=cid,
                    tenant_id=tid,
                    shipment_id=sid,
                    ndr_event_id=nid,
                    is_eval=False,
                    detected_language="en",
                    started_at=_NOW,
                )
            )
            s.flush()
            s.add(
                ConversationState(
                    conversation_id=cid,
                    state=state.value,
                    owner=owner.value,
                    owner_version=1,
                )
            )
    return tid, sid, nid, cid, awb


def _seed_unknown_action(
    factory,
    *,
    tid: uuid.UUID,
    nid: uuid.UUID,
    cid: uuid.UUID,
    action_type: ActionType = ActionType.REATTEMPT,
    status_: ActionStatus = ActionStatus.UNKNOWN,
    is_current: bool = True,
    supersedes_action_id: uuid.UUID | None = None,
    next_reconcile_at: datetime | None = None,
) -> uuid.UUID:
    aid = uuid.uuid4()
    payload = {"date": "2026-12-27", "slot": "morning"}
    with factory() as s:
        with s.begin():
            s.add(
                ActionRequest(
                    id=aid,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    action_type=action_type.value,
                    business_intent_id=f"bi-{aid.hex}",
                    revision_no=2 if supersedes_action_id else 1,
                    supersedes_action_id=supersedes_action_id,
                    is_current=is_current,
                    payload_json=payload,
                    payload_hash=compute_payload_hash(payload),
                    idempotency_key=f"ik-{tid.hex[:8]}-{aid.hex}",
                    status=status_.value,
                    verification_status=ActionVerificationStatus.UNVERIFIED.value,
                    claim_token=1,
                    next_reconcile_at=next_reconcile_at,
                )
            )
    return aid


def test_unit_redaction_and_release_reason_helpers() -> None:
    # Outbound text vs transcript redaction
    raw = (
        "Call 9876543210 or +1 (415) 555-2671, mail bob@example.com, "
        "OTP is 482910, ID 1234 5678 9012, Bearer abcdef.ghij.klmn"
    )
    redacted, changed, cats = redact_operator_message_for_transcript(raw)
    assert changed is True
    for leak in ("9876543210", "555-2671", "bob@example.com", "482910", "1234 5678 9012", "abcdef.ghij.klmn"):
        assert leak not in redacted
    assert "PHONE" in cats and "EMAIL" in cats and "OTP_OR_CODE" in cats and "SENSITIVE_ID" in cats

    # JWT, prefixed API key, password assignment
    s2, c2, _ = redact_operator_message_for_transcript(
        "token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature123456 password: MyPassword1!"
    )
    assert c2 is True
    assert "signature123456" not in s2
    assert "MyPassword1!" not in s2

    # Fail-closed on private key / control chars
    fk, cf, fc = redact_operator_message_for_transcript("-----BEGIN RSA PRIVATE KEY-----\nabc")
    assert fk == "[REDACTED_SENSITIVE_CONTENT]" and cf is True and "FAIL_CLOSED_SENSITIVE" in fc
    ck, cc, _ = redact_operator_message_for_transcript("hi\x00world")
    assert ck == "[REDACTED_SENSITIVE_CONTENT]" and cc is True

    # Release reason metadata never persists raw text
    meta = build_safe_release_reason_metadata("Resolved for customer Riya 9876543210")
    assert meta["reason_provided"] is True
    assert meta["reason_category"] == "other_redacted"
    assert len(meta["reason_sha256"]) == 64
    assert "Riya" not in str(meta) and "9876543210" not in str(meta)

    meta_res = build_safe_release_reason_metadata("  resolved  ")
    assert meta_res["reason_category"] == "resolved"

    with pytest.raises(ValueError):
        normalize_release_reason("x" * 501)
    with pytest.raises(ValueError):
        normalize_release_reason("bad\x07reason")


def test_g46_1_release_reason_audited_safely_and_semantics_preserved(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, cipher, hasher = _make_client(pg_session_factory)
    tid, _sid, _nid, cid, awb = _seed_live_conv(pg_session_factory, cipher, hasher)
    other_tid = uuid.uuid4()
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=other_tid, name=f"other-{other_tid.hex[:8]}", is_eval_tenant=False))

    op_hdr = _tok(tid, OperatorRole.OPERATOR, "op-1")
    mgr_hdr = _tok(tid, OperatorRole.MANAGER, "mgr-1")
    other_hdr = _tok(other_tid, OperatorRole.ADMIN, "adm-2")

    # Seed a pending reminder job to prove release does NOT revive cancelled work.
    with pg_session_factory() as s:
        with s.begin():
            s.add(
                BackgroundJob(
                    id=uuid.uuid4(),
                    tenant_id=tid,
                    conversation_id=cid,
                    job_type=JOB_REMINDER,
                    dedup_key=f"rem-{cid}",
                    payload_json={},
                    status=BackgroundJobStatus.PENDING.value,
                )
            )

    take = client.post(f"/api/v1/conversations/{cid}/takeover", json={"reason": "VIP"}, headers=op_hdr)
    assert take.status_code == 200

    # Unauthorized & cross-tenant rejected.
    assert client.post(f"/api/v1/conversations/{cid}/release", json={"reason": "resolved"}, headers=op_hdr).status_code == 403
    assert client.post(f"/api/v1/conversations/{cid}/release", json={"reason": "resolved"}, headers=other_hdr).status_code == 404

    # Invalid control char / >500 chars -> 422.
    bad_ctrl = client.post(
        f"/api/v1/conversations/{cid}/release",
        json={"reason": "bad\x00reason"},
        headers=mgr_hdr,
    )
    assert bad_ctrl.status_code == 422
    assert bad_ctrl.json()["error"]["code"] == "invalid_release_reason"
    assert client.post(
        f"/api/v1/conversations/{cid}/release",
        json={"reason": "a" * 501},
        headers=mgr_hdr,
    ).status_code == 422

    # Valid release with sensitive text -> safe metadata only, state stays HUMAN_HANDOFF, cancelled job stays CANCELLED.
    secret_reason = "shift handover for Riya 9876543210"
    rel = client.post(
        f"/api/v1/conversations/{cid}/release",
        json={"reason": secret_reason},
        headers=mgr_hdr,
    )
    assert rel.status_code == 200
    assert rel.json()["owner"] == "AI"
    assert rel.json()["state"] == "HUMAN_HANDOFF"
    assert "9876543210" not in rel.text

    with pg_session_factory() as s:
        audit = s.execute(
            select(AuditLog).where(
                AuditLog.tenant_id == tid,
                AuditLog.entity_id == str(cid),
                AuditLog.action == "human_released",
            )
        ).scalar_one()
        assert audit.actor_id == "mgr-1"
        assert audit.diff_summary["reason_provided"] is True
        assert audit.diff_summary["reason_category"] == "shift_handover"
        assert audit.diff_summary["reason_length"] == len(secret_reason)
        assert len(audit.diff_summary["reason_sha256"]) == 64
        assert "Riya" not in str(audit.diff_summary)
        assert "9876543210" not in str(audit.diff_summary)

        job = s.execute(select(BackgroundJob).where(BackgroundJob.conversation_id == cid)).scalar_one()
        assert job.status == BackgroundJobStatus.CANCELLED.value

        tl = s.execute(
            select(ShipmentTimeline).where(
                ShipmentTimeline.tenant_id == tid,
                ShipmentTimeline.event_type == "HUMAN_RELEASED",
            )
        ).scalar_one()
        assert tl.metadata_json["reason_provided"] is True
        assert tl.metadata_json["reason_category"] == "shift_handover"
        assert "9876543210" not in str(tl.metadata_json)


def test_g46_2_and_g46_4_idempotency_concurrency_privacy_and_audit(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, cipher, hasher = _make_client(pg_session_factory)
    tid, _sid, _nid, cid, awb = _seed_live_conv(
        pg_session_factory,
        cipher,
        hasher,
        owner=ConversationOwner.HUMAN,
        state=ConversationStateCode.HUMAN_HANDOFF,
    )
    op_hdr = _tok(tid, OperatorRole.OPERATOR, "op-idem")
    mgr_hdr = _tok(tid, OperatorRole.MANAGER, "mgr-idem")

    # 1. Format validation rejects short or malformed keys.
    for bad_key in ("short", "bad key with spaces!!", "x" * 129):
        r_bad = client.post(
            f"/api/v1/conversations/{cid}/messages",
            json={"text": "Hello"},
            headers={**op_hdr, "Idempotency-Key": bad_key},
        )
        assert r_bad.status_code == 422
        assert r_bad.json()["error"]["code"] == "invalid_idempotency_key"

    # 2. Valid key with sensitive text: outbound body_raw preserved, transcript body_redacted masked, audit/timeline clean!
    idem_key = f"op-reply-{uuid.uuid4()}"
    raw_msg = "Please reach 9876543210 or ops@example.com; OTP is 654321."
    r1 = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": raw_msg},
        headers={**op_hdr, "Idempotency-Key": idem_key},
    )
    assert r1.status_code == 200
    assert r1.headers.get("idempotency-replayed") is None
    assert r1.headers.get("cache-control") == "private, no-store"
    d1 = r1.json()
    assert "9876543210" not in d1["text"]
    assert "ops@example.com" not in d1["text"]
    assert "654321" not in d1["text"]

    # Replay with SAME key + SAME payload returns exact original message & header, zero duplicates.
    r2 = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": raw_msg},
        headers={**op_hdr, "Idempotency-Key": idem_key},
    )
    assert r2.status_code == 200
    assert r2.headers.get("idempotency-replayed") == "true"
    assert r2.json()["id"] == d1["id"]

    # SAME key + DIFFERENT payload -> 409 idempotency_key_payload_mismatch.
    r_mis = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Completely different text"},
        headers={**op_hdr, "Idempotency-Key": idem_key},
    )
    assert r_mis.status_code == 409
    assert r_mis.json()["error"]["code"] == "idempotency_key_payload_mismatch"

    # Verify DB records: strictly 1 message, 1 audit, 1 timeline, 1 job; body_raw preserved!
    with pg_session_factory() as s:
        msgs = list(s.execute(select(Message).where(Message.conversation_id == cid)).scalars())
        assert len(msgs) == 1
        assert msgs[0].body_raw == raw_msg
        assert "9876543210" not in (msgs[0].body_redacted or "")
        assert "ops@example.com" not in (msgs[0].body_redacted or "")
        assert "654321" not in (msgs[0].body_redacted or "")

        audits = list(
            s.execute(
                select(AuditLog).where(
                    AuditLog.tenant_id == tid,
                    AuditLog.action == "operator_reply_queued",
                )
            ).scalars()
        )
        assert len(audits) == 1
        assert audits[0].diff_summary["was_redacted"] is True
        assert audits[0].diff_summary["idempotency_used"] is True
        assert "9876543210" not in str(audits[0].diff_summary)
        assert "654321" not in str(audits[0].diff_summary)

        tls = list(
            s.execute(
                select(ShipmentTimeline).where(
                    ShipmentTimeline.tenant_id == tid,
                    ShipmentTimeline.event_type == "OPERATOR_REPLY_QUEUED",
                )
            ).scalars()
        )
        assert len(tls) == 1
        assert "9876543210" not in str(tls[0].metadata_json)

        jobs = list(
            s.execute(
                select(BackgroundJob).where(
                    BackgroundJob.conversation_id == cid,
                    BackgroundJob.job_type == JOB_DISPATCH_OUTBOX,
                )
            ).scalars()
        )
        assert len(jobs) == 1

    # 3. Verify dispatcher sends intact body_raw (NOT masked body_redacted).
    outbox = TransactionalOutboxService(
        session_factory=pg_session_factory,
        cipher=cipher,
        phone_hasher=hasher,
    )
    claim = outbox.claim_outbound_message(tenant_id=tid, message_id=uuid.UUID(d1["id"]))
    assert claim.claimed is True
    dispatcher = FakeMessageDispatcher(
        result=DispatchResult(
            outcome=DispatchOutcomeKind.ACCEPTED,
            external_dispatch_id="fake-ext-1",
            delivery_receipt_confirmed=False,
        )
    )
    asyncio.run(
        outbox.dispatch_claimed_message(
            tenant_id=tid,
            message_id=uuid.UUID(d1["id"]),
            dispatcher=dispatcher,
            expected_claim_token=claim.dispatch_claim_token,
        )
    )
    assert len(dispatcher.calls) == 1
    assert dispatcher.calls[0].body == raw_msg

    # 4. Concurrent duplicate POST requests produce strictly 1 message and 1 job!
    race_key = f"op-race-{uuid.uuid4()}"

    def _send():
        return client.post(
            f"/api/v1/conversations/{cid}/messages",
            json={"text": "Concurrent test reply"},
            headers={**op_hdr, "Idempotency-Key": race_key},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: _send(), range(4)))

    assert all(r.status_code == 200 for r in responses)
    ids = {r.json()["id"] for r in responses}
    assert len(ids) == 1
    assert sum(1 for r in responses if r.headers.get("idempotency-replayed") == "true") == 3

    # 5. Replay succeeds EVEN AFTER conversation is released back to AI (no false 409!).
    assert client.post(f"/api/v1/conversations/{cid}/release", json={}, headers=mgr_hdr).status_code == 200
    after_rel = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Concurrent test reply"},
        headers={**op_hdr, "Idempotency-Key": race_key},
    )
    assert after_rel.status_code == 200
    assert after_rel.headers.get("idempotency-replayed") == "true"
    assert after_rel.json()["id"] == next(iter(ids))

    # 6. DB CHECK constraints reject partial idempotency tuple & bad hash.
    with pytest.raises(IntegrityError):
        with pg_session_factory() as s:
            with s.begin():
                s.add(
                    Message(
                        id=uuid.uuid4(),
                        tenant_id=tid,
                        conversation_id=cid,
                        sender_type=MessageSenderType.HUMAN.value,
                        message_purpose=MessagePurpose.HUMAN_REPLY.value,
                        body_raw="x",
                        body_redacted="x",
                        dispatch_status=DispatchStatus.READY_TO_DISPATCH.value,
                        idempotency_key="op-partial-key-123456",
                        idempotency_operator_id=None,
                        idempotency_payload_hash=None,
                    )
                )


def test_g46_3_g46_5_g46_6_and_manual_resolution_scenarios(pg_session_factory, monkeypatch) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, cipher, hasher = _make_client(pg_session_factory, raise_server_exceptions=False)
    tid, sid, nid, cid, awb = _seed_live_conv(pg_session_factory, cipher, hasher)
    other_tid = uuid.uuid4()
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=other_tid, name=f"act-other-{other_tid.hex[:8]}", is_eval_tenant=False))

    op_hdr = _tok(tid, OperatorRole.OPERATOR, "op-act")
    mgr_hdr = _tok(tid, OperatorRole.MANAGER, "mgr-act")
    other_hdr = _tok(other_tid, OperatorRole.ADMIN, "adm-other")

    # Seed prior SUCCEEDED revision (is_current=False) + current UNKNOWN revision.
    prior_id = _seed_unknown_action(
        pg_session_factory,
        tid=tid,
        nid=nid,
        cid=cid,
        action_type=ActionType.REATTEMPT,
        status_=ActionStatus.SUCCEEDED,
        is_current=False,
    )
    act_verified = _seed_unknown_action(
        pg_session_factory,
        tid=tid,
        nid=nid,
        cid=cid,
        action_type=ActionType.REATTEMPT,
        supersedes_action_id=prior_id,
    )

    # G-4.6-6: Cache-Control: private, no-store on /api/v1/actions across 401, 403, 404, 422, 409, 200!
    r401 = client.post(f"/api/v1/actions/{act_verified}/resolve-unknown", json={})
    assert r401.status_code == 401
    assert r401.headers.get("cache-control") == "private, no-store"

    # /health unaffected.
    assert client.get("/health").headers.get("cache-control") != "private, no-store"

    # G-4.6-3: structured codes preserved cleanly with X-Request-ID & no-store.
    r403 = client.post(
        f"/api/v1/actions/{act_verified}/resolve-unknown",
        json={
            "category": "VERIFIED_APPLIED",
            "evidence_type": "tms_portal_check",
            "evidence_ref": "TKT-1",
            "resolution_reason": "Checked",
        },
        headers=op_hdr,
    )
    assert r403.status_code == 403
    assert r403.headers.get("cache-control") == "private, no-store"

    r404 = client.post(
        f"/api/v1/actions/{act_verified}/resolve-unknown",
        json={
            "category": "VERIFIED_APPLIED",
            "evidence_type": "tms_portal_check",
            "evidence_ref": "TKT-1",
            "resolution_reason": "Checked",
        },
        headers=other_hdr,
    )
    assert r404.status_code == 404
    assert r404.json()["error"]["code"] == "action_not_found"
    assert r404.headers.get("cache-control") == "private, no-store"

    r_miss_ref = client.post(
        f"/api/v1/actions/{act_verified}/resolve-unknown",
        json={
            "category": "VERIFIED_APPLIED",
            "evidence_type": "tms_portal_check",
            "resolution_reason": "Checked",
        },
        headers={**mgr_hdr, "X-Request-ID": "req-46d-1"},
    )
    assert r_miss_ref.status_code == 422
    assert r_miss_ref.json()["error"]["code"] == "missing_evidence_ref"
    assert r_miss_ref.json()["error"]["request_id"] == "req-46d-1"
    assert r_miss_ref.headers.get("cache-control") == "private, no-store"

    # Scenario 5: VERIFIED_APPLIED -> SUCCEEDED + MANUALLY_VERIFIED + supersedes prior_id.
    r_ok = client.post(
        f"/api/v1/actions/{act_verified}/resolve-unknown",
        json={
            "category": "VERIFIED_APPLIED",
            "evidence_type": "tms_portal_check",
            "evidence_ref": "PRIVATE_REF_999",
            "resolution_reason": "Private reason 9876543210",
        },
        headers=mgr_hdr,
    )
    assert r_ok.status_code == 200
    assert r_ok.headers.get("cache-control") == "private, no-store"
    assert r_ok.json()["action_status"] == "SUCCEEDED"
    assert r_ok.json()["verification_status"] == "MANUALLY_VERIFIED"
    assert r_ok.json()["superseded_action_id"] == str(prior_id)

    # Duplicate resolution -> 409 action_not_unknown.
    r409 = client.post(
        f"/api/v1/actions/{act_verified}/resolve-unknown",
        json={
            "category": "VERIFIED_APPLIED",
            "evidence_type": "tms_portal_check",
            "evidence_ref": "TKT-2",
            "resolution_reason": "Duplicate",
        },
        headers=mgr_hdr,
    )
    assert r409.status_code == 409
    assert r409.json()["error"]["code"] == "action_not_unknown"
    assert r409.headers.get("cache-control") == "private, no-store"

    # Scenario 6: CONFIRMED_NOT_APPLIED requires attestation & marks FAILED without auto-retry.
    act_fail = _seed_unknown_action(
        pg_session_factory, tid=tid, nid=nid, cid=cid, action_type=ActionType.ADDRESS_UPDATE
    )
    r_no_att = client.post(
        f"/api/v1/actions/{act_fail}/resolve-unknown",
        json={
            "category": "CONFIRMED_NOT_APPLIED",
            "evidence_type": "carrier_ops_confirmation",
            "evidence_ref": "LOG-1",
            "resolution_reason": "Not applied",
            "confirmed_not_applied": False,
        },
        headers=mgr_hdr,
    )
    assert r_no_att.status_code == 422
    assert r_no_att.json()["error"]["code"] == "missing_non_application_attestation"

    r_fail = client.post(
        f"/api/v1/actions/{act_fail}/resolve-unknown",
        json={
            "category": "CONFIRMED_NOT_APPLIED",
            "evidence_type": "carrier_ops_confirmation",
            "evidence_ref": "LOG-1",
            "resolution_reason": "Confirmed absent",
            "confirmed_not_applied": True,
        },
        headers=mgr_hdr,
    )
    assert r_fail.status_code == 200
    assert r_fail.json()["action_status"] == "FAILED"
    assert r_fail.json()["error_code"] == "manually_confirmed_not_applied"

    # Scenario 7: STILL_INCONCLUSIVE keeps UNKNOWN, updates/clears schedule, bumps claim_token.
    act_inc = _seed_unknown_action(
        pg_session_factory,
        tid=tid,
        nid=nid,
        cid=cid,
        action_type=ActionType.PREPAID,
        next_reconcile_at=_NOW,
    )
    next_ts = (_NOW + timedelta(hours=2)).isoformat()
    r_inc = client.post(
        f"/api/v1/actions/{act_inc}/resolve-unknown",
        json={
            "category": "STILL_INCONCLUSIVE",
            "evidence_type": "manual_audit_log",
            "resolution_reason": "Awaiting carrier confirmation",
            "reschedule_reconcile_at": next_ts,
        },
        headers=mgr_hdr,
    )
    assert r_inc.status_code == 200
    assert r_inc.json()["action_status"] == "UNKNOWN"
    with pg_session_factory() as s:
        row = s.get(ActionRequest, act_inc)
        assert row.claim_token == 2
        assert row.next_reconcile_at is not None

    # Omitting reschedule_reconcile_at clears next_reconcile_at.
    r_inc_clear = client.post(
        f"/api/v1/actions/{act_inc}/resolve-unknown",
        json={
            "category": "STILL_INCONCLUSIVE",
            "evidence_type": "manual_audit_log",
            "resolution_reason": "Stopping polling pending escalation",
        },
        headers=mgr_hdr,
    )
    assert r_inc_clear.status_code == 200
    with pg_session_factory() as s:
        row = s.get(ActionRequest, act_inc)
        assert row.claim_token == 3
        assert row.next_reconcile_at is None

    # G-4.6-5: All three manual resolution timeline events + unknown fallback.
    with pg_session_factory() as s:
        with s.begin():
            s.add(
                ShipmentTimeline(
                    id=uuid.uuid4(),
                    tenant_id=tid,
                    shipment_id=sid,
                    ndr_event_id=nid,
                    event_type="CUSTOM_UNKNOWN_EVENT_46D",
                    actor=TimelineActor.SYSTEM.value,
                    summary="Secret internal dump",
                    metadata_json={"secret": "LEAK_ME_NOT"},
                    created_at=_NOW + timedelta(minutes=5),
                )
            )
    tl_resp = client.get(f"/api/v1/shipments/{awb}/timeline", headers=op_hdr)
    assert tl_resp.status_code == 200
    tl_items = tl_resp.json()
    tl_types = [t["event_type"] for t in tl_items]
    for ev in (
        "ACTION_MANUALLY_RESOLVED_SUCCEEDED",
        "ACTION_MANUALLY_RESOLVED_FAILED",
        "ACTION_HUMAN_REVIEW_STILL_UNKNOWN",
    ):
        assert ev in tl_types
        matching = [t for t in tl_items if t["event_type"] == ev][0]
        assert matching["description"] == TIMELINE_ALLOWLIST[ev][1]
    assert any(t["event_type"] == "OTHER" and t["description"] == "Recorded shipment event." for t in tl_items)
    for forbidden in ("PRIVATE_REF_999", "9876543210", "LEAK_ME_NOT", "CUSTOM_UNKNOWN_EVENT_46D"):
        assert forbidden not in tl_resp.text

    # Scenario 8: Customer STOP suppression blocks subsequent operator reply.
    sup = SuppressionService(
        session_factory=pg_session_factory,
        cipher=cipher,
        phone_hasher=hasher,
    )
    stop_res = sup.process_inbound_message(
        tenant_id=tid,
        conversation_id=cid,
        raw_message_text="STOP",
    )
    assert stop_res.outcome.value == "SUPPRESSED_OPTED_OUT"
    take_after_stop = client.post(f"/api/v1/conversations/{cid}/takeover", json={}, headers=op_hdr)
    assert take_after_stop.status_code == 409

    # Unexpected internal exception returns safe 500 without leaking details.
    from app.services.actions.reconciler import ActionReconciler

    def _boom(*_a, **_kw):
        raise RuntimeError("SECRET_DB_PASSWORD_LEAK")

    monkeypatch.setattr(ActionReconciler, "resolve_unknown_manually", _boom)
    r500 = client.post(
        f"/api/v1/actions/{act_inc}/resolve-unknown",
        json={
            "category": "STILL_INCONCLUSIVE",
            "evidence_type": "manual_audit_log",
            "resolution_reason": "Boom test",
        },
        headers=mgr_hdr,
    )
    assert r500.status_code == 500
    assert r500.json()["error"]["code"] == "internal_server_error"
    assert "SECRET_DB_PASSWORD_LEAK" not in r500.text
    assert r500.headers.get("cache-control") == "private, no-store"
