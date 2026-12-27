"""Minimal scaffold tests for backend health, versioning, config, logging, and errors."""

import json
import logging

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging import JsonLogFormatter
from app.main import create_app


def _make_client(**overrides: str) -> TestClient:
    settings = Settings(app_env="test", cors_origins="http://localhost:3000", **overrides)
    return TestClient(create_app(settings))


def test_root_health_returns_ok() -> None:
    client = _make_client()
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "Dellivery NDR Rescue API"
    assert body["environment"] == "test"


def test_api_v1_health_returns_ok() -> None:
    client = _make_client()
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["api_version"] == "v1"


def test_not_found_uses_centralized_json_error_handler() -> None:
    client = _make_client()
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "http_404"
    assert "message" in body["error"]


def test_cors_origins_parses_comma_separated_list() -> None:
    settings = Settings(
        cors_origins="http://localhost:3000, https://example.vercel.app , ",
    )
    assert settings.cors_origins_list == [
        "http://localhost:3000",
        "https://example.vercel.app",
    ]


def test_structured_json_logger_scrubs_sensitive_keys() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="sample log",
        args=(),
        exc_info=None,
    )
    record.context = {"phone": "should_not_appear", "tms_api_key": "secret", "safe": "ok"}
    parsed = json.loads(formatter.format(record))
    assert parsed["message"] == "sample log"
    assert parsed["context"]["phone"] == "[REDACTED]"
    assert parsed["context"]["tms_api_key"] == "[REDACTED]"
    assert parsed["context"]["safe"] == "ok"
