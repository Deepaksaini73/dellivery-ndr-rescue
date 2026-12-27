"""Phase 4.7B-R1 tests: real worker daemon lifecycle, signal wiring, drain timeout, and PG18 timeouts."""

from __future__ import annotations

import asyncio
import base64
import os
import signal
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.db.session import build_engine_kwargs
from app.services.outbox.service import DispatchOutcomeKind, DispatchResult, FakeMessageDispatcher
from app.workers.__main__ import (
    WorkerConfigurationError,
    build_background_worker,
    install_signal_handlers,
    resolve_worker_dispatcher,
    run_worker_daemon,
)
from app.workers.handlers import LocalNoOpDispatcher
from app.workers.queue import JobClaim
from app.workers.runner import BackgroundWorker

_KEY_B64 = base64.urlsafe_b64encode(bytes([7]) * 32).decode("ascii")
_PEPPER = "r1-test-pepper-at-least-32-characters"
_AUTH_SECRET = "r1-auth-secret-at-least-32-characters"
_NOW = datetime(2026, 12, 26, 15, 0, 0, tzinfo=timezone.utc)


def _settings(app_env: str = "development", **overrides) -> Settings:
    base = dict(
        app_env=app_env,
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/ndr",
        pii_encryption_key=_KEY_B64,
        pii_encryption_key_version="v1",
        phone_hmac_pepper=_PEPPER,
        phone_hmac_pepper_version="v1",
        operator_auth_secret=_AUTH_SECRET,
        cors_origins="http://localhost:3000",
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def test_build_background_worker_constructs_real_graph() -> None:
    from app.services.ai import AIExtractionResponse, AIProviderOutcome, FakeAIExtractor
    from app.services.tms.client import TMSClient
    from app.services.tms.config import DEFAULT_TMS_BASE_URL, TMSClientConfig
    from app.services.tms.retry import RetryPolicy

    s = _settings(app_env="test")
    sf = MagicMock()
    tms_client = TMSClient(
        TMSClientConfig(
            base_url=DEFAULT_TMS_BASE_URL,
            api_key="synthetic-test-key",
            retry_policy=RetryPolicy(max_attempts=1),
        )
    )
    ai_extractor = FakeAIExtractor(
        [AIExtractionResponse(outcome=AIProviderOutcome.PROVIDER_ERROR, error_code="stub")]
    )
    dispatcher = FakeMessageDispatcher()

    worker = build_background_worker(
        settings=s,
        session_factory=sf,
        tms_client=tms_client,
        ai_extractor=ai_extractor,
        dispatcher=dispatcher,
        max_concurrency=2,
        poll_interval_seconds=0.5,
    )
    assert isinstance(worker, BackgroundWorker)
    assert worker.shutdown_requested is False
    assert worker._max_concurrency == 2
    assert worker._handlers._dispatcher is dispatcher


def test_resolve_dispatcher_rejects_noop_and_none_in_prod_staging() -> None:
    class _StubProviderAdapter:
        async def send(self, request):
            return DispatchResult(outcome=DispatchOutcomeKind.ACCEPTED)

    for env_name in ("staging", "production"):
        s = _settings(app_env=env_name)
        with pytest.raises(WorkerConfigurationError):
            resolve_worker_dispatcher(s, dispatcher=None)
        with pytest.raises(WorkerConfigurationError):
            resolve_worker_dispatcher(s, dispatcher=LocalNoOpDispatcher())
        with pytest.raises(WorkerConfigurationError):
            resolve_worker_dispatcher(s, dispatcher=FakeMessageDispatcher())

    # Production with non-fake dispatcher still fails closed if TMS client missing (GAP-05).
    prod_s = _settings(app_env="production")
    disposed = []
    rc = asyncio.run(
        run_worker_daemon(
            prod_s,
            dispatcher=_StubProviderAdapter(),
            tms_client=None,
            register_signals=False,
            dispose_fn=lambda: disposed.append(True),
        )
    )
    assert rc == 1
    assert disposed == [True]


def test_install_signal_handlers_wires_sigterm_and_sigint_idempotently(monkeypatch) -> None:
    registered: dict[int, object] = {}

    class _FakeLoop:
        def add_signal_handler(self, sig, callback):
            registered[int(sig)] = callback

        def call_soon_threadsafe(self, callback):
            callback()

    mock_worker = MagicMock()
    install_signal_handlers(_FakeLoop(), mock_worker.request_shutdown)  # type: ignore[arg-type]

    assert int(signal.SIGTERM) in registered
    assert int(signal.SIGINT) in registered
    # Repeated SIGTERM and SIGINT are completely safe and call request_shutdown() directly.
    registered[int(signal.SIGTERM)]()  # type: ignore[operator]
    registered[int(signal.SIGTERM)]()  # type: ignore[operator]
    registered[int(signal.SIGINT)]()  # type: ignore[operator]
    assert mock_worker.request_shutdown.call_count == 3


def test_worker_daemon_runs_worker_drains_in_flight_and_stops_new_claims() -> None:
    async def _run() -> None:
        in_flight_started = asyncio.Event()
        release_in_flight = asyncio.Event()
        claim_calls = 0
        disposed = []
        created_workers: list[BackgroundWorker] = []

        q = MagicMock()
        rec = MagicMock()
        outbox = MagicMock()
        handlers = MagicMock()

        job = JobClaim(
            id="00000000-0000-0000-0000-000000000001",
            tenant_id="00000000-0000-0000-0000-000000000002",
            conversation_id=None,
            job_type="OK_JOB",
            dedup_key="drain-1",
            payload_json={},
            attempts=1,
            max_attempts=3,
            locked_at=_NOW,
        )

        def _claim(**_kw):
            nonlocal claim_calls
            claim_calls += 1
            return [job] if claim_calls == 1 else []

        async def _handle(_claim):
            in_flight_started.set()
            await release_in_flight.wait()

        q.recover_expired_jobs.return_value = 0
        q.claim_due_jobs.side_effect = _claim
        rec.recover_expired_in_progress.return_value = []
        outbox.recover_expired_dispatches.return_value = []
        handlers.handle.side_effect = _handle

        def _factory(**_kw):
            w = BackgroundWorker(
                queue=q,
                handlers=handlers,
                reconciler=rec,
                outbox_service=outbox,
                poll_interval_seconds=0.05,
            )
            created_workers.append(w)
            return w

        daemon_task = asyncio.create_task(
            run_worker_daemon(
                _settings(app_env="development"),
                session_factory=MagicMock(),
                worker_factory=_factory,
                shutdown_timeout_seconds=2.0,
                register_signals=False,
                dispose_fn=lambda: disposed.append(True),
            )
        )
        await asyncio.wait_for(in_flight_started.wait(), timeout=2.0)
        assert len(created_workers) == 1
        # Repeated shutdown signals while in-flight job is running.
        created_workers[0].request_shutdown()
        created_workers[0].request_shutdown()
        await asyncio.sleep(0.05)
        assert not daemon_task.done()  # still draining in-flight job!
        assert claim_calls == 1  # zero new claims after shutdown requested!
        release_in_flight.set()
        rc = await asyncio.wait_for(daemon_task, timeout=2.0)
        assert rc == 0
        assert claim_calls == 1
        assert disposed == [True]

    asyncio.run(_run())


def test_worker_daemon_enforces_drain_timeout_and_disposes_on_error_and_cancel() -> None:
    async def _run() -> None:
        # 1. Drain timeout cancels stuck in-flight work, returns 1, and disposes engine.
        started = asyncio.Event()
        disposed_timeout = []
        holder: list[BackgroundWorker] = []

        q = MagicMock()
        rec = MagicMock()
        outbox = MagicMock()
        handlers = MagicMock()
        job = JobClaim(
            id="00000000-0000-0000-0000-000000000010",
            tenant_id="00000000-0000-0000-0000-000000000011",
            conversation_id=None,
            job_type="STUCK_JOB",
            dedup_key="stuck-1",
            payload_json={},
            attempts=1,
            max_attempts=3,
            locked_at=_NOW,
        )
        q.recover_expired_jobs.return_value = 0
        q.claim_due_jobs.return_value = [job]
        rec.recover_expired_in_progress.return_value = []
        outbox.recover_expired_dispatches.return_value = []

        async def _stuck(_claim):
            started.set()
            await asyncio.sleep(10.0)

        handlers.handle.side_effect = _stuck

        def _stuck_factory(**_kw):
            w = BackgroundWorker(
                queue=q, handlers=handlers, reconciler=rec, outbox_service=outbox, poll_interval_seconds=0.05
            )
            holder.append(w)
            return w

        t = asyncio.create_task(
            run_worker_daemon(
                _settings(app_env="development"),
                session_factory=MagicMock(),
                worker_factory=_stuck_factory,
                shutdown_timeout_seconds=0.1,
                register_signals=False,
                dispose_fn=lambda: disposed_timeout.append(True),
            )
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        holder[0].request_shutdown()
        rc = await asyncio.wait_for(t, timeout=2.0)
        assert rc == 1
        assert disposed_timeout == [True]

        # 2. Unhandled worker exception returns 1 AND still disposes engine.
        disposed_err = []

        def _boom_factory(**_kw):
            w = MagicMock(spec=BackgroundWorker)

            async def _boom():
                raise RuntimeError("fatal_worker_bug")

            async def _wait():
                await asyncio.Event().wait()

            w.run_forever.side_effect = _boom
            w.wait_for_shutdown.side_effect = _wait
            return w

        rc_err = await run_worker_daemon(
            _settings(app_env="development"),
            session_factory=MagicMock(),
            worker_factory=_boom_factory,
            register_signals=False,
            dispose_fn=lambda: disposed_err.append(True),
        )
        assert rc_err == 1
        assert disposed_err == [True]

        # 3. External CancelledError propagates AND still disposes engine.
        disposed_cancel = []
        entered = asyncio.Event()

        def _cancel_factory(**_kw):
            w = MagicMock(spec=BackgroundWorker)

            async def _wait_forever():
                entered.set()
                await asyncio.Event().wait()

            async def _wait_stop():
                await asyncio.Event().wait()

            w.run_forever.side_effect = _wait_forever
            w.wait_for_shutdown.side_effect = _wait_stop
            return w

        ct = asyncio.create_task(
            run_worker_daemon(
                _settings(app_env="development"),
                session_factory=MagicMock(),
                worker_factory=_cancel_factory,
                register_signals=False,
                dispose_fn=lambda: disposed_cancel.append(True),
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        ct.cancel()
        with pytest.raises(asyncio.CancelledError):
            await ct
        assert disposed_cancel == [True]

    asyncio.run(_run())


def test_direct_pg18_statement_timeout_enforced() -> None:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required for live PostgreSQL statement_timeout check.")
    s = _settings(
        app_env="test",
        db_statement_timeout_ms=100,
        db_use_transaction_pooler=False,
    )
    engine = create_engine(url, **build_engine_kwargs(url, s))
    try:
        with engine.connect() as conn:
            with pytest.raises(OperationalError) as exc_info:
                conn.execute(text("SELECT pg_sleep(1.0)"))
            assert "statement timeout" in str(exc_info.value).lower()
    finally:
        engine.dispose()
