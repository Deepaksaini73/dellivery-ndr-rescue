"""Safe, classified exception hierarchy for Dellivery TMS client calls.

Security invariant:
    Exception messages MUST remain generic and client-safe. Never attach API keys,
    Authorization headers, request bodies, customer PII, or raw upstream response
    bodies to any exception message or attribute.
"""

from __future__ import annotations

from fastapi import status

from app.core.exceptions import AppError


class TMSError(AppError):
    """Base error for all TMS client failures."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "tms_error",
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        upstream_status: int | None = None,
        retry_after_seconds: float | None = None,
        attempts: int | None = None,
        ambiguous: bool = False,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code)
        self.upstream_status = upstream_status
        self.retry_after_seconds = retry_after_seconds
        self.attempts = attempts
        self.ambiguous = ambiguous


class TMSConfigurationError(TMSError):
    """Raised on missing/invalid TMS client configuration or unsafe request usage."""

    def __init__(self, message: str = "TMS client is not properly configured.") -> None:
        super().__init__(
            message,
            code="tms_configuration_error",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


class TMSAuthenticationError(TMSError):
    """Raised on HTTP 401 from TMS."""

    def __init__(self, *, upstream_status: int = 401) -> None:
        super().__init__(
            "TMS authentication failed.",
            code="tms_authentication_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
        )


class TMSPermissionError(TMSError):
    """Raised on HTTP 403 from TMS."""

    def __init__(self, *, upstream_status: int = 403) -> None:
        super().__init__(
            "TMS permission denied.",
            code="tms_permission_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
        )


class TMSNotFoundError(TMSError):
    """Raised on HTTP 404 from TMS."""

    def __init__(self, *, upstream_status: int = 404) -> None:
        super().__init__(
            "Requested TMS resource was not found.",
            code="tms_not_found",
            status_code=status.HTTP_404_NOT_FOUND,
            upstream_status=upstream_status,
        )


class TMSRateLimitError(TMSError):
    """Raised on HTTP 429 from TMS (retry/backoff deferred to Phase 1.2)."""

    def __init__(
        self,
        *,
        upstream_status: int = 429,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            "TMS rate limit exceeded.",
            code="tms_rate_limit_exceeded",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            upstream_status=upstream_status,
            retry_after_seconds=retry_after_seconds,
        )


class TMSClientError(TMSError):
    """Raised on other HTTP 4xx errors from TMS."""

    def __init__(self, *, upstream_status: int) -> None:
        super().__init__(
            "TMS rejected the request.",
            code="tms_client_error",
            status_code=status.HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
        )


class TMSServerError(TMSError):
    """Raised on HTTP 5xx errors from TMS (retry deferred to Phase 1.2)."""

    def __init__(self, *, upstream_status: int) -> None:
        super().__init__(
            "TMS service encountered an internal error.",
            code="tms_server_error",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            upstream_status=upstream_status,
        )


class TMSConnectionError(TMSError):
    """Raised on network/DNS/TLS/connection failures reaching TMS."""

    def __init__(self, *, ambiguous: bool = False) -> None:
        super().__init__(
            "Unable to connect to TMS service.",
            code="tms_connection_error",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ambiguous=ambiguous,
        )


class TMSTimeoutError(TMSError):
    """Raised on connect, read, write, pool, or total request timeout."""

    def __init__(self, *, ambiguous: bool = True) -> None:
        super().__init__(
            "TMS request timed out.",
            code="tms_timeout",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            ambiguous=ambiguous,
        )


class TMSResponseError(TMSError):
    """Raised when TMS returns malformed JSON or an unexpected response format."""

    def __init__(self, *, upstream_status: int | None = None) -> None:
        super().__init__(
            "TMS returned an invalid or unexpected response.",
            code="tms_invalid_response",
            status_code=status.HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
        )
