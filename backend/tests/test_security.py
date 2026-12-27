"""Regression tests for logging redaction and hardened HTTP error responses.

All values in this module are strictly synthetic.
"""

import json
import logging
import sys

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.exceptions import AppError
from app.core.logging import JsonLogFormatter
from app.main import create_app


def _make_record(
    message: str,
    *,
    context: dict[str, object] | None = None,
    exc_info: object = None,
) -> logging.LogRecord:
    record = logging.LogRecord(
        name="app.security_test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=42,
        msg=message,
        args=(),
        exc_info=exc_info,  # type: ignore[arg-type]
    )
    if context is not None:
        record.context = context
    return record


def test_top_level_and_nested_sensitive_keys_are_redacted() -> None:
    formatter = JsonLogFormatter()
    record = _make_record(
        "processed event",
        context={
            "phone": "9876543210",
            "tms_api_key": "synthetic-tms-key",
            "request_id": "req-abc-123",
            "nested": {
                "authorization": "Bearer synthetic-token-value",
                "customer_name": "Synthetic User",
                "items": [
                    {"address": "123 Example Road", "count": 2},
                    {"gemini_api_key": "synthetic-gemini-key", "ok": True},
                ],
            },
        },
    )
    raw_output = formatter.format(record)
    parsed = json.loads(raw_output)

    assert "9876543210" not in raw_output
    assert "synthetic-tms-key" not in raw_output
    assert "synthetic-token-value" not in raw_output
    assert "Synthetic User" not in raw_output
    assert "123 Example Road" not in raw_output
    assert "synthetic-gemini-key" not in raw_output

    assert parsed["context"]["phone"] == "[REDACTED]"
    assert parsed["context"]["tms_api_key"] == "[REDACTED]"
    assert parsed["context"]["request_id"] == "req-abc-123"
    assert parsed["context"]["nested"]["authorization"] == "[REDACTED]"
    assert parsed["context"]["nested"]["customer_name"] == "[REDACTED]"
    assert parsed["context"]["nested"]["items"][0]["address"] == "[REDACTED]"
    assert parsed["context"]["nested"]["items"][0]["count"] == 2
    assert parsed["context"]["nested"]["items"][1]["gemini_api_key"] == "[REDACTED]"
    assert parsed["context"]["nested"]["items"][1]["ok"] is True


def test_exception_traceback_and_message_are_never_emitted() -> None:
    formatter = JsonLogFormatter()
    try:
        raise ValueError("secret-boom-value 9876543210 user@example.com")
    except ValueError:
        exc_info = sys.exc_info()

    record = _make_record("operation failed", exc_info=exc_info)
    record.stack_info = "Fake stack trace line with secret-stack-token"
    raw_output = formatter.format(record)
    parsed = json.loads(raw_output)

    assert parsed["exception_type"] == "ValueError"
    assert "secret-boom-value" not in raw_output
    assert "Traceback" not in raw_output
    assert "secret-stack-token" not in raw_output
    assert "9876543210" not in raw_output
    assert "user@example.com" not in raw_output


def test_inline_sensitive_patterns_in_message_are_masked_without_breaking_ops_logs() -> None:
    formatter = JsonLogFormatter()
    record = _make_record(
        "GET /api/v1/health status=200 id=req-42 contact=+91 9876543210 "
        "mail=synthetic.person@example.com Bearer fake-jwt.abc.def api_key=fake_key_999"
    )
    parsed = json.loads(formatter.format(record))
    msg = parsed["message"]

    assert "GET /api/v1/health status=200 id=req-42" in msg
    assert "9876543210" not in msg
    assert "[REDACTED_PHONE]" in msg
    assert "synthetic.person@example.com" not in msg
    assert "[REDACTED_EMAIL]" in msg
    assert "fake-jwt.abc.def" not in msg
    assert "Bearer [REDACTED]" in msg
    assert "fake_key_999" not in msg
    assert "api_key=[REDACTED]" in msg


def test_arbitrary_objects_in_context_are_not_serialized() -> None:
    class _OpaqueObj:
        def __repr__(self) -> str:
            return "SECRET_REPR_VALUE"

    formatter = JsonLogFormatter()
    raw_output = formatter.format(_make_record("ctx test", context={"obj": _OpaqueObj()}))
    parsed = json.loads(raw_output)

    assert "SECRET_REPR_VALUE" not in raw_output
    assert parsed["context"]["obj"] == "<_OpaqueObj>"


@pytest.mark.parametrize(
    ("status_code", "expected_msg"),
    [
        (400, "Bad request."),
        (401, "Authentication required."),
        (403, "Access forbidden."),
        (404, "Resource not found."),
        (503, "Service temporarily unavailable."),
    ],
)
def test_http_exception_does_not_leak_detail_and_preserves_status_and_request_id(
    status_code: int, expected_msg: str
) -> None:
    app = create_app(Settings(app_env="test"))

    @app.get("/_test/http-error")
    async def trigger_http_error() -> None:
        raise HTTPException(
            status_code=status_code,
            detail="leaked-internal-secret-token-xyz",
        )

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/_test/http-error", headers={"X-Request-ID": "req-test-01"})
    assert response.status_code == status_code
    body = response.json()
    assert "leaked-internal-secret-token-xyz" not in response.text
    assert body == {
        "error": {
            "code": f"http_{status_code}",
            "message": expected_msg,
            "request_id": "req-test-01",
        }
    }


def test_unhandled_exception_and_app_error_do_not_expose_secrets() -> None:
    app = create_app(Settings(app_env="test"))

    @app.get("/_test/crash")
    async def trigger_crash() -> None:
        raise RuntimeError("db-password-super-secret")

    @app.get("/_test/app-error")
    async def trigger_app_error() -> None:
        raise AppError("Contact failed for 9876543210", code="safe_test", status_code=400)

    client = TestClient(app, raise_server_exceptions=False)

    crash_res = client.get("/_test/crash")
    assert crash_res.status_code == 500
    assert "db-password-super-secret" not in crash_res.text
    assert crash_res.json()["error"]["code"] == "internal_server_error"

    app_err_res = client.get("/_test/app-error")
    assert app_err_res.status_code == 400
    assert "9876543210" not in app_err_res.text
    assert "[REDACTED_PHONE]" in app_err_res.json()["error"]["message"]
