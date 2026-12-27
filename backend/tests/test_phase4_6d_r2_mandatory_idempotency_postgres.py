"""PostgreSQL 18 regression tests for Phase 4.6D-R2: Mandatory Idempotency-Key contract."""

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
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    NdrSource,
)
from app.models.ops import AuditLog, BackgroundJob
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import Tenant
from app.services.conversation import JOB_DISPATCH_OUTBOX
from app.services.outbox.service import (
    DispatchOutcomeKind,
    DispatchResult,
    FakeMessageDispatcher,
    TransactionalOutboxService,
)
from app.services.suppression.service import SuppressionService
from app.workers.queue import PostgresJobQueue

_AUTH_SECRET = "test-phase46d-r2-auth-secret-min-32"
_NOW = datetime(2026, 12, 26, 13, 0, 0, tzinfo=timezone.utc)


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
    cipher = PIIEnvelopeCipher(active_key=bytes([61]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"phase46dr2-pepper-at-least-32-bytes", key_version="v1")
    settings = Settings(app_env="test", cors_origins="http://localhost:3000")
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(
        cipher=cipher, phone_hasher=hasher
    )
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app, raise_server_exceptions=raise_server_exceptions), cipher, hasher


def _tok(tid: uuid.UUID, role: OperatorRole, sub: str = "op-r2") -> dict[str, str]:
    tok = sign_operator_token(secret=_AUTH_SECRET, operator_id=sub, tenant_id=tid, role=role)
    return {"Authorization": f"Bearer {tok}"}


def _seed_human_conv(factory, cipher: PIIEnvelopeCipher, hasher: PhoneHasher):
    tid, sid, nid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    awb = f"AWBR2{uuid.uuid4().hex[:8].upper()}"
    with factory() as s:
        with s.begin():
            s.add(Tenant(id=tid, name=f"tr2-{tid.hex[:8]}", is_eval_tenant=False))
            s.flush()
            s.add(
                Shipment(
                    id=sid,
                    tenant_id=tid,
                    awb=awb,
                    brand_name="R2Brand",
                    payment_mode="COD",
                    cod_amount_inr=850,
                    customer_phone_hash=hasher.hash_phone("9876543210"),
                    customer_phone_enc=cipher.encrypt("9876543210", aad=f"{tid}:customer_phone_enc"),
                    customer_name="Synthetic R2",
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


def test_r2_a_b_missing_and_invalid_idempotency_keys_rejected_with_zero_writes(pg_session_factory) -> None:
    """Task 3 A & B: Missing, empty, whitespace, malformed, short, and long keys return 422 and write nothing."""
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, cipher, hasher = _make_client(pg_session_factory)
    tid, _sid, _nid, cid, _awb = _seed_human_conv(pg_session_factory, cipher, hasher)
    op_hdr = _tok(tid, OperatorRole.OPERATOR, "op-r2-check")

    # A. Missing Idempotency-Key header
    r_missing = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Must be rejected without key."},
        headers=op_hdr,
    )
    assert r_missing.status_code == 422
    assert r_missing.json()["error"]["code"] == "missing_idempotency_key"
    assert r_missing.headers.get("cache-control") == "private, no-store"
    assert _counts(pg_session_factory, tid, cid) == (0, 0, 0, 0)

    # B. Invalid keys: empty, whitespace, malformed, too short (<16), too long (>128)
    for bad_key in ("", "                ", "short-key", "has spaces inside!!", "bad/slash/key-123456", "x" * 129):
        r_bad = client.post(
            f"/api/v1/conversations/{cid}/messages",
            json={"text": "Must be rejected with invalid key."},
            headers={**op_hdr, "Idempotency-Key": bad_key},
        )
        assert r_bad.status_code == 422, f"Expected 422 for key={bad_key!r}"
        assert r_bad.json()["error"]["code"] == "invalid_idempotency_key"
        assert r_bad.headers.get("cache-control") == "private, no-store"
    assert _counts(pg_session_factory, tid, cid) == (0, 0, 0, 0)


def test_r2_c_d_e_mandatory_idempotency_atomicity_concurrency_and_replay(pg_session_factory, monkeypatch) -> None:
    """Task 3 C, D, E: Valid key atomicity, rollback/retry, concurrency, mismatch 409, replay after release/STOP, worker dispatch."""
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, cipher, hasher = _make_client(pg_session_factory, raise_server_exceptions=False)
    tid, _sid, _nid, cid, _awb = _seed_human_conv(pg_session_factory, cipher, hasher)
    op_hdr = _tok(tid, OperatorRole.OPERATOR, "op-r2-valid")
    mgr_hdr = _tok(tid, OperatorRole.MANAGER, "mgr-r2-valid")

    # D. Injected enqueue_in_session failure rolls back all 4 records; retry with same key succeeds!
    def _boom(*_a, **_kw):
        raise RuntimeError("injected_enqueue_failure")

    key1 = f"op-reply-r2-{uuid.uuid4()}"
    monkeypatch.setattr(PostgresJobQueue, "enqueue_in_session", _boom)
    r_fail = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Atomic R2 reply."},
        headers={**op_hdr, "Idempotency-Key": key1},
    )
    assert r_fail.status_code == 500
    assert _counts(pg_session_factory, tid, cid) == (0, 0, 0, 0)

    monkeypatch.undo()
    r_ok = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Atomic R2 reply."},
        headers={**op_hdr, "Idempotency-Key": key1},
    )
    assert r_ok.status_code == 200
    assert r_ok.headers.get("idempotency-replayed") is None
    assert _counts(pg_session_factory, tid, cid) == (1, 1, 1, 1)

    # C. Same key + same payload replays; same key + different payload -> 409
    r_rep = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Atomic R2 reply."},
        headers={**op_hdr, "Idempotency-Key": key1},
    )
    assert r_rep.status_code == 200
    assert r_rep.headers.get("idempotency-replayed") == "true"
    assert r_rep.json()["id"] == r_ok.json()["id"]
    assert _counts(pg_session_factory, tid, cid) == (1, 1, 1, 1)

    r_mis = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Changed payload text."},
        headers={**op_hdr, "Idempotency-Key": key1},
    )
    assert r_mis.status_code == 409
    assert r_mis.json()["error"]["code"] == "idempotency_key_payload_mismatch"

    # C. Concurrent duplicate requests -> strictly 1 new message/audit/timeline/job (total 2).
    key2 = f"op-reply-r2-race-{uuid.uuid4()}"

    def _race_post():
        return client.post(
            f"/api/v1/conversations/{cid}/messages",
            json={"text": "Concurrent R2 reply."},
            headers={**op_hdr, "Idempotency-Key": key2},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        resps = list(pool.map(lambda _: _race_post(), range(4)))
    assert all(r.status_code == 200 for r in resps)
    assert len({r.json()["id"] for r in resps}) == 1
    assert sum(1 for r in resps if r.headers.get("idempotency-replayed") == "true") == 3
    assert _counts(pg_session_factory, tid, cid) == (2, 2, 2, 2)

    # E. Worker dispatches first job -> ambiguous timeout marks UNKNOWN_DISPATCH (no auto-retry).
    queue = PostgresJobQueue(session_factory=pg_session_factory)
    claims = queue.claim_due_jobs(tenant_id=tid, limit=1, job_types=(JOB_DISPATCH_OUTBOX,))
    assert len(claims) == 1
    dispatched_msg_id = uuid.UUID(claims[0].payload_json["message_id"])
    outbox = TransactionalOutboxService(
        session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher
    )
    oc = outbox.claim_outbound_message(tenant_id=tid, message_id=dispatched_msg_id)
    assert oc.claimed is True
    dispatcher = FakeMessageDispatcher(
        result=DispatchResult(
            outcome=DispatchOutcomeKind.AMBIGUOUS_TIMEOUT,
            error_code="timeout",
            delivery_receipt_confirmed=False,
        )
    )
    res = asyncio.run(
        outbox.dispatch_claimed_message(
            tenant_id=tid,
            message_id=dispatched_msg_id,
            dispatcher=dispatcher,
            expected_claim_token=oc.dispatch_claim_token,
        )
    )
    assert res.outcome == DispatchOutcomeKind.AMBIGUOUS_TIMEOUT
    assert len(dispatcher.calls) == 1
    with pg_session_factory() as s:
        assert s.get(Message, dispatched_msg_id).dispatch_status == DispatchStatus.UNKNOWN_DISPATCH.value

    # E. Replay after release AND after STOP still returns original logical response without new writes.
    assert client.post(f"/api/v1/conversations/{cid}/release", json={"reason": "resolved"}, headers=mgr_hdr).status_code == 200
    assert _race_post().headers.get("idempotency-replayed") == "true"
    assert _counts(pg_session_factory, tid, cid) == (2, 2, 2, 2)

    sup = SuppressionService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher)
    sup.process_inbound_message(tenant_id=tid, conversation_id=cid, raw_message_text="STOP")
    r_stop_rep = _race_post()
    assert r_stop_rep.status_code == 200
    assert r_stop_rep.headers.get("idempotency-replayed") == "true"
    assert _counts(pg_session_factory, tid, cid) == (2, 2, 2, 2)
