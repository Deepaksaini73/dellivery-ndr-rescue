"""Phase 5.3C-R1 Stage B tests: tenant-scoped customer chat, strict env-ref allowlist,
domain-separated HMAC customer sessions, same-record operator visibility, takeover,
operator reply, AI suppression, release, audit/timeline, and eval contract preservation.

Zero live TMS calls, zero real customer PII, zero secrets exposed.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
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
from app.api.v1.customer_chat import get_customer_identity_verifier
from app.core.auth import OperatorRole, get_auth_signing_secret, sign_operator_token
from app.core.config import Settings, get_settings
from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.customer_session import (
    CUSTOMER_CHAT_MODE_HEADER,
    CUSTOMER_IDENTITY_PROOF_HEADER,
    CUSTOMER_SESSION_HEADER,
    VerifiedCustomerIdentity,
    issue_customer_session_token,
    verify_customer_session_token,
)
from app.core.exceptions import AppError
from app.main import create_app
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import ConversationOwner, MessageSenderType
from app.models.ops import AuditLog
from app.models.shipment import ShipmentTimeline
from app.models.tenant import Tenant
from app.services.ai import AIExtractionResponse, AIProviderOutcome, FakeAIExtractor
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.credentials import resolve_tenant_tms_api_key
from app.services.tms.retry import RetryPolicy
from app.services.tms.write_models import IST_TZ

_AUTH_SECRET = "stageb-operator-auth-secret-32chars!"
_CUST_SECRET = "stageb-customer-chat-secret-32chars!"
_ENV_REF = "TENANT_TMS_KEY_STAGEB_PILOT"
_FAKE_TMS_KEY = "syn-server-side-tms-key-never-exposed"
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


def test_credential_resolver_strict_allowlist_and_fail_closed() -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        customer_chat_allowed_tms_key_refs=_ENV_REF,
    )
    env = {_ENV_REF: _FAKE_TMS_KEY, "DATABASE_URL": "postgresql://should-never-read"}

    # Eval tenant rejected (403)
    with pytest.raises(AppError) as e_eval:
        resolve_tenant_tms_api_key(
            Tenant(id=uuid.uuid4(), name="eval-1", is_eval_tenant=True, tms_api_key_ref=_ENV_REF),
            settings,
            env=env,
        )
    assert e_eval.value.status_code == 403

    # Missing ref -> 503
    with pytest.raises(AppError) as e_none:
        resolve_tenant_tms_api_key(
            Tenant(id=uuid.uuid4(), name="t-none", is_eval_tenant=False, tms_api_key_ref=None),
            settings,
            env=env,
        )
    assert e_none.value.status_code == 503

    # Dangerous arbitrary env var name (DATABASE_URL) -> 503
    with pytest.raises(AppError) as e_db:
        resolve_tenant_tms_api_key(
            Tenant(id=uuid.uuid4(), name="t-db", is_eval_tenant=False, tms_api_key_ref="DATABASE_URL"),
            settings,
            env=env,
        )
    assert e_db.value.status_code == 503

    # Valid prefix but NOT on server allowlist -> 503
    with pytest.raises(AppError) as e_unlisted:
        resolve_tenant_tms_api_key(
            Tenant(id=uuid.uuid4(), name="t-other", is_eval_tenant=False, tms_api_key_ref="TENANT_TMS_KEY_OTHER"),
            settings,
            env={"TENANT_TMS_KEY_OTHER": "nope"},
        )
    assert e_unlisted.value.status_code == 503

    # Allowlisted ref but missing/blank in env -> 503
    with pytest.raises(AppError) as e_unset:
        resolve_tenant_tms_api_key(
            Tenant(id=uuid.uuid4(), name="t-unset", is_eval_tenant=False, tms_api_key_ref=_ENV_REF),
            settings,
            env={},
        )
    assert e_unset.value.status_code == 503

    # Valid allowlisted ref -> resolves SecretStr without leaking
    resolved = resolve_tenant_tms_api_key(
        Tenant(id=uuid.uuid4(), name="t-ok", is_eval_tenant=False, tms_api_key_ref=_ENV_REF),
        settings,
        env=env,
    )
    assert resolved.get_secret_value() == _FAKE_TMS_KEY
    assert _FAKE_TMS_KEY not in repr(resolved)


def test_dev_demo_mode_forbidden_in_staging_and_production() -> None:
    # Default OFF in every environment
    for env_name in ("development", "test", "staging", "production"):
        s = Settings(_env_file=None, app_env=env_name)
        assert s.allow_unverified_dev_customer_chat is False
        assert s.is_unverified_dev_customer_chat_allowed is False

    # Explicit opt-in allowed strictly in development/test
    assert Settings(
        _env_file=None, app_env="development", allow_unverified_dev_customer_chat=True
    ).is_unverified_dev_customer_chat_allowed is True
    assert Settings(
        _env_file=None, app_env="test", allow_unverified_dev_customer_chat=True
    ).is_unverified_dev_customer_chat_allowed is True

    # Forbidden in staging and production
    with pytest.raises(ValueError, match="staging or production"):
        Settings(_env_file=None, app_env="staging", allow_unverified_dev_customer_chat=True)
    with pytest.raises(ValueError, match="staging or production"):
        Settings(_env_file=None, app_env="production", allow_unverified_dev_customer_chat=True)

    # Even bypassing Pydantic validators via model_construct, runtime helper & startup guard fail closed
    bypassed = Settings.model_construct(
        app_env="production",
        allow_unverified_dev_customer_chat=True,
        allow_unverified_webhooks=False,
        session_cookie_secure=True,
        database_url="postgresql://unused",
    )
    assert bypassed.is_unverified_dev_customer_chat_allowed is False
    with pytest.raises(ValueError, match="forbidden in production"):
        bypassed.validate_production_requirements()


def test_customer_session_token_requires_ver_and_blocks_demo_when_disallowed() -> None:
    import base64
    import hashlib
    import hmac

    tid, cid = uuid.uuid4(), uuid.uuid4()
    # Legacy token missing 'ver' claim must be rejected (401)
    payload = {"typ": "cust_chat", "tid": str(tid), "cid": str(cid), "iat": int(time.time()), "exp": int(time.time()) + 3600}
    body_b64 = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    key = hmac.new(_CUST_SECRET.encode("utf-8"), b"ndr:customer_chat_session:v1", hashlib.sha256).digest()
    sig = base64.urlsafe_b64encode(hmac.new(key, body_b64.encode("ascii"), hashlib.sha256).digest()).rstrip(b"=").decode("ascii")
    with pytest.raises(AppError) as e_missing_ver:
        verify_customer_session_token(f"{body_b64}.{sig}", secret=_CUST_SECRET, expected_conversation_id=cid)
    assert e_missing_ver.value.status_code == 401

    # Demo token rejected when allow_unverified_demo=False (default)
    demo_tok = issue_customer_session_token(
        secret=_CUST_SECRET,
        tenant_id=tid,
        conversation_id=cid,
        verification_mode="dev_unverified_demo",
    )
    with pytest.raises(AppError) as e_demo:
        verify_customer_session_token(demo_tok, secret=_CUST_SECRET, expected_conversation_id=cid)
    assert e_demo.value.status_code == 403
    assert e_demo.value.code == "unverified_customer_session_rejected"

    # Demo token accepted ONLY when explicitly allowed in dev/test
    principal = verify_customer_session_token(
        demo_tok,
        secret=_CUST_SECRET,
        expected_conversation_id=cid,
        allow_unverified_demo=True,
    )
    assert principal.verification_mode == "dev_unverified_demo"
    assert principal.tenant_id == tid
    assert principal.conversation_id == cid


class _TestIdentityVerifier:
    """Test-only stub verifier bound to explicit (tenant_id, awb) -> proof pairs."""

    def __init__(self, allowed_proofs: dict[str, tuple[uuid.UUID, str]]) -> None:
        self._allowed = allowed_proofs

    def verify_shipment_access(
        self,
        *,
        tenant_id: uuid.UUID,
        awb: str,
        proof: str | None,
    ) -> VerifiedCustomerIdentity:
        if not proof or proof not in self._allowed:
            raise AppError(
                "Customer identity could not be verified.",
                code="customer_identity_unverified",
                status_code=403,
            )
        bound_tid, bound_awb = self._allowed[proof]
        if bound_tid != tenant_id or bound_awb != awb:
            raise AppError(
                "Customer identity proof does not match this tenant or shipment.",
                code="customer_identity_mismatch",
                status_code=403,
            )
        return VerifiedCustomerIdentity(
            tenant_id=bound_tid,
            awb=bound_awb,
            subject_hash="test-subject-hash",
            method="test_stub_verified",
        )


def _setup_app(
    pg_session_factory,
    monkeypatch,
    *,
    awbs: list[str],
    reattempt_log: list[dict],
    tms_calls: list[str] | None = None,
    allow_unverified_demo: bool = False,
    identity_verifier=None,
    app_env: str = "test",
):
    monkeypatch.setenv(_ENV_REF, _FAKE_TMS_KEY)
    cipher = PIIEnvelopeCipher(active_key=bytes([31]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"stageb-phone-hmac-pepper-32-chars!!", key_version="v1")
    settings = Settings(
        _env_file=None,
        app_env=app_env,
        operator_auth_secret=_AUTH_SECRET,
        customer_chat_session_secret=_CUST_SECRET,
        customer_chat_allowed_tms_key_refs=_ENV_REF,
        allow_unverified_dev_customer_chat=allow_unverified_demo,
    )

    def tms_handler(request: httpx.Request) -> httpx.Response:
        if tms_calls is not None:
            tms_calls.append(f"{request.method} {request.url.path}?{request.url.query}")
        assert request.headers.get("authorization") == f"Bearer {_FAKE_TMS_KEY}"
        if request.method == "GET" and "/v1/ndr" in str(request.url):
            req_awb = request.url.params.get("awb")
            matched = [a for a in awbs if a == req_awb]
            if not matched:
                return httpx.Response(200, json={"data": [], "next_page": None, "page": 1, "per_page": 50, "total": 0})
            target_awb = matched[0]
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": f"NDR-{target_awb}",
                            "awb": target_awb,
                            "brand": "PilotBrand",
                            "payment_mode": "COD",
                            "cod_amount": 899,
                            "reason_code": "FUTURE_DELIVERY_REQUESTED",
                            "courier_remark": "Customer asked later",
                            "attempt_no": 1,
                            "attempted_at": _NOW.isoformat(),
                            "customer": {"phone": "9876511122", "preferred_language": "en"},
                            "address": {"city": "Jaipur", "pincode": "302001", "line1": "Flat 7 Pilot"},
                            "items": [{"name": "Canvas Bag", "qty": 1, "sku": "CB-1"}],
                        }
                    ],
                    "next_page": None,
                    "page": 1,
                    "per_page": 50,
                    "total": 1,
                },
            )
        for target_awb in awbs:
            if request.method == "POST" and f"/v1/shipments/{target_awb}/reattempt" in str(request.url):
                body = json.loads(request.content.decode("utf-8"))
                reattempt_log.append(body)
                return httpx.Response(
                    200,
                    json={
                        "awb": target_awb,
                        "status": "REATTEMPT_SCHEDULED",
                        "next_attempt": {"date": body["date"], "slot": body["slot"]},
                        "opted_out": False,
                        "payment_mode": "COD",
                    },
                )
        return httpx.Response(404, json={"detail": "not found"})

    def build_tms(api_key: str) -> TMSClient:
        return TMSClient(
            TMSClientConfig(api_key=api_key, retry_policy=RetryPolicy(max_attempts=1)),
            transport=httpx.MockTransport(tms_handler),
        )

    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(cipher=cipher, phone_hasher=hasher)
    app.dependency_overrides[get_runtime_ai_extractor] = lambda: FakeAIExtractor(
        responses=[AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, result=None, attempts=1, error_code="off")],
        repeat_last=True,
    )
    app.dependency_overrides[get_runtime_model_name] = lambda: "off"
    app.dependency_overrides[get_tms_client_builder] = lambda: build_tms
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_settings] = lambda: settings
    if identity_verifier is not None:
        app.dependency_overrides[get_customer_identity_verifier] = lambda: identity_verifier
    return app, settings


def test_unverified_requester_fails_closed_by_default_pg18(
    pg_session_factory, monkeypatch
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    t_id = uuid.uuid4()
    t_name = f"pilot-unver-{t_id.hex[:8]}"
    awb = f"AWBUNV{uuid.uuid4().hex[:6].upper()}"
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=t_id, name=t_name, is_eval_tenant=False, tms_api_key_ref=_ENV_REF))

    tms_calls: list[str] = []
    app, _settings = _setup_app(
        pg_session_factory,
        monkeypatch,
        awbs=[awb],
        reattempt_log=[],
        tms_calls=tms_calls,
        allow_unverified_demo=False,
        identity_verifier=None,
    )

    with TestClient(app) as tc:
        # Knowledge of tenant_name + AWB alone MUST fail closed with 503 and zero TMS calls
        r = tc.post("/api/v1/customer-chat/conversations", json={"tenant_name": t_name, "awb": awb})
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "customer_identity_verification_required"
        assert "customer_session_token" not in r.text
        assert tms_calls == []

        # Even a pre-minted dev_unverified_demo token MUST be rejected (403) when demo mode is off
        fake_cid = uuid.uuid4()
        demo_tok = issue_customer_session_token(
            secret=_CUST_SECRET,
            tenant_id=t_id,
            conversation_id=fake_cid,
            verification_mode="dev_unverified_demo",
        )
        assert tc.get(
            f"/api/v1/customer-chat/conversations/{fake_cid}",
            headers={CUSTOMER_SESSION_HEADER: demo_tok},
        ).status_code == 403
        assert tc.post(
            f"/api/v1/customer-chat/conversations/{fake_cid}/messages",
            headers={CUSTOMER_SESSION_HEADER: demo_tok},
            json={"text": "hello"},
        ).status_code == 403

    with pg_session_factory() as s:
        assert s.execute(select(Conversation).where(Conversation.tenant_id == t_id)).scalars().all() == []


def test_dev_only_demo_mode_is_explicitly_labelled_pg18(
    pg_session_factory, monkeypatch
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    t_id = uuid.uuid4()
    t_name = f"pilot-demo-{t_id.hex[:8]}"
    awb = f"AWBDEMO{uuid.uuid4().hex[:6].upper()}"
    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=t_id, name=t_name, is_eval_tenant=False, tms_api_key_ref=_ENV_REF))

    app_demo, _ = _setup_app(
        pg_session_factory,
        monkeypatch,
        awbs=[awb],
        reattempt_log=[],
        allow_unverified_demo=True,
        identity_verifier=None,
        app_env="test",
    )
    with TestClient(app_demo) as tc:
        r_create = tc.post("/api/v1/customer-chat/conversations", json={"tenant_name": t_name, "awb": awb})
        assert r_create.status_code == 200
        assert r_create.headers.get(CUSTOMER_CHAT_MODE_HEADER) == "dev-unverified-demo"
        data = r_create.json()
        assert data["verification_mode"] == "dev_unverified_demo"
        cid = data["conversation_id"]
        demo_tok = data["customer_session_token"]

    # Switching to a genuine non-demo production app immediately rejects creation (503) & dev tokens (403)
    import base64 as _b64

    prod_key_b64 = _b64.b64encode(bytes([31]) * 32).decode("ascii")
    prod_pepper_b64 = _b64.b64encode(b"stageb-phone-hmac-pepper-32-chars!!").decode("ascii")
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        database_url=os.environ["TEST_DATABASE_URL"],
        operator_auth_secret=_AUTH_SECRET,
        customer_chat_session_secret=_CUST_SECRET,
        customer_chat_allowed_tms_key_refs=_ENV_REF,
        allow_unverified_dev_customer_chat=False,
        pii_encryption_key=prod_key_b64,
        phone_hmac_pepper=prod_pepper_b64,
    )
    app_prod = create_app(prod_settings)
    cipher = PIIEnvelopeCipher(active_key=bytes([31]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=b"stageb-phone-hmac-pepper-32-chars!!", key_version="v1")
    app_prod.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app_prod.dependency_overrides[get_runtime_crypto] = lambda: RuntimeCrypto(cipher=cipher, phone_hasher=hasher)
    app_prod.dependency_overrides[get_runtime_ai_extractor] = lambda: FakeAIExtractor(
        responses=[AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, result=None, attempts=1, error_code="off")],
        repeat_last=True,
    )
    app_prod.dependency_overrides[get_runtime_model_name] = lambda: "off"
    app_prod.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app_prod.dependency_overrides[get_settings] = lambda: prod_settings
    with TestClient(app_prod, raise_server_exceptions=False) as tc_prod:
        assert tc_prod.post(
            "/api/v1/customer-chat/conversations", json={"tenant_name": t_name, "awb": awb}
        ).status_code == 503
        assert tc_prod.get(
            f"/api/v1/customer-chat/conversations/{cid}",
            headers={CUSTOMER_SESSION_HEADER: demo_tok},
        ).status_code == 403
        assert tc_prod.post(
            f"/api/v1/customer-chat/conversations/{cid}/messages",
            headers={CUSTOMER_SESSION_HEADER: demo_tok},
            json={"text": "should fail in prod"},
        ).status_code == 403


def test_stageb_same_record_visibility_takeover_reply_isolation_and_sessions_pg18(
    pg_session_factory, monkeypatch
) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    t_a_id, t_b_id, t_eval_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    t_a_name = f"pilot-a-{t_a_id.hex[:8]}"
    t_b_name = f"other-b-{t_b_id.hex[:8]}"
    t_eval_name = f"eval-b-{t_eval_id.hex[:8]}"
    awb = f"AWBSTGB{uuid.uuid4().hex[:6].upper()}"
    awb_2 = f"AWBSTGB2{uuid.uuid4().hex[:5].upper()}"
    proof_a1 = "verified-proof-tenant-a-awb-1"
    proof_a2 = "verified-proof-tenant-a-awb-2"
    verifier = _TestIdentityVerifier(
        {
            proof_a1: (t_a_id, awb),
            proof_a2: (t_a_id, awb_2),
        }
    )

    with pg_session_factory() as s:
        with s.begin():
            s.add(Tenant(id=t_a_id, name=t_a_name, is_eval_tenant=False, tms_api_key_ref=_ENV_REF))
            s.add(Tenant(id=t_b_id, name=t_b_name, is_eval_tenant=False, tms_api_key_ref=_ENV_REF))
            s.add(Tenant(id=t_eval_id, name=t_eval_name, is_eval_tenant=True, tms_api_key_ref=_ENV_REF))

    reattempt_log: list[dict] = []
    tms_calls: list[str] = []
    app, _settings = _setup_app(
        pg_session_factory,
        monkeypatch,
        awbs=[awb, awb_2],
        reattempt_log=reattempt_log,
        tms_calls=tms_calls,
        identity_verifier=verifier,
    )
    op_a = sign_operator_token(secret=_AUTH_SECRET, operator_id="op-a", tenant_id=t_a_id, role=OperatorRole.ADMIN)
    op_b = sign_operator_token(secret=_AUTH_SECRET, operator_id="op-b", tenant_id=t_b_id, role=OperatorRole.ADMIN)

    with TestClient(app) as tc:
        # 1. Eval tenant rejected from customer-chat flow (403)
        r_eval = tc.post(
            "/api/v1/customer-chat/conversations",
            headers={CUSTOMER_IDENTITY_PROOF_HEADER: proof_a1},
            json={"tenant_name": t_eval_name, "awb": awb},
        )
        assert r_eval.status_code == 403

        # 1b. Missing proof, wrong AWB proof, and cross-tenant proof MUST fail (403) with zero TMS calls
        assert tc.post(
            "/api/v1/customer-chat/conversations", json={"tenant_name": t_a_name, "awb": awb}
        ).status_code == 403
        assert tc.post(
            "/api/v1/customer-chat/conversations",
            headers={CUSTOMER_IDENTITY_PROOF_HEADER: proof_a2},
            json={"tenant_name": t_a_name, "awb": awb},
        ).status_code == 403
        assert tc.post(
            "/api/v1/customer-chat/conversations",
            headers={CUSTOMER_IDENTITY_PROOF_HEADER: proof_a1},
            json={"tenant_name": t_b_name, "awb": awb},
        ).status_code == 403
        assert tms_calls == []

        # 2. Start verified tenant-scoped customer conversation for AWB 1 & AWB 2 (NO TMS key in request!)
        r_create = tc.post(
            "/api/v1/customer-chat/conversations",
            headers={CUSTOMER_IDENTITY_PROOF_HEADER: proof_a1},
            json={"tenant_name": t_a_name, "awb": awb},
        )
        assert r_create.status_code == 200
        assert _FAKE_TMS_KEY not in r_create.text
        assert r_create.headers.get(CUSTOMER_CHAT_MODE_HEADER) is None
        created = r_create.json()
        assert created["verification_mode"] == "verified"
        cid = created["conversation_id"]
        cust_tok = created["customer_session_token"]
        assert len(created["messages"]) == 1

        r_create_2 = tc.post(
            "/api/v1/customer-chat/conversations",
            headers={CUSTOMER_IDENTITY_PROOF_HEADER: proof_a2},
            json={"tenant_name": t_a_name, "awb": awb_2},
        )
        assert r_create_2.status_code == 200
        cid_2 = r_create_2.json()["conversation_id"]

        # Customer 1 token CANNOT read or message Customer 2's conversation (cross-customer block)
        assert tc.get(
            f"/api/v1/customer-chat/conversations/{cid_2}",
            headers={CUSTOMER_SESSION_HEADER: cust_tok},
        ).status_code == 403
        assert tc.post(
            f"/api/v1/customer-chat/conversations/{cid_2}/messages",
            headers={CUSTOMER_SESSION_HEADER: cust_tok},
            json={"text": "snooping"},
        ).status_code == 403

        # 3. Verify DB record: is_eval=False, exact tenant_a, eval_tms_key_enc=None
        with pg_session_factory() as s:
            conv_db = s.execute(select(Conversation).where(Conversation.id == uuid.UUID(cid))).scalar_one()
            assert conv_db.tenant_id == t_a_id
            assert conv_db.is_eval is False
            assert conv_db.eval_tms_key_enc is None

        # 4. Session security checks: missing, tampered, expired, wrong-conversation, cross-auth
        assert tc.get(f"/api/v1/customer-chat/conversations/{cid}").status_code == 401
        assert tc.get(
            f"/api/v1/customer-chat/conversations/{cid}",
            headers={CUSTOMER_SESSION_HEADER: cust_tok[:-2] + "XX"},
        ).status_code == 401
        expired_tok = issue_customer_session_token(
            secret=_CUST_SECRET,
            tenant_id=t_a_id,
            conversation_id=uuid.UUID(cid),
            verification_mode="verified",
            ttl_seconds=60,
            now_epoch=int(time.time()) - 120,
        )
        assert tc.get(
            f"/api/v1/customer-chat/conversations/{cid}",
            headers={CUSTOMER_SESSION_HEADER: expired_tok},
        ).status_code == 401
        wrong_cid = uuid.uuid4()
        assert tc.get(
            f"/api/v1/customer-chat/conversations/{wrong_cid}",
            headers={CUSTOMER_SESSION_HEADER: cust_tok},
        ).status_code == 403
        # Customer token cannot access operator endpoints; operator Bearer cannot act as customer token!
        assert tc.get("/api/v1/conversations", headers={"Authorization": f"Bearer {cust_tok}"}).status_code == 401
        assert tc.get(
            f"/api/v1/customer-chat/conversations/{cid}",
            headers={CUSTOMER_SESSION_HEADER: op_a},
        ).status_code == 401

        # 5. Customer completes reschedule synchronously via execute_sync=True!
        r_m1 = tc.post(
            f"/api/v1/customer-chat/conversations/{cid}/messages",
            headers={CUSTOMER_SESSION_HEADER: cust_tok},
            json={"text": f"Please reschedule delivery to {_NEXT_DATE_ISO} evening"},
        )
        assert r_m1.status_code == 200
        assert _FAKE_TMS_KEY not in r_m1.text
        assert len(reattempt_log) == 1
        assert reattempt_log[0]["date"] == _NEXT_DATE_ISO
        assert reattempt_log[0]["slot"] == "evening"

        # 6. Cross-tenant operator (tenant_b) CANNOT see tenant_a's conversation!
        r_list_b = tc.get("/api/v1/conversations", headers={"Authorization": f"Bearer {op_b}"})
        assert r_list_b.status_code == 200 and r_list_b.json()["items"] == []
        assert tc.get(f"/api/v1/conversations/{cid}", headers={"Authorization": f"Bearer {op_b}"}).status_code == 404

        # 7. Authorized operator in tenant_a sees the EXACT same conversation ID & transcript!
        r_list_a = tc.get("/api/v1/conversations", headers={"Authorization": f"Bearer {op_a}"})
        assert r_list_a.status_code == 200
        assert any(item["id"] == cid and item["awb"] == awb for item in r_list_a.json()["items"])

        r_det_a = tc.get(f"/api/v1/conversations/{cid}", headers={"Authorization": f"Bearer {op_a}"})
        assert r_det_a.status_code == 200
        det_msgs = r_det_a.json()["messages"]
        assert len(det_msgs) >= 3
        assert any(m["sender_type"] == MessageSenderType.CUSTOMER.value for m in det_msgs)
        # PII gate may withhold body_redacted for date-bearing raw text; AI confirmation MUST appear.
        assert any("scheduled" in (m["text"] or "").lower() for m in det_msgs)

        # 8. Operator performs HUMAN takeover on that exact conversation
        r_take = tc.post(
            f"/api/v1/conversations/{cid}/takeover",
            headers={"Authorization": f"Bearer {op_a}"},
            json={"reason": "Customer follow-up check"},
        )
        assert r_take.status_code == 200
        assert r_take.json()["owner"] == ConversationOwner.HUMAN.value

        # 9. Customer sends another turn while HUMAN-owned -> persisted, ZERO AI reply!
        r_m2 = tc.post(
            f"/api/v1/customer-chat/conversations/{cid}/messages",
            headers={CUSTOMER_SESSION_HEADER: cust_tok},
            json={"text": "Hello human agent, I have one more question"},
        )
        assert r_m2.status_code == 200
        assert r_m2.json()["messages"] == []
        assert r_m2.json()["owner"] == ConversationOwner.HUMAN.value

        # 10. Operator replies with mandatory Idempotency-Key -> visible in customer chat GET!
        r_rep = tc.post(
            f"/api/v1/conversations/{cid}/messages",
            headers={"Authorization": f"Bearer {op_a}", "Idempotency-Key": f"stageb-op-reply-{uuid.uuid4().hex[:12]}"},
            json={"text": "Hi, this is the support specialist helping you directly."},
        )
        assert r_rep.status_code == 200
        r_ctx = tc.get(
            f"/api/v1/customer-chat/conversations/{cid}",
            headers={CUSTOMER_SESSION_HEADER: cust_tok},
        )
        assert r_ctx.status_code == 200
        assert any("support specialist" in m["text"] for m in r_ctx.json()["messages"])

        # 11. Operator releases conversation back to AI
        r_rel = tc.post(
            f"/api/v1/conversations/{cid}/release",
            headers={"Authorization": f"Bearer {op_a}"},
            json={"reason": "Resolved manually"},
        )
        assert r_rel.status_code == 200
        assert r_rel.json()["owner"] == ConversationOwner.AI.value

        # 12. Verify audit log & shipment timeline recorded on that exact tenant & conversation!
        with pg_session_factory() as s:
            audits = list(
                s.execute(select(AuditLog.action).where(AuditLog.tenant_id == t_a_id)).scalars()
            )
            assert "human_takeover" in audits
            assert "human_released" in audits
            tl = list(
                s.execute(select(ShipmentTimeline.event_type).where(ShipmentTimeline.tenant_id == t_a_id)).scalars()
            )
            assert "NDR_INGESTED" in tl
            assert "HUMAN_TAKEOVER" in tl
            assert "HUMAN_RELEASED" in tl
            cust_msgs = list(
                s.execute(
                    select(Message.body_raw).where(
                        Message.conversation_id == uuid.UUID(cid),
                        Message.sender_type == MessageSenderType.CUSTOMER.value,
                    )
                ).scalars()
            )
            assert any("Hello human agent" in m for m in cust_msgs)
