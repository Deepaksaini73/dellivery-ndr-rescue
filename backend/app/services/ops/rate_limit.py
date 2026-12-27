"""Shared PostgreSQL fixed-window rate limiter (GAP-10; zero Redis, zero raw PII/IP storage)."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_rate_limit_key(namespace: str, identifier: str) -> str:
    """Return an opaque SHA-256 bucket key so raw IPs/emails are never stored in DB."""
    raw = f"{namespace.strip().lower()}:{identifier.strip().lower()}".encode("utf-8")
    return f"{namespace.strip().lower()}:{hashlib.sha256(raw).hexdigest()}"


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    hit_count: int
    limit: int
    retry_after_seconds: int


def check_and_increment_rate_limit(
    session: Session,
    *,
    bucket_key: str,
    limit: int,
    window_seconds: int,
    now: datetime | None = None,
) -> RateLimitDecision:
    """Atomically increment a fixed-window counter inside PostgreSQL.

    Concurrent-safe across multiple API processes/replicas using a single
    ``INSERT ... ON CONFLICT (bucket_key) DO UPDATE`` statement.
    Resets the window transparently once ``expires_at <= now``.
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")
    if window_seconds < 1:
        raise ValueError("window_seconds must be >= 1")

    ts = now or _utcnow()
    new_expires = ts + timedelta(seconds=window_seconds)

    row = session.execute(
        text(
            """
            INSERT INTO rate_limit_buckets (bucket_key, window_started_at, hit_count, expires_at)
            VALUES (:bucket_key, :now_ts, 1, :new_expires)
            ON CONFLICT (bucket_key) DO UPDATE SET
                window_started_at = CASE
                    WHEN rate_limit_buckets.expires_at <= :now_ts THEN :now_ts
                    ELSE rate_limit_buckets.window_started_at
                END,
                hit_count = CASE
                    WHEN rate_limit_buckets.expires_at <= :now_ts THEN 1
                    ELSE rate_limit_buckets.hit_count + 1
                END,
                expires_at = CASE
                    WHEN rate_limit_buckets.expires_at <= :now_ts THEN :new_expires
                    ELSE rate_limit_buckets.expires_at
                END
            RETURNING hit_count, expires_at
            """
        ),
        {
            "bucket_key": bucket_key,
            "now_ts": ts,
            "new_expires": new_expires,
        },
    ).one()

    hit_count = int(row[0])
    expires_at: datetime = row[1]
    remaining = max(1, math.ceil((expires_at - ts).total_seconds()))
    return RateLimitDecision(
        allowed=(hit_count <= limit),
        hit_count=hit_count,
        limit=limit,
        retry_after_seconds=0 if hit_count <= limit else remaining,
    )
