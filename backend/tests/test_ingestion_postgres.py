"""Real PostgreSQL integration tests for Subphase 2.2 NDR ingestion & deduplication.

Executed when TEST_DATABASE_URL points to a live PostgreSQL database (skipped
otherwise — never fakes PostgreSQL ON CONFLICT / concurrency with SQLite).
All identifiers, keys, and customer values are strictly synthetic.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.logging import JsonLogFormatter
from app.models.conversation import Conversation, ConversationState
from app.models.enums import ConversationStateCode, NdrSource, TmsOptOutStatus
from app.models.ops import BackgroundJob
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression, Tenant
from app.services.ingestion import (
    INITIATE_CONTACT_JOB_TYPE,
    IngestionOutcome,
    NdrIngestionService,
    TenantContext,
)

TEST_DB_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL not set; ingestion concurrency/ON CONFLICT tests require real PostgreSQL.",
)


@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)  # type: ignore[arg-type]
    yield engine
    engine.dispose()


@pytest.fixture()
def service_and_crypto():
    pepper = b"s" * 32
    key = bytes([7]) * 32
    hasher = PhoneHasher(pepper=pepper, key_version="v1")
    cipher = PIIEnvelopeCipher(active_key=key, key_version="v1")
    return NdrIngestionService(phone_hasher=hasher, cipher=cipher), hasher, cipher


def _new_tenant(engine, *, is_eval: bool = False) -> uuid.UUID:
    tid = uuid.uuid4()
    with Session(engine) as session:
        with session.begin():
            session.add(
                Tenant(id=tid, name=f"ing-tenant-{tid}", is_eval_tenant=is_eval)
            )
    return tid


def _cleanup_tenant(engine, tenant_id: uuid.UUID) -> None:
    """Clean committed test rows created by non-rolled-back concurrency tests."""
    with engine.begin() as conn:
        for stmt in [
            "DELETE FROM background_jobs WHERE tenant_id = :t",
            "DELETE FROM shipment_timeline WHERE tenant_id = :t",
            "DELETE FROM conversation_state WHERE conversation_id IN (SELECT id FROM conversations WHERE tenant_id = :t)",
            "DELETE FROM conversations WHERE tenant_id = :t",
            "DELETE FROM ndr_events WHERE tenant_id = :t",
            "DELETE FROM shipments WHERE tenant_id = :t",
            "DELETE FROM customer_suppressions WHERE tenant_id = :t",
            "DELETE FROM tenants WHERE id = :t",
        ]:
            conn.execute(text(stmt), {"t": tenant_id})


def _make_event(
    *,
    ndr_id: str,
    awb: str,
    phone: str = "9876543210",
    preferred_language: str | None = None,
) -> dict[str, object]:
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": "BrandDemo",
        "payment_mode": "COD",
        "cod_amount": 750,
        "reason_code": "ADDRESS_ISSUE",
        "courier_remark": "Secret gate remark",
        "attempt_no": 1,
        "attempted_at": "2026-12-22T09:00:00Z",
        "customer": {
            "name": "Synthetic Person",
            "phone": phone,
            "preferred_language": preferred_language,
        },
        "address": {
            "line1": "Flat 88 Hidden Colony",
            "city": "Pune",
            "pincode": "411001",
        },
        "items": [{"sku": "SKU-9", "name": "Test Item", "qty": 1}],
    }


def _counts(session: Session, tenant_id: uuid.UUID) -> dict[str, int]:
    return {
        "shipments": session.scalar(select(func.count()).select_from(Shipment).where(Shipment.tenant_id == tenant_id)) or 0,
        "ndr_events": session.scalar(select(func.count()).select_from(NdrEvent).where(NdrEvent.tenant_id == tenant_id)) or 0,
        "conversations": session.scalar(select(func.count()).select_from(Conversation).where(Conversation.tenant_id == tenant_id)) or 0,
        "states": session.scalar(
            select(func.count())
            .select_from(ConversationState)
            .join(Conversation, Conversation.id == ConversationState.conversation_id)
            .where(Conversation.tenant_id == tenant_id)
        ) or 0,
        "timeline": session.scalar(select(func.count()).select_from(ShipmentTimeline).where(ShipmentTimeline.tenant_id == tenant_id)) or 0,
        "jobs": session.scalar(select(func.count()).select_from(BackgroundJob).where(BackgroundJob.tenant_id == tenant_id)) or 0,
    }


def test_first_ingestion_creates_encrypted_pii_safe_records_and_duplicate_is_noop(
    pg_engine,
    service_and_crypto,
    caplog: pytest.LogCaptureFixture,
) -> None:
    service, hasher, cipher = service_and_crypto
    tid = _new_tenant(pg_engine)
    caplog.set_level(logging.INFO, logger="app.services.ingestion.service")
    formatter = JsonLogFormatter()
    try:
        event = _make_event(ndr_id="NDR-FIRST-1", awb="SYNAWB000000111")
        with Session(pg_engine) as session:
            r1 = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=tid),
                raw_event=event,
                source=NdrSource.POLL,
            )
            assert r1.outcome == IngestionOutcome.INGESTED
            assert r1.conversation_state == ConversationStateCode.CONTACT_PENDING
            assert r1.suppressed is False
            assert r1.contact_eligible is True
            assert r1.background_job_id is not None

            # Verify PII protection in persisted rows.
            ship = session.get(Shipment, r1.shipment_id)
            assert ship is not None
            assert ship.customer_name is None
            assert ship.customer_phone_hash == hasher.hash_phone("9876543210")
            assert ship.customer_phone_enc is not None
            assert "9876543210" not in ship.customer_phone_enc
            assert cipher.decrypt(ship.customer_phone_enc, aad=f"{tid}:customer_phone_enc") == "+919876543210"
            assert ship.address_line1_enc is not None
            assert "Hidden Colony" not in ship.address_line1_enc
            assert cipher.decrypt(ship.address_line1_enc, aad=f"{tid}:address_line1_enc") == "Flat 88 Hidden Colony"

            tl = session.scalars(select(ShipmentTimeline).where(ShipmentTimeline.tenant_id == tid)).one()
            assert "Synthetic Person" not in tl.summary
            assert "9876543210" not in tl.summary
            assert "Hidden Colony" not in tl.summary
            assert "Secret gate remark" not in tl.summary

            job = session.get(BackgroundJob, r1.background_job_id)
            assert job is not None
            assert job.job_type == INITIATE_CONTACT_JOB_TYPE
            assert "9876543210" not in json.dumps(job.payload_json)

            # Repeat ingestion (e.g. webhook + polling overlap) creates ZERO duplicates.
            r2 = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=tid),
                raw_event=event,
                source=NdrSource.WEBHOOK,
            )
            assert r2.outcome == IngestionOutcome.DUPLICATE
            assert r2.shipment_id == r1.shipment_id
            assert r2.ndr_event_id == r1.ndr_event_id
            assert r2.conversation_id == r1.conversation_id
            assert r2.contact_eligible is False
            assert _counts(session, tid) == {
                "shipments": 1,
                "ndr_events": 1,
                "conversations": 1,
                "states": 1,
                "timeline": 1,
                "jobs": 1,
            }

            # Same shipment, NEW NDR reuses shipment row cleanly.
            r3 = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=tid),
                raw_event=_make_event(ndr_id="NDR-SECOND-2", awb="SYNAWB000000111"),
                source=NdrSource.POLL,
            )
            assert r3.outcome == IngestionOutcome.INGESTED
            assert r3.shipment_id == r1.shipment_id
            assert _counts(session, tid) == {
                "shipments": 1,
                "ndr_events": 2,
                "conversations": 2,
                "states": 2,
                "timeline": 2,
                "jobs": 2,
            }

        combined_logs = "\n".join(formatter.format(r) for r in caplog.records)
        for forbidden in ["Synthetic Person", "9876543210", "Hidden Colony", "SYNAWB000000111", "NDR-FIRST-1", "411001"]:
            assert forbidden not in combined_logs
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_concurrent_duplicate_ingestion_produces_exactly_one_set_of_records(
    pg_engine,
    service_and_crypto,
) -> None:
    service, _, _ = service_and_crypto
    tid = _new_tenant(pg_engine)
    factory = sessionmaker(bind=pg_engine, future=True, expire_on_commit=False)
    barrier = threading.Barrier(2)
    event = _make_event(ndr_id="NDR-RACE-1", awb="SYNAWB000000222")

    def worker(src: NdrSource) -> IngestionOutcome:
        with factory() as session:
            barrier.wait()
            res = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=tid),
                raw_event=event,
                source=src,
            )
            return res.outcome

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(worker, [NdrSource.WEBHOOK, NdrSource.POLL]))
        assert sorted(o.value for o in outcomes) == ["DUPLICATE", "INGESTED"]
        with Session(pg_engine) as session:
            assert _counts(session, tid) == {
                "shipments": 1,
                "ndr_events": 1,
                "conversations": 1,
                "states": 1,
                "timeline": 1,
                "jobs": 1,
            }
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_two_tenants_ingest_identical_awb_and_ndr_id_independently(
    pg_engine,
    service_and_crypto,
) -> None:
    service, _, _ = service_and_crypto
    t1 = _new_tenant(pg_engine)
    t2 = _new_tenant(pg_engine)
    event = _make_event(ndr_id="NDR-SHARED-1", awb="SYNAWB000000333")
    try:
        with Session(pg_engine) as session:
            r1 = service.ingest_event(session, tenant=TenantContext(tenant_id=t1), raw_event=event, source=NdrSource.POLL)
            r2 = service.ingest_event(session, tenant=TenantContext(tenant_id=t2), raw_event=event, source=NdrSource.POLL)
            assert r1.outcome == IngestionOutcome.INGESTED
            assert r2.outcome == IngestionOutcome.INGESTED
            assert r1.shipment_id != r2.shipment_id
            assert r1.ndr_event_id != r2.ndr_event_id
            assert r1.conversation_id != r2.conversation_id
            assert _counts(session, t1)["jobs"] == 1
            assert _counts(session, t2)["jobs"] == 1
    finally:
        _cleanup_tenant(pg_engine, t1)
        _cleanup_tenant(pg_engine, t2)


def test_existing_suppression_blocks_contact_and_remains_intact(
    pg_engine,
    service_and_crypto,
) -> None:
    service, hasher, _ = service_and_crypto
    tid = _new_tenant(pg_engine)
    phone_hash = hasher.hash_phone("+91 98765-43210")
    sup_id = uuid.uuid4()
    try:
        with Session(pg_engine) as session:
            with session.begin():
                session.add(
                    CustomerSuppression(
                        id=sup_id,
                        tenant_id=tid,
                        phone_hash=phone_hash,
                        source="stop_keyword",
                        tms_opt_out_status=TmsOptOutStatus.PENDING.value,
                    )
                )

            # Ingest with differently formatted local phone — must normalize & match!
            r1 = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=tid),
                raw_event=_make_event(ndr_id="NDR-SUP-1", awb="SYNAWB000000444", phone="09876543210"),
                source=NdrSource.POLL,
            )
            assert r1.outcome == IngestionOutcome.SUPPRESSED
            assert r1.suppressed is True
            assert r1.contact_eligible is False
            assert r1.conversation_state == ConversationStateCode.OPTED_OUT
            assert r1.background_job_id is None
            assert _counts(session, tid)["jobs"] == 0

            # Suppression record completely untouched.
            sup = session.get(CustomerSuppression, sup_id)
            assert sup is not None
            assert sup.phone_hash == phone_hash
            assert sup.tms_opt_out_status == TmsOptOutStatus.PENDING.value

            # Repeat returns DUPLICATE + suppressed=True + still 0 jobs.
            r2 = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=tid),
                raw_event=_make_event(ndr_id="NDR-SUP-1", awb="SYNAWB000000444", phone="09876543210"),
                source=NdrSource.WEBHOOK,
            )
            assert r2.outcome == IngestionOutcome.DUPLICATE
            assert r2.suppressed is True
            assert r2.contact_eligible is False
            assert _counts(session, tid)["jobs"] == 0
    finally:
        _cleanup_tenant(pg_engine, tid)


def test_eval_tenant_mismatch_and_unknown_tenant_rejected(
    pg_engine,
    service_and_crypto,
) -> None:
    service, _, _ = service_and_crypto
    eval_tid = _new_tenant(pg_engine, is_eval=True)
    missing_tid = uuid.uuid4()
    try:
        with Session(pg_engine) as session:
            r_missing = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=missing_tid),
                raw_event=_make_event(ndr_id="NDR-MISS", awb="SYNAWB000000555"),
                source=NdrSource.POLL,
            )
            assert r_missing.outcome == IngestionOutcome.REJECTED
            assert r_missing.rejection_code == "tenant_not_found"

            r_eval = service.ingest_event(
                session,
                tenant=TenantContext(tenant_id=eval_tid, is_eval=False),
                raw_event=_make_event(ndr_id="NDR-EVAL", awb="SYNAWB000000556"),
                source=NdrSource.EVAL,
            )
            assert r_eval.outcome == IngestionOutcome.REJECTED
            assert r_eval.rejection_code == "tenant_eval_mismatch"
            assert _counts(session, eval_tid)["ndr_events"] == 0
    finally:
        _cleanup_tenant(pg_engine, eval_tid)


def test_transaction_failure_rolls_back_all_partial_records(
    pg_engine,
    service_and_crypto,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _, _ = service_and_crypto
    tid = _new_tenant(pg_engine)
    try:
        # Force a mid-transaction DB failure right after NDR insert.
        orig_flush = Session.flush
        calls = 0

        def flaky_flush(self: Session, objects=None):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("simulated mid-transaction failure")
            return orig_flush(self, objects)

        monkeypatch.setattr(Session, "flush", flaky_flush)
        with Session(pg_engine) as session:
            with pytest.raises(RuntimeError, match="simulated mid-transaction failure"):
                service.ingest_event(
                    session,
                    tenant=TenantContext(tenant_id=tid),
                    raw_event=_make_event(ndr_id="NDR-FAIL-1", awb="SYNAWB000000666"),
                    source=NdrSource.POLL,
                )

        monkeypatch.setattr(Session, "flush", orig_flush)
        with Session(pg_engine) as verify_session:
            assert _counts(verify_session, tid) == {
                "shipments": 0,
                "ndr_events": 0,
                "conversations": 0,
                "states": 0,
                "timeline": 0,
                "jobs": 0,
            }
    finally:
        _cleanup_tenant(pg_engine, tid)
