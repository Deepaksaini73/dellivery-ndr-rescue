"""PostgreSQL 18 verification for Phase 4.6D-R1:
- Task 1 (A-H): Atomic operator reply + AuditLog + ShipmentTimeline + BackgroundJob transaction
- Task 3 (1-12): Operator message transcript redaction regression matrix
"""

from __future__ import annotations

import asyncio
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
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
from app.main import create_app
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
)
from app.models.ops import AuditLog, BackgroundJob
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import Tenant
from app.services.conversation import JOB_DISPATCH_OUTBOX
from app.services.outbox.redaction import redact_operator_message_for_transcript
from app.services.outbox.service import (
    DispatchOutcomeKind,
    DispatchResult,
    FakeMessageDispatcher,
    TransactionalOutboxService,
)
from app.services.suppression.service import SuppressionService
from app.workers.queue import PostgresJobQueue

_AUTH_SECRET = "test-phase46d-r1-auth-secret-min-32"
_NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)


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
    cipher = PIIEnvelopeCipher(active_key=bytes([41]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"phase46dr1-pepper-at-least-32-bytes", key_version="v1")
    settings = Settings(app_env="test", cors_origins="http://localhost:3000")
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(
        cipher=cipher, phone_hasher=hasher
    )
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app, raise_server_exceptions=raise_server_exceptions), cipher, hasher


def _tok(tid: uuid.UUID, role: OperatorRole, sub: str = "op-r1") -> dict[str, str]:
    tok = sign_operator_token(secret=_AUTH_SECRET, operator_id=sub, tenant_id=tid, role=role)
    return {"Authorization": f"Bearer {tok}"}


def _seed_human_conv(factory, cipher: PIIEnvelopeCipher, hasher: PhoneHasher):
    tid, sid, nid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    awb = f"AWBR1{uuid.uuid4().hex[:8].upper()}"
    with factory() as s:
        with s.begin():
            s.add(Tenant(id=tid, name=f"tr1-{tid.hex[:8]}", is_eval_tenant=False))
            s.flush()
            s.add(
                Shipment(
                    id=sid,
                    tenant_id=tid,
                    awb=awb,
                    brand_name="R1Brand",
                    payment_mode="COD",
                    cod_amount_inr=900,
                    customer_phone_hash=hasher.hash_phone("9876543210"),
                    customer_phone_enc=cipher.encrypt("9876543210", aad=f"{tid}:customer_phone_enc"),
                    customer_name="Synthetic R1",
                    city="Delhi",
                    pincode="110001",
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
                    state=ConversationStateCode.HUMAN_HANDOFF.value,
                    owner=ConversationOwner.HUMAN.value,
                    owner_version=2,
                )
            )
    return tid, sid, nid, cid, awb


def _counts(factory, tid: uuid.UUID, cid: uuid.UUID) -> tuple[int, int, int, int]:
    with factory() as s:
        m = len(list(s.execute(select(Message).where(Message.conversation_id == cid)).scalars()))
        a = len(list(s.execute(select(AuditLog).where(AuditLog.tenant_id == tid, AuditLog.action == "operator_reply_queued")).scalars()))
        t = len(list(s.execute(select(ShipmentTimeline).where(ShipmentTimeline.tenant_id == tid, ShipmentTimeline.event_type == "OPERATOR_REPLY_QUEUED")).scalars()))
        j = len(list(s.execute(select(BackgroundJob).where(BackgroundJob.conversation_id == cid, BackgroundJob.job_type == JOB_DISPATCH_OUTBOX)).scalars()))
        return m, a, t, j


def test_task1_atomic_reply_and_dispatch_job_rollback_on_failure(pg_session_factory, monkeypatch) -> None:
    """Task 1 A & B: All four records commit together, or ALL four roll back on job-enqueue failure."""
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, cipher, hasher = _make_client(pg_session_factory, raise_server_exceptions=False)
    tid, _sid, _nid, cid, _awb = _seed_human_conv(pg_session_factory, cipher, hasher)
    op_hdr = _tok(tid, OperatorRole.OPERATOR, "op-atomic")

    # B. Inject BackgroundJob insertion failure -> ALL FOUR records must roll back!
    def _fail_enqueue(*_a, **_kw):
        raise RuntimeError("injected_job_insert_failure")

    monkeypatch.setattr(PostgresJobQueue, "enqueue_in_session", _fail_enqueue)
    fail_key = f"op-reply-fail-{uuid.uuid4()}"
    r_fail = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "This reply must roll back cleanly."},
        headers={**op_hdr, "Idempotency-Key": fail_key},
    )
    assert r_fail.status_code == 500
    assert r_fail.json()["error"]["code"] == "internal_server_error"
    assert r_fail.headers.get("cache-control") == "private, no-store"
    assert _counts(pg_session_factory, tid, cid) == (0, 0, 0, 0)

    # A. Restore enqueue_in_session and retry with the EXACT SAME key -> commits ALL FOUR records atomically!
    monkeypatch.undo()
    r_ok = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "This reply must roll back cleanly."},
        headers={**op_hdr, "Idempotency-Key": fail_key},
    )
    assert r_ok.status_code == 200
    assert r_ok.headers.get("idempotency-replayed") is None
    assert _counts(pg_session_factory, tid, cid) == (1, 1, 1, 1)

    msg_id = uuid.UUID(r_ok.json()["id"])
    with pg_session_factory() as s:
        job = s.execute(select(BackgroundJob).where(BackgroundJob.conversation_id == cid)).scalar_one()
        assert job.tenant_id == tid
        assert job.job_type == JOB_DISPATCH_OUTBOX
        assert job.dedup_key == f"dispatch_outbox:{msg_id}"
        assert job.payload_json == {"conversation_id": str(cid), "message_id": str(msg_id)}
        assert job.status == BackgroundJobStatus.PENDING.value
        assert job.attempts == 0
        assert job.max_attempts == 5

    # Read-only orphan diagnostic confirms healthy reply is NOT orphaned.
    queue = PostgresJobQueue(session_factory=pg_session_factory)
    assert queue.find_orphaned_ready_operator_messages(tenant_id=tid) == []


def test_task1_concurrency_replay_stop_release_and_worker_dispatch(pg_session_factory) -> None:
    """Task 1 C, D, E, F, G, H: Concurrency, mismatch 409, replay after release/STOP, worker dispatch, no auto-retry."""
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, cipher, hasher = _make_client(pg_session_factory)
    tid, _sid, _nid, cid, _awb = _seed_human_conv(pg_session_factory, cipher, hasher)
    op_hdr = _tok(tid, OperatorRole.OPERATOR, "op-race")
    mgr_hdr = _tok(tid, OperatorRole.MANAGER, "mgr-race")

    # C. Concurrent duplicate requests -> strictly (1, 1, 1, 1)
    race_key = f"op-reply-race-{uuid.uuid4()}"

    def _send():
        return client.post(
            f"/api/v1/conversations/{cid}/messages",
            json={"text": "Concurrent atomic reply."},
            headers={**op_hdr, "Idempotency-Key": race_key},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        resps = list(pool.map(lambda _: _send(), range(4)))

    assert all(r.status_code == 200 for r in resps)
    assert len({r.json()["id"] for r in resps}) == 1
    assert sum(1 for r in resps if r.headers.get("idempotency-replayed") == "true") == 3
    assert _counts(pg_session_factory, tid, cid) == (1, 1, 1, 1)

    # D. Same key + different payload -> 409 idempotency_key_payload_mismatch
    r_mis = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Different payload text"},
        headers={**op_hdr, "Idempotency-Key": race_key},
    )
    assert r_mis.status_code == 409
    assert r_mis.json()["error"]["code"] == "idempotency_key_payload_mismatch"

    # E. Lost response replay returns original logical result without duplicates
    r_rep = _send()
    assert r_rep.status_code == 200
    assert r_rep.headers.get("idempotency-replayed") == "true"
    assert r_rep.json()["id"] == resps[0].json()["id"]
    assert _counts(pg_session_factory, tid, cid) == (1, 1, 1, 1)

    # G & H. Worker claims the atomically created BackgroundJob and dispatches once; ambiguous timeout never auto-retries!
    queue = PostgresJobQueue(session_factory=pg_session_factory)
    claims = queue.claim_due_jobs(tenant_id=tid, limit=5, job_types=(JOB_DISPATCH_OUTBOX,))
    assert len(claims) == 1
    msg_id = uuid.UUID(claims[0].payload_json["message_id"])

    outbox = TransactionalOutboxService(
        session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher
    )
    outbox_claim = outbox.claim_outbound_message(tenant_id=tid, message_id=msg_id)
    assert outbox_claim.claimed is True
    dispatcher = FakeMessageDispatcher(
        result=DispatchResult(
            outcome=DispatchOutcomeKind.AMBIGUOUS_TIMEOUT,
            error_code="provider_timeout",
            delivery_receipt_confirmed=False,
        )
    )
    d_res = asyncio.run(
        outbox.dispatch_claimed_message(
            tenant_id=tid,
            message_id=msg_id,
            dispatcher=dispatcher,
            expected_claim_token=outbox_claim.dispatch_claim_token,
        )
    )
    assert d_res.outcome == DispatchOutcomeKind.AMBIGUOUS_TIMEOUT
    assert len(dispatcher.calls) == 1
    assert dispatcher.calls[0].body == "Concurrent atomic reply."
    queue.mark_done(claims[0])

    with pg_session_factory() as s:
        m = s.get(Message, msg_id)
        assert m.dispatch_status == DispatchStatus.UNKNOWN_DISPATCH.value

    # F. Replay after release AND after STOP still returns original logical message and creates ZERO duplicates!
    assert client.post(f"/api/v1/conversations/{cid}/release", json={"reason": "resolved"}, headers=mgr_hdr).status_code == 200
    r_after_rel = _send()
    assert r_after_rel.status_code == 200
    assert r_after_rel.headers.get("idempotency-replayed") == "true"
    assert _counts(pg_session_factory, tid, cid) == (1, 1, 1, 1)

    sup = SuppressionService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher)
    sup.process_inbound_message(tenant_id=tid, conversation_id=cid, raw_message_text="STOP")
    r_after_stop = _send()
    assert r_after_stop.status_code == 200
    assert r_after_stop.headers.get("idempotency-replayed") == "true"
    assert _counts(pg_session_factory, tid, cid) == (1, 1, 1, 1)

    # Diagnostic detects a simulated legacy orphan message without fabricating success or auto-enqueuing.
    orphan_id = uuid.uuid4()
    with pg_session_factory() as s:
        with s.begin():
            s.add(
                Message(
                    id=orphan_id,
                    tenant_id=tid,
                    conversation_id=cid,
                    sender_type=MessageSenderType.HUMAN.value,
                    message_purpose=MessagePurpose.HUMAN_REPLY.value,
                    body_raw="legacy",
                    body_redacted="legacy",
                    dispatch_status=DispatchStatus.READY_TO_DISPATCH.value,
                    dispatch_claim_token=0,
                )
            )
    assert queue.find_orphaned_ready_operator_messages(tenant_id=tid) == [orphan_id]


def test_task3_redaction_regression_matrix() -> None:
    """Task 3 (cases 1-12): Conservative, fail-closed transcript redaction without over-redacting harmless text."""
    # 1. Contiguous 16-digit identifier (card-like)
    r, ch, cats = redact_operator_message_for_transcript("Card 4111111111111111 charged")
    assert ch and "4111111111111111" not in r and "SENSITIVE_ID" in cats

    # 2. Grouped 12-digit and 16-digit identifiers
    r, ch, _ = redact_operator_message_for_transcript("ID 1234 5678 9012 and 4111-1111-1111-1111")
    assert ch and "1234 5678 9012" not in r and "4111-1111-1111-1111" not in r

    # 3. Unlabelled OTP-like numeric codes (context phrasing + reversed)
    for sample, secret in (
        ("Please enter 482910 on the screen", "482910"),
        ("Share 739104 with the executive", "739104"),
        ("918273 is your OTP for confirmation", "918273"),
    ):
        r, ch, cats = redact_operator_message_for_transcript(sample)
        assert ch and secret not in r and "OTP_OR_CODE" in cats

    # 4. Indian phone numbers
    r, ch, _ = redact_operator_message_for_transcript("Call +91 98765 43210 or 9876543210")
    assert ch and "98765" not in r and "43210" not in r

    # 5 & 6. International phone numbers with spaces, hyphens, parentheses
    r, ch, _ = redact_operator_message_for_transcript("Reach +1 (415) 555-2671 or +44 20 7946 0958")
    assert ch and "555-2671" not in r and "0958" not in r

    # 7. Secret/token strings with AND without labels
    r, ch, _ = redact_operator_message_for_transcript(
        "secret=MySecret99 sk_live_AbCdEf1234567890 aBcDeFgHiJkLmNoPqRsTuVwXyZ1234567890"
    )
    assert ch
    assert "MySecret99" not in r
    assert "sk_live_AbCdEf1234567890" not in r
    assert "aBcDeFgHiJkLmNoPqRsTuVwXyZ1234567890" not in r

    # 8. JWT-like values
    r, ch, _ = redact_operator_message_for_transcript(
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    assert ch and "dozjgNryP4J3jVmNHl0w5N" not in r

    # 9. Private-key markers -> fail closed completely
    r, ch, cats = redact_operator_message_for_transcript("-----BEGIN PRIVATE KEY-----\nMIIEvg")
    assert ch and r == "[REDACTED_SENSITIVE_CONTENT]" and "FAIL_CLOSED_SENSITIVE" in cats

    # 10. Control characters -> fail closed completely
    r, ch, _ = redact_operator_message_for_transcript("Hello\x00Customer")
    assert ch and r == "[REDACTED_SENSITIVE_CONTENT]"

    # 11. Multiple sensitive values in one message
    r, ch, cats = redact_operator_message_for_transcript(
        "Call 9876543210, mail a@b.co, OTP 112233, ID 1234 5678 9012"
    )
    assert ch and len(cats) >= 3
    for leak in ("9876543210", "a@b.co", "112233", "1234 5678 9012"):
        assert leak not in r

    # 12. Ordinary harmless messages stay readable (no false-positive over-redaction)
    harmless = "Your delivery for order 458912 (COD Rs 1250) is scheduled for 2026-12-28 morning."
    r, ch, cats = redact_operator_message_for_transcript(harmless)
    assert r == harmless and ch is False and cats == ()
