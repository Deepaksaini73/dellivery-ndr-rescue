"""Phase 4.7B-R3 regression tests: unconditional GAP-05 fail-closed boundary in staging/production."""

from __future__ import annotations

import asyncio
import base64
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
from app.services.ai import AIExtractionResponse, AIProviderOutcome, FakeAIExtractor
from app.services.outbox.service import (
    DispatchOutcomeKind,
    DispatchResult,
    FakeMessageDispatcher,
    OutboundDispatchRequest,
)
from app.services.tms.client import TMSClient
from app.services.tms.config import DEFAULT_TMS_BASE_URL, TMSClientConfig
from app.services.tms.retry import RetryPolicy
from app.workers.__main__ import (
    WorkerConfigurationError,
    build_background_worker,
    main,
    resolve_worker_dispatcher,
    run_worker_daemon,
)
from app.workers.handlers import LocalNoOpDispatcher

_KEY_B64 = base64.urlsafe_b64encode(bytes([11]) * 32).decode("ascii")
_PEPPER = "r3-test-pepper-at-least-32-characters"
_AUTH_SECRET = "r3-auth-secret-at-least-32-characters"


def _settings(app_env: str = "production", **overrides) -> Settings:
    base = dict(
        app_env=app_env,
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/ndr",
        pii_encryption_key=_KEY_B64,
        pii_encryption_key_version="v1",
        phone_hmac_pepper=_PEPPER,
        phone_hmac_pepper_version="v1",
        operator_auth_secret=_AUTH_SECRET,
        cors_origins="https://ops.example.com",
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def _tms_client() -> TMSClient:
    return TMSClient(
        TMSClientConfig(
            base_url=DEFAULT_TMS_BASE_URL,
            api_key="synthetic-r3-single-key",
            retry_policy=RetryPolicy(max_attempts=1),
        )
    )


def _fake_ai() -> FakeAIExtractor:
    return FakeAIExtractor(
        [AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, error_code="stub")]
    )


class _LegitimateProviderAdapter:
    """Non-fake MessageDispatcher protocol implementation for boundary testing."""

    async def send(self, request: OutboundDispatchRequest) -> DispatchResult:
        return DispatchResult(
            outcome=DispatchOutcomeKind.ACCEPTED,
            external_dispatch_id="provider-ext-r3",
            delivery_receipt_confirmed=False,
        )


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_gap05_blocks_directly_supplied_tms_client_in_protected_envs(
    monkeypatch: pytest.MonkeyPatch, env_name: str
) -> None:
    s = _settings(app_env=env_name)
    tms = _tms_client()
    tms_request_spy = MagicMock(side_effect=AssertionError("TMSClient must never be invoked"))
    monkeypatch.setattr(tms, "request", tms_request_spy)

    builder_spy = MagicMock(side_effect=AssertionError("build_background_worker must never be called"))
    session_factory_spy = MagicMock(side_effect=AssertionError("get_session_factory must never be called"))
    run_forever_spy = MagicMock(side_effect=AssertionError("run_forever must never be called"))
    monkeypatch.setattr("app.workers.__main__.build_background_worker", builder_spy)
    monkeypatch.setattr("app.workers.__main__.get_session_factory", session_factory_spy)
    monkeypatch.setattr("app.workers.runner.BackgroundWorker.run_forever", run_forever_spy)

    disposed: list[bool] = []
    rc = asyncio.run(
        run_worker_daemon(
            s,
            session_factory=None,
            dispatcher=_LegitimateProviderAdapter(),
            tms_client=tms,
            ai_extractor=_fake_ai(),
            worker_factory=None,
            register_signals=False,
            dispose_fn=lambda: disposed.append(True),
        )
    )
    assert rc == 1
    assert disposed == [True]
    assert builder_spy.call_count == 0
    assert session_factory_spy.call_count == 0
    assert run_forever_spy.call_count == 0
    assert tms_request_spy.call_count == 0


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_gap05_blocks_direct_build_background_worker_in_protected_envs(env_name: str) -> None:
    s = _settings(app_env=env_name)
    sf_spy = MagicMock(side_effect=AssertionError("session_factory must never be used"))
    with pytest.raises(WorkerConfigurationError, match="GAP-05"):
        build_background_worker(
            settings=s,
            session_factory=sf_spy,
            tms_client=_tms_client(),
            ai_extractor=_fake_ai(),
            dispatcher=_LegitimateProviderAdapter(),
        )
    assert sf_spy.call_count == 0


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_gap05_blocks_worker_factory_and_missing_tms_and_fake_dispatchers(
    monkeypatch: pytest.MonkeyPatch, env_name: str
) -> None:
    s = _settings(app_env=env_name)
    factory_spy = MagicMock(side_effect=AssertionError("worker_factory must never be called"))
    builder_spy = MagicMock(side_effect=AssertionError("build_background_worker must never be called"))
    monkeypatch.setattr("app.workers.__main__.build_background_worker", builder_spy)

    # worker_factory + legitimate adapter + real TMSClient -> blocked before factory/builder!
    rc_factory = asyncio.run(
        run_worker_daemon(
            s,
            dispatcher=_LegitimateProviderAdapter(),
            tms_client=_tms_client(),
            worker_factory=factory_spy,
            register_signals=False,
        )
    )
    assert rc_factory == 1
    assert factory_spy.call_count == 0
    assert builder_spy.call_count == 0

    # Missing TMSClient -> blocked!
    rc_missing = asyncio.run(
        run_worker_daemon(
            s,
            dispatcher=_LegitimateProviderAdapter(),
            tms_client=None,
            register_signals=False,
        )
    )
    assert rc_missing == 1
    assert builder_spy.call_count == 0

    # Fake and NoOp dispatchers remain rejected!
    for bad in (None, LocalNoOpDispatcher(), FakeMessageDispatcher()):
        with pytest.raises(WorkerConfigurationError):
            resolve_worker_dispatcher(s, dispatcher=bad)


def test_dev_and_test_injection_and_cli_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Development/test build_background_worker + run_worker_daemon remain functional.
    worker = build_background_worker(
        settings=_settings(app_env="test"),
        session_factory=MagicMock(),
        tms_client=_tms_client(),
        ai_extractor=_fake_ai(),
        dispatcher=FakeMessageDispatcher(),
    )
    assert worker.shutdown_requested is False

    started = False

    def _dev_factory(**_kw):
        w = MagicMock()

        async def _run():
            nonlocal started
            started = True

        async def _wait():
            await asyncio.Event().wait()

        w.run_forever.side_effect = _run
        w.wait_for_shutdown.side_effect = _wait
        return w

    rc_dev = asyncio.run(
        run_worker_daemon(
            _settings(app_env="development"),
            session_factory=MagicMock(),
            worker_factory=_dev_factory,
            register_signals=False,
        )
    )
    assert rc_dev == 0
    assert started is True

    # CLI main() continues to exit non-zero without external integrations.
    for env_name in ("production", "staging", "development"):
        monkeypatch.setattr(
            "app.workers.__main__.get_settings",
            lambda _env=env_name: _settings(app_env=_env),
        )
        assert main() == 1
