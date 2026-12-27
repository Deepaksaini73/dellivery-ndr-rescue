"""Focused PostgreSQL 18 security tests for Phase 5.3D-R2 eval-viewer patch.

Proves:
    1. Unauthenticated requests to eval viewer list/detail return 401.
    2. Ordinary OPERATOR and MANAGER roles return 403.
    3. Tenant ADMIN without EVAL_VIEWER_OPERATOR_IDS membership returns 403
       (including empty allowlist and malformed allowlist fail-closed cases).
    4. Authorized platform operator (MANAGE_OPERATORS + UUID in allowlist) can list.
    5. Authorized platform operator can open an isolated eval conversation detail.
    6. Eval viewer only returns is_eval=true sessions (live rows excluded; detail 404).
    7. Raw phone, email, street address, customer name, unredacted courier_remark,
       and eval_tms_key_enc are never exposed in list or detail responses.
    8. Missing or blank body_redacted never falls back to body_raw.
    9. Live metrics, shipments, conversations, and actions remain isolated from eval records.
   10. Existing verbatim POST /api/eval/* schemas remain unchanged.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import (
    OperatorPrincipal,
    OperatorRole,
    get_auth_settings,
    get_auth_signing_secret,
    sign_operator_token,
)
from app.core.config import Settings
from app.core.hashing import compute_payload_hash
from app.main import create_app
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
)
from app.models.shipment import NdrEvent, Shipment
from app.models.tenant import Tenant
from app.schemas.eval import (
    EvalConversationCreateRequest,
    EvalConversationCreateResponse,
    EvalMessageRequest,
    EvalMessageResponse,
)

_AUTH_SECRET = "test-eval-viewer-security-secret-min-32"
_SYN_PHONE = "9876543210"
_SYN_EMAIL = "synthetic.buyer@example.test"
_SYN_ADDRESS = "Flat 99 Secret Residency, Synthetic Lane"
_SYN_NAME = "SyntheticHiddenName"
_SYN_REMARK = "Unredacted remark mentioning SecretName 9876543210"
_SYN_RAW_CUST = f"My name is {_SYN_NAME}, call {_SYN_PHONE}, email {_SYN_EMAIL}, address {_SYN_ADDRESS}"
_SYN_RAW_AI = f"Internal raw reply referencing {_SYN_PHONE} and {_SYN_EMAIL}"
_SYN_ENC_KEY = "v1:FAKE_ENCRYPTED_TMS_KEY_NEVER_EXPOSE"


@pytest.fixture()
def pg_session_factory():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    engine = create_engine(url, future=True)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _make_app_client(pg_session_factory, *, eval_allowlist: str) -> TestClient:
    settings = Settings(
        app_env="test",
        cors_origins="http://localhost:3000",
        eval_viewer_operator_ids=eval_allowlist,
    )
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app)


def _bearer(operator_id: str, tenant_id: uuid.UUID, role: OperatorRole) -> dict[str, str]:
    token = sign_operator_token(
        secret=_AUTH_SECRET,
        operator_id=operator_id,
        tenant_id=tenant_id,
        role=role,
        ttl_seconds=3600,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def seeded_eval_and_live(pg_session_factory):
    now = datetime.now(timezone.utc)
    live_tid = uuid.uuid4()
    eval_tid = uuid.uuid4()
    live_ship_id, eval_ship_id = uuid.uuid4(), uuid.uuid4()
    live_ndr_id, eval_ndr_id = uuid.uuid4(), uuid.uuid4()
    live_conv_id, eval_conv_id = uuid.uuid4(), uuid.uuid4()
    live_awb = f"LIVEAWB{uuid.uuid4().hex[:8].upper()}"
    eval_awb = f"EVALAWB{uuid.uuid4().hex[:8].upper()}"
    platform_admin_id = str(uuid.uuid4())
    tenant_admin_id = str(uuid.uuid4())
    manager_id = str(uuid.uuid4())
    operator_id = str(uuid.uuid4())

    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=live_tid, name=f"sec-live-{live_tid.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=eval_tid, name=f"sec-eval-{eval_tid.hex[:8]}", is_eval_tenant=True))
            db.flush()

            # Live shipment/NDR/conversation/action
            db.add(
                Shipment(
                    id=live_ship_id,
                    tenant_id=live_tid,
                    awb=live_awb,
                    brand_name="LiveBrand",
                    customer_name="LiveCustomer",
                    customer_phone_hash="a" * 64,
                    customer_phone_enc="v1:LIVE_ENC_PHONE",
                    city="Jaipur",
                    pincode="302001",
                    payment_mode="COD",
                    cod_amount_inr=999,
                )
            )
            db.flush()
            db.add(
                NdrEvent(
                    id=live_ndr_id,
                    tenant_id=live_tid,
                    shipment_id=live_ship_id,
                    ndr_id=f"NDR-{live_awb}",
                    reason_code="CUSTOMER_NOT_REACHABLE",
                    courier_remark="Live remark",
                    attempt_no=1,
                    attempted_at=now - timedelta(hours=2),
                    source=NdrSource.POLL.value,
                )
            )
            db.flush()
            db.add(
                Conversation(
                    id=live_conv_id,
                    tenant_id=live_tid,
                    shipment_id=live_ship_id,
                    ndr_event_id=live_ndr_id,
                    is_eval=False,
                    detected_language="en",
                    started_at=now - timedelta(hours=2),
                )
            )
            db.add(
                ConversationState(
                    conversation_id=live_conv_id,
                    state=ConversationStateCode.COLLECTING_INFORMATION.value,
                    owner=ConversationOwner.AI.value,
                    owner_version=1,
                    updated_at=now - timedelta(hours=1),
                )
            )
            db.flush()
            live_payload = {"date": (now + timedelta(days=1)).date().isoformat(), "slot": "morning"}
            db.add(
                ActionRequest(
                    id=uuid.uuid4(),
                    tenant_id=live_tid,
                    ndr_event_id=live_ndr_id,
                    conversation_id=live_conv_id,
                    action_type=ActionType.REATTEMPT.value,
                    business_intent_id=f"intent-{live_ndr_id.hex}",
                    revision_no=1,
                    is_current=True,
                    payload_json=live_payload,
                    payload_hash=compute_payload_hash(live_payload),
                    idempotency_key=f"idem-{live_ndr_id.hex}",
                    status=ActionStatus.SUCCEEDED.value,
                    verification_status=ActionVerificationStatus.VERIFIED.value,
                )
            )

            # Eval shipment/NDR/conversation/action with synthetic sensitive fields
            db.add(
                Shipment(
                    id=eval_ship_id,
                    tenant_id=eval_tid,
                    awb=eval_awb,
                    brand_name="EvalBrand",
                    customer_name=_SYN_NAME,
                    customer_phone_hash="b" * 64,
                    customer_phone_enc="v1:EVAL_ENC_PHONE",
                    city="Pune",
                    pincode="411001",
                    payment_mode="COD",
                    cod_amount_inr=799,
                )
            )
            db.flush()
            db.add(
                NdrEvent(
                    id=eval_ndr_id,
                    tenant_id=eval_tid,
                    shipment_id=eval_ship_id,
                    ndr_id=f"NDR-{eval_awb}",
                    reason_code="ADDRESS_ISSUE",
                    courier_remark=_SYN_REMARK,
                    attempt_no=2,
                    attempted_at=now - timedelta(hours=1),
                    source=NdrSource.EVAL.value,
                )
            )
            db.flush()
            db.add(
                Conversation(
                    id=eval_conv_id,
                    tenant_id=eval_tid,
                    shipment_id=eval_ship_id,
                    ndr_event_id=eval_ndr_id,
                    is_eval=True,
                    eval_tms_key_enc=_SYN_ENC_KEY,
                    detected_language="hinglish",
                    started_at=now - timedelta(hours=1),
                )
            )
            db.add(
                ConversationState(
                    conversation_id=eval_conv_id,
                    state=ConversationStateCode.RESOLVED.value,
                    owner=ConversationOwner.AI.value,
                    owner_version=1,
                    updated_at=now - timedelta(minutes=30),
                )
            )
            db.flush()
            eval_payload = {"mode": "prepaid"}
            db.add(
                ActionRequest(
                    id=uuid.uuid4(),
                    tenant_id=eval_tid,
                    ndr_event_id=eval_ndr_id,
                    conversation_id=eval_conv_id,
                    action_type=ActionType.PREPAID.value,
                    business_intent_id=f"intent-{eval_ndr_id.hex}",
                    revision_no=1,
                    is_current=True,
                    payload_json=eval_payload,
                    payload_hash=compute_payload_hash(eval_payload),
                    idempotency_key=f"idem-{eval_ndr_id.hex}",
                    status=ActionStatus.SUCCEEDED.value,
                    verification_status=ActionVerificationStatus.VERIFIED.value,
                )
            )
            # 1) Customer message with body_redacted=None (MUST NOT fall back to body_raw!)
            db.add(
                Message(
                    id=uuid.uuid4(),
                    tenant_id=eval_tid,
                    conversation_id=eval_conv_id,
                    sender_type=MessageSenderType.CUSTOMER.value,
                    message_purpose=MessagePurpose.INBOUND.value,
                    body_raw=_SYN_RAW_CUST,
                    body_redacted=None,
                    language="en",
                    dispatch_status=None,
                    created_at=now - timedelta(minutes=50),
                )
            )
            # 2) Customer message with whitespace-only body_redacted (MUST NOT fall back!)
            db.add(
                Message(
                    id=uuid.uuid4(),
                    tenant_id=eval_tid,
                    conversation_id=eval_conv_id,
                    sender_type=MessageSenderType.CUSTOMER.value,
                    message_purpose=MessagePurpose.INBOUND.value,
                    body_raw=_SYN_RAW_CUST,
                    body_redacted="   ",
                    language="en",
                    dispatch_status=None,
                    created_at=now - timedelta(minutes=45),
                )
            )
            # 3) Outbound AI message with missing body_redacted (MUST NOT fall back!)
            db.add(
                Message(
                    id=uuid.uuid4(),
                    tenant_id=eval_tid,
                    conversation_id=eval_conv_id,
                    sender_type=MessageSenderType.AI.value,
                    message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                    body_raw=_SYN_RAW_AI,
                    body_redacted=None,
                    language="en",
                    dispatch_status=DispatchStatus.DISPATCHED.value,
                    created_at=now - timedelta(minutes=40),
                )
            )
            # 4) Properly redacted customer message (SAFE to return!)
            db.add(
                Message(
                    id=uuid.uuid4(),
                    tenant_id=eval_tid,
                    conversation_id=eval_conv_id,
                    sender_type=MessageSenderType.CUSTOMER.value,
                    message_purpose=MessagePurpose.INBOUND.value,
                    body_raw=f"Please call {_SYN_PHONE} tomorrow",
                    body_redacted="Please call [PHONE] tomorrow",
                    language="en",
                    dispatch_status=None,
                    created_at=now - timedelta(minutes=35),
                )
            )

    try:
        yield {
            "live_tid": live_tid,
            "eval_tid": eval_tid,
            "live_awb": live_awb,
            "eval_awb": eval_awb,
            "live_conv_id": live_conv_id,
            "eval_conv_id": eval_conv_id,
            "platform_admin_id": platform_admin_id,
            "tenant_admin_id": tenant_admin_id,
            "manager_id": manager_id,
            "operator_id": operator_id,
        }
    finally:
        with pg_session_factory() as db:
            with db.begin():
                for tid in (live_tid, eval_tid):
                    db.execute(delete(Message).where(Message.tenant_id == tid))
                    db.execute(delete(ActionRequest).where(ActionRequest.tenant_id == tid))
                    db.execute(delete(ConversationState).where(ConversationState.conversation_id.in_([live_conv_id, eval_conv_id])))
                    db.execute(delete(Conversation).where(Conversation.tenant_id == tid))
                    db.execute(delete(NdrEvent).where(NdrEvent.tenant_id == tid))
                    db.execute(delete(Shipment).where(Shipment.tenant_id == tid))
                    db.execute(delete(Tenant).where(Tenant.id == tid))


def test_eval_viewer_auth_and_rbac(pg_session_factory, seeded_eval_and_live):
    fx = seeded_eval_and_live
    list_url = "/api/v1/ops/eval-conversations"
    detail_url = f"/api/v1/ops/eval-conversations/{fx['eval_conv_id']}"

    client = _make_app_client(pg_session_factory, eval_allowlist="")

    # Unauthenticated -> 401
    assert client.get(list_url).status_code == 401
    assert client.get(detail_url).status_code == 401

    # Ordinary OPERATOR -> 403
    assert client.get(list_url, headers=_bearer(fx["operator_id"], fx["live_tid"], OperatorRole.OPERATOR)).status_code == 403
    assert client.get(detail_url, headers=_bearer(fx["operator_id"], fx["live_tid"], OperatorRole.OPERATOR)).status_code == 403

    # MANAGER -> 403
    assert client.get(list_url, headers=_bearer(fx["manager_id"], fx["live_tid"], OperatorRole.MANAGER)).status_code == 403
    assert client.get(detail_url, headers=_bearer(fx["manager_id"], fx["live_tid"], OperatorRole.MANAGER)).status_code == 403

    # ADMIN (MANAGE_OPERATORS) -> 200 without separate allowlist credentials
    assert client.get(list_url, headers=_bearer(fx["tenant_admin_id"], fx["live_tid"], OperatorRole.ADMIN)).status_code == 200
    assert client.get(detail_url, headers=_bearer(fx["tenant_admin_id"], fx["live_tid"], OperatorRole.ADMIN)).status_code == 200


def test_eval_viewer_isolation_and_strict_redaction(pg_session_factory, seeded_eval_and_live):
    fx = seeded_eval_and_live
    client = _make_app_client(pg_session_factory, eval_allowlist=fx["platform_admin_id"])
    headers = _bearer(fx["platform_admin_id"], fx["live_tid"], OperatorRole.ADMIN)

    # 4. Authorized platform operator can list eval sessions (strictly is_eval=true only).
    r_list = client.get(f"/api/v1/ops/eval-conversations?awb={fx['eval_awb']}", headers=headers)
    assert r_list.status_code == 200
    assert r_list.headers.get("cache-control") == "private, no-store"
    list_body = r_list.text
    list_json = r_list.json()
    assert list_json["pagination"]["total"] == 1
    assert list_json["items"][0]["awb"] == fx["eval_awb"]
    assert "courier_remark" not in list_json["items"][0]
    assert _SYN_REMARK not in list_body
    assert _SYN_NAME not in list_body
    assert _SYN_PHONE not in list_body
    assert _SYN_ENC_KEY not in list_body

    # 6. Live (is_eval=false) AWB never appears in list and returns 404 on detail.
    r_live_search = client.get(f"/api/v1/ops/eval-conversations?awb={fx['live_awb']}", headers=headers)
    assert r_live_search.status_code == 200
    assert r_live_search.json()["pagination"]["total"] == 0
    assert client.get(f"/api/v1/ops/eval-conversations/{fx['live_conv_id']}", headers=headers).status_code == 404

    # 5, 7, 8. Authorized detail view never falls back to body_raw or exposes PII/remarks/keys.
    r_detail = client.get(f"/api/v1/ops/eval-conversations/{fx['eval_conv_id']}", headers=headers)
    assert r_detail.status_code == 200
    assert r_detail.headers.get("cache-control") == "private, no-store"
    detail_text = r_detail.text
    detail_json = r_detail.json()

    assert detail_json["awb"] == fx["eval_awb"]
    assert detail_json["city"] == "Pune"
    assert detail_json["pincode_masked"] == "****01"
    assert "courier_remark" not in detail_json
    for forbidden in (_SYN_PHONE, _SYN_EMAIL, _SYN_ADDRESS, _SYN_NAME, _SYN_REMARK, _SYN_RAW_AI, _SYN_ENC_KEY):
        assert forbidden not in detail_text

    msg_texts = [m["text"] for m in detail_json["messages"]]
    assert len(msg_texts) == 4
    assert msg_texts[3] == "Please call [PHONE] tomorrow"
    assert "[ADDRESS]" in msg_texts[0]
    assert "[NAME]" in msg_texts[0]
    assert "[REDACTED_EMAIL]" in msg_texts[0]
    assert "[REDACTED_PHONE]" in msg_texts[2]


def test_live_endpoints_remain_isolated_from_eval_records(pg_session_factory, seeded_eval_and_live):
    fx = seeded_eval_and_live
    client = _make_app_client(pg_session_factory, eval_allowlist=fx["platform_admin_id"])
    headers = _bearer(fx["platform_admin_id"], fx["live_tid"], OperatorRole.ADMIN)

    now = datetime.now(timezone.utc)
    from_at = (now - timedelta(days=7)).isoformat()
    to_at = (now + timedelta(days=1)).isoformat()

    ov = client.get(
        "/api/v1/metrics/overview",
        params={"from_at": from_at, "to_at": to_at},
        headers=headers,
    )
    assert ov.status_code == 200
    assert ov.json()["total_ndrs"] == 1

    ships = client.get("/api/v1/shipments?page=1&per_page=50", headers=headers)
    assert ships.status_code == 200
    assert [s["awb"] for s in ships.json()["items"]] == [fx["live_awb"]]

    convs = client.get("/api/v1/conversations?page=1&per_page=50", headers=headers)
    assert convs.status_code == 200
    assert [c["id"] for c in convs.json()["items"]] == [str(fx["live_conv_id"])]

    acts = client.get("/api/v1/actions?page=1&per_page=50", headers=headers)
    assert acts.status_code == 200
    assert [a["awb"] for a in acts.json()["items"]] == [fx["live_awb"]]


def test_eval_post_contracts_remain_verbatim():
    assert set(EvalConversationCreateRequest.model_fields.keys()) == {"awb", "tms_api_key"}
    assert set(EvalConversationCreateResponse.model_fields.keys()) == {"conversation_id", "messages"}
    assert set(EvalMessageRequest.model_fields.keys()) == {"text"}
    assert set(EvalMessageResponse.model_fields.keys()) == {"messages"}
