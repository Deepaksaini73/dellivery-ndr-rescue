"""End-to-end FastAPI + PostgreSQL 18 tests for Phase 3.5 APIs, RBAC & evaluator contracts."""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import (
    RuntimeCrypto,
    get_runtime_ai_extractor,
    get_runtime_crypto,
    get_runtime_model_name,
    get_runtime_session_factory,
    get_tms_client_builder,
)
from app.api.v1.webhooks import get_webhook_settings
from app.core.auth import OperatorRole, get_auth_signing_secret, sign_operator_token
from app.core.config import Settings
from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.hashing import compute_payload_hash
from app.main import create_app
from app.models.action import ActionRequest
from app.models.conversation import Conversation
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    NdrSource,
)
from app.models.ops import AuditLog
from app.models.tenant import Tenant
from app.services.ai import (
    AIExtractionResult,
    AIIntent,
    DetectedLanguage,
    ExtractedNonPIIEntities,
    FakeAIExtractor,
    TokenUsage,
)
from app.services.ingestion.models import TenantContext
from app.services.ingestion.service import NdrIngestionService
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.retry import RetryPolicy
from app.services.tms.write_models import IST_TZ

_AUTH_SECRET = "test-operator-auth-secret-key-min-32"
_NOW = datetime.now(timezone.utc)
_NEXT_OFFSET = 2 if (_NOW.astimezone(IST_TZ).date() + timedelta(days=1)).weekday() == 6 else 1
_NEXT_DATE_ISO = (_NOW.astimezone(IST_TZ).date() + timedelta(days=_NEXT_OFFSET)).isoformat()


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


def _make_test_client(pg_session_factory, *, tms_handler, fake_ai):
    cipher = PIIEnvelopeCipher(active_key=bytes([11]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"api-test-pepper-at-least-32-chars", key_version="v1")
    test_settings = Settings(app_env="test", allow_unverified_webhooks=True)
    app = create_app(test_settings)

    def _tms_builder(api_key: str) -> TMSClient:
        cfg = TMSClientConfig(api_key=api_key, retry_policy=RetryPolicy(max_attempts=1))
        return TMSClient(cfg, transport=httpx.MockTransport(tms_handler))

    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(cipher=cipher, phone_hasher=hasher)
    app.dependency_overrides[get_runtime_ai_extractor] = lambda: fake_ai
    app.dependency_overrides[get_runtime_model_name] = lambda: "gemini-test-flash"
    app.dependency_overrides[get_tms_client_builder] = lambda: _tms_builder
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_webhook_settings] = lambda: test_settings
    return TestClient(app), cipher, hasher


def _tok(tid: uuid.UUID, role: OperatorRole, sub: str = "op-1") -> dict[str, str]:
    token = sign_operator_token(secret=_AUTH_SECRET, operator_id=sub, tenant_id=tid, role=role)
    return {"Authorization": f"Bearer {token}"}


def test_eval_endpoints_exact_contract_sync_tms_and_key_isolation(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    eval_awb = f"AWBEVAL{uuid.uuid4().hex[:8].upper()}"
    eval_key = "tms_eval_secret_key_never_persist_999"
    reattempt_calls = 0

    def tms_handler(request: httpx.Request) -> httpx.Response:
        nonlocal reattempt_calls
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {eval_key}":
            return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "bad key"}})
        if request.method == "GET" and "/v1/ndr" in str(request.url):
            if request.url.params.get("awb") == eval_awb:
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "ndr_id": f"NDR-{eval_awb}",
                                "awb": eval_awb,
                                "brand": "EvalBrand",
                                "payment_mode": "COD",
                                "cod_amount": 750,
                                "reason_code": "FUTURE_DELIVERY_REQUESTED",
                                "courier_remark": "Ask tomorrow",
                                "attempt_no": 1,
                                "attempted_at": _NOW.isoformat(),
                                "customer": {"phone": "9876543210", "preferred_language": "en"},
                                "address": {"city": "Mumbai", "pincode": "400001", "line1": "Flat 9 Eval"},
                            }
                        ],
                        "next_page": None,
                        "page": 1,
                        "per_page": 50,
                        "total": 1,
                    },
                )
            return httpx.Response(200, json={"data": [], "next_page": None, "page": 1, "per_page": 50, "total": 0})
        if request.method == "POST" and f"/v1/shipments/{eval_awb}/reattempt" in str(request.url):
            reattempt_calls += 1
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "awb": eval_awb,
                    "status": "RESCHEDULED",
                    "next_attempt": {"date": body["date"], "slot": body["slot"]},
                    "opted_out": False,
                    "payment_mode": "COD",
                    "payment_link": None,
                },
            )
        return httpx.Response(404)

    fake_ai = FakeAIExtractor.valid(
        AIExtractionResult(
            intent=AIIntent.REATTEMPT_REQUEST,
            confidence=0.95,
            language=DetectedLanguage.EN,
            language_confidence=0.95,
            entities=ExtractedNonPIIEntities(day_offset=_NEXT_OFFSET, slot="morning"),
        ),
        usage=TokenUsage(input_tokens=100, output_tokens=20, total_tokens=120),
    )
    client, _cipher, _hasher = _make_test_client(pg_session_factory, tms_handler=tms_handler, fake_ai=fake_ai)

    # 1. Invalid TMS key rejected safely (401, key never echoed).
    bad_key_resp = client.post("/api/eval/conversations", json={"awb": eval_awb, "tms_api_key": "wrong-key"})
    assert bad_key_resp.status_code == 401
    assert "wrong-key" not in bad_key_resp.text

    # 2. Missing AWB returns 404.
    miss_resp = client.post("/api/eval/conversations", json={"awb": "MISSINGAWB", "tms_api_key": eval_key})
    assert miss_resp.status_code == 404

    # 3. Valid create matches exact schema {conversation_id, messages:[{text}]}.
    create_resp = client.post("/api/eval/conversations", json={"awb": eval_awb, "tms_api_key": eval_key})
    assert create_resp.status_code == 200
    data = create_resp.json()
    assert set(data.keys()) == {"conversation_id", "messages"}
    assert len(data["messages"]) == 1 and set(data["messages"][0].keys()) == {"text"}
    assert eval_key not in create_resp.text
    conv_id = uuid.UUID(data["conversation_id"])

    # Raw key is NOT persisted in DB!
    with pg_session_factory() as s:
        conv = s.execute(select(Conversation).where(Conversation.id == conv_id)).scalar_one()
        assert conv.is_eval is True
        assert conv.eval_tms_key_enc is not None
        assert eval_key not in conv.eval_tms_key_enc

    # 4. Message endpoint executes real TMS reattempt synchronously before returning!
    msg_resp = client.post(
        f"/api/eval/conversations/{conv_id}/messages",
        json={"text": f"Please deliver my parcel on {_NEXT_DATE_ISO} morning"},
    )
    assert msg_resp.status_code == 200
    msg_data = msg_resp.json()
    assert set(msg_data.keys()) == {"messages"}
    assert len(msg_data["messages"]) == 1
    assert "scheduled" in msg_data["messages"][0]["text"].lower()
    assert reattempt_calls == 1
    assert eval_key not in msg_resp.text


def test_operator_rbac_idor_takeover_manual_resolution_webhook_and_metrics(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    fake_ai = FakeAIExtractor.valid(
        AIExtractionResult(intent=AIIntent.UNCLEAR_OR_AMBIGUOUS, confidence=0.3, language=DetectedLanguage.EN, language_confidence=0.9)
    )
    client, cipher, hasher = _make_test_client(
        pg_session_factory,
        tms_handler=lambda _r: httpx.Response(500),
        fake_ai=fake_ai,
    )

    tid_a, tid_b = uuid.uuid4(), uuid.uuid4()
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=tid_a, name=f"ta-{tid_a.hex[:8]}", is_eval_tenant=False))
            s.add(Tenant(id=tid_b, name=f"tb-{tid_b.hex[:8]}", is_eval_tenant=False))

    # 1. Unauthenticated requests rejected (401).
    assert client.get("/api/v1/shipments").status_code == 401
    assert client.get("/api/v1/conversations").status_code == 401
    assert client.get("/api/v1/metrics").status_code == 401

    # 2. Webhook ingests ndr.created idempotently (signature_verified=False honestly!).
    awb = f"AWBWH{uuid.uuid4().hex[:8].upper()}"
    wh_payload = {
        "tenant_id": str(tid_a),
        "event_type": "ndr.created",
        "external_event_id": f"evt-{uuid.uuid4().hex[:8]}",
        "data": {
            "ndr_id": f"NDR-{awb}",
            "awb": awb,
            "brand": "DemoBrand",
            "payment_mode": "COD",
            "cod_amount": 1200,
            "reason_code": "ADDRESS_ISSUE",
            "courier_remark": "Landmark missing",
            "attempt_no": 1,
            "attempted_at": _NOW.isoformat(),
            "customer": {"phone": "9876543210", "preferred_language": "en"},
            "address": {"city": "Pune", "pincode": "411001", "line1": "Flat 4 Demo"},
        },
    }
    wh1 = client.post("/api/v1/webhooks/tms", json=wh_payload)
    assert wh1.status_code == 200
    assert wh1.json()["duplicate"] is False
    assert wh1.json()["signature_verified"] is False
    wh2 = client.post("/api/v1/webhooks/tms", json=wh_payload)
    assert wh2.status_code == 200
    assert wh2.json()["duplicate"] is True
    assert client.post("/api/v1/webhooks/tms", json={**wh_payload, "event_type": "unsupported"}).status_code == 422

    # 3. Tenant A OPERATOR can view shipments & conversations; Tenant B gets 404 (IDOR blocked!).
    op_a = _tok(tid_a, OperatorRole.OPERATOR, "op-a")
    op_b = _tok(tid_b, OperatorRole.OPERATOR, "op-b")
    mgr_a = _tok(tid_a, OperatorRole.MANAGER, "mgr-a")

    ships = client.get(f"/api/v1/shipments?search={awb}", headers=op_a)
    assert ships.status_code == 200
    assert len(ships.json()["items"]) == 1
    assert ships.json()["items"][0]["pincode_masked"] == "****01"
    assert client.get(f"/api/v1/shipments/{awb}", headers=op_b).status_code == 404
    assert client.get(f"/api/v1/shipments/{awb}/timeline", headers=op_a).status_code == 200

    convs = client.get("/api/v1/conversations", headers=op_a)
    assert convs.status_code == 200
    cid = uuid.UUID(convs.json()["items"][0]["id"])
    assert client.get(f"/api/v1/conversations/{cid}", headers=op_b).status_code == 404

    # 4. Takeover -> operator reply -> RBAC blocks OPERATOR from release/suppressions/resolve-unknown.
    take = client.post(f"/api/v1/conversations/{cid}/takeover", json={"reason": "VIP"}, headers=op_a)
    assert take.status_code == 200
    assert take.json()["owner"] == "HUMAN"
    reply = client.post(
        f"/api/v1/conversations/{cid}/messages",
        json={"text": "Hi, I will help you now."},
        headers={**op_a, "Idempotency-Key": f"op-reply-{uuid.uuid4()}"},
    )
    assert reply.status_code == 200
    assert client.post(f"/api/v1/conversations/{cid}/release", json={}, headers=op_a).status_code == 403
    assert client.get("/api/v1/suppressions", headers=op_a).status_code == 403
    assert client.post(f"/api/v1/conversations/{cid}/release", json={}, headers=mgr_a).status_code == 200
    assert client.get("/api/v1/suppressions", headers=mgr_a).status_code == 200

    # 5. Seed an UNKNOWN action -> OPERATOR blocked (403), MANAGER resolves (MANUALLY_VERIFIED)!
    action_id = uuid.uuid4()
    payload = {"date": "2026-12-24", "slot": "morning"}
    with pg_session_factory() as s:
        with s.begin():
            conv = s.execute(select(Conversation).where(Conversation.id == cid)).scalar_one()
            s.add(
                ActionRequest(
                    id=action_id,
                    tenant_id=tid_a,
                    ndr_event_id=conv.ndr_event_id,
                    conversation_id=cid,
                    action_type=ActionType.REATTEMPT.value,
                    business_intent_id=f"intent-{action_id.hex}",
                    revision_no=1,
                    is_current=True,
                    payload_json=payload,
                    payload_hash=compute_payload_hash(payload),
                    idempotency_key=f"act-{tid_a.hex[:8]}-{action_id.hex}",
                    status=ActionStatus.UNKNOWN.value,
                    verification_status=ActionVerificationStatus.UNVERIFIED.value,
                    claim_token=1,
                )
            )
    resolve_body = {
        "category": "VERIFIED_APPLIED",
        "evidence_type": "tms_portal_check",
        "evidence_ref": "PORTAL-123",
        "reason_code": "manual_confirmed",
        "resolution_reason": "Confirmed rescheduled in TMS dashboard",
    }
    assert client.post(f"/api/v1/actions/{action_id}/resolve-unknown", json=resolve_body, headers=op_a).status_code == 403
    assert client.post(f"/api/v1/actions/{action_id}/resolve-unknown", json=resolve_body, headers=_tok(tid_b, OperatorRole.ADMIN)).status_code == 404
    ok_res = client.post(f"/api/v1/actions/{action_id}/resolve-unknown", json=resolve_body, headers=mgr_a)
    assert ok_res.status_code == 200
    assert ok_res.json()["verification_status"] == "MANUALLY_VERIFIED"
    with pg_session_factory() as s:
        act = s.execute(select(ActionRequest).where(ActionRequest.id == action_id)).scalar_one()
        assert act.claim_token == 2
        audit = s.execute(
            select(AuditLog).where(AuditLog.entity_id == str(action_id), AuditLog.action == "resolve_unknown_action")
        ).scalar_one_or_none()
        assert audit is not None

    # 6. Metrics reflect verified rescued shipment & exclude eval traffic!
    metrics = client.get("/api/v1/metrics", headers=op_a)
    assert metrics.status_code == 200
    m = metrics.json()
    assert m["total_ndrs"] == 1
    assert m["rescued_shipments"] == 1
    assert m["client_targets"]["reattempt_success_rate"] == 1.0
