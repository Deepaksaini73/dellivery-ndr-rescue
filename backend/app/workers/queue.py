"""Durable PostgreSQL job queue primitives using ``FOR UPDATE SKIP LOCKED`` (Phase 3.4).

Reuses the existing ``background_jobs`` table (zero migrations, zero Redis).
Concurrency safety:
    - Claims atomically transition ``PENDING -> RUNNING`` with ``locked_at = now``
      and ``attempts += 1``.
    - Completion/retry/failure updates are fenced on ``locked_at == claim.locked_at``
      so a stalled worker whose expired lease was reclaimed cannot overwrite a
      newer worker's outcome.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.models.action import ActionRequest
from app.models.enums import ActionStatus, BackgroundJobStatus
from app.models.ops import BackgroundJob

DEFAULT_JOB_LEASE_SECONDS = 120.0
DEFAULT_BASE_BACKOFF_SECONDS = 15.0
DEFAULT_MAX_BACKOFF_SECONDS = 300.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobClaim(BaseModel):
    """Detached job snapshot carried outside DB transactions during execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    tenant_id: UUID
    conversation_id: UUID | None
    job_type: str
    dedup_key: str
    payload_json: dict[str, Any] = Field(repr=False)
    attempts: int
    max_attempts: int
    locked_at: datetime


class JobFinishStatus(StrEnum):
    DONE = "DONE"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    STALE_FENCED = "STALE_FENCED"


class QueueHealthSnapshot(BaseModel):
    """PII-free operational visibility into queue & UNKNOWN action counts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pending_jobs: int
    running_jobs: int
    failed_jobs: int
    cancelled_jobs: int
    unknown_actions: int
    captured_at: datetime


class PostgresJobQueue:
    """PostgreSQL-backed durable job queue with lease recovery & fencing."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        lease_seconds: float = DEFAULT_JOB_LEASE_SECONDS,
        base_backoff_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
        max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be > 0.")
        self._session_factory = session_factory
        self._lease_seconds = float(lease_seconds)
        self._base_backoff = float(base_backoff_seconds)
        self._max_backoff = float(max_backoff_seconds)
        self._utc_clock = utc_clock or _utcnow

    def _compute_backoff(self, attempts: int) -> float:
        exponent = max(0, attempts - 1)
        return float(min(self._max_backoff, self._base_backoff * (2 ** exponent)))

    def enqueue_in_session(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        conversation_id: UUID | None,
        job_type: str,
        dedup_key: str,
        payload_json: dict[str, Any],
        run_at: datetime | None = None,
        max_attempts: int = 5,
    ) -> UUID | None:
        """Insert a durable job inside the caller's existing transaction (no nested session/commit).

        Uses PostgreSQL ``ON CONFLICT DO NOTHING`` against the active partial unique index
        ``(tenant_id, dedup_key) WHERE status IN ('PENDING', 'RUNNING')``.
        Returns the created ``BackgroundJob.id``, or ``None`` if an active duplicate exists.
        """
        now = self._utc_clock()
        job_id = session.execute(
            pg_insert(BackgroundJob)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                job_type=job_type,
                dedup_key=dedup_key,
                payload_json=payload_json,
                status=BackgroundJobStatus.PENDING.value,
                run_at=run_at or now,
                attempts=0,
                max_attempts=max_attempts,
                created_at=now,
            )
            .on_conflict_do_nothing(
                index_elements=["tenant_id", "dedup_key"],
                index_where=text("status IN ('PENDING', 'RUNNING')"),
            )
            .returning(BackgroundJob.id)
        ).scalar_one_or_none()
        return job_id

    def enqueue(
        self,
        *,
        tenant_id: UUID,
        conversation_id: UUID | None,
        job_type: str,
        dedup_key: str,
        payload_json: dict[str, Any],
        run_at: datetime | None = None,
        max_attempts: int = 5,
    ) -> UUID | None:
        """Persist a durable job idempotently (returns ``None`` if active dedup exists)."""
        with self._session_factory() as session:
            with session.begin():
                return self.enqueue_in_session(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    job_type=job_type,
                    dedup_key=dedup_key,
                    payload_json=payload_json,
                    run_at=run_at,
                    max_attempts=max_attempts,
                )

    def claim_due_jobs(
        self,
        *,
        limit: int = 10,
        tenant_id: UUID | None = None,
        job_types: tuple[str, ...] | None = None,
    ) -> list[JobClaim]:
        """Atomically claim due PENDING jobs using ``FOR UPDATE SKIP LOCKED``."""
        now = self._utc_clock()
        claims: list[JobClaim] = []
        with self._session_factory() as session:
            with session.begin():
                stmt = (
                    select(BackgroundJob)
                    .where(
                        BackgroundJob.status == BackgroundJobStatus.PENDING.value,
                        BackgroundJob.run_at <= now,
                        BackgroundJob.attempts < BackgroundJob.max_attempts,
                    )
                    .order_by(BackgroundJob.run_at.asc(), BackgroundJob.created_at.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                if tenant_id is not None:
                    stmt = stmt.where(BackgroundJob.tenant_id == tenant_id)
                if job_types is not None:
                    stmt = stmt.where(BackgroundJob.job_type.in_(job_types))

                rows = list(session.execute(stmt).scalars())
                for row in rows:
                    row.status = BackgroundJobStatus.RUNNING.value
                    row.locked_at = now
                    row.attempts = row.attempts + 1
                    claims.append(
                        JobClaim(
                            id=row.id,
                            tenant_id=row.tenant_id,
                            conversation_id=row.conversation_id,
                            job_type=row.job_type,
                            dedup_key=row.dedup_key,
                            payload_json=dict(row.payload_json),
                            attempts=row.attempts,
                            max_attempts=row.max_attempts,
                            locked_at=now,
                        )
                    )
                session.flush()
        return claims

    def mark_done(self, claim: JobClaim) -> JobFinishStatus:
        """Mark job DONE if caller still owns its ``locked_at`` claim."""
        with self._session_factory() as session:
            with session.begin():
                row = session.execute(
                    select(BackgroundJob)
                    .where(BackgroundJob.tenant_id == claim.tenant_id, BackgroundJob.id == claim.id)
                    .with_for_update()
                ).scalar_one_or_none()
                if (
                    row is None
                    or row.status != BackgroundJobStatus.RUNNING.value
                    or row.locked_at != claim.locked_at
                ):
                    return JobFinishStatus.STALE_FENCED
                row.status = BackgroundJobStatus.DONE.value
                row.locked_at = None
                row.last_error = None
                session.flush()
                return JobFinishStatus.DONE

    def mark_cancelled(self, claim: JobClaim, *, reason_code: str) -> JobFinishStatus:
        with self._session_factory() as session:
            with session.begin():
                row = session.execute(
                    select(BackgroundJob)
                    .where(BackgroundJob.tenant_id == claim.tenant_id, BackgroundJob.id == claim.id)
                    .with_for_update()
                ).scalar_one_or_none()
                if (
                    row is None
                    or row.status != BackgroundJobStatus.RUNNING.value
                    or row.locked_at != claim.locked_at
                ):
                    return JobFinishStatus.STALE_FENCED
                row.status = BackgroundJobStatus.CANCELLED.value
                row.locked_at = None
                row.last_error = reason_code[:128]
                session.flush()
                return JobFinishStatus.CANCELLED

    def mark_retry_or_fail(
        self,
        claim: JobClaim,
        *,
        error_code: str,
        terminal: bool = False,
    ) -> JobFinishStatus:
        """Schedule bounded retry backoff or transition to terminal FAILED."""
        now = self._utc_clock()
        safe_err = (error_code or "job_error")[:128]
        with self._session_factory() as session:
            with session.begin():
                row = session.execute(
                    select(BackgroundJob)
                    .where(BackgroundJob.tenant_id == claim.tenant_id, BackgroundJob.id == claim.id)
                    .with_for_update()
                ).scalar_one_or_none()
                if (
                    row is None
                    or row.status != BackgroundJobStatus.RUNNING.value
                    or row.locked_at != claim.locked_at
                ):
                    return JobFinishStatus.STALE_FENCED
                row.locked_at = None
                row.last_error = safe_err
                if terminal or row.attempts >= row.max_attempts:
                    row.status = BackgroundJobStatus.FAILED.value
                    session.flush()
                    return JobFinishStatus.FAILED
                backoff_s = self._compute_backoff(row.attempts)
                row.status = BackgroundJobStatus.PENDING.value
                row.run_at = now + timedelta(seconds=backoff_s)
                session.flush()
                return JobFinishStatus.RETRY_SCHEDULED

    def recover_expired_jobs(
        self,
        *,
        tenant_id: UUID | None = None,
        limit: int = 20,
    ) -> int:
        """Reclaim abandoned RUNNING jobs whose lease expired (SKIP LOCKED)."""
        now = self._utc_clock()
        cutoff = now - timedelta(seconds=self._lease_seconds)
        recovered = 0
        with self._session_factory() as session:
            with session.begin():
                stmt = (
                    select(BackgroundJob)
                    .where(
                        BackgroundJob.status == BackgroundJobStatus.RUNNING.value,
                        BackgroundJob.locked_at.is_not(None),
                        BackgroundJob.locked_at < cutoff,
                    )
                    .order_by(BackgroundJob.locked_at.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                if tenant_id is not None:
                    stmt = stmt.where(BackgroundJob.tenant_id == tenant_id)
                for row in session.execute(stmt).scalars():
                    row.locked_at = None
                    if row.attempts >= row.max_attempts:
                        row.status = BackgroundJobStatus.FAILED.value
                        row.last_error = "expired_lease_max_attempts"
                    else:
                        row.status = BackgroundJobStatus.PENDING.value
                        row.run_at = now
                        row.last_error = "expired_lease_requeued"
                    recovered += 1
                session.flush()
        return recovered

    def health_snapshot(self, *, tenant_id: UUID | None = None) -> QueueHealthSnapshot:
        """Return safe PII-free operational counts for queue & UNKNOWN actions."""
        now = self._utc_clock()
        with self._session_factory() as session:
            def _count_jobs(status_val: str) -> int:
                q = select(func.count(BackgroundJob.id)).where(BackgroundJob.status == status_val)
                if tenant_id is not None:
                    q = q.where(BackgroundJob.tenant_id == tenant_id)
                return int(session.execute(q).scalar() or 0)

            uq = select(func.count(ActionRequest.id)).where(
                ActionRequest.status == ActionStatus.UNKNOWN.value
            )
            if tenant_id is not None:
                uq = uq.where(ActionRequest.tenant_id == tenant_id)
            return QueueHealthSnapshot(
                pending_jobs=_count_jobs(BackgroundJobStatus.PENDING.value),
                running_jobs=_count_jobs(BackgroundJobStatus.RUNNING.value),
                failed_jobs=_count_jobs(BackgroundJobStatus.FAILED.value),
                cancelled_jobs=_count_jobs(BackgroundJobStatus.CANCELLED.value),
                unknown_actions=int(session.execute(uq).scalar() or 0),
                captured_at=now,
            )

    def find_orphaned_ready_operator_messages(
        self,
        *,
        tenant_id: UUID,
        limit: int = 100,
    ) -> list[UUID]:
        """Read-only diagnostic: locate legacy READY_TO_DISPATCH messages lacking any dispatch job.

        Does NOT automatically enqueue or resend messages so external sends can never be
        duplicated blindly. Operators/ops must inspect before choosing explicit repair.
        """
        from sqlalchemy import String, cast, exists

        from app.models.conversation import Message
        from app.models.enums import DispatchStatus, MessagePurpose

        with self._session_factory() as session:
            has_job = exists().where(
                BackgroundJob.tenant_id == Message.tenant_id,
                BackgroundJob.dedup_key == ("dispatch_outbox:" + cast(Message.id, String)),
            )
            return list(
                session.execute(
                    select(Message.id)
                    .where(
                        Message.tenant_id == tenant_id,
                        Message.message_purpose == MessagePurpose.HUMAN_REPLY.value,
                        Message.dispatch_status == DispatchStatus.READY_TO_DISPATCH.value,
                        ~has_job,
                    )
                    .order_by(Message.created_at.asc())
                    .limit(limit)
                ).scalars()
            )
