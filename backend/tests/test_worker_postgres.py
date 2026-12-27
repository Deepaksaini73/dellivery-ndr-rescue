"""Real PostgreSQL 18 tests for durable job queue, concurrency & worker handlers (Phase 3.4)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.models.action import ActionRequest
from app.models.conversation import ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    NdrSource,
)
from app.models.ops import BackgroundJob
from app.models.tenant import Tenant
from app.services.actions.executor import ActionExecutor
from app.services.actions.reconciler import ActionReconciler
from app.services.actions.revisions import ActionRevisionCreator
from app.services.ai import (
    AIExtractionResult,
    AIIntent,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    FakeAIExtractor,
)
from app.services.conversation import (
    JOB_DISPATCH_OUTBOX,
    JOB_EXECUTE_ACTION,
    JOB_NO_REPLY_CHECK,
    JOB_REMINDER,
    ConversationOrchestrator,
)
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import INITIATE_CONTACT_JOB_TYPE, NdrIngestionService
from app.services.outbox.service import (
    DispatchOutcomeKind,
    DispatchResult,
    FakeMessageDispatcher,
    TransactionalOutboxService,
)
from app.services.rules.pincode import PincodePolicy
from app.services.suppression.service import SuppressionService
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.reads import TMSReadService
from app.services.tms.retry import RetryPolicy
from app.services.tms.writes import TMSWriteService
from app.workers import (
    BackgroundWorker,
    JobFinishStatus,
    LocalNoOpDispatcher,
    PostgresJobQueue,
    WorkerJobHandlers,
)

_BASE_NOW = datetime.now(timezone.utc)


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


def _seed(pg_session_factory, *, phone: str = "9876543210"):
    cipher = PIIEnvelopeCipher(active_key=bytes([9]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"worker-test-pepper-at-least-32-chars", key_version="v1")
    tid = uuid.uuid4()
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tid, name=f"wt-{tid.hex[:8]}", is_eval_tenant=False))
    ing = NdrIngestionService(phone_hasher=hasher, cipher=cipher)
    awb = f"AWB{uuid.uuid4().hex[:10].upper()}"
    raw = {
        "ndr_id": f"NDR-{uuid.uuid4().hex[:8]}",
        "awb": awb,
        "brand": "DemoBrand",
        "payment_mode": "COD",
        "cod_amount": 599,
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "No answer",
        "attempt_no": 1,
        "attempted_at": _BASE_NOW.isoformat(),
        "customer": {"phone": phone, "preferred_language": "en"},
        "address": {"city": "Mumbai", "pincode": "400001", "line1": "Flat 2 Sample"},
    }
    with pg_session_factory() as s:
        res = ing.ingest_event(s, tenant=TenantContext(tenant_id=tid, is_eval=False), raw_event=raw, source=NdrSource.WEBHOOK)
    return tid, res.conversation_id, res.ndr_event_id, awb, cipher, hasher


def test_concurrent_skip_locked_claim_lease_recovery_and_fencing(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, _nid, _awb, _c, _h = _seed(pg_session_factory)
    clock_now = [_BASE_NOW]
    q = PostgresJobQueue(session_factory=pg_session_factory, lease_seconds=60.0, utc_clock=lambda: clock_now[0])

    # Enqueue 6 distinct jobs.
    job_ids = []
    for i in range(6):
        jid = q.enqueue(
            tenant_id=tid,
            conversation_id=cid,
            job_type="TEST_JOB",
            dedup_key=f"dedup-{i}",
            payload_json={"idx": i},
            max_attempts=2,
        )
        assert jid is not None
        job_ids.append(jid)

    # Duplicate active dedup_key is rejected idempotently.
    assert (
        q.enqueue(
            tenant_id=tid,
            conversation_id=cid,
            job_type="TEST_JOB",
            dedup_key="dedup-0",
            payload_json={"idx": 0},
        )
        is None
    )

    # Two concurrent workers claiming limit=6 must NOT double-claim any job!
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(q.claim_due_jobs, limit=6, tenant_id=tid, job_types=("TEST_JOB",))
        f2 = pool.submit(q.claim_due_jobs, limit=6, tenant_id=tid, job_types=("TEST_JOB",))
        c1, c2 = f1.result(), f2.result()

    ids1 = {c.id for c in c1}
    ids2 = {c.id for c in c2}
    assert ids1.isdisjoint(ids2)
    assert (ids1 | ids2) == set(job_ids)

    # Simulate lease expiry on first claimed job -> recover requeues it (attempts=1 < max_attempts=2).
    stale_claim = (c1 + c2)[0]
    clock_now[0] = _BASE_NOW + timedelta(seconds=65)
    recovered = q.recover_expired_jobs(tenant_id=tid)
    assert recovered == 6

    # Stale worker trying to mark_done MUST be fenced!
    assert q.mark_done(stale_claim) == JobFinishStatus.STALE_FENCED

    # Re-claim & exceed max_attempts -> terminal FAILED on retry!
    reclaimed = q.claim_due_jobs(limit=1, tenant_id=tid, job_types=("TEST_JOB",))
    assert len(reclaimed) == 1
    assert reclaimed[0].attempts == 2
    assert q.mark_retry_or_fail(reclaimed[0], error_code="boom") == JobFinishStatus.FAILED

    health = q.health_snapshot(tenant_id=tid)
    assert health.failed_jobs == 1
    # 5 remaining TEST_JOBs + 1 INITIATE_CONTACT job created by NDR ingestion = 6.
    assert health.pending_jobs == 6


def test_initiate_contact_single_reminder_no_reply_and_graceful_shutdown(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid, cid, _nid, awb, cipher, hasher = _seed(pg_session_factory)
    start_now = datetime.now(timezone.utc) + timedelta(seconds=1)
    clock_now = [start_now]
    q = PostgresJobQueue(session_factory=pg_session_factory, utc_clock=lambda: clock_now[0])
    dispatcher = LocalNoOpDispatcher()

    def tms_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    cfg = TMSClientConfig(api_key="test-tms-key", retry_policy=RetryPolicy(max_attempts=1))
    client = TMSClient(cfg, transport=httpx.MockTransport(tms_handler))
    reads = TMSReadService(client)
    writes = TMSWriteService(client)
    sup = SuppressionService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: clock_now[0])
    outbox = TransactionalOutboxService(session_factory=pg_session_factory, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: clock_now[0])
    revs = ActionRevisionCreator(cipher=cipher, phone_hasher=hasher, pincode_policy=PincodePolicy(reads), utc_clock=lambda: clock_now[0])
    executor = ActionExecutor(session_factory=pg_session_factory, tms_client=client, write_service=writes, cipher=cipher, phone_hasher=hasher, utc_clock=lambda: clock_now[0])
    reconciler = ActionReconciler(session_factory=pg_session_factory, read_service=reads, utc_clock=lambda: clock_now[0])
    ai = FakeAIExtractor.valid(
        AIExtractionResult(
            intent=AIIntent.UNCLEAR_OR_AMBIGUOUS,
            confidence=0.3,
            language=DetectedLanguage.EN,
            language_confidence=0.9,
        )
    )
    orch = ConversationOrchestrator(
        session_factory=pg_session_factory,
        cipher=cipher,
        phone_hasher=hasher,
        ai_extractor=ai,
        model_name="gemini-test-flash",
        suppression_service=sup,
        outbox_service=outbox,
        revision_creator=revs,
        action_executor=executor,
        utc_clock=lambda: clock_now[0],
    )
    handlers = WorkerJobHandlers(
        session_factory=pg_session_factory,
        queue=q,
        cipher=cipher,
        phone_hasher=hasher,
        orchestrator=orch,
        outbox_service=outbox,
        action_executor=executor,
        action_reconciler=reconciler,
        dispatcher=dispatcher,
        reminder_delay_seconds=60.0,
        no_reply_check_delay_seconds=120.0,
        utc_clock=lambda: clock_now[0],
    )
    worker = BackgroundWorker(
        queue=q,
        handlers=handlers,
        reconciler=reconciler,
        outbox_service=outbox,
        max_concurrency=2,
        poll_interval_seconds=0.05,
    )

    async def _run() -> None:
        try:
            # 1. INITIATE_CONTACT (already enqueued by ingestion) + DISPATCH_OUTBOX
            assert await worker.run_once(tenant_id=tid) == 1
            assert await worker.run_once(tenant_id=tid) == 1
            assert len(dispatcher.sent) == 1

            # 2. Advance past reminder delay -> sends EXACTLY ONE reminder.
            clock_now[0] = start_now + timedelta(seconds=70)
            assert await worker.run_once(tenant_id=tid) == 1  # REMINDER
            assert await worker.run_once(tenant_id=tid) == 1  # DISPATCH_OUTBOX
            assert len(dispatcher.sent) == 2

            with pg_session_factory() as s:
                st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
                assert st.reminder_count == 1

            # Attempting to enqueue/run a SECOND reminder MUST be blocked!
            q.enqueue(
                tenant_id=tid,
                conversation_id=cid,
                job_type=JOB_REMINDER,
                dedup_key=f"reminder-dup:{cid}",
                payload_json={"conversation_id": str(cid)},
            )
            assert await worker.run_once(tenant_id=tid) == 1
            assert len(dispatcher.sent) == 2

            # 3. Advance past NO_REPLY_CHECK delay -> escalates to HUMAN_HANDOFF!
            clock_now[0] = start_now + timedelta(seconds=200)
            assert await worker.run_once(tenant_id=tid) == 1
            with pg_session_factory() as s:
                st = s.execute(select(ConversationState).where(ConversationState.conversation_id == cid)).scalar_one()
                assert st.state == ConversationStateCode.HUMAN_HANDOFF.value

            # 4. Graceful shutdown exits promptly.
            worker.request_shutdown()
            await asyncio.wait_for(worker.run_forever(tenant_id=tid), timeout=1.0)
        finally:
            await client.aclose()

    asyncio.run(_run())
