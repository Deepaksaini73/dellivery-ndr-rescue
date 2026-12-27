"""Deterministic isolated unit tests for Phase 1.2 TMS rate limiting and retry safety.

Covers all 19 required scenarios using mocked transports, fake monotonic clocks,
fake sleepers, and deterministic RNG — zero real waiting and zero live TMS calls.
All keys, payloads, and phone numbers are strictly synthetic.
"""

from __future__ import annotations

import asyncio
import json
import logging
from email.utils import formatdate

import httpx
import pytest

from app.core.logging import JsonLogFormatter
from app.services.tms import (
    DEFAULT_TMS_BASE_URL,
    KeyedRateLimiterRegistry,
    RateLimiterConfig,
    RetryPolicy,
    TMSAuthenticationError,
    TMSClient,
    TMSClientConfig,
    TMSClientError,
    TMSConfigurationError,
    TMSNotFoundError,
    TMSPermissionError,
    TMSRateLimitError,
    TMSServerError,
    TMSTimeoutError,
    compute_backoff_delay,
    parse_retry_after,
)

KEY_A = "syn-tms-key-alpha-001"
KEY_B = "syn-tms-key-beta-002"


class FakeClock:
    """Deterministic monotonic clock + sleeper tracking exact recorded waits."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def _cfg(
    api_key: str = KEY_A,
    *,
    max_requests: int = 26,
    window_seconds: float = 60.0,
    max_attempts: int = 4,
    base_backoff: float = 0.5,
    max_backoff: float = 15.0,
    max_deadline: float = 45.0,
    jitter_ratio: float = 0.5,
) -> TMSClientConfig:
    return TMSClientConfig(
        base_url=DEFAULT_TMS_BASE_URL,
        api_key=api_key,
        rate_limit=RateLimiterConfig(max_requests=max_requests, window_seconds=window_seconds),
        retry_policy=RetryPolicy(
            max_attempts=max_attempts,
            base_backoff_seconds=base_backoff,
            max_backoff_seconds=max_backoff,
            max_total_deadline_seconds=max_deadline,
            jitter_ratio=jitter_ratio,
        ),
    )


# 1. Requests below rate limit execute with zero wait.
def test_requests_below_rate_limit_do_not_wait() -> None:
    clock = FakeClock()
    registry = KeyedRateLimiterRegistry()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_requests=5, window_seconds=60.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=registry,
            clock=clock,
            sleeper=clock.sleep,
        ) as client:
            for _ in range(5):
                assert await client.request("GET", "/v1/ping") == {"ok": True}

    asyncio.run(run())
    assert clock.sleeps == []


# 2. Multiple TMSClient instances using the same API key share one limiter.
def test_multiple_clients_share_same_api_key_limiter() -> None:
    clock = FakeClock()
    registry = KeyedRateLimiterRegistry()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        cfg = _cfg(KEY_A, max_requests=2, window_seconds=60.0, max_deadline=120.0)
        c1 = TMSClient(
            cfg,
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=registry,
            clock=clock,
            sleeper=clock.sleep,
        )
        c2 = TMSClient(
            cfg,
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=registry,
            clock=clock,
            sleeper=clock.sleep,
        )
        try:
            await c1.request("GET", "/v1/one")
            clock.now += 10.0
            await c2.request("GET", "/v1/two")
            # Third request across c1+c2 must wait 50s until slot 1 expires.
            await c1.request("GET", "/v1/three")
        finally:
            await c1.aclose()
            await c2.aclose()

    asyncio.run(run())
    assert clock.sleeps == [pytest.approx(50.0)]


# 3. Different API keys use independent rate limits.
def test_different_api_keys_have_independent_limits() -> None:
    clock = FakeClock()
    registry = KeyedRateLimiterRegistry()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        c_a = TMSClient(
            _cfg(KEY_A, max_requests=1, window_seconds=60.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=registry,
            clock=clock,
            sleeper=clock.sleep,
        )
        c_b = TMSClient(
            _cfg(KEY_B, max_requests=1, window_seconds=60.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=registry,
            clock=clock,
            sleeper=clock.sleep,
        )
        try:
            await c_a.request("GET", "/v1/ping")
            await c_b.request("GET", "/v1/ping")
        finally:
            await c_a.aclose()
            await c_b.aclose()

    asyncio.run(run())
    assert clock.sleeps == []


# 4. Concurrent requests respect the rolling-window limit.
def test_concurrent_requests_never_exceed_limit() -> None:
    clock = FakeClock()
    registry = KeyedRateLimiterRegistry()
    request_times: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        request_times.append(clock.now)
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        cfg = _cfg(KEY_A, max_requests=3, window_seconds=60.0, max_deadline=300.0)
        async with TMSClient(
            cfg,
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=registry,
            clock=clock,
            sleeper=clock.sleep,
        ) as client:
            await asyncio.gather(*(client.request("GET", "/v1/ping") for _ in range(7)))

    asyncio.run(run())
    assert len(request_times) == 7
    # No rolling 60s window may contain more than 3 requests.
    for ts in request_times:
        in_window = [t for t in request_times if ts <= t < ts + 60.0]
        assert len(in_window) <= 3


# 5. 500 followed by success succeeds on retry.
def test_500_followed_by_success_retries_and_succeeds() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(500, text="flaky")
        return httpx.Response(200, json={"recovered": True})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=3, base_backoff=1.0, jitter_ratio=0.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
            rng=lambda: 1.0,
        ) as client:
            result = await client.request("GET", "/v1/flaky")
            assert result == {"recovered": True}

    asyncio.run(run())
    assert calls == 2
    assert clock.sleeps == [pytest.approx(1.0)]


# 6. Repeated 503 exhausts retry budget and preserves upstream status.
def test_repeated_503_exhausts_retry_budget() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, text="down")

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=3, base_backoff=0.5, jitter_ratio=0.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
            rng=lambda: 1.0,
        ) as client:
            with pytest.raises(TMSServerError) as exc_info:
                await client.request("GET", "/v1/down")
            assert exc_info.value.upstream_status == 503
            assert exc_info.value.attempts == 3

    asyncio.run(run())
    assert calls == 3
    assert clock.sleeps == [pytest.approx(0.5), pytest.approx(1.0)]


# 7. 429 with numeric Retry-After uses exact delay (and fails fast when > max_backoff).
def test_429_with_numeric_retry_after() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "4"})
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=3, max_backoff=15.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
        ) as client:
            assert await client.request("GET", "/v1/limited") == {"ok": True}

    asyncio.run(run())
    assert calls == 2
    assert clock.sleeps == [pytest.approx(4.0)]


def test_429_retry_after_exceeding_max_backoff_fails_fast_preserving_metadata() -> None:
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "60"})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=3, max_backoff=15.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
        ) as client:
            with pytest.raises(TMSRateLimitError) as exc_info:
                await client.request("GET", "/v1/limited")
            assert exc_info.value.upstream_status == 429
            assert exc_info.value.retry_after_seconds == pytest.approx(60.0)
            assert exc_info.value.attempts == 1

    asyncio.run(run())
    assert clock.sleeps == []


# 8. 429 with HTTP-date Retry-After parses accurately.
def test_429_with_http_date_retry_after() -> None:
    wall_now = 1_700_000_000.0
    http_date = formatdate(wall_now + 7.0, usegmt=True)
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": http_date})
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=2, max_backoff=15.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            wall_clock=lambda: wall_now,
            sleeper=clock.sleep,
        ) as client:
            assert await client.request("GET", "/v1/date-limited") == {"ok": True}

    asyncio.run(run())
    assert calls == 2
    assert clock.sleeps == [pytest.approx(7.0)]


# 9. Invalid Retry-After values fall back cleanly to exponential backoff.
@pytest.mark.parametrize("bad_header", ["invalid-date", "NaN", "inf", "-inf", "1e999", "-5", "   "])
def test_invalid_retry_after_returns_none_and_falls_back(bad_header: str) -> None:
    assert parse_retry_after(bad_header, now_wall=1_700_000_000.0) is None

    # Past HTTP-date clamps safely to 0.0.
    past_date = formatdate(1_699_999_900.0, usegmt=True)
    assert parse_retry_after(past_date, now_wall=1_700_000_000.0) == 0.0


# 10. Exponential backoff and jitter bounds.
def test_exponential_backoff_and_jitter_bounds() -> None:
    policy = RetryPolicy(
        max_attempts=5,
        base_backoff_seconds=1.0,
        max_backoff_seconds=5.0,
        jitter_ratio=0.5,
    )
    # rng=0.0 hits jitter floor (0.5x); rng=1.0 hits cap (1.0x).
    assert compute_backoff_delay(1, policy, rng=lambda: 0.0) == pytest.approx(0.5)
    assert compute_backoff_delay(1, policy, rng=lambda: 1.0) == pytest.approx(1.0)
    assert compute_backoff_delay(2, policy, rng=lambda: 0.0) == pytest.approx(1.0)
    assert compute_backoff_delay(2, policy, rng=lambda: 1.0) == pytest.approx(2.0)
    # Attempt 4 raw=8.0 -> capped at max_backoff_seconds=5.0.
    assert compute_backoff_delay(4, policy, rng=lambda: 1.0) == pytest.approx(5.0)
    assert compute_backoff_delay(4, policy, rng=lambda: 0.0) == pytest.approx(2.5)


# 11. Permanent 4xx errors are NEVER retried.
@pytest.mark.parametrize(
    ("status_code", "expected_exc"),
    [
        (400, TMSClientError),
        (401, TMSAuthenticationError),
        (403, TMSPermissionError),
        (404, TMSNotFoundError),
    ],
)
def test_no_retry_for_permanent_4xx(status_code: int, expected_exc: type[Exception]) -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, text="nope")

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=4),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
        ) as client:
            with pytest.raises(expected_exc) as exc_info:
                await client.request("GET", "/v1/perm")
            assert exc_info.value.attempts == 1  # type: ignore[attr-defined]

    asyncio.run(run())
    assert calls == 1
    assert clock.sleeps == []


# 12. GET retries on transient connection error and read timeout.
def test_get_retries_on_connect_error_and_read_timeout() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("transient dns")
        if calls == 2:
            raise httpx.ReadTimeout("slow read")
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=4, base_backoff=0.25, jitter_ratio=0.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
            rng=lambda: 1.0,
        ) as client:
            assert await client.request("GET", "/v1/read") == {"ok": True}

    asyncio.run(run())
    assert calls == 3


# 13. POST without retry_safe permission is NOT retried.
def test_post_without_retry_safe_is_not_retried() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, text="down")

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=4),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
        ) as client:
            with pytest.raises(TMSServerError):
                await client.request("POST", "/v1/write", json={"x": 1})
            # retry_safe=True WITHOUT idempotency_key must fail fast.
            with pytest.raises(TMSConfigurationError):
                await client.request("POST", "/v1/write", json={"x": 1}, retry_safe=True)

    asyncio.run(run())
    assert calls == 1
    assert clock.sleeps == []


# 14 & 15. POST with retry_safe + idempotency_key reuses exact key & identical payload.
def test_retry_safe_post_reuses_exact_idempotency_key_and_payload() -> None:
    clock = FakeClock()
    seen_keys: list[str] = []
    seen_bodies: list[bytes] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_keys.append(request.headers.get("Idempotency-Key", ""))
        seen_bodies.append(request.content)
        if calls < 3:
            return httpx.Response(503, text="flaky")
        return httpx.Response(200, json={"applied": True})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=4, base_backoff=0.25, jitter_ratio=0.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
            rng=lambda: 1.0,
        ) as client:
            payload = {"slot": "evening", "nested": {"flag": True}}
            result = await client.request(
                "POST",
                "/v1/write",
                json=payload,
                retry_safe=True,
                idempotency_key="idem-fixed-key-001",
            )
            assert result == {"applied": True}

    asyncio.run(run())
    assert calls == 3
    assert seen_keys == ["idem-fixed-key-001"] * 3
    assert len(set(seen_bodies)) == 1


# 16. No automatic retry after ambiguous write timeout even with retry_safe=True.
def test_post_does_not_auto_retry_after_ambiguous_read_timeout() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("lost response post-send")

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=4),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
        ) as client:
            with pytest.raises(TMSTimeoutError) as exc_info:
                await client.request(
                    "POST",
                    "/v1/write",
                    json={"slot": "morning"},
                    retry_safe=True,
                    idempotency_key="idem-ambig-001",
                )
            assert exc_info.value.ambiguous is True
            assert exc_info.value.attempts == 1

    asyncio.run(run())
    assert calls == 1
    assert clock.sleeps == []


# 17. Overall retry deadline stops further waiting/attempts.
def test_overall_deadline_stops_retry_wait() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, text="still down")

    async def run() -> None:
        cfg = _cfg(
            max_attempts=5,
            base_backoff=3.0,
            max_backoff=15.0,
            max_deadline=4.0,
            jitter_ratio=0.0,
        )
        async with TMSClient(
            cfg,
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
            rng=lambda: 1.0,
        ) as client:
            with pytest.raises(TMSServerError) as exc_info:
                await client.request("GET", "/v1/slow-fail")
            # Attempt 1 sleeps 3.0s (<=4.0s); attempt 2 wants 6.0s (>remaining 1.0s) -> stop!
            assert exc_info.value.attempts == 2

    asyncio.run(run())
    assert calls == 2
    assert clock.sleeps == [pytest.approx(3.0)]


# 18. Cancellation propagates cleanly during rate-limit waiting and retry backoff waiting.
def test_cancellation_propagates_during_rate_limit_and_retry_waits() -> None:
    entered_sleep = asyncio.Event()

    async def blocking_sleep(seconds: float) -> None:
        entered_sleep.set()
        await asyncio.sleep(10.0)

    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    async def run_rate_limit_cancel() -> None:
        nonlocal entered_sleep
        entered_sleep = asyncio.Event()
        clock = FakeClock()
        async with TMSClient(
            _cfg(max_requests=1, window_seconds=60.0, max_deadline=120.0),
            transport=httpx.MockTransport(ok_handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=blocking_sleep,
        ) as client:
            await client.request("GET", "/v1/first")
            task = asyncio.create_task(client.request("GET", "/v1/second"))
            await entered_sleep.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    async def run_retry_cancel() -> None:
        nonlocal entered_sleep
        entered_sleep = asyncio.Event()
        clock = FakeClock()
        async with TMSClient(
            _cfg(max_attempts=3, base_backoff=5.0),
            transport=httpx.MockTransport(fail_handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=blocking_sleep,
        ) as client:
            task = asyncio.create_task(client.request("GET", "/v1/retry-wait"))
            await entered_sleep.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run_rate_limit_cancel())
    asyncio.run(run_retry_cancel())


# 19. Logging never exposes API keys, key hashes, idempotency keys, PII, or request payloads.
def test_resilience_logging_never_exposes_secrets_pii_or_payloads(
    caplog: pytest.LogCaptureFixture,
) -> None:
    formatter = JsonLogFormatter()
    caplog.set_level(logging.INFO, logger="app.services.tms.client")
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="secret-upstream-err 9876543210")
        return httpx.Response(200, json={"customer_phone": "9876543210"})

    async def run() -> None:
        async with TMSClient(
            _cfg(max_attempts=3, base_backoff=0.1, jitter_ratio=0.0),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
            clock=clock,
            sleeper=clock.sleep,
            rng=lambda: 1.0,
        ) as client:
            await client.request(
                "POST",
                "/v1/write",
                params={"phone": "9876543210"},
                json={"address": "synthetic-secret-address"},
                retry_safe=True,
                idempotency_key="secret-idem-key-xyz",
            )

    asyncio.run(run())
    combined = "\n".join(formatter.format(r) for r in caplog.records)
    for forbidden in [
        KEY_A,
        "secret-idem-key-xyz",
        "secret-upstream-err",
        "synthetic-secret-address",
        "9876543210",
        "Bearer ",
    ]:
        assert forbidden not in combined
    assert any(json.loads(formatter.format(r))["context"]["outcome"] == "retry_scheduled" for r in caplog.records)
