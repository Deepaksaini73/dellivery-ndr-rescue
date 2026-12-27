"""Phase 4.7B focused security & runtime hardening tests (GAP-01, 02, 03, 08, 09, 11)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_runtime_crypto, get_runtime_session_factory
from app.api.v1.webhooks import get_webhook_settings
from app.core.config import Settings, get_settings
from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.exceptions import AppError
from app.db.session import build_engine_kwargs
from app.main import create_app
from app.models.conversation import Conversation, ConversationState, Message
from app.models.enums import (
    ConversationOwner,
    ConversationStateCode,
    DispatchStatus,
    MessagePurpose,
    MessageSenderType,
    NdrSource,
    TmsOptOutStatus,
)
from app.models.ops import BackgroundJob
from app.models.shipment import NdrEvent, Shipment
from app.models.tenant import CustomerSuppression, Tenant
from app.services.outbox.service import TransactionalOutboxService
from app.workers.__main__ import (
    WorkerConfigurationError,
    install_signal_handlers,
    resolve_worker_dispatcher,
    run_worker_daemon,
    validate_worker_settings,
)
from app.workers.queue import JobClaim
from app.workers.runner import BackgroundWorker

_OLD_KEY = bytes([1]) * 32
_NEW_KEY = bytes([2]) * 32
_OLD_KEY_B64 = base64.urlsafe_b64encode(_OLD_KEY).decode("ascii")
_NEW_KEY_B64 = base64.urlsafe_b64encode(_NEW_KEY).decode("ascii")
_OLD_PEPPER = "old-pepper-value-at-least-32-chars"
_NEW_PEPPER = "new-pepper-value-at-least-32-chars"
_AUTH_SECRET = "prod-auth-secret-at-least-32-chars"
_NOW = datetime(2026, 12, 26, 14, 0, 0, tzinfo=timezone.utc)


def _valid_prod_settings(**overrides) -> Settings:
    base = dict(
        app_env="production",
        database_url="postgresql+psycopg://user:pass@db.example:5432/ndr",
        pii_encryption_key=_NEW_KEY_B64,
        pii_encryption_key_version="v2",
        pii_encryption_previous_keys=f"v1:{_OLD_KEY_B64}",
        phone_hmac_pepper=_NEW_PEPPER,
        phone_hmac_pepper_version="v2",
        phone_hmac_previous_peppers=f"v1:{_OLD_PEPPER}",
        operator_auth_secret=_AUTH_SECRET,
        cors_origins="https://ops.example.com",
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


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


# ---------------------------------------------------------------------------
# GAP-01: TMS Webhook Security (fail-closed by default; forbidden in prod/staging)
# ---------------------------------------------------------------------------

def test_gap01_webhook_disabled_by_default_and_forbidden_in_prod_staging(pg_session_factory) -> None:
    # Default Settings leaves allow_unverified_webhooks=False.
    default_s = Settings(_env_file=None, app_env="development")
    assert default_s.allow_unverified_webhooks is False

    # Staging & production cannot accidentally enable unsigned webhooks.
    for env_name in ("staging", "production"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, app_env=env_name, allow_unverified_webhooks=True)

    # Disabled webhook fails closed (503) BEFORE touching DB or creating NDRs.
    dev_settings = Settings(_env_file=None, app_env="development")
    app = create_app(dev_settings)
    mock_sf = MagicMock(side_effect=AssertionError("DB must never be called when webhook is disabled"))
    app.dependency_overrides[get_runtime_session_factory] = lambda: mock_sf
    app.dependency_overrides[get_webhook_settings] = lambda: dev_settings
    app.dependency_overrides[get_runtime_crypto] = lambda: MagicMock()

    client = TestClient(app)
    resp = client.post(
        "/api/v1/webhooks/tms",
        json={
            "tenant_id": str(uuid.uuid4()),
            "event_type": "ndr.created",
            "data": {"ndr_id": "NDR-SPOOF"},
        },
    )
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "webhook_disabled_unverified_contract"
    assert mock_sf.call_count == 0


# ---------------------------------------------------------------------------
# GAP-02: Cryptographic Key & Pepper Rotation via get_runtime_crypto()
# ---------------------------------------------------------------------------

def test_gap02_get_runtime_crypto_supports_key_and_pepper_rotation(monkeypatch, pg_session_factory) -> None:
    # Encrypt & hash with historical v1 credentials.
    old_cipher = PIIEnvelopeCipher(active_key=_OLD_KEY, key_version="v1")
    old_hasher = PhoneHasher(pepper=_OLD_PEPPER.encode("utf-8"), key_version="v1")
    tid = uuid.uuid4()
    old_ct = old_cipher.encrypt("9876543210", aad=f"{tid}:customer_phone_enc")
    old_hash = old_hasher.hash_phone("9876543210")

    # Configure active v2 + previous v1 and resolve through ACTUAL FastAPI dependency.
    rotated_settings = _valid_prod_settings(app_env="test")
    get_settings.cache_clear()
    monkeypatch.setattr("app.api.deps.get_settings", lambda: rotated_settings)
    runtime = get_runtime_crypto()

    # Old ciphertext decrypts; new encryption uses active v2 version.
    assert runtime.cipher.decrypt(old_ct, aad=f"{tid}:customer_phone_enc") == "9876543210"
    new_ct = runtime.cipher.encrypt("9876543210", aad=f"{tid}:customer_phone_enc")
    assert new_ct.startswith("v2:")

    # Hash candidates contain BOTH active v2 and historical v1 hashes (active first).
    candidates = runtime.phone_hasher.hash_phone_candidates("9876543210")
    assert candidates[0].startswith("v2:")
    assert old_hash in candidates

    # Invalid previous-key config fails closed with safe 503 (never echoes secret).
    bad_settings = Settings(
        _env_file=None,
        app_env="test",
        pii_encryption_key=_NEW_KEY_B64,
        pii_encryption_key_version="v2",
        pii_encryption_previous_keys="v1:NOT_VALID_SECRET_VALUE",
        phone_hmac_pepper=_NEW_PEPPER,
    )
    monkeypatch.setattr("app.api.deps.get_settings", lambda: bad_settings)
    with pytest.raises(AppError) as exc_info:
        get_runtime_crypto()
    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "crypto_not_configured"
    assert "NOT_VALID_SECRET_VALUE" not in exc_info.value.message

    # PG18 end-to-end check: historical v1-encrypted phone & v1 STOP suppression still block
    # outbound contact via TransactionalOutboxService after rotating to v2 via get_runtime_crypto()!
    if pg_session_factory is not None:
        sid, nid, cid, mid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        with pg_session_factory() as s:
            with s.begin():
                s.add(Tenant(id=tid, name=f"rot-{tid.hex[:8]}", is_eval_tenant=False))
                s.flush()
                s.add(
                    Shipment(
                        id=sid,
                        tenant_id=tid,
                        awb=f"AWBROT{uuid.uuid4().hex[:6].upper()}",
                        brand_name="RotBrand",
                        payment_mode="COD",
                        cod_amount_inr=500,
                        customer_phone_hash=old_hash,
                        customer_phone_enc=old_ct,
                        customer_name="Synthetic",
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
                        is_eval=False,
                    )
                )
                s.flush()
                s.add(
                    ConversationState(
                        conversation_id=cid,
                        state=ConversationStateCode.WAITING_FOR_CUSTOMER.value,
                        owner=ConversationOwner.AI.value,
                    )
                )
                s.add(
                    Message(
                        id=mid,
                        tenant_id=tid,
                        conversation_id=cid,
                        sender_type=MessageSenderType.AI.value,
                        message_purpose=MessagePurpose.NORMAL_RECOVERY.value,
                        body_raw="Checking delivery update",
                        body_redacted="Checking delivery update",
                        language="en",
                        dispatch_status=DispatchStatus.READY_TO_DISPATCH.value,
                        dispatch_claim_token=0,
                        owner_version_at_claim=0,
                        created_at=_NOW,
                    )
                )
                s.add(
                    CustomerSuppression(
                        id=uuid.uuid4(),
                        tenant_id=tid,
                        phone_hash=old_hash,
                        source="inbound_stop",
                        tms_opt_out_status=TmsOptOutStatus.PENDING.value,
                    )
                )
        monkeypatch.setattr("app.api.deps.get_settings", lambda: rotated_settings)
        rt = get_runtime_crypto()
        outbox = TransactionalOutboxService(
            session_factory=pg_session_factory,
            cipher=rt.cipher,
            phone_hasher=rt.phone_hasher,
        )
        claim = outbox.claim_outbound_message(tenant_id=tid, message_id=mid)
        assert claim.claimed is False
        assert claim.dispatch_status == DispatchStatus.CANCELLED_BY_OPT_OUT


# ---------------------------------------------------------------------------
# GAP-03: Worker Crash Resilience, Backoff, Isolation, Signals & Entrypoint
# ---------------------------------------------------------------------------

def test_gap03_worker_resilience_backoff_reset_isolation_and_shutdown() -> None:
    async def _run() -> None:
        # 1. Transient sweep failure + claim failure recover with bounded exponential backoff & reset.
        sweep_calls = 0
        claim_calls = 0
        sleeps: list[float] = []

        q = MagicMock()
        rec = MagicMock()
        outbox = MagicMock()
        handlers = MagicMock()

        def _sweep_side_effect(**_kw):
            nonlocal sweep_calls
            sweep_calls += 1
            if sweep_calls == 1:
                raise ConnectionError("db_down_sweep")
            return []

        def _claim_side_effect(**_kw):
            nonlocal claim_calls
            claim_calls += 1
            if claim_calls == 1:
                raise RuntimeError("db_down_claim")
            worker.request_shutdown()
            return []

        q.recover_expired_jobs.side_effect = _sweep_side_effect
        q.claim_due_jobs.side_effect = _claim_side_effect
        rec.recover_expired_in_progress.return_value = []
        outbox.recover_expired_dispatches.return_value = []

        worker = BackgroundWorker(
            queue=q,
            handlers=handlers,
            reconciler=rec,
            outbox_service=outbox,
            poll_interval_seconds=0.01,
            error_backoff_base_seconds=1.0,
            error_backoff_max_seconds=4.0,
            jitter_fn=lambda d: d,  # deterministic backoff
        )

        orig_sleep = worker._sleep_or_stop

        async def _capture_sleep(delay: float) -> None:
            sleeps.append(delay)
            await orig_sleep(0.0)

        worker._sleep_or_stop = _capture_sleep  # type: ignore[method-assign]
        await worker.run_forever()

        assert sleeps == [1.0, 2.0]  # exponential backoff on 2 consecutive errors
        assert worker.consecutive_errors == 0  # reset on successful recovery!
        assert worker.shutdown_requested is True

        # 2. Mixed batch: one uncaught handler exception does NOT prevent sibling jobs from completing.
        completed: list[str] = []
        c_ok_1 = JobClaim(
            id=uuid.uuid4(), tenant_id=uuid.uuid4(), conversation_id=None,
            job_type="OK_JOB", dedup_key="k1", payload_json={}, attempts=1, max_attempts=3, locked_at=_NOW,
        )
        c_bad = JobClaim(
            id=uuid.uuid4(), tenant_id=uuid.uuid4(), conversation_id=None,
            job_type="BAD_JOB", dedup_key="k2", payload_json={}, attempts=1, max_attempts=3, locked_at=_NOW,
        )
        c_ok_2 = JobClaim(
            id=uuid.uuid4(), tenant_id=uuid.uuid4(), conversation_id=None,
            job_type="OK_JOB", dedup_key="k3", payload_json={}, attempts=1, max_attempts=3, locked_at=_NOW,
        )

        q2 = MagicMock()
        q2.claim_due_jobs.return_value = [c_ok_1, c_bad, c_ok_2]

        async def _handle(claim: JobClaim) -> None:
            if claim.job_type == "BAD_JOB":
                raise RuntimeError("boom_in_one_job")
            completed.append(claim.dedup_key)

        h2 = MagicMock()
        h2.handle.side_effect = _handle
        w2 = BackgroundWorker(queue=q2, handlers=h2, reconciler=rec, outbox_service=outbox, max_concurrency=2)
        count = await w2.run_once()
        assert count == 3
        assert sorted(completed) == ["k1", "k3"]

        # 3. After request_shutdown(), run_once() makes ZERO new claims.
        q2.claim_due_jobs.reset_mock()
        w2.request_shutdown()
        assert await w2.run_once() == 0
        assert q2.claim_due_jobs.call_count == 0

        # 4. CancelledError is NEVER swallowed.
        w3 = BackgroundWorker(queue=q2, handlers=h2, reconciler=rec, outbox_service=outbox)
        q2.recover_expired_jobs.side_effect = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await w3.run_forever()

    asyncio.run(_run())


def test_gap03_worker_entrypoint_fails_closed_in_prod_and_handles_signals() -> None:
    prod_s = _valid_prod_settings()
    with pytest.raises(WorkerConfigurationError):
        resolve_worker_dispatcher(prod_s)
    with pytest.raises(WorkerConfigurationError):
        validate_worker_settings(prod_s)

    # daemon returns exit code 1 cleanly in production without real dispatcher.
    assert asyncio.run(run_worker_daemon(prod_s)) == 1

    # Staging also refuses fake/no-op dispatcher.
    staging_s = _valid_prod_settings(app_env="staging")
    with pytest.raises(WorkerConfigurationError):
        resolve_worker_dispatcher(staging_s)

    # Portable signal registration executes cleanly without raising on POSIX or Windows.
    async def _test_signals() -> None:
        loop = asyncio.get_running_loop()
        flag = {"stopped": False}
        install_signal_handlers(loop, lambda: flag.__setitem__("stopped", True))

    asyncio.run(_test_signals())


# ---------------------------------------------------------------------------
# GAP-08 & GAP-09: Readiness, Prod Startup Validation, Docs Gating, Security & Cache Headers
# ---------------------------------------------------------------------------

def test_gap08_and_gap09_readiness_prod_validation_docs_security_and_cache_headers() -> None:
    # 1. Production startup validation catches missing secrets & insecure cookies.
    with pytest.raises(ValueError, match="DATABASE_URL"):
        _valid_prod_settings(database_url=None).validate_production_requirements()
    with pytest.raises(ValueError, match="OPERATOR_AUTH_SECRET"):
        _valid_prod_settings(operator_auth_secret="short").validate_production_requirements()
    with pytest.raises(ValidationError):
        _valid_prod_settings(session_cookie_secure=False)
    with pytest.raises(ValueError, match="Gemini"):
        _valid_prod_settings(ai_enabled=True, gemini_api_key=None, gemini_model=None).validate_production_requirements()
    # Valid prod config with ai_enabled=False passes cleanly.
    _valid_prod_settings(ai_enabled=False).validate_production_requirements()

    # 2. Readiness probe: 200 when DB reachable, 503 when DB down (zero secret leak); /health stays 200!
    dev_app = create_app(Settings(_env_file=None, app_env="development"))
    good_sf = MagicMock()
    good_ctx = MagicMock()
    good_ctx.execute.return_value.scalar_one.return_value = 1
    good_sf.return_value.__enter__.return_value = good_ctx
    dev_app.dependency_overrides[get_runtime_session_factory] = lambda: good_sf

    with TestClient(dev_app) as client:
        r_ok = client.get("/ready")
        assert r_ok.status_code == 200
        assert r_ok.json() == {
            "status": "ready",
            "database_reachable": True,
            "worker_heartbeat_fresh": None,
            "worker_heartbeat_age_seconds": None,
            "worker_required": False,
        }
        assert client.get("/api/v1/ready").status_code == 200
        # Dev docs remain enabled & HSTS is NOT sent on insecure local HTTP.
        assert client.get("/docs").status_code == 200
        assert r_ok.headers.get("x-content-type-options") == "nosniff"
        assert r_ok.headers.get("x-frame-options") == "DENY"
        assert r_ok.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
        assert r_ok.headers.get("strict-transport-security") is None

    # DB failure -> /ready returns 503 w/o leaking credentials; /health stays 200!
    bad_sf = MagicMock(side_effect=RuntimeError("postgresql://secret_user:secret_pass@host"))
    dev_app.dependency_overrides[get_runtime_session_factory] = lambda: bad_sf
    with TestClient(dev_app) as client:
        r_down = client.get("/ready")
        assert r_down.status_code == 503
        assert r_down.json()["status"] == "not_ready"
        assert r_down.json()["database_reachable"] is False
        assert "secret_pass" not in r_down.text
        assert client.get("/health").status_code == 200

    # 3. Production disables /docs, /redoc, /openapi.json and sends HSTS!
    prod_app = create_app(_valid_prod_settings())
    prod_app.dependency_overrides[get_runtime_session_factory] = lambda: good_sf
    with TestClient(prod_app) as pclient:
        assert pclient.get("/docs").status_code == 404
        assert pclient.get("/redoc").status_code == 404
        assert pclient.get("/openapi.json").status_code == 404
        h = pclient.get("/health")
        assert h.status_code == 200
        assert h.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"

    # 4. GAP-09: Cache-Control: private, no-store on all sensitive prefixes (success & error).
    for path in (
        "/api/v1/auth/me",
        "/api/v1/operators",
        "/api/v1/suppressions",
        "/api/v1/shipments",
        "/api/v1/conversations",
        "/api/v1/actions/00000000-0000-0000-0000-000000000000/resolve-unknown",
        "/api/eval/conversations",
    ):
        method = "POST" if path.endswith(("resolve-unknown", "/eval/conversations")) else "GET"
        resp = TestClient(dev_app).request(method, path, json={} if method == "POST" else None)
        assert resp.headers.get("cache-control") == "private, no-store", f"Missing no-store on {path}"
    # /health & /ready unaffected.
    assert TestClient(dev_app).get("/health").headers.get("cache-control") != "private, no-store"


# ---------------------------------------------------------------------------
# GAP-11: Database Pool & Timeout Configuration
# ---------------------------------------------------------------------------

def test_gap11_db_pool_and_timeout_settings() -> None:
    s_direct = Settings(
        _env_file=None,
        db_pool_size=8,
        db_max_overflow=4,
        db_pool_timeout_seconds=12.5,
        db_pool_recycle_seconds=900,
        db_connect_timeout_seconds=7,
        db_statement_timeout_ms=20000,
        db_use_transaction_pooler=False,
    )
    kw_direct = build_engine_kwargs("postgresql+psycopg://u:p@h:5432/db", s_direct)
    assert kw_direct["pool_size"] == 8
    assert kw_direct["max_overflow"] == 4
    assert kw_direct["pool_timeout"] == 12.5
    assert kw_direct["pool_recycle"] == 900
    assert kw_direct["connect_args"] == {
        "connect_timeout": 7,
        "options": "-c statement_timeout=20000",
    }

    # Supabase Supavisor transaction-mode pooler omits incompatible startup options.
    s_pooler = Settings(_env_file=None, db_use_transaction_pooler=True, db_connect_timeout_seconds=9)
    kw_pooler = build_engine_kwargs("postgresql+psycopg://u:p@pooler:6543/postgres", s_pooler)
    assert kw_pooler["connect_args"] == {"connect_timeout": 9}

    # Invalid bounds rejected.
    with pytest.raises(ValidationError):
        Settings(_env_file=None, db_pool_size=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, db_pool_timeout_seconds=0)
