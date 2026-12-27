"""Bounded, idempotent cleanup for expired sessions, eval keys, and rate-limit buckets (GAP-10).

Safety invariants:
    - NEVER deletes ``audit_logs`` or ``shipment_timeline``.
    - NEVER deletes ``conversations`` or analytics records (only nulls expired ``eval_tms_key_enc``).
    - Every write is strictly bounded by ``LIMIT :batch_size`` so cleanup never causes lock storms.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.models.conversation import Conversation
from app.models.operator import OperatorSession
from app.models.ops import RateLimitBucket
from app.services.ops.telemetry import ops_telemetry

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class CleanupResult:
    deleted_sessions: int = 0
    cleared_eval_keys: int = 0
    deleted_rate_limit_buckets: int = 0

    def as_summary_dict(self) -> dict[str, int]:
        return asdict(self)


def run_bounded_cleanup(
    session_factory: sessionmaker[Session],
    *,
    batch_size: int = 500,
    session_grace_hours: int = 24,
    eval_key_retention_hours: int = 24,
    now: datetime | None = None,
) -> CleanupResult:
    """Execute one bounded, idempotent cleanup pass across expired operational records."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    ts = now or _utcnow()
    session_cutoff = ts - timedelta(hours=max(0, session_grace_hours))
    eval_cutoff = ts - timedelta(hours=max(0, eval_key_retention_hours))

    with session_factory() as session:
        with session.begin():
            # 1. Expired or long-revoked operator_sessions (bounded delete).
            expired_sess_ids = (
                session.execute(
                    select(OperatorSession.id)
                    .where(
                        or_(
                            OperatorSession.expires_at < session_cutoff,
                            OperatorSession.revoked_at < session_cutoff,
                        )
                    )
                    .order_by(OperatorSession.expires_at.asc())
                    .limit(batch_size)
                )
                .scalars()
                .all()
            )
            deleted_sessions = 0
            if expired_sess_ids:
                deleted_sessions = int(
                    session.execute(
                        text("DELETE FROM operator_sessions WHERE id = ANY(:ids)"),
                        {"ids": list(expired_sess_ids)},
                    ).rowcount
                    or 0
                )

            # 2. Eligible expired eval_tms_key_enc (preserve conversation & metrics rows!).
            eval_conv_ids = (
                session.execute(
                    select(Conversation.id)
                    .where(
                        Conversation.is_eval.is_(True),
                        Conversation.eval_tms_key_enc.is_not(None),
                        func.coalesce(Conversation.resolved_at, Conversation.started_at) < eval_cutoff,
                    )
                    .order_by(Conversation.started_at.asc())
                    .limit(batch_size)
                )
                .scalars()
                .all()
            )
            cleared_eval_keys = 0
            if eval_conv_ids:
                cleared_eval_keys = int(
                    session.execute(
                        text(
                            "UPDATE conversations SET eval_tms_key_enc = NULL "
                            "WHERE id = ANY(:ids) AND is_eval = true"
                        ),
                        {"ids": list(eval_conv_ids)},
                    ).rowcount
                    or 0
                )

            # 3. Expired rate-limit buckets (bounded delete).
            expired_bucket_keys = (
                session.execute(
                    select(RateLimitBucket.bucket_key)
                    .where(RateLimitBucket.expires_at < ts)
                    .order_by(RateLimitBucket.expires_at.asc())
                    .limit(batch_size)
                )
                .scalars()
                .all()
            )
            deleted_buckets = 0
            if expired_bucket_keys:
                deleted_buckets = int(
                    session.execute(
                        text("DELETE FROM rate_limit_buckets WHERE bucket_key = ANY(:keys)"),
                        {"keys": list(expired_bucket_keys)},
                    ).rowcount
                    or 0
                )

    result = CleanupResult(
        deleted_sessions=deleted_sessions,
        cleared_eval_keys=cleared_eval_keys,
        deleted_rate_limit_buckets=deleted_buckets,
    )
    ops_telemetry.record_cleanup_result(
        deleted_sessions=deleted_sessions,
        cleared_eval_keys=cleared_eval_keys,
        deleted_buckets=deleted_buckets,
    )
    logger.info(
        "Bounded operational cleanup completed",
        extra={"context": result.as_summary_dict()},
    )
    return result
