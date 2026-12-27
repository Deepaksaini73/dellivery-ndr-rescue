"""Phase 4.7B-R2 security regression tests: fake dispatcher & worker_factory bypass closure."""

from __future__ import annotations

import asyncio
import base64
from unittest.mock import MagicMock

import pytest

from app.core.config import Settings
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
    main,
    resolve_worker_dispatcher,
    run_worker_daemon,
    validate_worker_settings,
)
from app.workers.handlers import LocalNoOpDispatcher

_KEY_B64 = base64.urlsafe_b64encode(bytes([9]) * 32).decode("ascii")
_PEPPER = "r2-test-pepper-at-least-32-characters"
_AUTH_SECRET = "r2-auth-secret-at-least-32-characters"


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
            api_key="synthetic-r2-test-key",
            retry_policy=RetryPolicy(max_attempts=1),
        )
    )


class _LegitimateProviderAdapter:
    """Minimal non-fake test double implementing the MessageDispatcher protocol."""

    async def send(self, request: OutboundDispatchRequest) -> DispatchResult:
        return DispatchResult(
            outcome=DispatchOutcomeKind.ACCEPTED,
            external_dispatch_id="provider-ext-1",
            delivery_receipt_confirmed=False,
        )


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_task_a_rejects_fake_noop_and_none_dispatchers_in_protected_envs(env_name: str) -> None:
    s = _settings(app_env=env_name)

    for bad_dispatcher in (None, LocalNoOpDispatcher(), FakeMessageDispatcher()):
        with pytest.raises(WorkerConfigurationError):
            resolve_worker_dispatcher(s, dispatcher=bad_dispatcher)
        with pytest.raises(WorkerConfigurationError):
            validate_worker_settings(s, dispatcher=bad_dispatcher)

    # A future legitimate adapter implementing MessageDispatcher is NOT rejected.
    legit = _LegitimateProviderAdapter()
    assert resolve_worker_dispatcher(s, dispatcher=legit) is legit


@pytest.mark.parametrize("env_name", ["development", "test"])
def test_task_a_allows_test_adapters_in_dev_and_test(env_name: str) -> None:
    s = _settings(app_env=env_name)
    fake = FakeMessageDispatcher()
    noop = LocalNoOpDispatcher()
    assert resolve_worker_dispatcher(s, dispatcher=fake) is fake
    assert resolve_worker_dispatcher(s, dispatcher=noop) is noop
    assert isinstance(resolve_worker_dispatcher(s, dispatcher=None), LocalNoOpDispatcher)


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_task_a_fake_dispatcher_with_tms_client_cannot_start_worker(env_name: str) -> None:
    s = _settings(app_env=env_name)
    fake = FakeMessageDispatcher()
    factory = MagicMock(side_effect=AssertionError("worker_factory must never run"))
    session_factory = MagicMock(side_effect=AssertionError("session_factory must never run"))

    rc = asyncio.run(
        run_worker_daemon(
            s,
            session_factory=session_factory,
            dispatcher=fake,
            tms_client=_tms_client(),
            worker_factory=factory,
            register_signals=False,
        )
    )
    assert rc == 1
    assert factory.call_count == 0
    assert session_factory.call_count == 0
    assert fake.calls == []


@pytest.mark.parametrize("env_name", ["staging", "production"])
def test_task_b_worker_factory_cannot_bypass_missing_tms_or_env_guard(env_name: str) -> None:
    s = _settings(app_env=env_name)
    factory_called = False
    worker_started = False

    def _spy_factory(**_kw):
        nonlocal factory_called, worker_started
        factory_called = True
        w = MagicMock()

        async def _run():
            nonlocal worker_started
            worker_started = True

        w.run_forever.side_effect = _run
        return w

    # Case 1: valid custom adapter + missing TMS client + worker_factory -> blocked, never called!
    rc_missing_tms = asyncio.run(
        run_worker_daemon(
            s,
            session_factory=MagicMock(),
            dispatcher=_LegitimateProviderAdapter(),
            tms_client=None,
            worker_factory=_spy_factory,
            register_signals=False,
        )
    )
    assert rc_missing_tms == 1
    assert factory_called is False
    assert worker_started is False

    # Case 2: valid custom adapter + real TMS client + worker_factory -> STILL blocked in prod/staging!
    rc_with_tms = asyncio.run(
        run_worker_daemon(
            s,
            session_factory=MagicMock(),
            dispatcher=_LegitimateProviderAdapter(),
            tms_client=_tms_client(),
            worker_factory=_spy_factory,
            register_signals=False,
        )
    )
    assert rc_with_tms == 1
    assert factory_called is False
    assert worker_started is False


def test_task_b_test_and_dev_dependency_injection_still_works() -> None:
    started = False
    disposed = []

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

    rc = asyncio.run(
        run_worker_daemon(
            _settings(app_env="test"),
            session_factory=MagicMock(),
            dispatcher=FakeMessageDispatcher(),
            tms_client=None,
            worker_factory=_dev_factory,
            register_signals=False,
            dispose_fn=lambda: disposed.append(True),
        )
    )
    assert rc == 0
    assert started is True
    assert disposed == [True]


def test_task_c_cli_main_exits_nonzero_without_external_adapters(monkeypatch) -> None:
    from app.core.config import get_settings

    for env_name in ("production", "staging", "development"):
        monkeypatch.setattr(
            "app.workers.__main__.get_settings",
            lambda _env=env_name: _settings(app_env=_env),
        )
        get_settings.cache_clear()
        rc = main()
        assert rc == 1
