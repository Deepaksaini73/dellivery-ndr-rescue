"""Comprehensive PostgreSQL 18 tests for Phase 4.2 auth, sessions, CSRF, RBAC & provisioning."""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_runtime_session_factory
from app.core.auth import (
    OperatorPrincipal,
    OperatorRole,
    Permission,
    get_auth_settings,
    get_auth_signing_secret,
    hash_opaque_token,
    sign_operator_token,
)
from app.core.config import Settings
from app.core.hashing import compute_payload_hash
from app.core.logging import REDACTED_KEYS
from app.core.passwords import hash_password, verify_dummy_password, verify_password
from app.main import create_app
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationOwner,
    ConversationStateCode,
)
from app.models.operator import Operator, OperatorSession
from app.models.ops import AuditLog
from app.models.shipment import NdrEvent, Shipment
from app.models.tenant import Tenant

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT / "scripts"))

from provision_operator import provision_operator  # noqa: E402

_AUTH_SECRET = "test-operator-auth-secret-key-min-32"
_ALLOWED_ORIGIN = "http://localhost:3000"
_EVIL_ORIGIN = "https://evil.example.com"
_STRONG_PW = "CorrectHorse!Battery99"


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


def _make_client(pg_session_factory) -> tuple[TestClient, Settings]:
    settings = Settings(
        app_env="test",
        cors_origins=_ALLOWED_ORIGIN,
        session_ttl_seconds=3600,
    )
    app = create_app(settings)
    app.dependency_overrides[get_runtime_session_factory] = lambda: pg_session_factory
    app.dependency_overrides[get_auth_signing_secret] = lambda: _AUTH_SECRET
    app.dependency_overrides[get_auth_settings] = lambda: settings
    return TestClient(app), settings


def _seed_tenant_and_ops(pg_session_factory):
    tid_a, tid_b = uuid.uuid4(), uuid.uuid4()
    pw_hash = hash_password(_STRONG_PW)
    ops: dict[str, Operator] = {}
    with pg_session_factory() as db:
        with db.begin():
            db.add(Tenant(id=tid_a, name=f"auth-a-{tid_a.hex[:8]}", is_eval_tenant=False))
            db.add(Tenant(id=tid_b, name=f"auth-b-{tid_b.hex[:8]}", is_eval_tenant=False))
            db.flush()
            for key, tid, role, active in (
                ("admin_a", tid_a, OperatorRole.ADMIN, True),
                ("manager_a", tid_a, OperatorRole.MANAGER, True),
                ("operator_a", tid_a, OperatorRole.OPERATOR, True),
                ("inactive_a", tid_a, OperatorRole.ADMIN, False),
                ("admin_b", tid_b, OperatorRole.ADMIN, True),
            ):
                op = Operator(
                    id=uuid.uuid4(),
                    tenant_id=tid,
                    email=f"{key}-{uuid.uuid4().hex[:6]}@example.test",
                    full_name=f"Test {key}",
                    password_hash=pw_hash,
                    role=role.value,
                    is_active=active,
                )
                db.add(op)
                ops[key] = op
    return tid_a, tid_b, ops


def _seed_unknown_action(pg_session_factory, tenant_id: uuid.UUID) -> uuid.UUID:
    now = datetime.now(timezone.utc)
    ship_id, ndr_id, conv_id, act_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    payload = {"date": "2026-12-26", "slot": "morning"}
    with pg_session_factory() as db:
        with db.begin():
            db.add(
                Shipment(
                    id=ship_id,
                    tenant_id=tenant_id,
                    awb=f"AWB{uuid.uuid4().hex[:10].upper()}",
                    brand_name="DemoBrand",
                    payment_mode="COD",
                    cod_amount_inr=999,
                    customer_phone_hash=uuid.uuid4().hex,
                )
            )
            db.flush()
            db.add(
                NdrEvent(
                    id=ndr_id,
                    tenant_id=tenant_id,
                    shipment_id=ship_id,
                    ndr_id=f"NDR-{uuid.uuid4().hex[:8]}",
                    reason_code="FUTURE_DELIVERY_REQUESTED",
                    attempt_no=1,
                    attempted_at=now,
                    source="webhook",
                )
            )
            db.flush()
            db.add(
                Conversation(
                    id=conv_id,
                    tenant_id=tenant_id,
                    shipment_id=ship_id,
                    ndr_event_id=ndr_id,
                    is_eval=False,
                )
            )
            db.flush()
            db.add(
                ConversationState(
                    conversation_id=conv_id,
                    state=ConversationStateCode.ACTION_PENDING.value,
                    owner=ConversationOwner.AI.value,
                )
            )
            db.add(
                ActionRequest(
                    id=act_id,
                    tenant_id=tenant_id,
                    ndr_event_id=ndr_id,
                    conversation_id=conv_id,
                    action_type=ActionType.REATTEMPT.value,
                    business_intent_id=f"intent-{act_id.hex}",
                    revision_no=1,
                    is_current=True,
                    payload_json=payload,
                    payload_hash=compute_payload_hash(payload),
                    idempotency_key=f"act-{tenant_id.hex[:8]}-{act_id.hex}",
                    status=ActionStatus.UNKNOWN.value,
                    verification_status=ActionVerificationStatus.UNVERIFIED.value,
                    claim_token=1,
                )
            )
    return act_id


def test_password_hashing_and_config_hardening() -> None:
    h1 = hash_password(_STRONG_PW)
    h2 = hash_password(_STRONG_PW)
    assert h1.startswith("scrypt$n=16384$r=8$p=1$")
    assert h1 != h2  # unique CSPRNG salt
    assert _STRONG_PW not in h1
    assert verify_password(_STRONG_PW, h1) is True
    assert verify_password("WrongPassword!123", h1) is False
    assert verify_password(_STRONG_PW, "plaintext") is False
    assert verify_password("a" * 300, h1) is False
    verify_dummy_password("anything")

    with pytest.raises(ValueError):
        hash_password("short")

    with pytest.raises(ValidationError):
        Settings(cors_origins="*")

    # Sensitive auth keys must be redacted in structured logs.
    for key in ("password_hash", "token_hash", "session_token", "csrf_token", "ndr_session"):
        assert key in REDACTED_KEYS

    # Default-deny unknown permission.
    principal = OperatorPrincipal(
        operator_id="op-1",
        tenant_id=uuid.uuid4(),
        role=OperatorRole.ADMIN,
    )
    assert principal.has_permission(Permission.MANAGE_OPERATORS) is True
    assert principal.has_permission("unknown_nonexistent_permission") is False


def test_login_rotation_logout_expiry_and_no_token_exposure(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, settings = _make_client(pg_session_factory)
    _tid_a, _tid_b, ops = _seed_tenant_and_ops(pg_session_factory)
    admin = ops["admin_a"]
    inactive = ops["inactive_a"]

    # No public registration endpoint.
    assert client.post("/api/v1/auth/register", json={}).status_code == 404

    # /auth/me unauthenticated -> 401.
    assert client.get("/api/v1/auth/me").status_code == 401

    # Invalid password, unknown email, inactive account -> identical generic 401.
    r_bad_pw = client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": "WrongPassword!99"},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert r_bad_pw.status_code == 401
    assert r_bad_pw.json()["error"]["code"] == "invalid_credentials"
    assert r_bad_pw.json()["error"]["message"] == "Invalid email or password."

    r_unknown = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.test", "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert r_unknown.status_code == 401
    assert r_unknown.json()["error"]["code"] == "invalid_credentials"
    assert r_unknown.json()["error"]["message"] == "Invalid email or password."

    r_inactive = client.post(
        "/api/v1/auth/login",
        json={"email": inactive.email, "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert r_inactive.status_code == 401
    assert r_inactive.json()["error"]["code"] == "invalid_credentials"
    assert r_inactive.json()["error"]["message"] == "Invalid email or password."

    # Correction A: failed-login audit rows MUST persist independently of the 401 response (zero PII/secrets).
    with pg_session_factory() as db:
        bad_pw_audit = db.execute(
            select(AuditLog).where(
                AuditLog.entity_id == str(admin.id),
                AuditLog.action == "operator_login_failed",
            )
        ).scalar_one()
        assert bad_pw_audit.diff_summary == {"reason": "invalid_password"}
        serialized_bad = str(bad_pw_audit.diff_summary)
        assert "WrongPassword!99" not in serialized_bad
        assert admin.email not in serialized_bad

        inactive_audit = db.execute(
            select(AuditLog).where(
                AuditLog.entity_id == str(inactive.id),
                AuditLog.action == "operator_login_failed",
            )
        ).scalar_one()
        assert inactive_audit.diff_summary == {"reason": "inactive"}

        # Unknown email must not create an operator_login_failed record in this tenant.
        unknown_audits = list(
            db.execute(
                select(AuditLog).where(
                    AuditLog.tenant_id == _tid_a,
                    AuditLog.action == "operator_login_failed",
                    AuditLog.entity_id.notin_([str(admin.id), str(inactive.id)]),
                )
            ).scalars()
        )
        assert unknown_audits == []

    # Valid login sets HttpOnly cookie, readable CSRF cookie, X-CSRF-Token header, zero password/token in JSON.
    r_login1 = client.post(
        "/api/v1/auth/login",
        json={"email": admin.email.upper(), "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert r_login1.status_code == 200
    body1 = r_login1.json()
    assert body1["email"] == admin.email
    assert body1["role"] == "ADMIN"
    assert "password_hash" not in body1 and "password" not in body1
    assert "token" not in body1 and "session_id" not in body1
    tok1 = r_login1.cookies.get(settings.session_cookie_name)
    csrf1 = r_login1.headers.get("X-CSRF-Token")
    assert tok1 and csrf1
    set_cookie_headers = r_login1.headers.get_list("set-cookie")
    session_cookie_hdr = next(h for h in set_cookie_headers if h.startswith(f"{settings.session_cookie_name}="))
    assert "HttpOnly" in session_cookie_hdr
    assert "samesite=lax" in session_cookie_hdr.lower()

    # Raw token is NOT stored in DB (only SHA-256 digest).
    with pg_session_factory() as db:
        sess1 = db.execute(
            select(OperatorSession).where(OperatorSession.token_hash == hash_opaque_token(tok1))
        ).scalar_one()
        assert sess1.token_hash != tok1
        assert sess1.csrf_token_hash != csrf1
        assert sess1.revoked_at is None
        op_db = db.execute(select(Operator).where(Operator.id == admin.id)).scalar_one()
        assert op_db.password_hash != _STRONG_PW

    # Session rotation: second login while holding first cookie revokes first session.
    r_login2 = client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert r_login2.status_code == 200
    tok2 = r_login2.cookies.get(settings.session_cookie_name)
    csrf2 = r_login2.headers.get("X-CSRF-Token")
    assert tok2 and tok2 != tok1
    with pg_session_factory() as db:
        old_row = db.execute(
            select(OperatorSession).where(OperatorSession.token_hash == hash_opaque_token(tok1))
        ).scalar_one()
        assert old_row.revoked_at is not None

    # /auth/me works with valid cookie and returns X-CSRF-Token header.
    r_me = client.get("/api/v1/auth/me")
    assert r_me.status_code == 200
    assert r_me.json()["id"] == str(admin.id)
    assert r_me.headers.get("X-CSRF-Token") == csrf2

    # Expired session is rejected with 401.
    with pg_session_factory() as db:
        with db.begin():
            s_row = db.execute(
                select(OperatorSession).where(OperatorSession.token_hash == hash_opaque_token(tok2))
            ).scalar_one()
            s_row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    assert client.get("/api/v1/auth/me").status_code == 401

    # Restore expiry, then verify logout revokes session & clears cookies.
    with pg_session_factory() as db:
        with db.begin():
            s_row = db.execute(
                select(OperatorSession).where(OperatorSession.token_hash == hash_opaque_token(tok2))
            ).scalar_one()
            s_row.expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    r_logout = client.post(
        "/api/v1/auth/logout",
        headers={"Origin": _ALLOWED_ORIGIN, "X-CSRF-Token": csrf2},
    )
    assert r_logout.status_code == 200
    with pg_session_factory() as db:
        revoked_row = db.execute(
            select(OperatorSession).where(OperatorSession.token_hash == hash_opaque_token(tok2))
        ).scalar_one()
        assert revoked_row.revoked_at is not None
    # Replaying revoked cookie must fail closed (401).
    replay_client, _ = _make_client(pg_session_factory)
    replay_client.cookies.set(settings.session_cookie_name, tok2)
    assert replay_client.get("/api/v1/auth/me").status_code == 401


def test_csrf_protection_and_origin_validation(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, settings = _make_client(pg_session_factory)
    tid_a, _tid_b, ops = _seed_tenant_and_ops(pg_session_factory)
    admin = ops["admin_a"]

    # Cross-origin login rejected (403).
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": _STRONG_PW},
        headers={"Origin": _EVIL_ORIGIN},
    )
    assert bad_login.status_code == 403
    assert bad_login.json()["error"]["code"] == "csrf_origin_rejected"

    # Valid login.
    r_login = client.post(
        "/api/v1/auth/login",
        json={"email": admin.email, "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert r_login.status_code == 200
    csrf = r_login.headers["X-CSRF-Token"]
    bad_cookie = r_login.cookies.get(settings.session_cookie_name)

    # Safe read-only GET works without CSRF header.
    assert client.get("/api/v1/metrics").status_code == 200
    assert client.get("/api/v1/operators").status_code == 200

    payload = {
        "email": f"new-{uuid.uuid4().hex[:6]}@example.test",
        "full_name": "New Op",
        "password": _STRONG_PW,
        "role": "OPERATOR",
    }

    # Missing CSRF token -> 403.
    r_missing = client.post("/api/v1/operators", json=payload, headers={"Origin": _ALLOWED_ORIGIN})
    assert r_missing.status_code == 403
    assert r_missing.json()["error"]["code"] == "csrf_token_missing"

    # Invalid CSRF token -> 403.
    r_invalid = client.post(
        "/api/v1/operators",
        json=payload,
        headers={"Origin": _ALLOWED_ORIGIN, "X-CSRF-Token": "wrong-csrf-token"},
    )
    assert r_invalid.status_code == 403
    assert r_invalid.json()["error"]["code"] == "csrf_token_invalid"

    # Cross-origin state-changing request even WITH valid CSRF -> 403.
    r_evil = client.post(
        "/api/v1/operators",
        json=payload,
        headers={"Origin": _EVIL_ORIGIN, "X-CSRF-Token": csrf},
    )
    assert r_evil.status_code == 403
    assert r_evil.json()["error"]["code"] == "csrf_origin_rejected"

    # Invalid session cookie + valid Bearer token MUST still fail closed (401).
    bearer = sign_operator_token(
        secret=_AUTH_SECRET, operator_id="b-1", tenant_id=tid_a, role=OperatorRole.ADMIN
    )
    mixed_client, _ = _make_client(pg_session_factory)
    mixed_client.cookies.set(settings.session_cookie_name, "invalid-dead-token")
    r_mixed = mixed_client.get(
        "/api/v1/metrics",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    assert r_mixed.status_code == 401

    # Valid CSRF + Origin -> 201 Created!
    r_ok = client.post(
        "/api/v1/operators",
        json=payload,
        headers={"Origin": _ALLOWED_ORIGIN, "X-CSRF-Token": csrf},
    )
    assert r_ok.status_code == 201
    assert "password_hash" not in r_ok.json()
    assert bad_cookie  # silence unused warning


def test_rbac_matrix_revocation_on_role_change_and_provisioning_cli(pg_session_factory) -> None:
    if pg_session_factory is None:
        pytest.skip("TEST_DATABASE_URL not configured")

    client, _settings = _make_client(pg_session_factory)
    tid_a, _tid_b, ops = _seed_tenant_and_ops(pg_session_factory)
    act_id = _seed_unknown_action(pg_session_factory, tid_a)

    resolve_body = {
        "category": "VERIFIED_APPLIED",
        "evidence_type": "portal",
        "evidence_ref": "REF-1",
        "reason_code": "manual_confirmed",
        "resolution_reason": "Verified manually",
    }

    # Unauthenticated blocked.
    assert client.get("/api/v1/operators").status_code == 401
    assert client.post(f"/api/v1/actions/{act_id}/resolve-unknown", json=resolve_body).status_code == 401

    # OPERATOR: allowed metrics/shipments/conversations; blocked suppressions/resolve-unknown/operators.
    r_op = client.post(
        "/api/v1/auth/login",
        json={"email": ops["operator_a"].email, "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    op_csrf = r_op.headers["X-CSRF-Token"]
    assert client.get("/api/v1/metrics").status_code == 200
    assert client.get("/api/v1/shipments").status_code == 200
    assert client.get("/api/v1/conversations").status_code == 200
    assert client.get("/api/v1/suppressions").status_code == 403
    assert client.get("/api/v1/operators").status_code == 403
    assert (
        client.post(
            f"/api/v1/actions/{act_id}/resolve-unknown",
            json=resolve_body,
            headers={"Origin": _ALLOWED_ORIGIN, "X-CSRF-Token": op_csrf},
        ).status_code
        == 403
    )

    # MANAGER: allowed suppressions + resolve-unknown; blocked operators (manage_operators).
    r_mgr = client.post(
        "/api/v1/auth/login",
        json={"email": ops["manager_a"].email, "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    mgr_csrf = r_mgr.headers["X-CSRF-Token"]
    assert client.get("/api/v1/suppressions").status_code == 200
    assert client.get("/api/v1/operators").status_code == 403
    assert (
        client.post(
            f"/api/v1/actions/{act_id}/resolve-unknown",
            json=resolve_body,
            headers={"Origin": _ALLOWED_ORIGIN, "X-CSRF-Token": mgr_csrf},
        ).status_code
        == 200
    )

    # Deactivating an operator revokes their active session immediately.
    op_client, _ = _make_client(pg_session_factory)
    r_op2 = op_client.post(
        "/api/v1/auth/login",
        json={"email": ops["operator_a"].email, "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    assert r_op2.status_code == 200
    assert op_client.get("/api/v1/auth/me").status_code == 200

    r_adm = client.post(
        "/api/v1/auth/login",
        json={"email": ops["admin_a"].email, "password": _STRONG_PW},
        headers={"Origin": _ALLOWED_ORIGIN},
    )
    adm_csrf = r_adm.headers["X-CSRF-Token"]
    hdrs = {"Origin": _ALLOWED_ORIGIN, "X-CSRF-Token": adm_csrf}

    # Self-deactivation / self-demotion prevented (409).
    assert client.patch(f"/api/v1/operators/{ops['admin_a'].id}", json={"is_active": False}, headers=hdrs).status_code == 409
    assert client.patch(f"/api/v1/operators/{ops['admin_a'].id}", json={"role": "OPERATOR"}, headers=hdrs).status_code == 409

    # Cross-tenant operator modification -> 404 (IDOR blocked).
    assert client.patch(f"/api/v1/operators/{ops['admin_b'].id}", json={"is_active": False}, headers=hdrs).status_code == 404

    # Deactivate operator_a -> operator_a's existing session immediately fails with 401!
    r_deact = client.patch(f"/api/v1/operators/{ops['operator_a'].id}", json={"is_active": False}, headers=hdrs)
    assert r_deact.status_code == 200
    assert op_client.get("/api/v1/auth/me").status_code == 401

    # Provisioning CLI creates tenant + admin, rejects duplicate email & short password.
    cli_email = f"cli-{uuid.uuid4().hex[:6]}@example.test"
    summary = provision_operator(
        pg_session_factory,
        tenant_name=f"cli-tenant-{uuid.uuid4().hex[:6]}",
        create_tenant=True,
        email=cli_email,
        full_name="CLI Admin",
        role=OperatorRole.ADMIN,
        password=_STRONG_PW,
    )
    assert summary["role"] == "ADMIN" and summary["is_active"] is True
    with pytest.raises(ValueError, match="already exists"):
        provision_operator(
            pg_session_factory,
            tenant_name="unused",
            create_tenant=True,
            email=cli_email,
            full_name="Dup",
            role=OperatorRole.OPERATOR,
            password=_STRONG_PW,
        )
    with pytest.raises(ValueError, match="at least 12"):
        provision_operator(
            pg_session_factory,
            tenant_name="unused",
            create_tenant=True,
            email=f"weak-{uuid.uuid4().hex[:6]}@example.test",
            full_name="Weak",
            role=OperatorRole.OPERATOR,
            password="short",
        )
    with pg_session_factory() as db:
        audit = db.execute(
            select(AuditLog).where(
                AuditLog.entity_id == summary["operator_id"],
                AuditLog.action == "operator_provisioned",
            )
        ).scalar_one_or_none()
        assert audit is not None
