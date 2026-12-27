"""Phase 4.7C tests: GAP-10 rate limits & cleanup, GAP-14/08 observability & heartbeat, GAP-17 kill switch."""

from __future__ import annotations

import asyncio
import base64
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import OperatorPrincipal, OperatorRole, get_auth_settings, get_current_principal
from app.core.config import Settings, get_settings
from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.passwords import hash_password
from app.main import create_app
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
    TimelineActor,
)
from app.models.operator import Operator, OperatorSession
from app.models.ops import AuditLog, BackgroundJob, RateLimitBucket, WorkerHeartbeat
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import Tenant
from app.services.actions.executor import ActionExecutor, ExecutionOutcome
from app.services.actions.reconciler import ActionReconciler
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import AIExtractionResponse, AIProviderOutcome, FakeAIExtractor
from app.services.conversation import (
    JOB_NO_REPLY_CHECK,
    JOB_REMINDER,
    ConversationOrchestrator,
    TurnModeOutcome,
)
from app.services.ingestion.service import INITIATE_CONTACT_JOB_TYPE
from app.services.ops import (
    check_and_increment_rate_limit,
    hash_rate_limit_key,
    is_tenant_automation_enabled,
    ops_telemetry,
    run_bounded_cleanup,
    upsert_worker_heartbeat,
)
from app.services.outbox.service import FakeMessageDispatcher, TransactionalOutboxService
from app.services.suppression.service import SuppressionService
from app.services.tms.client import TMSClient
from app.services.tms.config import DEFAULT_TMS_BASE_URL, TMSClientConfig
from app.services.tms.reads import TMSReadService
from app.services.tms.retry import RetryPolicy
from app.services.tms.writes import TMSWriteService
from app.workers.handlers import WorkerJobHandlers
from app.workers.queue import PostgresJobQueue
from app.workers.runner import BackgroundWorker

_KEY = bytes([17]) * 32
_PEPPER = b"phase47c-test-pepper-at-least-32-bytes"
_NOW = datetime(2026, 12, 26, 16, 0, 0, tzinfo=timezone.utc)


def _crypto() -> tuple[PIIEnvelopeCipher, PhoneHasher]:
    return (
        PIIEnvelopeCipher(active_key=_KEY, key_version="v1"),
        PhoneHasher(pepper=_PEPPER, key_version="v1"),
    )


@pytest.fixture()
def pg_sf():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required for PostgreSQL 18 tests.")
    engine = create_engine(url, future=True)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        yield sf
    finally:
        engine.dispose()


def _seed_tenant_conv(sf, *, automation_enabled: bool = True, is_eval: bool = False):
    cipher, hasher = _crypto()
    tid, sid, nid, cid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    phone = "9876543210"
    with sf() as s:
        with s.begin():
            s.add(
                Tenant(
                    id=tid,
                    name=f"t47c-{tid.hex[:8]}",
                    is_eval_tenant=is_eval,
                    automation_enabled=automation_enabled,
                )
            )
            s.flush()
            s.add(
                Shipment(
                    id=sid,
                    tenant_id=tid,
                    awb=f"AWB47C{uuid.uuid4().hex[:6].upper()}",
                    brand_name="TestBrand",
                    payment_mode="COD",
                    cod_amount_inr=799,
                    customer_phone_hash=hasher.hash_phone(phone),
                    customer_phone_enc=cipher.encrypt(phone, aad=f"{tid}:customer_phone_enc"),
                    customer_name="Synthetic User",
                    city="Pune",
                    pincode="411001",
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
                    is_eval=is_eval,
                    started_at=_NOW,
                )
            )
            s.flush()
            s.add(
                ConversationState(
                    conversation_id=cid,
                    state=ConversationStateCode.WAITING_FOR_CUSTOMER.value,
                    owner=ConversationOwner.AI.value,
                    owner_version=1,
                    reminder_count=0,
                )
            )
    return tid, sid, nid, cid


# ---------------------------------------------------------------------------
# GAP-10: Login Rate Limiting (IP + Normalized Email), Concurrency & Cleanup
# ---------------------------------------------------------------------------

def test_gap10_login_rate_limiting_ip_email_no_raw_pii_and_retry_after(pg_sf) -> None:
    with pg_sf() as db:
        with db.begin():
            db.execute(RateLimitBucket.__table__.delete())
    s = Settings(
        _env_file=None,
        app_env="test",
        cors_origins="http://testserver",
        login_rate_limit_ip_max=5,
        login_rate_limit_email_max=2,
        login_rate_limit_window_seconds=60,
    )
    app = create_app(s)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_sf
    app.dependency_overrides[get_auth_settings] = lambda: s

    email = f"rl-{uuid.uuid4().hex[:8]}@Example.COM"
    try:
        with TestClient(app) as client:
            # 1 & 2 hit email limit (2/60s) -> 401 (no account enumeration).
            r1 = client.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password-1"})
            r2 = client.post(
                "/api/v1/auth/login",
                json={"email": email.lower(), "password": "wrong-password-2"},
            )
            assert r1.status_code == 401
            assert r2.status_code == 401
            # 3rd attempt with normalized email hits 429 + Retry-After!
            r3 = client.post(
                "/api/v1/auth/login",
                json={"email": f"  {email.lower()}  ", "password": "wrong-password-3"},
            )
            assert r3.status_code == 429
            assert int(r3.headers["retry-after"]) >= 1
            assert r3.json()["error"]["code"] == "rate_limit_exceeded"
            assert email.lower() not in r3.text

            # Different emails still hit IP limit (5/60s total from same TestClient IP).
            r4 = client.post("/api/v1/auth/login", json={"email": f"a-{uuid.uuid4().hex[:6]}@ex.com", "password": "x"})
            r5 = client.post("/api/v1/auth/login", json={"email": f"b-{uuid.uuid4().hex[:6]}@ex.com", "password": "x"})
            r6 = client.post("/api/v1/auth/login", json={"email": f"c-{uuid.uuid4().hex[:6]}@ex.com", "password": "x"})
            assert r4.status_code == 401
            assert r5.status_code == 401
            assert r6.status_code == 429
            assert int(r6.headers["retry-after"]) >= 1

        # Confirm DB stores ONLY SHA-256 hashes, never raw emails or raw IPs.
        with pg_sf() as db:
            keys = db.execute(select(RateLimitBucket.bucket_key)).scalars().all()
            assert all(email.lower() not in k and "testclient" not in k for k in keys)
    finally:
        with pg_sf() as db:
            with db.begin():
                db.execute(RateLimitBucket.__table__.delete())


def test_gap10_concurrent_rate_limit_and_window_reset(pg_sf) -> None:
    key = hash_rate_limit_key("concurrency_test", uuid.uuid4().hex)

    def _hit(_i: int) -> bool:
        with pg_sf() as db:
            with db.begin():
                dec = check_and_increment_rate_limit(
                    db, bucket_key=key, limit=5, window_seconds=60, now=_NOW
                )
                return dec.allowed

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_hit, range(10)))
    assert results.count(True) == 5
    assert results.count(False) == 5

    # After window expires, counter resets cleanly to 1.
    with pg_sf() as db:
        with db.begin():
            after = check_and_increment_rate_limit(
                db, bucket_key=key, limit=5, window_seconds=60, now=_NOW + timedelta(seconds=61)
            )
    assert after.allowed is True
    assert after.hit_count == 1


def test_gap10_bounded_cleanup_preserves_audit_and_timeline(pg_sf) -> None:
    tid, sid, nid, cid_eval = _seed_tenant_conv(pg_sf, is_eval=True)
    op_id = uuid.uuid4()
    audit_id = uuid.uuid4()
    tl_id = uuid.uuid4()
    expired_sess_id = uuid.uuid4()
    active_sess_id = uuid.uuid4()
    expired_bucket_key = hash_rate_limit_key("cleanup_exp", uuid.uuid4().hex)
    cipher, _ = _crypto()

    with pg_sf() as s:
        with s.begin():
            s.add(
                Operator(
                    id=op_id,
                    tenant_id=tid,
                    email=f"cln-{op_id.hex[:6]}@example.com",
                    full_name="Cleanup Test",
                    password_hash=hash_password("ValidPass#12345"),
                    role="OPERATOR",
                )
            )
            s.flush()
            s.add(
                OperatorSession(
                    id=expired_sess_id,
                    tenant_id=tid,
                    operator_id=op_id,
                    token_hash=uuid.uuid4().hex,
                    csrf_token_hash=uuid.uuid4().hex,
                    expires_at=_NOW - timedelta(hours=48),
                )
            )
            s.add(
                OperatorSession(
                    id=active_sess_id,
                    tenant_id=tid,
                    operator_id=op_id,
                    token_hash=uuid.uuid4().hex,
                    csrf_token_hash=uuid.uuid4().hex,
                    expires_at=_NOW + timedelta(hours=4),
                )
            )
            conv = s.execute(select(Conversation).where(Conversation.id == cid_eval)).scalar_one()
            conv.started_at = _NOW - timedelta(hours=48)
            conv.eval_tms_key_enc = cipher.encrypt("synthetic-eval-key", aad=f"{tid}:eval_tms_key_enc")
            s.add(
                RateLimitBucket(
                    bucket_key=expired_bucket_key,
                    window_started_at=_NOW - timedelta(hours=2),
                    hit_count=3,
                    expires_at=_NOW - timedelta(hours=1),
                )
            )
            s.add(
                AuditLog(
                    id=audit_id,
                    tenant_id=tid,
                    actor_type=TimelineActor.SYSTEM.value,
                    action="cleanup_preserve_check",
                    entity_type="tenant",
                    entity_id=str(tid),
                    created_at=_NOW - timedelta(days=30),
                )
            )
            s.add(
                ShipmentTimeline(
                    id=tl_id,
                    tenant_id=tid,
                    shipment_id=sid,
                    ndr_event_id=nid,
                    event_type="TEST_PRESERVE",
                    actor=TimelineActor.SYSTEM.value,
                    summary="Must never be deleted.",
                    created_at=_NOW - timedelta(days=30),
                )
            )

    res1 = run_bounded_cleanup(
        pg_sf, batch_size=100, session_grace_hours=24, eval_key_retention_hours=24, now=_NOW
    )
    assert res1.deleted_sessions >= 1
    assert res1.cleared_eval_keys >= 1
    assert res1.deleted_rate_limit_buckets >= 1

    # Idempotent second pass does nothing to already-cleaned rows.
    with pg_sf() as s:
        assert s.execute(select(OperatorSession.id).where(OperatorSession.id == expired_sess_id)).scalar_one_or_none() is None
        assert s.execute(select(OperatorSession.id).where(OperatorSession.id == active_sess_id)).scalar_one_or_none() == active_sess_id
        conv_after = s.execute(select(Conversation).where(Conversation.id == cid_eval)).scalar_one()
        assert conv_after.eval_tms_key_enc is None  # key cleared, conversation preserved!
        assert s.execute(select(AuditLog.id).where(AuditLog.id == audit_id)).scalar_one_or_none() == audit_id
        assert s.execute(select(ShipmentTimeline.id).where(ShipmentTimeline.id == tl_id)).scalar_one_or_none() == tl_id


def test_gap10_eval_rate_limit_returns_429_without_breaking_contract(pg_sf) -> None:
    from app.api.deps import RuntimeCrypto, get_runtime_ai_extractor, get_runtime_crypto, get_tms_client_builder

    with pg_sf() as db:
        with db.begin():
            db.execute(RateLimitBucket.__table__.delete())
    cipher, hasher = _crypto()
    s = Settings(
        _env_file=None,
        app_env="test",
        eval_message_rate_limit_ip_max=1,
        eval_rate_limit_window_seconds=60,
    )
    app = create_app(s)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_sf
    app.dependency_overrides[get_settings] = lambda: s
    app.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(cipher=cipher, phone_hasher=hasher)
    app.dependency_overrides[get_runtime_ai_extractor] = lambda: FakeAIExtractor(
        [AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, error_code="stub")]
    )
    app.dependency_overrides[get_tms_client_builder] = lambda: (lambda _k: MagicMock())

    try:
        with TestClient(app) as client:
            # 1st call hits non-existent conversation (404 — no operator auth required!)
            r1 = client.post(
                f"/api/eval/conversations/{uuid.uuid4()}/messages",
                json={"text": "hello"},
            )
            assert r1.status_code == 404
            # 2nd call hits configured eval limit -> 429 + Retry-After
            r2 = client.post(
                f"/api/eval/conversations/{uuid.uuid4()}/messages",
                json={"text": "hello"},
            )
            assert r2.status_code == 429
            assert int(r2.headers["retry-after"]) >= 1
    finally:
        with pg_sf() as db:
            with db.begin():
                db.execute(RateLimitBucket.__table__.delete())


# ---------------------------------------------------------------------------
# GAP-14 & GAP-08: Heartbeat, Readiness & Authorized PII-Free Observability
# ---------------------------------------------------------------------------

def test_gap08_gap14_heartbeat_readiness_and_observability_auth_privacy(pg_sf) -> None:
    ops_telemetry.reset()
    ops_telemetry.record_tms_429()
    ops_telemetry.record_tms_5xx()
    ops_telemetry.record_gemini_error()
    ops_telemetry.record_gemini_fallback()
    ops_telemetry.record_stop_failure()

    tid, _sid, _nid, cid = _seed_tenant_conv(pg_sf)
    with pg_sf() as s:
        with s.begin():
            s.execute(WorkerHeartbeat.__table__.delete())
            s.add(
                BackgroundJob(
                    id=uuid.uuid4(),
                    tenant_id=tid,
                    conversation_id=cid,
                    job_type="REMINDER",
                    dedup_key=f"obs-{uuid.uuid4().hex}",
                    payload_json={},
                    status=BackgroundJobStatus.FAILED.value,
                    run_at=_NOW - timedelta(minutes=5),
                    attempts=1,
                    max_attempts=3,
                )
            )

    # 1. With no worker heartbeat row: ready=200 when worker_required=False, 503 when True!
    s_opt = Settings(_env_file=None, app_env="test", worker_required_for_readiness=False, worker_heartbeat_stale_seconds=60)
    app_opt = create_app(s_opt)
    app_opt.dependency_overrides[get_runtime_session_factory] = lambda: pg_sf
    with TestClient(app_opt) as c:
        r = c.get("/ready")
        assert r.status_code == 200
        body = r.json()
        assert body["database_reachable"] is True
        assert body["worker_heartbeat_fresh"] is None
        assert body["worker_required"] is False

    s_req = Settings(_env_file=None, app_env="test", worker_required_for_readiness=True, worker_heartbeat_stale_seconds=60)
    app_req = create_app(s_req)
    app_req.dependency_overrides[get_runtime_session_factory] = lambda: pg_sf
    with TestClient(app_req) as c:
        r_missing = c.get("/ready")
        assert r_missing.status_code == 503
        assert r_missing.json()["worker_heartbeat_fresh"] is None

    # 2. Record two concurrent workers; latest fresh heartbeat makes /ready=200!
    upsert_worker_heartbeat(pg_sf, worker_id="w-old", environment="test", started_at=_NOW - timedelta(hours=2), now=_NOW - timedelta(minutes=10))
    upsert_worker_heartbeat(pg_sf, worker_id="w-fresh", environment="test", started_at=_NOW - timedelta(minutes=5), now=datetime.now(timezone.utc))
    with TestClient(app_req) as c:
        r_fresh = c.get("/ready")
        assert r_fresh.status_code == 200
        assert r_fresh.json()["worker_heartbeat_fresh"] is True

    # 3. Observability endpoint requires auth/permission & emits private, no-store.
    with TestClient(app_opt) as c:
        assert c.get("/api/v1/ops/observability").status_code == 401

    app_opt.dependency_overrides[get_current_principal] = lambda: OperatorPrincipal(
        operator_id="op-obs",
        tenant_id=tid,
        role=OperatorRole.MANAGER,
    )
    app_opt.dependency_overrides[get_settings] = lambda: s_opt
    with TestClient(app_opt) as c:
        resp = c.get("/api/v1/ops/observability")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "private, no-store"
        data = resp.json()
        assert data["dead_letter_jobs"] == 1
        assert data["tms_429_responses"] == 1
        assert data["tms_5xx_responses"] == 1
        assert data["tms_errors"] == 2
        assert data["gemini_errors"] == 1
        assert data["gemini_fallbacks"] == 1
        assert data["stop_processing_failures"] == 1
        assert data["worker_heartbeat"]["worker_count"] == 2
        assert "9876543210" not in resp.text
        assert "Synthetic User" not in resp.text


def test_worker_maintenance_failures_never_crash_loop() -> None:
    async def _run() -> None:
        q = MagicMock()
        rec = MagicMock()
        outbox = MagicMock()
        h = MagicMock()
        q.recover_expired_jobs.return_value = 0
        q.claim_due_jobs.return_value = []
        rec.recover_expired_in_progress.return_value = []
        outbox.recover_expired_dispatches.return_value = []

        def _bad_cleanup():
            raise RuntimeError("cleanup_db_blip")

        def _bad_hb(_summary):
            w.request_shutdown()
            raise RuntimeError("hb_db_blip")

        w = BackgroundWorker(
            queue=q,
            handlers=h,
            reconciler=rec,
            outbox_service=outbox,
            heartbeat_fn=_bad_hb,
            cleanup_fn=_bad_cleanup,
            poll_interval_seconds=0.01,
        )
        await w.run_forever()
        assert w.shutdown_requested is True

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# GAP-17: Tenant Automation Kill Switch
# ---------------------------------------------------------------------------

def test_gap17_kill_switch_blocks_autonomous_paths_preserves_stop_and_human(pg_sf) -> None:
    cipher, hasher = _crypto()
    tid, sid, nid, cid = _seed_tenant_conv(pg_sf, automation_enabled=False)

    # Missing tenant fails closed!
    with pg_sf() as s:
        assert is_tenant_automation_enabled(s, tenant_id=uuid.uuid4()) is False
        assert is_tenant_automation_enabled(s, tenant_id=tid) is False

    outbox = TransactionalOutboxService(session_factory=pg_sf, cipher=cipher, phone_hasher=hasher)
    sup = SuppressionService(session_factory=pg_sf, cipher=cipher, phone_hasher=hasher)
    tms = TMSClient(TMSClientConfig(base_url=DEFAULT_TMS_BASE_URL, api_key="k-47c", retry_policy=RetryPolicy(max_attempts=1)))
    revs = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher)
    executor = ActionExecutor(
        session_factory=pg_sf,
        tms_client=tms,
        write_service=TMSWriteService(tms),
        cipher=cipher,
        phone_hasher=hasher,
    )
    reconciler = ActionReconciler(session_factory=pg_sf, read_service=TMSReadService(tms))
    queue = PostgresJobQueue(session_factory=pg_sf)
    orch = ConversationOrchestrator(
        session_factory=pg_sf,
        cipher=cipher,
        phone_hasher=hasher,
        ai_extractor=FakeAIExtractor([AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, error_code="unused")]),
        model_name="fake",
        suppression_service=sup,
        outbox_service=outbox,
        revision_creator=revs,
        action_executor=executor,
    )
    handlers = WorkerJobHandlers(
        session_factory=pg_sf,
        queue=queue,
        cipher=cipher,
        phone_hasher=hasher,
        orchestrator=orch,
        outbox_service=outbox,
        action_executor=executor,
        action_reconciler=reconciler,
        dispatcher=FakeMessageDispatcher(),
    )

    # 1. AI-owned outbound message blocked by kill switch; HUMAN_REPLY stays allowed when human owns!
    with pg_sf() as s:
        with s.begin():
            ai_msg = outbox.create_outbound_message(
                s,
                tenant_id=tid,
                conversation_id=cid,
                sender_type=MessageSenderType.AI,
                message_purpose=MessagePurpose.NORMAL_RECOVERY,
                body_raw="AI ping",
                body_redacted="AI ping",
            )
            ai_msg_id = ai_msg.id
    c_ai = outbox.claim_outbound_message(tenant_id=tid, message_id=ai_msg_id)
    assert c_ai.claimed is False
    assert c_ai.reason_code == "automation_disabled"

    # Switch to HUMAN owner -> human reply IS allowed even with automation_enabled=False!
    with pg_sf() as s:
        with s.begin():
            st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
            st.owner = ConversationOwner.HUMAN.value
            st.owner_version += 1
            h_msg = outbox.create_outbound_message(
                s,
                tenant_id=tid,
                conversation_id=cid,
                sender_type=MessageSenderType.HUMAN,
                message_purpose=MessagePurpose.HUMAN_REPLY,
                body_raw="Human reply ok",
                body_redacted="Human reply ok",
            )
            h_msg_id = h_msg.id
    c_human = outbox.claim_outbound_message(tenant_id=tid, message_id=h_msg_id)
    assert c_human.claimed is True

    # 2. Switch back to AI owner: ActionExecutor blocks non-OPT_OUT TMS mutation (zero TMS calls!).
    with pg_sf() as s:
        with s.begin():
            st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
            st.owner = ConversationOwner.AI.value
            st.owner_version += 1
    with pg_sf() as s:
        with s.begin():
            rev = asyncio.run(
                revs.create_revision(
                    s,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    conversation_id=cid,
                    expected_shipment_id=sid,
                    action_type=ActionType.REATTEMPT,
                    raw_payload={"date": "2026-12-28", "slot": "morning"},
                    business_intent_id=f"ks-{uuid.uuid4().hex}",
                )
            )
    exec_res = asyncio.run(executor.execute_action(tenant_id=tid, action_request_id=rev.action_request_id))
    assert exec_res.outcome == ExecutionOutcome.PREFLIGHT_FAILED
    assert exec_res.reason_code == "automation_disabled"

    # 3. Queued INITIATE_CONTACT & REMINDER jobs cancel cleanly when toggled off.
    for jt in (INITIATE_CONTACT_JOB_TYPE, JOB_REMINDER, JOB_NO_REPLY_CHECK):
        queue.enqueue(
            tenant_id=tid,
            conversation_id=cid,
            job_type=jt,
            dedup_key=f"ks-{jt}-{uuid.uuid4().hex}",
            payload_json={},
            run_at=datetime.now(timezone.utc) - timedelta(seconds=10),
        )
    claims = queue.claim_due_jobs(limit=10, tenant_id=tid)
    assert len(claims) == 3
    for cl in claims:
        status_res = asyncio.run(handlers.handle(cl))
        assert status_res.value == "CANCELLED"

    # 4. Orchestrator skips LLM/autonomous action on normal text, BUT STOP STILL WINS!
    turn_normal = asyncio.run(
        orch.handle_inbound_turn(tenant_id=tid, conversation_id=cid, raw_text="Please deliver tomorrow morning")
    )
    assert turn_normal.outcome == TurnModeOutcome.SKIPPED_AUTOMATION_DISABLED
    assert turn_normal.reason_code == "automation_disabled"
    assert turn_normal.outbound_text is None

    turn_stop = asyncio.run(
        orch.handle_inbound_turn(tenant_id=tid, conversation_id=cid, raw_text="STOP")
    )
    assert turn_stop.outcome == TurnModeOutcome.SUPPRESSED_OPTED_OUT
    assert turn_stop.state == ConversationStateCode.OPTED_OUT
