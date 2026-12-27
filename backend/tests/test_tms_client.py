"""Isolated unit tests for the Phase 1.1 TMS HTTP client foundation.

Uses ``httpx.MockTransport`` exclusively — never calls the live TMS API.
All credentials, URLs, and payloads are strictly synthetic.
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging import JsonLogFormatter
from app.services.tms import (
    DEFAULT_TMS_BASE_URL,
    KeyedRateLimiterRegistry,
    RetryPolicy,
    TMSAuthenticationError,
    TMSClient,
    TMSClientConfig,
    TMSClientError,
    TMSConfigurationError,
    TMSConnectionError,
    TMSNotFoundError,
    TMSPermissionError,
    TMSRateLimitError,
    TMSResponseError,
    TMSServerError,
    TMSTimeoutError,
)

SYNTHETIC_KEY = "syn-tms-bearer-secret-001"


def _make_config(**overrides: object) -> TMSClientConfig:
    data: dict[str, object] = {
        "base_url": DEFAULT_TMS_BASE_URL,
        "api_key": SYNTHETIC_KEY,
        "connect_timeout_seconds": 1.0,
        "read_timeout_seconds": 2.0,
        "total_timeout_seconds": 3.0,
        "retry_policy": RetryPolicy(max_attempts=1),
    }
    data.update(overrides)
    return TMSClientConfig(**data)  # type: ignore[arg-type]


def test_config_requires_non_blank_api_key_and_valid_base_url() -> None:
    with pytest.raises(ValidationError):
        _make_config(api_key="")

    with pytest.raises(ValidationError):
        _make_config(api_key="   ")

    with pytest.raises(ValidationError):
        _make_config(base_url="ftp://invalid.example.com")

    with pytest.raises(ValidationError):
        _make_config(base_url="https://user:pass@example.com")

    cfg = TMSClientConfig.from_settings(Settings(), SYNTHETIC_KEY)
    assert cfg.base_url == DEFAULT_TMS_BASE_URL
    assert SYNTHETIC_KEY not in repr(cfg)
    assert SYNTHETIC_KEY not in str(cfg)

    with pytest.raises(ValidationError):
        TMSClientConfig.from_settings(Settings(), None)


@pytest.mark.parametrize(
    "field_name",
    ["connect_timeout_seconds", "read_timeout_seconds", "total_timeout_seconds"],
)
@pytest.mark.parametrize(
    "bad_value",
    [0.0, -1.0, float("nan"), float("inf"), float("-inf")],
)
def test_config_rejects_invalid_timeout_values(field_name: str, bad_value: float) -> None:
    with pytest.raises(ValidationError):
        _make_config(**{field_name: bad_value})


def test_successful_response_and_bearer_auth_header() -> None:
    captured: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization", "")
        captured["accept"] = request.headers.get("Accept", "")
        return httpx.Response(200, json={"ok": True, "count": 0})

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            result = await client.request("get", "/v1/ping", params={"page": 1})
            assert result == {"ok": True, "count": 0}
        assert client.is_closed is True

    asyncio.run(run())
    assert captured["method"] == "GET"
    assert captured["url"] == f"{DEFAULT_TMS_BASE_URL}/v1/ping?page=1"
    assert captured["authorization"] == f"Bearer {SYNTHETIC_KEY}"
    assert captured["accept"] == "application/json"


def test_204_no_content_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204)

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            result = await client.request("POST", "/v1/noop")
            assert result is None

    asyncio.run(run())


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "",
        "   ",
        "https://evil.example.com/steal",
        "http://evil.example.com/steal",
        "http:evil.example.com",
        "//evil.example.com/steal",
        "/v1/ndr?awb=123",
        "/v1/ndr?",
        "/v1/ndr#frag",
        "/v1/ndr\\..\\admin",
        "/v1/ndr\r\nInjected: yes",
        "/v1/ndr\x00evil",
        "/v1/../secret",
        "/v1/%2e%2e/secret",
        "/v1/%5cadmin",
        "/v1/%0d%0ainjected",
    ],
)
def test_rejects_unsafe_paths(unsafe_path: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Transport must not be called for unsafe paths")

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(TMSConfigurationError):
                await client.request("GET", unsafe_path)

    asyncio.run(run())


def test_rejects_external_url_path_and_authorization_override() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Transport must not be called for unsafe requests")

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(TMSConfigurationError):
                await client.request("GET", "https://evil.example.com/steal")
            with pytest.raises(TMSConfigurationError):
                await client.request("GET", "/v1/ping", headers={"Authorization": "Bearer other"})
            with pytest.raises(TMSConfigurationError):
                await client.request("GET", "/v1/ping", headers={"authorization": "Bearer other"})

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status_code", "expected_exc", "headers", "expected_retry_after"),
    [
        (401, TMSAuthenticationError, {}, None),
        (403, TMSPermissionError, {}, None),
        (404, TMSNotFoundError, {}, None),
        (400, TMSClientError, {}, None),
        (429, TMSRateLimitError, {"Retry-After": "12"}, 12.0),
        (429, TMSRateLimitError, {"Retry-After": "0"}, 0.0),
        (429, TMSRateLimitError, {"Retry-After": "not-a-number"}, None),
        (429, TMSRateLimitError, {"Retry-After": "NaN"}, None),
        (429, TMSRateLimitError, {"Retry-After": "inf"}, None),
        (429, TMSRateLimitError, {"Retry-After": "-inf"}, None),
        (429, TMSRateLimitError, {"Retry-After": "1e999"}, None),
        (429, TMSRateLimitError, {"Retry-After": "-5"}, None),
        (500, TMSServerError, {}, None),
        (503, TMSServerError, {}, None),
        (302, TMSResponseError, {"Location": "https://other.example.com"}, None),
    ],
)
def test_http_error_classification_never_leaks_upstream_body_or_secret(
    status_code: int,
    expected_exc: type[Exception],
    headers: dict[str, str],
    expected_retry_after: float | None,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            headers=headers,
            text=f"upstream leak 9876543210 {SYNTHETIC_KEY}",
        )

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(expected_exc) as exc_info:
                await client.request("GET", "/v1/resource")
            err = exc_info.value
            assert err.upstream_status == status_code  # type: ignore[attr-defined]
            assert err.retry_after_seconds == expected_retry_after  # type: ignore[attr-defined]
            assert SYNTHETIC_KEY not in str(err)
            assert "9876543210" not in str(err)
            assert "upstream leak" not in str(err)

    asyncio.run(run())


def test_connection_error_classified_safely() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed reaching {SYNTHETIC_KEY}")

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(TMSConnectionError) as exc_info:
                await client.request("GET", "/v1/resource")
            assert SYNTHETIC_KEY not in str(exc_info.value)

    asyncio.run(run())


def test_httpx_timeout_and_total_wall_timeout_classified_safely() -> None:
    def slow_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow upstream")

    async def async_slow_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(slow_handler)) as c1:
            with pytest.raises(TMSTimeoutError):
                await c1.request("GET", "/v1/slow")

        tight_cfg = _make_config(total_timeout_seconds=0.05)
        async with TMSClient(tight_cfg, transport=httpx.MockTransport(async_slow_handler)) as c2:
            with pytest.raises(TMSTimeoutError):
                await c2.request("GET", "/v1/wall-timeout")

    asyncio.run(run())


def test_malformed_json_and_unexpected_shape_raise_response_error() -> None:
    responses = [
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json="just-a-string"),
        httpx.Response(200, json=123),
    ]
    idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        resp = responses[idx]
        idx += 1
        return resp

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            for _ in responses:
                with pytest.raises(TMSResponseError):
                    await client.request("GET", "/v1/weird")

    asyncio.run(run())


def test_logging_never_exposes_api_key_headers_query_pii_or_bodies(
    caplog: pytest.LogCaptureFixture,
) -> None:
    formatter = JsonLogFormatter()
    caplog.set_level(logging.INFO, logger="app.services.tms.client")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"customer_phone": "9876543210", "secret_field": "raw-body-token"},
        )

    async def run() -> None:
        async with TMSClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
            await client.request(
                "POST",
                "/v1/sample",
                params={"phone": "9876543210", "search": "sensitive-query-value"},
                json={"body_secret": "raw-request-payload"},
            )

    asyncio.run(run())
    assert len(caplog.records) >= 1
    formatted_logs = "\n".join(formatter.format(r) for r in caplog.records)
    for forbidden in [
        SYNTHETIC_KEY,
        "Bearer ",
        "9876543210",
        "sensitive-query-value",
        "raw-request-payload",
        "raw-body-token",
    ]:
        assert forbidden not in formatted_logs
    parsed = json.loads(formatter.format(caplog.records[0]))
    assert parsed["context"]["path"] == "/[redacted]"
    assert parsed["context"]["status_code"] == 200
    assert parsed["context"]["outcome"] == "ok"


def test_transport_logging_redacts_awb_pincode_and_unknown_paths(
    caplog: pytest.LogCaptureFixture,
) -> None:
    formatter = JsonLogFormatter()
    caplog.set_level(logging.INFO, logger="app.services.tms.client")
    synthetic_awb = "SYNAWB998877665"
    synthetic_pincode = "400099"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        async with TMSClient(
            _make_config(),
            transport=httpx.MockTransport(handler),
            rate_limiter_registry=KeyedRateLimiterRegistry(),
        ) as client:
            await client.request("GET", f"/v1/shipments/{synthetic_awb}")
            await client.request("POST", f"/v1/shipments/{synthetic_awb}/reattempt")
            await client.request("POST", f"/v1/shipments/{synthetic_awb}/custom-step")
            await client.request("GET", f"/v1/pincodes/{synthetic_pincode}")
            await client.request("GET", "/v1/ndr")
            await client.request("GET", "/v1/customers/9876543210")

    asyncio.run(run())
    formatted = "\n".join(formatter.format(r) for r in caplog.records)
    assert synthetic_awb not in formatted
    assert synthetic_pincode not in formatted
    assert "9876543210" not in formatted
    assert "custom-step" not in formatted

    logged_paths = [json.loads(formatter.format(r))["context"]["path"] for r in caplog.records]
    assert logged_paths == [
        "/v1/shipments/{awb}",
        "/v1/shipments/{awb}/reattempt",
        "/v1/shipments/{awb}/{action}",
        "/v1/pincodes/{pincode}",
        "/v1/ndr",
        "/[redacted]",
    ]


def test_client_retry_max_attempts_property() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    single_cfg = _make_config(retry_policy=RetryPolicy(max_attempts=1))
    default_cfg = TMSClientConfig(base_url=DEFAULT_TMS_BASE_URL, api_key=SYNTHETIC_KEY)

    c_single = TMSClient(single_cfg, transport=httpx.MockTransport(handler))
    c_default = TMSClient(default_cfg, transport=httpx.MockTransport(handler))
    assert c_single.retry_max_attempts == 1
    assert c_default.retry_max_attempts == 4


def test_client_lifecycle_cleanup_is_idempotent_and_blocks_reuse() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        client = TMSClient(_make_config(), transport=httpx.MockTransport(handler))
        await client.request("GET", "/v1/ping")
        assert client.is_closed is False
        await client.aclose()
        assert client.is_closed is True
        # Second close is a safe no-op.
        await client.aclose()
        assert client.is_closed is True
        # Reuse after close raises TMSConfigurationError.
        with pytest.raises(TMSConfigurationError):
            await client.request("GET", "/v1/ping")

    asyncio.run(run())
