"""Centralized FastAPI exception-handling foundation."""

import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import scrub_text

logger = logging.getLogger(__name__)

_SAFE_HTTP_MESSAGES: dict[int, str] = {
    400: "Bad request.",
    401: "Authentication required.",
    403: "Access forbidden.",
    404: "Resource not found.",
    405: "Method not allowed.",
    409: "Request conflict.",
    422: "Request validation failed.",
    429: "Too many requests.",
    500: "An unexpected error occurred.",
    502: "Service temporarily unavailable.",
    503: "Service temporarily unavailable.",
    504: "Service temporarily unavailable.",
}


class AppError(Exception):
    """Base application error mapped to a safe JSON HTTP response.

    Security rule: Callers MUST provide client-safe, non-PII messages only.
    Never pass customer names, phone numbers, raw addresses, credentials, or
    API keys into ``message``.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "application_error",
        status_code: int = status.HTTP_400_BAD_REQUEST,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.headers = headers


def _error_payload(code: str, message: str, request_id: str | None = None) -> dict[str, object]:
    error: dict[str, object] = {"code": code, "message": message}
    if request_id:
        error["request_id"] = request_id
    return {"error": error}


def register_exception_handlers(app: FastAPI) -> None:
    """Attach safe, consistent JSON exception handlers without leaking internals."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        safe_message = scrub_text(exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(exc.code, safe_message, request.headers.get("X-Request-ID")),
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        # Never echo arbitrary exc.detail strings to API clients.
        safe_message = _SAFE_HTTP_MESSAGES.get(
            exc.status_code, "Request could not be completed."
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(
                f"http_{exc.status_code}",
                safe_message,
                request.headers.get("X-Request-ID"),
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Do not echo raw input values back in error logs or responses (PII safety).
        logger.warning(
            "Request validation failed",
            extra={"context": {"path": request.url.path, "error_count": len(exc.errors())}},
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=_error_payload(
                "validation_error",
                _SAFE_HTTP_MESSAGES[422],
                request.headers.get("X-Request-ID"),
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "Unhandled server error",
            extra={"context": {"path": request.url.path, "exception_type": type(exc).__name__}},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_error_payload(
                "internal_server_error",
                _SAFE_HTTP_MESSAGES[500],
                request.headers.get("X-Request-ID"),
            ),
            headers={"Cache-Control": "private, no-store"},
        )
