"""Safe, PII-free domain exceptions for action revisions, execution, and reconciliation."""

from __future__ import annotations

from fastapi import status

from app.core.exceptions import AppError


class ActionServiceError(AppError):
    """Base safe exception for action lifecycle services."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "action_error",
        status_code: int = status.HTTP_400_BAD_REQUEST,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code)


class ActionNotFoundError(ActionServiceError):
    """Raised when a tenant-scoped action, NDR, conversation, or shipment is missing."""

    def __init__(self, code: str = "action_not_found") -> None:
        super().__init__(
            "Requested action resource was not found.",
            code=code,
            status_code=status.HTTP_404_NOT_FOUND,
        )


class ActionValidationError(ActionServiceError):
    """Raised when an action payload, identity, or policy check fails."""

    def __init__(
        self,
        code: str,
        message: str = "Action request failed validation.",
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )


class ActionHashMismatchError(ActionServiceError):
    """Raised when stored payload_hash is malformed or differs from canonical payload."""

    def __init__(self, code: str = "payload_hash_mismatch") -> None:
        super().__init__(
            "Action payload hash verification failed.",
            code=code,
            status_code=status.HTTP_409_CONFLICT,
        )


class ActionConflictError(ActionServiceError):
    """Raised when a competing active action or mismatched business intent exists."""

    def __init__(
        self,
        code: str = "action_already_active",
        message: str = "A conflicting action revision already exists.",
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status.HTTP_409_CONFLICT,
        )


class ActionSuppressedError(ActionServiceError):
    """Raised when STOP suppression or OPTED_OUT blocks a non-OPT_OUT action."""

    def __init__(self, code: str = "customer_suppressed") -> None:
        super().__init__(
            "Action is blocked by customer opt-out suppression.",
            code=code,
            status_code=status.HTTP_409_CONFLICT,
        )


class ActionPreflightError(ActionServiceError):
    """Raised when preflight verification fails before any TMS write is attempted."""

    def __init__(
        self,
        code: str,
        message: str = "Action failed preflight checks.",
    ) -> None:
        super().__init__(
            message,
            code=code,
            status_code=status.HTTP_409_CONFLICT,
        )


class ActionFencingError(ActionServiceError):
    """Raised when a stale worker loses its claim_token lease."""

    def __init__(self, code: str = "stale_worker_fenced") -> None:
        super().__init__(
            "Worker lease claim token is no longer current.",
            code=code,
            status_code=status.HTTP_409_CONFLICT,
        )


class ActionPermissionError(ActionServiceError):
    """Raised when an unauthorized caller attempts manual UNKNOWN resolution."""

    def __init__(self, code: str = "manual_resolution_unauthorized") -> None:
        super().__init__(
            "Caller is not authorized to perform manual action resolution.",
            code=code,
            status_code=status.HTTP_403_FORBIDDEN,
        )
