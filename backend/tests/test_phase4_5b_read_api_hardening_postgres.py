"""PostgreSQL 18 regression tests for Phase 4.5B backend read-API hardening (G1, G2, G3, G4, G6)."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import (
    ROLE_PERMISSIONS,
    OperatorRole,
    get_auth_settings,
    get_auth_signing_secret,
    sign_operator_token,
)
from app.core.config import Settings
from app.core.hashing import compute_payload_hash
from app.main import create_app
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationOwner,
    ConversationStateCode,
    NdrSource,
    TimelineActor,
)
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import Tenant
from app.schemas.shipment import ActionRequestSummary
from app.services.analytics.activity import TIMELINE_ALLOWLIST

_AUTH_SECRET = "test-phase45b-auth-secret-min-32"
_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)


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


def _make_client(pg_session_factory) -> TestClient:
    settings = Settings(app_env="test", cors_origins="http://localhost:3000")
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app)


def _auth(tid: uuid.UUID, role: OperatorRole = OperatorRole.OPERATOR) -> dict[str, str]:
    tok = sign_operator_token(
        secret=_AUTH_SECRET, operator_id="op-45b", tenant_id=tid, role=role
    )
    return {"Authorization": f"Bearer {tok}"}


def _add_shipment(db, tid: uuid.UUID, *, awb: str, updated_at: datetime | None = None) -> uuid.UUID:
    sid = uuid.uuid4()
    db.add(
        Shipment(
            id=sid,
            tenant_id=tid,
            awb=awb,
            brand_name="HardeningBrand",
            payment_mode="COD",
            cod_amount_inr=999,
            customer_phone_hash=uuid.uuid4().hex,
            customer_phone_enc="enc-secret-phone",
            customer_name="Riya Sharma",
            city="Bengaluru",
            pincode="560001",
            address_line1_enc="enc-secret-address",
            preferred_language="en",
            updated_at=updated_at or _NOW,
        )
    )
    db.flush()
    return sid


def _add_ndr(
    db,
    tid: uuid.UUID,
    sid: uuid.UUID,
    *,
    attempt_no: int = 1,
    attempted_at: datetime = _NOW,
    source: NdrSource = NdrSource.WEBHOOK,
    reason_code: str = "ADDRESS_ISSUE",
    ndr_id_pk: uuid.UUID | None = None,
) -> uuid.UUID:
    nid = ndr_id_pk or uuid.uuid4()
    db.add(
        NdrEvent(
            id=nid,
            tenant_id=tid,
            shipment_id=sid,
            ndr_id=f"NDR-{nid.hex}",
            reason_code=reason_code,
            attempt_no=attempt_no,
            attempted_at=attempted_at,
            source=source.value,
        )
    )
    db.flush()
    return nid


def _add_conv(
    db,
    tid: uuid.UUID,
    sid: uuid.UUID,
    nid: uuid.UUID,
    *,
    is_eval: bool = False,
    state: ConversationStateCode = ConversationStateCode.WAITING_FOR_CUSTOMER,
) -> uuid.UUID:
    cid = uuid.uuid4()
    db.add(
        Conversation(
            id=cid,
            tenant_id=tid,
            shipment_id=sid,
            ndr_event_id=nid,
            is_eval=is_eval,
            detected_language="en",
            started_at=_NOW,
        )
    )
    db.flush()
    db.add(ConversationState(conversation_id=cid, state=state.value, owner=ConversationOwner.AI.value))
    db.flush()
    return cid


def _add_action(
    db,
    tid: uuid.UUID,
    nid: uuid.UUID,
    cid: uuid.UUID,
    *,
    action_type: ActionType = ActionType.REATTEMPT,
    status_: ActionStatus = ActionStatus.PENDING,
    ver_status: ActionVerificationStatus = ActionVerificationStatus.UNVERIFIED,
    error_code: str | None = None,
    reconciliation_attempts: int = 0,
    updated_at: datetime = _NOW,
) -> uuid.UUID:
    aid = uuid.uuid4()
    payload = {"secret_addr": "42 MG Road Flat 7"}
    db.add(
        ActionRequest(
            id=aid,
            tenant_id=tid,
            ndr_event_id=nid,
            conversation_id=cid,
            action_type=action_type.value,
            business_intent_id=f"bi-{aid.hex}",
            revision_no=1,
            is_current=True,
            payload_json=payload,
            payload_hash=compute_payload_hash(payload),
            idempotency_key=f"ik-secret-{aid.hex}",
            status=status_.value,
            verification_status=ver_status.value,
            error_code=error_code,
            reconciliation_attempts=reconciliation_attempts,
            claimed_by="secret-worker-1",
            updated_at=updated_at,
        )
    )
    db.flush()
    return aid


def test_g1_latest_ndr_conversation_semantics_and_deterministic_ordering(
    pg_session_factory,
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid_a, tid_b = uuid.uuid4(), uuid.uuid4()
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid_a, name=f"g1a-{tid_a.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=tid_b, name=f"g1b-{tid_b.hex[:8]}", is_eval_tenant=False))
            db.flush()

            # 1. Shipment with NO NDR.
            awb_none = f"AWBNONE{uuid.uuid4().hex[:6].upper()}"
            _add_shipment(db, tid_a, awb=awb_none)

            # 2. Latest NDR has NO conversation, older NDR HAS one -> MUST return None!
            awb_gap = f"AWBGAP{uuid.uuid4().hex[:6].upper()}"
            s_gap = _add_shipment(db, tid_a, awb=awb_gap)
            n_old = _add_ndr(db, tid_a, s_gap, attempt_no=1, attempted_at=_NOW - timedelta(hours=2))
            _add_conv(db, tid_a, s_gap, n_old)
            n_new = _add_ndr(db, tid_a, s_gap, attempt_no=2, attempted_at=_NOW - timedelta(hours=1))

            # 3. Multiple NDRs with multiple conversations -> strictly latest NDR's conversation.
            awb_multi = f"AWBMUL{uuid.uuid4().hex[:6].upper()}"
            s_mul = _add_shipment(db, tid_a, awb=awb_multi)
            nm1 = _add_ndr(db, tid_a, s_mul, attempt_no=1, attempted_at=_NOW - timedelta(hours=3))
            _add_conv(db, tid_a, s_mul, nm1)
            nm2 = _add_ndr(db, tid_a, s_mul, attempt_no=2, attempted_at=_NOW - timedelta(minutes=30))
            cm2 = _add_conv(db, tid_a, s_mul, nm2)

            # 4. Equal attempted_at timestamps -> attempt_no DESC, then id DESC tie-breaker!
            awb_tie = f"AWBTIE{uuid.uuid4().hex[:6].upper()}"
            s_tie = _add_shipment(db, tid_a, awb=awb_tie)
            _add_ndr(db, tid_a, s_tie, attempt_no=1, attempted_at=_NOW)
            id_low, id_high = sorted((uuid.uuid4(), uuid.uuid4()))
            n_t1 = _add_ndr(db, tid_a, s_tie, attempt_no=2, attempted_at=_NOW, ndr_id_pk=id_low)
            n_t2 = _add_ndr(db, tid_a, s_tie, attempt_no=2, attempted_at=_NOW, ndr_id_pk=id_high)
            _add_conv(db, tid_a, s_tie, n_t1)
            c_t2 = _add_conv(db, tid_a, s_tie, n_t2)

    client = _make_client(pg_session_factory)
    hdr_a, hdr_b = _auth(tid_a), _auth(tid_b)

    r_none = client.get(f"/api/v1/shipments/{awb_none}", headers=hdr_a).json()
    assert r_none["latest_ndr"] is None
    assert r_none["latest_ndr_conversation_id"] is None

    r_gap = client.get(f"/api/v1/shipments/{awb_gap}", headers=hdr_a).json()
    assert r_gap["latest_ndr"]["id"] == str(n_new)
    assert r_gap["latest_ndr_conversation_id"] is None

    r_mul = client.get(f"/api/v1/shipments/{awb_multi}", headers=hdr_a).json()
    assert r_mul["latest_ndr"]["id"] == str(nm2)
    assert r_mul["latest_ndr_conversation_id"] == str(cm2)

    # Tie-breaker identical on list AND detail!
    r_tie_detail = client.get(f"/api/v1/shipments/{awb_tie}", headers=hdr_a).json()
    r_tie_list = client.get(f"/api/v1/shipments?search={awb_tie}", headers=hdr_a).json()["items"][0]
    assert r_tie_detail["latest_ndr"]["id"] == str(n_t2)
    assert r_tie_list["latest_ndr"]["id"] == str(n_t2)
    assert r_tie_detail["latest_ndr_conversation_id"] == str(c_t2)
    assert "latest_ndr_conversation_id" not in r_tie_list

    # Tenant isolation.
    assert client.get(f"/api/v1/shipments/{awb_multi}", headers=hdr_b).status_code == 404


def test_g2_eval_isolation_and_private_no_store_headers(pg_session_factory, monkeypatch) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid_live, tid_eval = uuid.uuid4(), uuid.uuid4()
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid_live, name=f"g2l-{tid_live.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=tid_eval, name=f"g2e-{tid_eval.hex[:8]}", is_eval_tenant=True))
            db.flush()

            # Eval-only shipment inside live tenant (eval source + eval conv).
            awb_eval = f"AWBEV{uuid.uuid4().hex[:6].upper()}"
            s_ev = _add_shipment(db, tid_live, awb=awb_eval)
            n_ev = _add_ndr(db, tid_live, s_ev, source=NdrSource.EVAL, reason_code="EVAL_REASON")
            c_ev = _add_conv(db, tid_live, s_ev, n_ev, is_eval=True)
            db.add(
                ShipmentTimeline(
                    tenant_id=tid_live,
                    shipment_id=s_ev,
                    ndr_event_id=n_ev,
                    event_type="NDR_INGESTED",
                    actor=TimelineActor.SYSTEM.value,
                    summary="eval only",
                    created_at=_NOW,
                )
            )

            # Mixed shipment: older live NDR + newer eval NDR. Live endpoint MUST show ONLY live NDR!
            awb_mix = f"AWBMIX{uuid.uuid4().hex[:6].upper()}"
            s_mix = _add_shipment(db, tid_live, awb=awb_mix)
            n_live = _add_ndr(db, tid_live, s_mix, attempt_no=1, attempted_at=_NOW - timedelta(hours=2))
            c_live = _add_conv(db, tid_live, s_mix, n_live, is_eval=False)
            n_mix_ev = _add_ndr(db, tid_live, s_mix, attempt_no=2, attempted_at=_NOW, source=NdrSource.EVAL)
            c_mix_ev = _add_conv(db, tid_live, s_mix, n_mix_ev, is_eval=True)
            _add_action(db, tid_live, n_mix_ev, c_mix_ev, status_=ActionStatus.FAILED)
            db.add(
                ShipmentTimeline(
                    tenant_id=tid_live,
                    shipment_id=s_mix,
                    ndr_event_id=n_live,
                    event_type="NDR_INGESTED",
                    actor=TimelineActor.SYSTEM.value,
                    summary="live event",
                    created_at=_NOW - timedelta(hours=2),
                )
            )
            db.add(
                ShipmentTimeline(
                    tenant_id=tid_live,
                    shipment_id=s_mix,
                    ndr_event_id=n_mix_ev,
                    event_type="ACTION_FAILED",
                    actor=TimelineActor.SYSTEM.value,
                    summary="eval event must stay hidden",
                    created_at=_NOW,
                )
            )
            db.add(
                ShipmentTimeline(
                    tenant_id=tid_live,
                    shipment_id=s_mix,
                    ndr_event_id=None,
                    event_type="HUMAN_TAKEOVER",
                    actor=TimelineActor.HUMAN.value,
                    summary="null ndr live shipment event",
                    created_at=_NOW + timedelta(minutes=1),
                )
            )

            # Eval-tenant shipment (must never appear on live operator API).
            awb_et = f"AWBET{uuid.uuid4().hex[:6].upper()}"
            s_et = _add_shipment(db, tid_eval, awb=awb_et)
            n_et = _add_ndr(db, tid_eval, s_et, source=NdrSource.WEBHOOK)
            c_et = _add_conv(db, tid_eval, s_et, n_et, is_eval=False)

    client = _make_client(pg_session_factory)
    hdr_live, hdr_eval = _auth(tid_live), _auth(tid_eval)

    # Eval-only shipment completely invisible on list/detail/timeline.
    ships = client.get("/api/v1/shipments", headers=hdr_live)
    assert ships.status_code == 200
    assert ships.headers.get("cache-control") == "private, no-store"
    awbs = [i["awb"] for i in ships.json()["items"]]
    assert awb_eval not in awbs
    assert awb_mix in awbs
    assert client.get("/api/v1/shipments?reason_code=EVAL_REASON", headers=hdr_live).json()["items"] == []

    r404_ev = client.get(f"/api/v1/shipments/{awb_eval}", headers=hdr_live)
    assert r404_ev.status_code == 404
    assert r404_ev.headers.get("cache-control") == "private, no-store"

    r404_tl = client.get(f"/api/v1/shipments/{awb_eval}/timeline", headers=hdr_live)
    assert r404_tl.status_code == 404
    assert r404_tl.headers.get("cache-control") == "private, no-store"

    # Mixed shipment exposes ONLY live NDR, live conversation, null-action, and live/null-NDR timeline rows.
    r_mix = client.get(f"/api/v1/shipments/{awb_mix}", headers=hdr_live)
    assert r_mix.status_code == 200
    assert r_mix.json()["latest_ndr"]["id"] == str(n_live)
    assert r_mix.json()["latest_ndr_conversation_id"] == str(c_live)
    assert r_mix.json()["latest_action"] is None

    r_mix_tl = client.get(f"/api/v1/shipments/{awb_mix}/timeline", headers=hdr_live)
    assert r_mix_tl.status_code == 200
    tl_types = [t["event_type"] for t in r_mix_tl.json()]
    assert tl_types == ["NDR_INGESTED", "HUMAN_TAKEOVER"]

    # Eval conversations hidden from list & detail.
    convs = client.get("/api/v1/conversations", headers=hdr_live)
    assert convs.status_code == 200
    assert convs.headers.get("cache-control") == "private, no-store"
    assert [c["id"] for c in convs.json()["items"]] == [str(c_live)]
    assert client.get(f"/api/v1/conversations/{c_ev}", headers=hdr_live).status_code == 404
    r404_c = client.get(f"/api/v1/conversations/{c_mix_ev}", headers=hdr_live)
    assert r404_c.status_code == 404
    assert r404_c.headers.get("cache-control") == "private, no-store"

    # Eval tenant blocked from live operator shipment/conversation endpoints.
    assert client.get("/api/v1/shipments", headers=hdr_eval).json()["items"] == []
    assert client.get(f"/api/v1/shipments/{awb_et}", headers=hdr_eval).status_code == 404
    assert client.get("/api/v1/conversations", headers=hdr_eval).json()["items"] == []
    assert client.get(f"/api/v1/conversations/{c_et}", headers=hdr_eval).status_code == 404

    # Cache-Control: private, no-store on 401, 403, 422 as well!
    for ep in ("/api/v1/shipments", "/api/v1/conversations"):
        r401 = client.get(ep)
        assert r401.status_code == 401
        assert r401.headers.get("cache-control") == "private, no-store"

    r422_s = client.get("/api/v1/shipments?per_page=999", headers=hdr_live)
    assert r422_s.status_code == 422
    assert r422_s.headers.get("cache-control") == "private, no-store"

    r422_c = client.get("/api/v1/conversations/not-a-uuid", headers=hdr_live)
    assert r422_c.status_code == 422
    assert r422_c.headers.get("cache-control") == "private, no-store"

    monkeypatch.setitem(ROLE_PERMISSIONS, OperatorRole.OPERATOR, frozenset())
    for ep in ("/api/v1/shipments", f"/api/v1/shipments/{awb_mix}", f"/api/v1/shipments/{awb_mix}/timeline", "/api/v1/conversations", f"/api/v1/conversations/{c_live}"):
        r403 = client.get(ep, headers=hdr_live)
        assert r403.status_code == 403
        assert r403.headers.get("cache-control") == "private, no-store"


def test_g3_shipment_list_bounded_queries_no_n_plus_one_and_stable_pagination(
    pg_session_factory,
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid = uuid.uuid4()
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid, name=f"g3-{tid.hex[:8]}", is_eval_tenant=False))
            db.flush()
            for i in range(25):
                ts = _NOW - timedelta(minutes=i)
                sid = _add_shipment(db, tid, awb=f"AWBG3{i:04d}", updated_at=ts)
                if i % 5 == 0:
                    # No NDRs
                    continue
                if i % 2 == 0:
                    # Multiple NDRs (3 attempts)
                    _add_ndr(db, tid, sid, attempt_no=1, attempted_at=ts - timedelta(hours=3))
                    _add_ndr(db, tid, sid, attempt_no=2, attempted_at=ts - timedelta(hours=2))
                    _add_ndr(db, tid, sid, attempt_no=3, attempted_at=ts - timedelta(hours=1))
                else:
                    _add_ndr(db, tid, sid, attempt_no=1, attempted_at=ts - timedelta(hours=1))

    client = _make_client(pg_session_factory)
    hdr = _auth(tid)
    engine = pg_session_factory.kw["bind"]
    counter = {"n": 0}

    def _listen(*_a):
        counter["n"] += 1

    event.listen(engine, "before_cursor_execute", _listen)
    try:
        counter["n"] = 0
        r_small = client.get("/api/v1/shipments?page=1&per_page=2", headers=hdr)
        q_small = counter["n"]

        counter["n"] = 0
        r_large = client.get("/api/v1/shipments?page=1&per_page=20", headers=hdr)
        q_large = counter["n"]

        counter["n"] = 0
        r_p2 = client.get("/api/v1/shipments?page=2&per_page=20", headers=hdr)
        q_p2 = counter["n"]
    finally:
        event.remove(engine, "before_cursor_execute", _listen)

    assert r_small.status_code == 200
    assert r_large.status_code == 200
    assert r_p2.status_code == 200
    # Exactly 2 SQL queries (COUNT + single LEFT JOIN ROW_NUMBER query) regardless of page size (Bearer auth has 0 DB auth queries).
    assert q_small == 2
    assert q_large == 2
    assert q_p2 == 2

    all_awbs = [i["awb"] for i in r_large.json()["items"]] + [i["awb"] for i in r_p2.json()["items"]]
    assert len(all_awbs) == 25
    assert len(set(all_awbs)) == 25  # zero duplicate shipment rows!
    assert r_large.json()["items"][0]["awb"] == "AWBG30000"
    assert r_large.json()["items"][0]["latest_ndr"] is None
    assert r_large.json()["items"][2]["latest_ndr"]["attempt_no"] == 3


def test_g4_action_verification_status_and_no_secret_leak(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    # Legacy/missing verification_status stays None (never fabricated as VERIFIED).
    legacy = ActionRequestSummary(
        id=uuid.uuid4(),
        action_type=ActionType.REATTEMPT,
        revision_no=1,
        is_current=True,
        status=ActionStatus.SUCCEEDED,
        updated_at=_NOW,
    )
    assert legacy.verification_status is None
    assert legacy.reconciliation_attempts is None

    tid = uuid.uuid4()
    cases = [
        (ActionStatus.PENDING, ActionVerificationStatus.UNVERIFIED, None, 0),
        (ActionStatus.IN_PROGRESS, ActionVerificationStatus.UNVERIFIED, None, 0),
        (ActionStatus.SUCCEEDED, ActionVerificationStatus.UNVERIFIED, None, 0),
        (ActionStatus.SUCCEEDED, ActionVerificationStatus.VERIFIED, None, 0),
        (ActionStatus.SUCCEEDED, ActionVerificationStatus.RECONCILED_FROM_READ, None, 2),
        (ActionStatus.SUCCEEDED, ActionVerificationStatus.MANUALLY_VERIFIED, None, 3),
        (ActionStatus.SUCCEEDED, ActionVerificationStatus.MISMATCH, "payload_hash_mismatch", 1),
        (ActionStatus.UNKNOWN, ActionVerificationStatus.UNVERIFIED, "timeout_ambiguous", 2),
        (ActionStatus.FAILED, ActionVerificationStatus.UNVERIFIED, "Customer Phone 9876543210 leak", 0),
    ]
    seeded = []
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid, name=f"g4-{tid.hex[:8]}", is_eval_tenant=False))
            db.flush()
            for idx, (st, vs, err, rec) in enumerate(cases):
                awb = f"AWBG4{idx:03d}"
                sid = _add_shipment(db, tid, awb=awb)
                nid = _add_ndr(db, tid, sid)
                cid = _add_conv(db, tid, sid, nid)
                _add_action(
                    db, tid, nid, cid,
                    status_=st, ver_status=vs, error_code=err, reconciliation_attempts=rec,
                )
                seeded.append((awb, cid, st, vs, err, rec))

    client = _make_client(pg_session_factory)
    hdr = _auth(tid)

    for awb, cid, st, vs, err, rec in seeded:
        s_resp = client.get(f"/api/v1/shipments/{awb}", headers=hdr)
        c_resp = client.get(f"/api/v1/conversations/{cid}", headers=hdr)
        assert s_resp.status_code == 200
        assert c_resp.status_code == 200

        for resp in (s_resp, c_resp):
            act = resp.json()["latest_action"]
            assert act["status"] == st.value
            assert act["verification_status"] == vs.value
            assert act["reconciliation_attempts"] == rec
            if err and " " in err:
                # Free-text / PII-bearing error code sanitized away!
                assert act["error_code"] is None
            else:
                assert act["error_code"] == err
            for forbidden_key in (
                "payload_json", "payload_hash", "idempotency_key", "claim_token", "claimed_by",
            ):
                assert forbidden_key not in act
            raw = resp.text
            for forbidden_val in (
                "ik-secret-", "secret-worker-1", "42 MG Road Flat 7",
                "9876543210", "enc-secret-phone", "enc-secret-address",
            ):
                assert forbidden_val not in raw


def test_g6_timeline_privacy_allowlist_and_generic_fallback(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    tid = uuid.uuid4()
    awb = f"AWBG6{uuid.uuid4().hex[:6].upper()}"
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid, name=f"g6-{tid.hex[:8]}", is_eval_tenant=False))
            db.flush()
            sid = _add_shipment(db, tid, awb=awb)
            nid = _add_ndr(db, tid, sid)
            _add_conv(db, tid, sid, nid)

            # Known allowlisted event packed with sensitive summary & nested metadata.
            db.add(
                ShipmentTimeline(
                    tenant_id=tid,
                    shipment_id=sid,
                    ndr_event_id=nid,
                    event_type="ACTION_SUCCEEDED",
                    actor=TimelineActor.AI.value,
                    summary="Riya Sharma phone 9876543210 addr 42 MG Road Flat 7 pin 560001",
                    metadata_json={
                        "customer_name": "Riya Sharma",
                        "nested": {"phone": "9876543210", "pincode": "560001", "secret": "TOP_SECRET"},
                    },
                    created_at=_NOW,
                )
            )
            # Unknown event type & unexpected actor.
            db.add(
                ShipmentTimeline(
                    tenant_id=tid,
                    shipment_id=sid,
                    ndr_event_id=nid,
                    event_type="INTERNAL_SECRET_CUSTOM_EVENT",
                    actor=TimelineActor.SYSTEM.value,
                    summary="Free text internal dump 9998887776",
                    metadata_json={"raw_key": "DO_NOT_LEAK"},
                    created_at=_NOW + timedelta(seconds=10),
                )
            )

    client = _make_client(pg_session_factory)
    resp = client.get(f"/api/v1/shipments/{awb}/timeline", headers=_auth(tid))
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "private, no-store"
    items = resp.json()
    assert len(items) == 2

    # 1. Exact declared schema keys only (no summary, no metadata_json).
    for item in items:
        assert set(item.keys()) == {"id", "event_type", "description", "actor", "created_at"}

    # 2. Known event gets exact static allowlisted description.
    assert items[0]["event_type"] == "ACTION_SUCCEEDED"
    assert items[0]["description"] == TIMELINE_ALLOWLIST["ACTION_SUCCEEDED"][1]
    assert items[0]["actor"] == "ai"

    # 3. Unknown event gets safe generic fallback (even event_type string is NOT echoed!).
    assert items[1]["event_type"] == "OTHER"
    assert items[1]["description"] == "Recorded shipment event."
    assert items[1]["actor"] == "system"

    # 4. Zero sensitive values anywhere in response body.
    raw = resp.text
    for forbidden in (
        "Riya Sharma", "9876543210", "9998887776", "42 MG Road Flat 7",
        "560001", "TOP_SECRET", "DO_NOT_LEAK", "INTERNAL_SECRET_CUSTOM_EVENT",
        "metadata_json", "summary",
    ):
        assert forbidden not in raw

    # 5. Stored DB rows remain untouched (no destructive mutation!).
    with pg_session_factory() as db:
        stored = db.execute(select(ShipmentTimeline).where(ShipmentTimeline.tenant_id == tid)).scalars().all()
        assert len(stored) == 2
        assert any("Riya Sharma" in r.summary for r in stored)
        assert any(r.metadata_json and "nested" in r.metadata_json for r in stored)


def test_g6_unexpected_actor_maps_to_unknown_defensively() -> None:
    """Defense-in-depth: even if DB check constraint were relaxed, unexpected actors never leak."""
    from app.api.v1.shipments import _map_safe_timeline_item

    row = ShipmentTimeline(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        shipment_id=uuid.uuid4(),
        ndr_event_id=None,
        event_type="UNKNOWN_FREE_TEXT_EVENT",
        actor="evil_actor_9876543210",
        summary="Riya Sharma 9876543210",
        metadata_json={"phone": "9876543210"},
        created_at=_NOW,
    )
    mapped = _map_safe_timeline_item(row)
    assert mapped.event_type == "OTHER"
    assert mapped.description == "Recorded shipment event."
    assert mapped.actor == "unknown"
    assert "9876543210" not in mapped.model_dump_json()
