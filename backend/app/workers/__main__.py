"""Standalone production worker daemon entrypoint: ``python -m app.workers`` (GAP-03).

Lifecycle & safety guarantees:
    - Loads and validates backend ``Settings`` before creating worker resources.
    - Never silently substitutes ``LocalNoOpDispatcher`` / ``FakeMessageDispatcher``
      in ``production`` or ``staging``: fails closed with non-zero exit status when
      no real message dispatcher adapter or tenant TMS credential resolver exists.
    - When all required dependencies are provided/configured, builds the real
      :class:`~app.workers.runner.BackgroundWorker` using existing application
      services via :func:`build_background_worker`.
    - Installs ``SIGTERM`` and ``SIGINT`` handlers (POSIX ``add_signal_handler`` with
      Windows ``signal.signal`` fallback) wired directly to
      ``worker.request_shutdown()`` (idempotent on repeated signals).
    - Bounded graceful shutdown: stops claiming new jobs, waits up to
      ``shutdown_timeout_seconds`` for in-flight work to finish, cancels remaining
      work cleanly if the drain timeout expires, propagates external
      ``asyncio.CancelledError``, and ALWAYS disposes the DB engine in ``finally``.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.logging import configure_logging
from app.db.session import dispose_engine_if_initialized, get_session_factory
from app.services.ai import AIExtractor
from app.services.outbox.service import (
    FakeMessageDispatcher,
    MessageDispatcher,
    TransactionalOutboxService,
)
from app.services.tms.client import TMSClient
from app.workers.handlers import LocalNoOpDispatcher, WorkerJobHandlers
from app.workers.queue import PostgresJobQueue
from app.workers.runner import BackgroundWorker

logger = logging.getLogger(__name__)

DEFAULT_SHUTDOWN_TIMEOUT_SECONDS = 30.0


class WorkerConfigurationError(RuntimeError):
    """Safe startup error raised when required worker dependencies are absent."""


_FORBIDDEN_PROD_DISPATCHERS: tuple[type[object], ...] = (
    LocalNoOpDispatcher,
    FakeMessageDispatcher,
)
_PROTECTED_ENVS: frozenset[str] = frozenset({"production", "staging"})


def resolve_worker_dispatcher(
    settings: Settings,
    *,
    dispatcher: MessageDispatcher | None = None,
) -> MessageDispatcher:
    """Validate/resolve the outbound message dispatcher or fail closed in prod/staging.

    Real WhatsApp/SMS integration (``GAP-04``) is deferred. Production and staging
    MUST reject ``None`` and explicitly refuse known test/no-op adapters
    (``LocalNoOpDispatcher``, ``FakeMessageDispatcher``), while allowing future
    legitimate providers implementing :class:`MessageDispatcher`.
    """
    if dispatcher is not None:
        if settings.app_env in _PROTECTED_ENVS and isinstance(
            dispatcher, _FORBIDDEN_PROD_DISPATCHERS
        ):
            raise WorkerConfigurationError(
                f"{type(dispatcher).__name__} is forbidden in staging and production."
            )
        return dispatcher

    if settings.app_env in _PROTECTED_ENVS:
        raise WorkerConfigurationError(
            "Production message dispatcher adapter is not configured (GAP-04). "
            "Refusing to start worker with a no-op/fake dispatcher."
        )
    logger.warning(
        "Starting worker with LocalNoOpDispatcher (non-production only)",
        extra={"context": {"environment": settings.app_env}},
    )
    return LocalNoOpDispatcher()


def validate_worker_settings(
    settings: Settings,
    *,
    dispatcher: MessageDispatcher | None = None,
) -> MessageDispatcher:
    """Validate mandatory runtime dependencies & dispatcher before launching the worker loop."""
    settings.validate_production_requirements()
    if not settings.database_url or not settings.database_url.strip():
        raise WorkerConfigurationError("DATABASE_URL is required to start the worker.")
    try:
        PIIEnvelopeCipher.from_settings(settings)
        PhoneHasher.from_settings(settings)
    except CryptoError as exc:
        raise WorkerConfigurationError("PII crypto settings are missing or invalid.") from exc
    return resolve_worker_dispatcher(settings, dispatcher=dispatcher)


def build_background_worker(
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
    tms_client: TMSClient,
    ai_extractor: AIExtractor,
    dispatcher: MessageDispatcher,
    model_name: str | None = None,
    max_concurrency: int = 4,
    poll_interval_seconds: float = 1.0,
) -> BackgroundWorker:
    """Construct the real ``BackgroundWorker`` graph from existing Phase 2–3 services.

    Raises:
        WorkerConfigurationError: Always raised in ``staging``/``production`` while
            ``GAP-05`` (per-tenant TMS credential vault resolver) remains unresolved,
            because :class:`TMSClientConfig` holds only a single API key.
    """
    if settings.app_env in _PROTECTED_ENVS:
        raise WorkerConfigurationError(
            "Per-tenant TMS credential resolver is not implemented (GAP-05). "
            "Refusing to build BackgroundWorker with a single TMSClient in staging/production."
        )
    from app.services.actions.executor import ActionExecutor
    from app.services.actions.reconciler import ActionReconciler
    from app.services.actions.revisions import ActionRevisionCreator
    from app.services.conversation import ConversationOrchestrator
    from app.services.rules.pincode import PincodePolicy
    from app.services.suppression.service import SuppressionService
    from app.services.tms.reads import TMSReadService
    from app.services.tms.writes import TMSWriteService

    cipher = PIIEnvelopeCipher.from_settings(settings)
    phone_hasher = PhoneHasher.from_settings(settings)
    queue = PostgresJobQueue(session_factory=session_factory)
    read_service = TMSReadService(tms_client)
    write_service = TMSWriteService(tms_client)
    pincode_policy = PincodePolicy(read_service)
    outbox = TransactionalOutboxService(
        session_factory=session_factory,
        cipher=cipher,
        phone_hasher=phone_hasher,
    )
    suppression = SuppressionService(
        session_factory=session_factory,
        cipher=cipher,
        phone_hasher=phone_hasher,
    )
    revision_creator = ActionRevisionCreator(
        cipher=cipher,
        phone_hasher=phone_hasher,
        pincode_policy=pincode_policy,
    )
    executor = ActionExecutor(
        session_factory=session_factory,
        tms_client=tms_client,
        write_service=write_service,
        cipher=cipher,
        phone_hasher=phone_hasher,
        pincode_policy=pincode_policy,
    )
    reconciler = ActionReconciler(
        session_factory=session_factory,
        read_service=read_service,
    )
    orchestrator = ConversationOrchestrator(
        session_factory=session_factory,
        cipher=cipher,
        phone_hasher=phone_hasher,
        ai_extractor=ai_extractor,
        model_name=model_name or settings.gemini_model or "unconfigured",
        suppression_service=suppression,
        outbox_service=outbox,
        revision_creator=revision_creator,
        action_executor=executor,
        pincode_policy=pincode_policy,
    )
    handlers = WorkerJobHandlers(
        session_factory=session_factory,
        queue=queue,
        cipher=cipher,
        phone_hasher=phone_hasher,
        orchestrator=orchestrator,
        outbox_service=outbox,
        action_executor=executor,
        action_reconciler=reconciler,
        dispatcher=dispatcher,
    )
    import os
    import socket
    from datetime import datetime, timezone
    from app.services.ops.cleanup import run_bounded_cleanup
    from app.services.ops.heartbeat import upsert_worker_heartbeat
    from app.services.ops.telemetry import ops_telemetry

    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    started_at = datetime.now(timezone.utc)

    def _cleanup_cb() -> dict[str, int]:
        try:
            return run_bounded_cleanup(
                session_factory,
                batch_size=settings.cleanup_batch_size,
                session_grace_hours=settings.session_cleanup_grace_hours,
                eval_key_retention_hours=settings.eval_key_retention_hours,
            ).as_summary_dict()
        except Exception:
            ops_telemetry.record_cleanup_failure()
            raise

    def _heartbeat_cb(cleanup_summary: dict[str, int] | None) -> None:
        upsert_worker_heartbeat(
            session_factory,
            worker_id=worker_id,
            environment=settings.app_env,
            started_at=started_at,
            cleanup_summary=cleanup_summary,
        )

    return BackgroundWorker(
        queue=queue,
        handlers=handlers,
        reconciler=reconciler,
        outbox_service=outbox,
        max_concurrency=max_concurrency,
        poll_interval_seconds=poll_interval_seconds,
        heartbeat_fn=_heartbeat_cb,
        heartbeat_interval_seconds=settings.worker_heartbeat_interval_seconds,
        cleanup_fn=_cleanup_cb,
        cleanup_interval_seconds=settings.cleanup_interval_seconds,
    )


def install_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    on_shutdown: Callable[[], None],
) -> None:
    """Register SIGTERM/SIGINT handlers portably across POSIX and Windows.

    Repeated signals are safe because ``on_shutdown`` calls the idempotent
    ``worker.request_shutdown()``.
    """
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, on_shutdown)
        except NotImplementedError:
            # Windows ProactorEventLoop does not support add_signal_handler.
            def _win_handler(_signum: int, _frame: Any, _cb: Callable[[], None] = on_shutdown) -> None:
                loop.call_soon_threadsafe(_cb)

            signal.signal(sig, _win_handler)


async def run_worker_daemon(
    settings: Settings | None = None,
    *,
    session_factory: sessionmaker[Session] | None = None,
    dispatcher: MessageDispatcher | None = None,
    tms_client: TMSClient | None = None,
    ai_extractor: AIExtractor | None = None,
    worker_factory: Callable[..., BackgroundWorker] | None = None,
    shutdown_timeout_seconds: float = DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
    register_signals: bool = True,
    dispose_fn: Callable[[], None] = dispose_engine_if_initialized,
) -> int:
    """Validate config, build ``BackgroundWorker``, wire signals, drain, and dispose DB.

    Returns:
        ``0`` on clean exit / graceful drain.
        ``1`` on configuration block, unimplemented prod dependency (``GAP-04``/``GAP-05``),
        worker runtime exception, or forced cancellation after shutdown drain timeout.
    """
    if shutdown_timeout_seconds <= 0:
        raise ValueError("shutdown_timeout_seconds must be > 0.")

    resolved = settings or get_settings()
    configure_logging(resolved.log_level)

    try:
        resolved_dispatcher = validate_worker_settings(resolved, dispatcher=dispatcher)
    except (WorkerConfigurationError, ValueError) as exc:
        logger.error(
            "Worker startup aborted due to invalid configuration",
            extra={"context": {"exception_type": type(exc).__name__}},
        )
        return 1

    # worker_factory is strictly a test/development injection seam and cannot
    # be used to bypass production or staging dependency requirements.
    if resolved.app_env in _PROTECTED_ENVS and worker_factory is not None:
        logger.error(
            "Worker startup aborted: worker_factory injection is forbidden in staging/production",
            extra={"context": {"environment": resolved.app_env}},
        )
        return 1

    # GAP-05: TMSClientConfig holds a single API key and no per-tenant TMS
    # credential vault resolver exists yet. Passing a non-null TMSClient does NOT
    # prove tenant-aware credential resolution, so staging/production MUST fail
    # closed unconditionally before constructing any session factory or worker.
    if resolved.app_env in _PROTECTED_ENVS:
        logger.error(
            "Worker startup aborted: per-tenant TMS credential resolver is not implemented (GAP-05)",
            extra={"context": {"environment": resolved.app_env}},
        )
        dispose_fn()
        return 1

    # Fail closed in dev/test when no TMS client is supplied and no worker_factory is injected.
    if worker_factory is None and tms_client is None:
        logger.error(
            "Worker startup aborted: TMS client dependency is missing",
            extra={"context": {"environment": resolved.app_env}},
        )
        dispose_fn()
        return 1

    # Fail closed if AI extractor is required and unconfigured.
    resolved_ai = ai_extractor
    if worker_factory is None and resolved_ai is None:
        if resolved.ai_enabled and (not resolved.gemini_api_key or not resolved.gemini_model):
            logger.error(
                "Worker startup aborted: AI extractor settings are missing",
                extra={"context": {"environment": resolved.app_env}},
            )
            dispose_fn()
            return 1
        from app.services.ai import create_ai_extractor

        resolved_ai = create_ai_extractor(resolved)

    worker_task: asyncio.Task[None] | None = None
    shutdown_wait_task: asyncio.Task[None] | None = None
    try:
        resolved_sf = session_factory or get_session_factory()
        if worker_factory is not None:
            worker = worker_factory(
                settings=resolved,
                session_factory=resolved_sf,
                dispatcher=resolved_dispatcher,
                tms_client=tms_client,
                ai_extractor=resolved_ai,
            )
        else:
            assert tms_client is not None and resolved_ai is not None
            worker = build_background_worker(
                settings=resolved,
                session_factory=resolved_sf,
                tms_client=tms_client,
                ai_extractor=resolved_ai,
                dispatcher=resolved_dispatcher,
            )

        if register_signals:
            loop = asyncio.get_running_loop()
            install_signal_handlers(loop, worker.request_shutdown)

        worker_task = asyncio.create_task(worker.run_forever())
        shutdown_wait_task = asyncio.create_task(worker.wait_for_shutdown())

        done, _pending = await asyncio.wait(
            {worker_task, shutdown_wait_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        if worker_task in done:
            # Worker exited on its own (either clean stop or exception).
            shutdown_wait_task.cancel()
            await asyncio.gather(shutdown_wait_task, return_exceptions=True)
            await worker_task
            return 0

        # Shutdown requested: stop new claims & drain in-flight jobs within bounded timeout.
        logger.info(
            "Worker shutdown requested; draining in-flight jobs",
            extra={"context": {"shutdown_timeout_seconds": shutdown_timeout_seconds}},
        )
        try:
            await asyncio.wait_for(asyncio.shield(worker_task), timeout=shutdown_timeout_seconds)
            return 0
        except TimeoutError:
            logger.error(
                "Worker drain timeout expired; cancelling remaining work",
                extra={"context": {"shutdown_timeout_seconds": shutdown_timeout_seconds}},
            )
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)
            return 1
    except asyncio.CancelledError:
        if worker_task is not None and not worker_task.done():
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)
        raise
    except Exception as exc:
        logger.error(
            "Worker daemon exited with unhandled error",
            extra={"context": {"exception_type": type(exc).__name__}},
        )
        return 1
    finally:
        if shutdown_wait_task is not None and not shutdown_wait_task.done():
            shutdown_wait_task.cancel()
            await asyncio.gather(shutdown_wait_task, return_exceptions=True)
        dispose_fn()


def main() -> int:
    try:
        return asyncio.run(run_worker_daemon())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())