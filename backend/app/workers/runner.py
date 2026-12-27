"""Bounded-concurrency PostgreSQL worker loop with crash resilience & graceful shutdown (Phase 3.4 + 4.7B)."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable
from uuid import UUID

from app.services.actions.reconciler import ActionReconciler
from app.services.outbox.service import TransactionalOutboxService
from app.workers.handlers import WorkerJobHandlers
from app.workers.queue import PostgresJobQueue, QueueHealthSnapshot

logger = logging.getLogger(__name__)

DEFAULT_ERROR_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_ERROR_BACKOFF_MAX_SECONDS = 30.0


def _default_jitter(delay: float) -> float:
    return delay * random.uniform(0.5, 1.0)


class BackgroundWorker:
    """Runs periodic recovery sweeps and bounded-concurrency job execution.

    Phase 4.7B crash resilience guarantees:
        - Transient DB/network exceptions inside ``run_recovery_sweeps()`` or
          ``run_once()`` never permanently kill ``run_forever()``.
        - Uses bounded exponential backoff with jitter, reset immediately on
          the next successful iteration, and interruptible by shutdown.
        - ``asyncio.CancelledError`` is ALWAYS propagated (never swallowed).
        - ``run_once()`` isolates unexpected handler failures via
          ``return_exceptions=True`` so sibling claimed jobs always finish.
    """

    def __init__(
        self,
        *,
        queue: PostgresJobQueue,
        handlers: WorkerJobHandlers,
        reconciler: ActionReconciler,
        outbox_service: TransactionalOutboxService,
        max_concurrency: int = 4,
        poll_interval_seconds: float = 1.0,
        error_backoff_base_seconds: float = DEFAULT_ERROR_BACKOFF_BASE_SECONDS,
        error_backoff_max_seconds: float = DEFAULT_ERROR_BACKOFF_MAX_SECONDS,
        jitter_fn: Callable[[float], float] | None = None,
        heartbeat_fn: Callable[[dict[str, int] | None], None] | None = None,
        heartbeat_interval_seconds: float = 30.0,
        cleanup_fn: Callable[[], dict[str, int]] | None = None,
        cleanup_interval_seconds: float = 300.0,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1.")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be > 0.")
        if error_backoff_base_seconds <= 0:
            raise ValueError("error_backoff_base_seconds must be > 0.")
        if error_backoff_max_seconds < error_backoff_base_seconds:
            raise ValueError("error_backoff_max_seconds must be >= error_backoff_base_seconds.")
        self._queue = queue
        self._handlers = handlers
        self._reconciler = reconciler
        self._outbox = outbox_service
        self._max_concurrency = max_concurrency
        self._poll_interval = float(poll_interval_seconds)
        self._error_backoff_base = float(error_backoff_base_seconds)
        self._error_backoff_max = float(error_backoff_max_seconds)
        self._jitter_fn = jitter_fn or _default_jitter
        self._heartbeat_fn = heartbeat_fn
        self._heartbeat_interval = max(1.0, float(heartbeat_interval_seconds))
        self._cleanup_fn = cleanup_fn
        self._cleanup_interval = max(1.0, float(cleanup_interval_seconds))
        self._last_heartbeat_mono = 0.0
        self._last_cleanup_mono = 0.0
        self._stop_event = asyncio.Event()
        self.consecutive_errors = 0

    @property
    def shutdown_requested(self) -> bool:
        return self._stop_event.is_set()

    def request_shutdown(self) -> None:
        """Signal the loop to stop claiming new work, drain in-flight jobs, and exit cleanly."""
        self._stop_event.set()

    async def wait_for_shutdown(self) -> None:
        """Wait until :meth:`request_shutdown` has been invoked (idempotent)."""
        await self._stop_event.wait()

    def _compute_error_backoff(self, error_count: int) -> float:
        exponent = max(0, error_count - 1)
        raw = min(self._error_backoff_max, self._error_backoff_base * (2 ** exponent))
        jittered = self._jitter_fn(raw)
        return max(0.0, min(self._error_backoff_max, float(jittered)))

    def health(self, *, tenant_id: UUID | None = None) -> QueueHealthSnapshot:
        return self._queue.health_snapshot(tenant_id=tenant_id)

    async def run_recovery_sweeps(self, *, tenant_id: UUID | None = None) -> dict[str, int]:
        """Recover expired job, action, and outbox leases without blind resends."""
        recovered_jobs = self._queue.recover_expired_jobs(tenant_id=tenant_id)
        recovered_actions = self._reconciler.recover_expired_in_progress(tenant_id=tenant_id)
        for rec_claim in recovered_actions:
            await self._reconciler.reconcile_claimed_action(rec_claim)
        recovered_outbox = self._outbox.recover_expired_dispatches(tenant_id=tenant_id)
        return {
            "recovered_jobs": recovered_jobs,
            "recovered_actions": len(recovered_actions),
            "recovered_outbox": len(recovered_outbox),
        }

    async def run_once(
        self,
        *,
        tenant_id: UUID | None = None,
        batch_size: int | None = None,
    ) -> int:
        """Claim and process one bounded batch of due jobs with per-job error isolation."""
        if self._stop_event.is_set():
            return 0
        limit = batch_size or self._max_concurrency
        claims = self._queue.claim_due_jobs(limit=limit, tenant_id=tenant_id)
        if not claims:
            return 0
        sem = asyncio.Semaphore(self._max_concurrency)

        async def _run_one(claim) -> None:
            async with sem:
                await self._handlers.handle(claim)

        results = await asyncio.gather(
            *(_run_one(c) for c in claims),
            return_exceptions=True,
        )
        cancelled: BaseException | None = None
        for idx, res in enumerate(results):
            if isinstance(res, asyncio.CancelledError):
                cancelled = res
            elif isinstance(res, BaseException):
                logger.error(
                    "Worker job raised uncaught exception; sibling jobs continued",
                    extra={
                        "context": {
                            "job_type": claims[idx].job_type,
                            "exception_type": type(res).__name__,
                        }
                    },
                )
        if cancelled is not None:
            raise cancelled
        return len(claims)

    async def _sleep_or_stop(self, timeout_seconds: float) -> None:
        if timeout_seconds <= 0:
            await asyncio.sleep(0)
            return
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=timeout_seconds)
        except TimeoutError:
            pass

    def _maybe_run_maintenance(self) -> None:
        """Run throttled heartbeat & bounded cleanup safely (never kills worker loop)."""
        mono = time.monotonic()
        cleanup_summary: dict[str, int] | None = None
        if self._cleanup_fn is not None and (
            self._last_cleanup_mono == 0.0
            or (mono - self._last_cleanup_mono) >= self._cleanup_interval
        ):
            self._last_cleanup_mono = mono
            try:
                cleanup_summary = self._cleanup_fn()
            except Exception as exc:
                logger.warning(
                    "Worker bounded cleanup failed; continuing loop",
                    extra={"context": {"exception_type": type(exc).__name__}},
                )

        if self._heartbeat_fn is not None and (
            cleanup_summary is not None
            or self._last_heartbeat_mono == 0.0
            or (mono - self._last_heartbeat_mono) >= self._heartbeat_interval
        ):
            self._last_heartbeat_mono = mono
            try:
                self._heartbeat_fn(cleanup_summary)
            except Exception as exc:
                logger.warning(
                    "Worker heartbeat update failed; continuing loop",
                    extra={"context": {"exception_type": type(exc).__name__}},
                )

    async def run_forever(self, *, tenant_id: UUID | None = None) -> None:
        """Continuously sweep and process jobs with bounded backoff until shutdown."""
        logger.info("Background worker started")
        try:
            while not self._stop_event.is_set():
                try:
                    self._maybe_run_maintenance()
                    await self.run_recovery_sweeps(tenant_id=tenant_id)
                    if self._stop_event.is_set():
                        break
                    processed = await self.run_once(tenant_id=tenant_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.consecutive_errors += 1
                    delay = self._compute_error_backoff(self.consecutive_errors)
                    logger.error(
                        "Worker iteration failed; backing off before retry",
                        extra={
                            "context": {
                                "exception_type": type(exc).__name__,
                                "consecutive_errors": self.consecutive_errors,
                                "backoff_seconds": round(delay, 3),
                            }
                        },
                    )
                    await self._sleep_or_stop(delay)
                    continue

                if self.consecutive_errors:
                    logger.info(
                        "Worker recovered after transient errors",
                        extra={"context": {"cleared_errors": self.consecutive_errors}},
                    )
                    self.consecutive_errors = 0

                if processed == 0 and not self._stop_event.is_set():
                    await self._sleep_or_stop(self._poll_interval)
        finally:
            logger.info("Background worker stopped cleanly")
