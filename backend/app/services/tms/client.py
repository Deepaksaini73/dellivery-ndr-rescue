"""Asynchronous HTTP client for the Dellivery TMS API (Phase 1.2 resilience layer).

Capabilities:
    - Bearer-token authentication with strict path/header/redirect guards.
    - Configurable connect, read, and total wall-clock request timeouts.
    - Process-local rolling-window rate limiting per API key (default 26 req / 60s).
    - Bounded retry engine with exponential backoff + jitter and Retry-After support
      (numeric seconds and HTTP-date).
    - Explicit write-safety policy: non-idempotent methods are NOT retried unless
      ``retry_safe=True`` and an ``Idempotency-Key`` is supplied; ambiguous post-send
      timeouts are NOT retried automatically unless explicitly allowed.
    - Zero-secret, zero-PII operational logging and idempotent lifecycle cleanup.

Out of scope in Phase 1.2 (deferred to Phase 1.3+):
    - Cross-process / distributed rate limiting (requires DB table or external store).
    - Domain methods (NDR polling, shipments, reattempt, address, prepaid, RTO, opt-out).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from app.services.ops.telemetry import ops_telemetry
from app.services.tms.config import TMSClientConfig
from app.services.tms.exceptions import (
    TMSAuthenticationError,
    TMSClientError,
    TMSConfigurationError,
    TMSConnectionError,
    TMSError,
    TMSNotFoundError,
    TMSPermissionError,
    TMSRateLimitError,
    TMSResponseError,
    TMSServerError,
    TMSTimeoutError,
)
from app.services.tms.rate_limiter import (
    KeyedRateLimiterRegistry,
    get_default_rate_limiter_registry,
)
from app.services.tms.retry import (
    compute_backoff_delay,
    is_naturally_safe_method,
    parse_retry_after,
)

logger = logging.getLogger(__name__)


def _parse_retry_after(header_value: str | None, *, now_wall: float | None = None) -> float | None:
    """Backwards-compatible alias delegating to :func:`parse_retry_after`."""
    return parse_retry_after(header_value, now_wall=now_wall)


def _sanitize_path(path: str) -> str:
    """Validate that ``path`` is a safe relative path with no query/fragment/traversal."""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        raise TMSConfigurationError("TMS request path must not contain control characters.")
    cleaned = path.strip()
    if not cleaned:
        raise TMSConfigurationError("TMS request path must not be empty.")
    if "\\" in cleaned:
        raise TMSConfigurationError("TMS request path must not contain backslashes.")
    if "?" in cleaned or "#" in cleaned:
        raise TMSConfigurationError(
            "TMS request path must not contain query strings or fragments; use params."
        )
    parsed = urlsplit(cleaned)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        # Prevent bearer token exfiltration to an arbitrary absolute or protocol-relative URL.
        raise TMSConfigurationError("TMS request path must be relative to base_url.")
    decoded = unquote(parsed.path)
    if "\\" in decoded or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in decoded):
        raise TMSConfigurationError("TMS request path contains unsafe encoded characters.")
    if ".." in decoded.split("/"):
        raise TMSConfigurationError("TMS request path must not contain traversal segments.")
    return parsed.path if parsed.path.startswith("/") else f"/{parsed.path}"


_ALLOWED_SHIPMENT_ACTIONS: frozenset[str] = frozenset(
    {"reattempt", "address", "payment-mode", "rto", "opt-out"}
)
_STATIC_LOG_PATHS: frozenset[str] = frozenset(
    {"/v1/ndr", "/v1/webhooks", "/v1/sandbox/tenants", "/v1/sandbox/ndr"}
)


def _redact_path_for_log(path: str) -> str:
    """Map concrete request paths to static route templates before logging.

    Prevents raw AWBs, pincodes, or unknown dynamic identifiers from appearing
    in ``app.services.tms.client`` logs while preserving route observability.
    """
    if path in _STATIC_LOG_PATHS:
        return path
    parts = path.strip("/").split("/")
    if len(parts) == 3 and parts[0] == "v1" and parts[1] == "pincodes":
        return "/v1/pincodes/{pincode}"
    if len(parts) == 3 and parts[0] == "v1" and parts[1] == "shipments":
        return "/v1/shipments/{awb}"
    if len(parts) == 4 and parts[0] == "v1" and parts[1] == "shipments":
        action = parts[3] if parts[3] in _ALLOWED_SHIPMENT_ACTIONS else "{action}"
        return f"/v1/shipments/{{awb}}/{action}"
    return "/[redacted]"


def _sanitize_headers(extra_headers: dict[str, str] | None) -> dict[str, str]:
    """Reject attempts to override the client's Authorization header."""
    if not extra_headers:
        return {}
    sanitized: dict[str, str] = {}
    for key, value in extra_headers.items():
        if key.lower() == "authorization":
            raise TMSConfigurationError("Authorization header cannot be overridden per request.")
        sanitized[key] = value
    return sanitized


def _resolve_idempotency_key(
    headers: dict[str, str],
    idempotency_key: str | None,
) -> str | None:
    """Resolve and validate any Idempotency-Key across parameter and headers."""
    header_key_name = next((k for k in headers if k.lower() == "idempotency-key"), None)
    header_value = headers[header_key_name].strip() if header_key_name else None
    param_value = idempotency_key.strip() if idempotency_key is not None else None

    if param_value is not None and not param_value:
        raise TMSConfigurationError("Idempotency-Key must not be blank.")
    if header_key_name and not header_value:
        raise TMSConfigurationError("Idempotency-Key header must not be blank.")
    if param_value and header_value and param_value != header_value:
        raise TMSConfigurationError("Conflicting Idempotency-Key parameter and header values.")

    resolved = param_value or header_value
    if resolved and not header_key_name:
        headers["Idempotency-Key"] = resolved
    elif resolved and header_key_name:
        headers[header_key_name] = resolved
    return resolved


def _classify_http_error(
    response: httpx.Response,
    *,
    now_wall: float | None = None,
) -> TMSError:
    """Map an error HTTP status code to a safe, typed :class:`TMSError`."""
    code = response.status_code
    if code == 401:
        ops_telemetry.record_tms_error()
        return TMSAuthenticationError(upstream_status=code)
    if code == 403:
        ops_telemetry.record_tms_error()
        return TMSPermissionError(upstream_status=code)
    if code == 404:
        ops_telemetry.record_tms_error()
        return TMSNotFoundError(upstream_status=code)
    if code == 429:
        ops_telemetry.record_tms_429()
        retry_after = parse_retry_after(
            response.headers.get("Retry-After"),
            now_wall=now_wall,
        )
        return TMSRateLimitError(upstream_status=code, retry_after_seconds=retry_after)
    if 400 <= code < 500:
        ops_telemetry.record_tms_error()
        return TMSClientError(upstream_status=code)
    if 500 <= code < 600:
        ops_telemetry.record_tms_5xx()
        return TMSServerError(upstream_status=code)
    ops_telemetry.record_tms_error()
    return TMSResponseError(upstream_status=code)


def _classify_request_exception(exc: BaseException) -> TMSError:
    """Classify timeout/connection exceptions, preserving pre-send vs ambiguous flag."""
    ops_telemetry.record_tms_error()
    if isinstance(exc, httpx.ConnectTimeout):
        return TMSTimeoutError(ambiguous=False)
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)):
        return TMSTimeoutError(ambiguous=True)
    if isinstance(exc, httpx.ConnectError):
        return TMSConnectionError(ambiguous=False)
    if isinstance(exc, httpx.RemoteProtocolError):
        return TMSConnectionError(ambiguous=True)
    return TMSConnectionError(ambiguous=False)


class TMSClient:
    """Async context-managed HTTP boundary with rate limiting and safe retries."""

    def __init__(
        self,
        config: TMSClientConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_limiter_registry: KeyedRateLimiterRegistry | None = None,
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
        rng: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        self._transport = transport
        self._registry = rate_limiter_registry or get_default_rate_limiter_registry()
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._sleeper = sleeper or asyncio.sleep
        self._rng = rng or random.random
        self._client: httpx.AsyncClient | None = None
        self._closed = False
        self._rate_limiter = self._registry.get_limiter(
            self._config.api_key.get_secret_value(),
            self._config.rate_limit,
            clock=self._clock,
            sleeper=self._sleeper,
        )

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def base_url(self) -> str:
        return self._config.base_url

    @property
    def retry_max_attempts(self) -> int:
        """Return the configured retry policy's maximum attempt count."""
        return self._config.retry_policy.max_attempts

    def _build_client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(
            timeout=self._config.total_timeout_seconds,
            connect=self._config.connect_timeout_seconds,
            read=self._config.read_timeout_seconds,
            write=self._config.read_timeout_seconds,
            pool=self._config.connect_timeout_seconds,
        )
        headers = {
            "Authorization": f"Bearer {self._config.api_key.get_secret_value()}",
            "Accept": "application/json",
        }
        return httpx.AsyncClient(
            base_url=self._config.base_url,
            headers=headers,
            timeout=timeout,
            transport=self._transport,
            follow_redirects=False,  # Avoid forwarding Authorization headers across redirects.
        )

    def _get_client(self) -> httpx.AsyncClient:
        if self._closed:
            raise TMSConfigurationError("TMS client has already been closed.")
        if self._client is None:
            self._client = self._build_client()
        return self._client

    async def __aenter__(self) -> TMSClient:
        self._get_client()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying ``httpx.AsyncClient`` safely and idempotently."""
        if self._closed:
            return
        self._closed = True
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _is_retry_eligible(
        self,
        *,
        method: str,
        error: TMSError,
        retry_safe: bool,
        idempotency_key: str | None,
        retry_on_ambiguous_timeout: bool,
    ) -> bool:
        policy = self._config.retry_policy
        is_transient = (
            error.upstream_status in policy.retryable_status_codes
            if error.upstream_status is not None
            else isinstance(error, (TMSConnectionError, TMSTimeoutError))
        )
        if not is_transient:
            return False

        if is_naturally_safe_method(method):
            return True

        # Non-idempotent write methods require explicit opt-in AND an Idempotency-Key.
        if not retry_safe or not idempotency_key:
            return False

        # Never retry ambiguous post-send timeouts/drops unless caller explicitly opts in.
        if error.ambiguous and not retry_on_ambiguous_timeout:
            return False

        return True

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any | None = None,
        headers: dict[str, str] | None = None,
        expect_json: bool = True,
        retry_safe: bool = False,
        idempotency_key: str | None = None,
        retry_on_ambiguous_timeout: bool = False,
    ) -> Any:
        """Execute an authenticated, rate-limited, bounded-retry TMS request.

        Write-safety rules:
            - Safe reads (``GET``, ``HEAD``, ``OPTIONS``) retry transient failures.
            - Non-idempotent methods (e.g. ``POST``) NEVER retry unless ``retry_safe=True``
              and a non-blank ``idempotency_key`` (or ``Idempotency-Key`` header) is given.
            - The exact same ``Idempotency-Key`` and immutable payload copy are reused
              across every retry attempt.
            - Ambiguous post-send timeouts/drops do NOT retry automatically unless
              ``retry_on_ambiguous_timeout=True`` is explicitly set by the caller.
        """
        client = self._get_client()
        normalized_method = method.strip().upper()
        safe_path = _sanitize_path(path)
        request_headers = _sanitize_headers(headers)
        resolved_idem_key = _resolve_idempotency_key(request_headers, idempotency_key)

        if retry_safe and not is_naturally_safe_method(normalized_method) and not resolved_idem_key:
            raise TMSConfigurationError(
                "retry_safe writes require a non-blank Idempotency-Key."
            )

        # Freeze payload/params once so retries send byte-equivalent inputs.
        frozen_params = copy.deepcopy(params) if params is not None else None
        frozen_json = copy.deepcopy(json) if json is not None else None

        policy = self._config.retry_policy
        deadline = self._clock() + policy.max_total_deadline_seconds

        for attempt in range(1, policy.max_attempts + 1):
            acquired = await self._rate_limiter.acquire(deadline=deadline)
            if not acquired:
                err = TMSTimeoutError(ambiguous=False)
                err.attempts = attempt - 1
                self._log_event(
                    logging.WARNING,
                    "TMS rate-limit wait exceeded deadline",
                    method=normalized_method,
                    path=safe_path,
                    outcome="deadline_exceeded",
                    latency_ms=0,
                    attempt=attempt,
                    max_attempts=policy.max_attempts,
                )
                raise err

            remaining = deadline - self._clock()
            if remaining <= 0.0:
                err = TMSTimeoutError(ambiguous=False)
                err.attempts = attempt - 1
                raise err

            attempt_timeout = min(self._config.total_timeout_seconds, remaining)
            started = time.perf_counter()
            error: TMSError | None = None
            response: httpx.Response | None = None

            try:
                response = await asyncio.wait_for(
                    client.request(
                        normalized_method,
                        safe_path,
                        params=frozen_params,
                        json=frozen_json,
                        headers=request_headers or None,
                    ),
                    timeout=attempt_timeout,
                )
            except (httpx.TimeoutException, asyncio.TimeoutError, httpx.RequestError) as exc:
                error = _classify_request_exception(exc)
                error.attempts = attempt
                self._log_event(
                    logging.WARNING,
                    "TMS request transport error",
                    method=normalized_method,
                    path=safe_path,
                    outcome=error.code,
                    latency_ms=_elapsed_ms(started),
                    attempt=attempt,
                    max_attempts=policy.max_attempts,
                )

            if error is None and response is not None:
                latency_ms = _elapsed_ms(started)
                status_code = response.status_code
                if status_code >= 300:
                    error = _classify_http_error(response, now_wall=self._wall_clock())
                    error.attempts = attempt
                    extra_ctx: dict[str, Any] = {
                        "attempt": attempt,
                        "max_attempts": policy.max_attempts,
                    }
                    if error.retry_after_seconds is not None:
                        extra_ctx["retry_after_seconds"] = error.retry_after_seconds
                    self._log_event(
                        logging.WARNING,
                        "TMS request returned error status",
                        method=normalized_method,
                        path=safe_path,
                        status_code=status_code,
                        outcome=error.code,
                        latency_ms=latency_ms,
                        extra=extra_ctx,
                    )
                else:
                    return self._handle_success_response(
                        response,
                        method=normalized_method,
                        path=safe_path,
                        latency_ms=latency_ms,
                        expect_json=expect_json,
                        attempt=attempt,
                        max_attempts=policy.max_attempts,
                    )

            assert error is not None
            should_retry = attempt < policy.max_attempts and self._is_retry_eligible(
                method=normalized_method,
                error=error,
                retry_safe=retry_safe,
                idempotency_key=resolved_idem_key,
                retry_on_ambiguous_timeout=retry_on_ambiguous_timeout,
            )
            if not should_retry:
                raise error

            if (
                isinstance(error, TMSRateLimitError)
                and error.retry_after_seconds is not None
            ):
                if error.retry_after_seconds > policy.max_backoff_seconds:
                    raise error
                delay = error.retry_after_seconds
            else:
                delay = compute_backoff_delay(attempt, policy, rng=self._rng)

            if (self._clock() + delay) > deadline:
                raise error

            self._log_event(
                logging.INFO,
                "Retrying TMS request",
                method=normalized_method,
                path=safe_path,
                status_code=error.upstream_status,
                outcome="retry_scheduled",
                latency_ms=0,
                extra={
                    "attempt": attempt,
                    "max_attempts": policy.max_attempts,
                    "delay_seconds": round(delay, 3),
                },
            )
            await self._sleeper(delay)

        raise TMSResponseError()  # pragma: no cover

    def _handle_success_response(
        self,
        response: httpx.Response,
        *,
        method: str,
        path: str,
        latency_ms: int,
        expect_json: bool,
        attempt: int,
        max_attempts: int,
    ) -> Any:
        status_code = response.status_code
        if status_code == 204:
            self._log_event(
                logging.INFO,
                "TMS request completed",
                method=method,
                path=path,
                status_code=status_code,
                outcome="ok_no_content",
                latency_ms=latency_ms,
                attempt=attempt,
                max_attempts=max_attempts,
            )
            return None

        if not expect_json:
            self._log_event(
                logging.INFO,
                "TMS request completed",
                method=method,
                path=path,
                status_code=status_code,
                outcome="ok",
                latency_ms=latency_ms,
                attempt=attempt,
                max_attempts=max_attempts,
            )
            return response.text

        try:
            payload = response.json()
        except ValueError as exc:
            self._log_event(
                logging.WARNING,
                "TMS returned invalid JSON",
                method=method,
                path=path,
                status_code=status_code,
                outcome="invalid_json",
                latency_ms=latency_ms,
                attempt=attempt,
                max_attempts=max_attempts,
            )
            err = TMSResponseError(upstream_status=status_code)
            err.attempts = attempt
            raise err from exc

        if not isinstance(payload, (dict, list)):
            self._log_event(
                logging.WARNING,
                "TMS returned unexpected JSON shape",
                method=method,
                path=path,
                status_code=status_code,
                outcome="unexpected_shape",
                latency_ms=latency_ms,
                attempt=attempt,
                max_attempts=max_attempts,
            )
            err = TMSResponseError(upstream_status=status_code)
            err.attempts = attempt
            raise err

        self._log_event(
            logging.INFO,
            "TMS request completed",
            method=method,
            path=path,
            status_code=status_code,
            outcome="ok",
            latency_ms=latency_ms,
            attempt=attempt,
            max_attempts=max_attempts,
        )
        return payload

    def _log_event(
        self,
        level: int,
        message: str,
        *,
        method: str,
        path: str,
        outcome: str,
        latency_ms: int,
        status_code: int | None = None,
        attempt: int | None = None,
        max_attempts: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        context: dict[str, Any] = {
            "method": method,
            "path": _redact_path_for_log(path),
            "outcome": outcome,
            "latency_ms": latency_ms,
        }
        if status_code is not None:
            context["status_code"] = status_code
        if attempt is not None:
            context["attempt"] = attempt
        if max_attempts is not None:
            context["max_attempts"] = max_attempts
        if extra:
            context.update(extra)
        logger.log(level, message, extra={"context": context})


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))
