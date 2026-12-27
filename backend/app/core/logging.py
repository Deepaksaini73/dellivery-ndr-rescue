"""Minimal PII-safe structured JSON logging foundation.

Design notes:
    - Never emits exception tracebacks or raw exception messages.
    - Recursively scrubs sensitive dictionary keys (case-insensitive).
    - Masks common accidental inline patterns (phone numbers, email addresses,
      Bearer tokens, and inline secret query/assignment pairs) in message and
      context strings without obscuring ordinary operational details.
    - Never serializes arbitrary objects (e.g. request or exception instances).
"""

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

REDACTED_KEYS = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "api_key",
        "gemini_api_key",
        "tms_api_key",
        "database_url",
        "password",
        "password_hash",
        "secret",
        "token",
        "token_hash",
        "session_token",
        "csrf_token",
        "csrf_token_hash",
        "x-csrf-token",
        "ndr_session",
        "ndr_csrf",
        "pii_encryption_key",
        "pii_encryption_previous_keys",
        "phone_hmac_pepper",
        "phone_hmac_previous_peppers",
        "pepper",
        "encryption_key",
        "customer_phone_enc",
        "address_line1_enc",
        "eval_tms_key_enc",
        "phone",
        "customer_phone",
        "customer_name",
        "name",
        "email",
        "line1",
        "address",
        "address_line1",
        "landmark",
        "body_raw",
    }
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*")
_INLINE_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|tms[_-]?api[_-]?key|gemini[_-]?api[_-]?key|password|secret|authorization|token)"
    r"=([^\s&;,\"']+)"
)


def scrub_text(text: str) -> str:
    """Mask common PII/secret patterns inside plain text log strings."""
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", text)
    cleaned = _INLINE_SECRET_RE.sub(r"\1=[REDACTED]", cleaned)
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    return cleaned


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): ("[REDACTED]" if str(k).lower() in REDACTED_KEYS else _scrub(v))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    # Avoid leaking raw data through __repr__ / __str__ of arbitrary objects.
    return f"<{type(value).__name__}>"


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line JSON without tracebacks or raw PII."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_text(record.getMessage()),
        }
        extra_context = getattr(record, "context", None)
        if isinstance(extra_context, dict):
            payload["context"] = _scrub(extra_context)
        if record.exc_info:
            payload["exception_type"] = (
                record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
            )
        # Intentionally omit formatException(), exc_text, and stack_info so raw
        # exception messages and tracebacks are never written to logs.
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger with structured JSON output to stdout."""
    root = logging.getLogger()
    root.setLevel(level)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())

    root.handlers.clear()
    root.addHandler(handler)

    # Prevent httpx/httpcore INFO logs from echoing full URLs with query-string PII/secrets.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
