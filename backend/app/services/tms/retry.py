"""Bounded retry policy, Retry-After parsing, backoff/jitter, and write-safety rules."""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable
from datetime import timezone
from email.utils import parsedate_to_datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SAFE_RETRY_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})
DEFAULT_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


class RetryPolicy(BaseModel):
    """Configurable bounded retry policy for TMS requests."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_attempts: int = Field(default=4, ge=1, le=10)
    base_backoff_seconds: float = Field(default=0.5)
    max_backoff_seconds: float = Field(default=15.0)
    max_total_deadline_seconds: float = Field(default=45.0)
    jitter_ratio: float = Field(default=0.5, ge=0.0, le=1.0)
    retryable_status_codes: frozenset[int] = DEFAULT_RETRYABLE_STATUS_CODES

    @field_validator("base_backoff_seconds", "max_backoff_seconds", "max_total_deadline_seconds")
    @classmethod
    def validate_positive_finite(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("duration values must be finite and greater than zero")
        return value

    @model_validator(mode="after")
    def validate_backoff_order(self) -> RetryPolicy:
        if self.max_backoff_seconds < self.base_backoff_seconds:
            raise ValueError("max_backoff_seconds must be >= base_backoff_seconds")
        return self


def parse_retry_after(
    header_value: str | None,
    *,
    now_wall: float | None = None,
) -> float | None:
    """Parse ``Retry-After`` as finite non-negative seconds or HTTP-date format."""
    if not header_value:
        return None
    stripped = header_value.strip()
    if not stripped:
        return None

    # 1. Numeric delay-seconds form.
    try:
        seconds = float(stripped)
    except ValueError:
        seconds = None
    else:
        if not math.isfinite(seconds) or seconds < 0.0:
            return None
        return seconds

    # 2. HTTP-date form (RFC 9110 / IMF-fixdate).
    try:
        target = parsedate_to_datetime(stripped)
    except (TypeError, ValueError, IndexError):
        return None
    if target is None:
        return None
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    else:
        target = target.astimezone(timezone.utc)

    current_ts = time.time() if now_wall is None else now_wall
    delta = target.timestamp() - current_ts
    if not math.isfinite(delta):
        return None
    return max(0.0, delta)


def compute_backoff_delay(
    attempt_number: int,
    policy: RetryPolicy,
    *,
    rng: Callable[[], float] = random.random,
) -> float:
    """Compute capped exponential backoff with bounded jitter for ``attempt_number`` (>=1)."""
    exponent = max(0, attempt_number - 1)
    capped_exp = min(policy.max_backoff_seconds, policy.base_backoff_seconds * (2 ** exponent))
    jitter_floor = 1.0 - policy.jitter_ratio
    sample = rng()
    if not math.isfinite(sample):
        sample = 1.0
    sample = min(1.0, max(0.0, sample))
    delay = capped_exp * (jitter_floor + sample * policy.jitter_ratio)
    return min(policy.max_backoff_seconds, max(0.0, delay))


def is_naturally_safe_method(method: str) -> bool:
    """Return True only for safe read HTTP methods (GET, HEAD, OPTIONS)."""
    return method.strip().upper() in SAFE_RETRY_METHODS
