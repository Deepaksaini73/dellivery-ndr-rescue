"""Persistent multi-worker heartbeat & PII-free observability snapshot queries (GAP-08 / GAP-14)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.models.action import ActionRequest
from app.models.conversation import Message
from app.models.enums import ActionStatus, BackgroundJobStatus, DispatchStatus
from app.models.ops import BackgroundJob, WorkerHeartbeat
from app.services.ops.telemetry import ops_telemetry


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class HeartbeatStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    worker_count: int
    worker_heartbeat_fresh: bool | None
    worker_heartbeat_age_seconds: float | None
    latest_heartbeat_at: datetime | None


class OpsObservabilitySnapshot(BaseModel):
    """PII-free operational snapshot combining durable DB counts & process telemetry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    queue_depth: int
    oldest_pending_job_age_seconds: float | None
    job_status_counts: dict[str, int]
    dead_letter_jobs: int
    unknown_actions: int
    unknown_dispatches: int
    worker_heartbeat: HeartbeatStatus
    tms_errors: int
    tms_429_responses: int
    tms_5xx_responses: int
    gemini_errors: int
    gemini_fallbacks: int
    stop_processing_failures: int
    cleanup_runs: int
    cleanup_failures: int
    cleanup_deleted_sessions: int
    cleanup_cleared_eval_keys: int
    cleanup_deleted_rate_limit_buckets: int
    last_cleanup_at: datetime | None
    last_cleanup_summary: dict[str, int] | None
    captured_at: datetime


def upsert_worker_heartbeat(
    session_factory: sessionmaker[Session],
    *,
    worker_id: str,
    environment: str,
    started_at: datetime,
    now: datetime | None = None,
    cleanup_summary: dict[str, int] | None = None,
) -> None:
    """Persist one worker's heartbeat atomically (supports multiple concurrent workers)."""
    ts = now or _utcnow()
    values: dict[str, Any] = {
        "worker_id": worker_id.strip()[:128],
        "environment": environment.strip()[:32],
        "last_heartbeat_at": ts,
        "started_at": started_at,
        "updated_at": ts,
    }
    update_set: dict[str, Any] = {
        "environment": values["environment"],
        "last_heartbeat_at": ts,
        "updated_at": ts,
    }
    if cleanup_summary is not None:
        safe_summary = {k: int(v) for k, v in cleanup_summary.items() if isinstance(v, int)}
        values["last_cleanup_at"] = ts
        values["last_cleanup_summary"] = safe_summary
        update_set["last_cleanup_at"] = ts
        update_set["last_cleanup_summary"] = safe_summary

    with session_factory() as session:
        with session.begin():
            stmt = pg_insert(WorkerHeartbeat).values(**values)
            stmt = stmt.on_conflict_do_update(
                index_elements=["worker_id"],
                set_=update_set,
            )
            session.execute(stmt)


def get_worker_heartbeat_status(
    session: Session,
    *,
    stale_after_seconds: int = 120,
    now: datetime | None = None,
) -> HeartbeatStatus:
    """Return honest heartbeat freshness across all recorded workers (never fabricated)."""
    ts = now or _utcnow()
    worker_count = int(
        session.execute(select(func.count(WorkerHeartbeat.worker_id))).scalar_one() or 0
    )
    if worker_count == 0:
        return HeartbeatStatus(
            worker_count=0,
            worker_heartbeat_fresh=None,
            worker_heartbeat_age_seconds=None,
            latest_heartbeat_at=None,
        )
    latest: datetime | None = session.execute(
        select(func.max(WorkerHeartbeat.last_heartbeat_at))
    ).scalar_one()
    if latest is None:
        return HeartbeatStatus(
            worker_count=worker_count,
            worker_heartbeat_fresh=None,
            worker_heartbeat_age_seconds=None,
            latest_heartbeat_at=None,
        )
    age = max(0.0, (ts - latest).total_seconds())
    return HeartbeatStatus(
        worker_count=worker_count,
        worker_heartbeat_fresh=(age <= float(stale_after_seconds)),
        worker_heartbeat_age_seconds=round(age, 2),
        latest_heartbeat_at=latest,
    )


def snapshot_observability(
    session_factory: sessionmaker[Session],
    *,
    tenant_id: UUID,
    stale_after_seconds: int = 120,
    now: datetime | None = None,
) -> OpsObservabilitySnapshot:
    """Compute a tenant-scoped, PII-free operational observability snapshot."""
    ts = now or _utcnow()
    with session_factory() as session:
        status_rows = session.execute(
            select(BackgroundJob.status, func.count(BackgroundJob.id))
            .where(BackgroundJob.tenant_id == tenant_id)
            .group_by(BackgroundJob.status)
        ).all()
        job_counts = {s.value: 0 for s in BackgroundJobStatus}
        for st, cnt in status_rows:
            job_counts[str(st)] = int(cnt)

        oldest_pending: datetime | None = session.execute(
            select(func.min(BackgroundJob.run_at)).where(
                BackgroundJob.tenant_id == tenant_id,
                BackgroundJob.status == BackgroundJobStatus.PENDING.value,
            )
        ).scalar_one()
        oldest_age = (
            round(max(0.0, (ts - oldest_pending).total_seconds()), 2)
            if oldest_pending is not None
            else None
        )

        unknown_actions = int(
            session.execute(
                select(func.count(ActionRequest.id)).where(
                    ActionRequest.tenant_id == tenant_id,
                    ActionRequest.status == ActionStatus.UNKNOWN.value,
                )
            ).scalar_one()
            or 0
        )
        unknown_dispatches = int(
            session.execute(
                select(func.count(Message.id)).where(
                    Message.tenant_id == tenant_id,
                    Message.dispatch_status == DispatchStatus.UNKNOWN_DISPATCH.value,
                )
            ).scalar_one()
            or 0
        )

        hb = get_worker_heartbeat_status(
            session, stale_after_seconds=stale_after_seconds, now=ts
        )
        last_cleanup_row = session.execute(
            select(WorkerHeartbeat.last_cleanup_at, WorkerHeartbeat.last_cleanup_summary)
            .where(WorkerHeartbeat.last_cleanup_at.is_not(None))
            .order_by(WorkerHeartbeat.last_cleanup_at.desc())
            .limit(1)
        ).one_or_none()

    counters = ops_telemetry.snapshot()
    return OpsObservabilitySnapshot(
        queue_depth=job_counts.get(BackgroundJobStatus.PENDING.value, 0)
        + job_counts.get(BackgroundJobStatus.RUNNING.value, 0),
        oldest_pending_job_age_seconds=oldest_age,
        job_status_counts=job_counts,
        dead_letter_jobs=job_counts.get(BackgroundJobStatus.FAILED.value, 0),
        unknown_actions=unknown_actions,
        unknown_dispatches=unknown_dispatches,
        worker_heartbeat=hb,
        tms_errors=counters.tms_errors,
        tms_429_responses=counters.tms_429_responses,
        tms_5xx_responses=counters.tms_5xx_responses,
        gemini_errors=counters.gemini_errors,
        gemini_fallbacks=counters.gemini_fallbacks,
        stop_processing_failures=counters.stop_processing_failures,
        cleanup_runs=counters.cleanup_runs,
        cleanup_failures=counters.cleanup_failures,
        cleanup_deleted_sessions=counters.cleanup_deleted_sessions,
        cleanup_cleared_eval_keys=counters.cleanup_cleared_eval_keys,
        cleanup_deleted_rate_limit_buckets=counters.cleanup_deleted_rate_limit_buckets,
        last_cleanup_at=last_cleanup_row[0] if last_cleanup_row else None,
        last_cleanup_summary=(
            {str(k): int(v) for k, v in last_cleanup_row[1].items() if isinstance(v, int)}
            if last_cleanup_row and isinstance(last_cleanup_row[1], dict)
            else None
        ),
        captured_at=ts,
    )
