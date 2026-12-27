"""Process-local rolling-window async rate limiter per TMS API key.

Coordination scope:
    - Coordinates across ALL ``TMSClient`` instances using the same API key
      within ONE Python application process (and per active asyncio event loop).
    - Does NOT coordinate across separate OS processes or deployed replicas
      (e.g. separate ``api`` and ``worker`` containers). Cross-process limiting
      without Redis requires a database-backed lease/bucket table (deferred).

Security note:
    - API keys are mapped to salted process-local HMAC-SHA256 digests used
      strictly as in-memory dict keys. Neither raw API keys nor their hashes
      are ever logged or attached to exceptions.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import math
import os
import time
from collections import deque
from collections.abc import Awaitable, Callable
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_MAX_REQUESTS = 26
DEFAULT_WINDOW_SECONDS = 60.0

_PROCESS_HMAC_KEY = os.urandom(32)


class RateLimiterConfig(BaseModel):
    """Configuration for rolling-window rate limiting per TMS API key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_requests: int = Field(default=DEFAULT_MAX_REQUESTS, ge=1)
    window_seconds: float = Field(default=DEFAULT_WINDOW_SECONDS)

    @field_validator("window_seconds")
    @classmethod
    def validate_window_seconds(cls, value: float) -> float:
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("window_seconds must be finite and greater than zero")
        return value


def _internal_bucket_id(api_key: str) -> bytes:
    """Derive a non-reversible, process-local bucket key (never logged)."""
    return hmac.new(_PROCESS_HMAC_KEY, api_key.encode("utf-8"), hashlib.sha256).digest()


class RollingWindowRateLimiter:
    """Async rolling-window rate limiter safe for concurrent tasks on one loop."""

    def __init__(
        self,
        config: RateLimiterConfig,
        *,
        clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._config = config
        self._clock = clock or time.monotonic
        self._sleeper = sleeper or asyncio.sleep
        self._timestamps: deque[float] = deque()
        # Keep one asyncio.Lock per event loop so repeated asyncio.run() calls work cleanly.
        self._locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            WeakKeyDictionary()
        )

    @property
    def config(self) -> RateLimiterConfig:
        return self._config

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    def _prune(self, now: float) -> None:
        window = self._config.window_seconds
        while self._timestamps and (now - self._timestamps[0]) >= window:
            self._timestamps.popleft()

    async def acquire(self, *, deadline: float | None = None) -> bool:
        """Reserve a single request slot, sleeping asynchronously when saturated.

        Returns ``True`` when a slot is reserved, or ``False`` if waiting would
        exceed ``deadline`` (without modifying the window timestamps).
        Propagates ``asyncio.CancelledError`` cleanly if cancelled while waiting.
        """
        lock = self._get_lock()
        while True:
            async with lock:
                now = self._clock()
                self._prune(now)
                if len(self._timestamps) < self._config.max_requests:
                    self._timestamps.append(now)
                    return True
                wait_seconds = self._config.window_seconds - (now - self._timestamps[0])
                if wait_seconds < 0.0:
                    wait_seconds = 0.0
                if deadline is not None and (now + wait_seconds) > deadline:
                    return False

            # Sleep outside the lock so cancellation and other keys/tasks stay responsive.
            await self._sleeper(wait_seconds)


class KeyedRateLimiterRegistry:
    """Process-local registry sharing one limiter per distinct API key."""

    def __init__(self) -> None:
        self._limiters: dict[tuple[bytes, int, float], RollingWindowRateLimiter] = {}

    def get_limiter(
        self,
        api_key: str,
        config: RateLimiterConfig,
        *,
        clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
    ) -> RollingWindowRateLimiter:
        bucket_key = (
            _internal_bucket_id(api_key),
            config.max_requests,
            config.window_seconds,
        )
        limiter = self._limiters.get(bucket_key)
        if limiter is None:
            limiter = RollingWindowRateLimiter(config, clock=clock, sleeper=sleeper)
            self._limiters[bucket_key] = limiter
        return limiter


_DEFAULT_REGISTRY = KeyedRateLimiterRegistry()


def get_default_rate_limiter_registry() -> KeyedRateLimiterRegistry:
    """Return the process-wide shared rate limiter registry."""
    return _DEFAULT_REGISTRY
