"""Deterministic offline tests for Phase 3.2 Checkpoint C (AIExtractor, FakeAIExtractor, GeminiStructuredExtractor)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.core.logging import JsonLogFormatter
from app.services.ai import (
    AIExtractionResponse,
    AIExtractionResult,
    AIExtractor,
    AIIntent,
    AIProviderOutcome,
    CustomerSentiment,
    DetectedLanguage,
    FakeAIExtractor,
    GeminiConfig,
    GeminiConfigurationError,
    GeminiStructuredExtractor,
    SafeAIInput,
    TokenUsage,
    build_safe_ai_input,
)

_TEST_API_KEY = "AIzaSyTEST_FAKE_KEY_NEVER_LOG_12345"
_TEST_MODEL = "gemini-test-flash"


def _make_config(*, timeout_seconds: float = 10.0, max_repair_retries: int = 1) -> GeminiConfig:
    return GeminiConfig(
        api_key=_TEST_API_KEY,
        model=_TEST_MODEL,
        timeout_seconds=timeout_seconds,
        max_repair_retries=max_repair_retries,
    )


def _make_safe_input() -> SafeAIInput:
    return build_safe_ai_input(
        text="Please deliver my parcel tomorrow evening",
        ndr_reason_code="FUTURE_DELIVERY_REQUESTED",
        attempt_no=1,
        payment_mode="COD",
    )


def _valid_result() -> AIExtractionResult:
    return AIExtractionResult(
        intent=AIIntent.REATTEMPT_REQUEST,
        confidence=0.92,
        language=DetectedLanguage.EN,
        language_confidence=0.95,
        sentiment=CustomerSentiment.NEUTRAL,
    )


def _valid_json_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_version": "1.0",
        "intent": "REATTEMPT_REQUEST",
        "secondary_intent": None,
        "confidence": 0.92,
        "language": "en",
        "language_confidence": 0.95,
        "unsupported_language_detected": False,
        "sentiment": "neutral",
        "entities": {
            "day_offset": 1,
            "requested_date_iso": None,
            "slot": "evening",
            "payment_preference": None,
            "confirmed_action": None,
            "has_address_details_in_turn": False,
            "has_landmark_in_turn": False,
            "has_pincode_in_turn": False,
            "explicitly_denies_order": False,
            "requests_human": False,
        },
        "missing_fields": [],
        "is_ambiguous": False,
        "ambiguity_reason_code": None,
    }
    base.update(overrides)
    return base


def _gemini_ok_envelope(
    text: str,
    *,
    in_tok: int | None = 120,
    out_tok: int | None = 45,
    total_tok: int | None = 165,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [{"text": text}],
                }
            }
        ]
    }
    usage: dict[str, int] = {}
    if in_tok is not None:
        usage["promptTokenCount"] = in_tok
    if out_tok is not None:
        usage["candidatesTokenCount"] = out_tok
    if total_tok is not None:
        usage["totalTokenCount"] = total_tok
    if usage:
        body["usageMetadata"] = usage
    return body


# --- 1. Config & protocol safety ---
def test_gemini_config_secret_safety_and_validation() -> None:
    cfg = _make_config()
    assert _TEST_API_KEY not in repr(cfg)
    assert _TEST_API_KEY not in str(cfg)
    assert cfg.temperature == 0.0
    assert cfg.timeout_seconds == 10.0
    assert cfg.max_repair_retries == 1

    # Missing env configuration fails safely without leaking values.
    with pytest.raises(GeminiConfigurationError, match="GEMINI_API_KEY"):
        GeminiConfig.from_settings(Settings(gemini_api_key=None, gemini_model=_TEST_MODEL))
    with pytest.raises(GeminiConfigurationError, match="GEMINI_MODEL"):
        GeminiConfig.from_settings(Settings(gemini_api_key=_TEST_API_KEY, gemini_model="   "))

    # Disallow unsafe temperature, repair cap > 1, timeout > 10s, non-https/unofficial base_url, traversal model ID.
    with pytest.raises(ValueError, match="temperature"):
        GeminiConfig(api_key=_TEST_API_KEY, model=_TEST_MODEL, temperature=0.3)
    with pytest.raises(ValueError, match="max_repair_retries"):
        GeminiConfig(api_key=_TEST_API_KEY, model=_TEST_MODEL, max_repair_retries=2)
    for bad_timeout in (0.0, -1.0, 10.01, 15.0, 30.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="timeout_seconds"):
            GeminiConfig(api_key=_TEST_API_KEY, model=_TEST_MODEL, timeout_seconds=bad_timeout)
    with pytest.raises(ValueError, match="model"):
        GeminiConfig(api_key=_TEST_API_KEY, model="../other", base_url="https://generativelanguage.googleapis.com")
    with pytest.raises(ValueError, match="base_url"):
        GeminiConfig(api_key=_TEST_API_KEY, model=_TEST_MODEL, base_url="http://example.com")

    # Official Gemini hostname accepted (canonicalized without trailing slash).
    ok_trailing = GeminiConfig(
        api_key=_TEST_API_KEY,
        model=_TEST_MODEL,
        base_url="https://generativelanguage.googleapis.com/",
    )
    assert ok_trailing.base_url == "https://generativelanguage.googleapis.com"

    assert isinstance(FakeAIExtractor.valid(_valid_result()), AIExtractor)
    assert isinstance(GeminiStructuredExtractor(cfg), AIExtractor)


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example.com",
        "https://sub.generativelanguage.googleapis.com",
        "https://127.0.0.1",
        "https://169.254.169.254",
        "https://[::1]",
        "https://generativelanguage.googleapis.com:8443",
        "https://generativelanguage.googleapis.com:8080",
        "https://user:pass@generativelanguage.googleapis.com",
        "https://generativelanguage.googleapis.com@evil.com",
        f"https://generativelanguage.googleapis.com?key={_TEST_API_KEY}",
        "https://generativelanguage.googleapis.com#frag",
        "https://generativelanguage.googleapis.com/v1/other",
        "https://generativelanguage.googleapis.com\\@evil.com",
    ],
)
def test_gemini_config_rejects_disallowed_destinations_without_leaking_key(bad_url: str) -> None:
    with pytest.raises(ValueError, match="base_url") as exc_info:
        GeminiConfig(api_key=_TEST_API_KEY, model=_TEST_MODEL, base_url=bad_url)
    assert _TEST_API_KEY not in str(exc_info.value)


# --- 2. FakeAIExtractor deterministic behavior ---
def test_fake_ai_extractor_valid_errors_and_safe_input_only() -> None:
    async def _run() -> None:
        usage = TokenUsage(input_tokens=100, output_tokens=40, total_tokens=140)
        fake = FakeAIExtractor(
            [
                (_valid_result(), usage),
                AIExtractionResponse(
                    outcome=AIProviderOutcome.TIMEOUT,
                    attempts=1,
                    error_code="request_timeout",
                ),
                AIExtractionResponse(
                    outcome=AIProviderOutcome.MALFORMED_RESPONSE,
                    attempts=1,
                    error_code="invalid_json",
                ),
            ]
        )
        safe = _make_safe_input()

        # Non-SafeAIInput rejected strictly.
        with pytest.raises(TypeError, match="SafeAIInput"):
            await fake.extract("raw customer text")  # type: ignore[arg-type]

        r1 = await fake.extract(safe)
        r2 = await fake.extract(safe)
        r3 = await fake.extract(safe)
        assert r1.outcome == AIProviderOutcome.OK and r1.usage == usage
        assert r2.outcome == AIProviderOutcome.TIMEOUT
        assert r3.outcome == AIProviderOutcome.MALFORMED_RESPONSE
        assert fake.call_count == 3

        with pytest.raises(RuntimeError, match="exhausted"):
            await fake.extract(safe)

    asyncio.run(_run())


# --- 3. Gemini valid request contract & zero-PII/secret check ---
def test_gemini_valid_response_contract_header_stateless_and_no_repair(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    formatter = JsonLogFormatter()
    captured_requests: list[httpx.Request] = []
    captured_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json=_gemini_ok_envelope(json.dumps(_valid_json_dict())),
        )

    async def _run() -> None:
        safe = build_safe_ai_input(
            text=(
                "Please deliver my parcel tomorrow evening, "
                "Address: Flat 12B Sample Tower, near Demo Park, city: Mumbai, "
                "pincode 400001, call 9876543210, contact Rohan Mehta"
            ),
            ndr_reason_code="ADDRESS_ISSUE",
            attempt_no=1,
            payment_mode="COD",
            known_customer_name="Rohan Mehta",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            extractor = GeminiStructuredExtractor(_make_config(), client=client)
            # Non-SafeAIInput rejected before any network call.
            with pytest.raises(TypeError, match="SafeAIInput"):
                await extractor.extract("9876543210 Rohan Mehta")  # type: ignore[arg-type]
            resp = await extractor.extract(safe)
            # Second call stays stateless (single turn in contents).
            resp2 = await extractor.extract(safe)

        assert resp.outcome == AIProviderOutcome.OK
        assert resp.attempts == 1
        assert resp.result is not None
        assert resp.result.intent == AIIntent.REATTEMPT_REQUEST
        assert resp.usage == TokenUsage(input_tokens=120, output_tokens=45, total_tokens=165)
        assert resp2.outcome == AIProviderOutcome.OK
        assert len(captured_requests) == 2

        for req, body in zip(captured_requests, captured_bodies, strict=True):
            # API key strictly in header, NEVER in URL query string.
            assert req.headers["x-goog-api-key"] == _TEST_API_KEY
            assert "key=" not in str(req.url)
            assert _TEST_API_KEY not in str(req.url)
            # Stateless single turn, temperature 0.0, strict JSON schema, ZERO tools.
            assert len(body["contents"]) == 1
            assert "tools" not in body
            assert "toolConfig" not in body
            gen_cfg = body["generationConfig"]
            assert gen_cfg["temperature"] == 0.0
            assert gen_cfg["responseMimeType"] == "application/json"
            assert "responseJsonSchema" in gen_cfg
            # Zero raw PII anywhere in outgoing prompt.
            serialized_body = json.dumps(body)
            for forbidden in ("9876543210", "Sample Tower", "Demo Park", "Mumbai", "400001", "Rohan", "Mehta"):
                assert forbidden not in serialized_body

    asyncio.run(_run())

    logs = "\n".join(formatter.format(r) for r in caplog.records)
    for forbidden in (_TEST_API_KEY, "9876543210", "Sample Tower", "Mumbai", "400001", "Rohan", "Please deliver"):
        assert forbidden not in logs


# --- 4. Exact bounded repair policy (invalid JSON & schema failure -> max 1 repair) ---
def test_invalid_json_triggers_exactly_one_repair_and_combines_usage() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode("utf-8")))
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=_gemini_ok_envelope("{not valid json", in_tok=100, out_tok=20, total_tok=120),
            )
        return httpx.Response(
            200,
            json=_gemini_ok_envelope(json.dumps(_valid_json_dict()), in_tok=130, out_tok=40, total_tok=170),
        )

    async def _run() -> AIExtractionResponse:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await GeminiStructuredExtractor(_make_config(), client=client).extract(_make_safe_input())

    resp = asyncio.run(_run())
    assert len(calls) == 2
    assert resp.outcome == AIProviderOutcome.OK
    assert resp.attempts == 2
    assert resp.usage == TokenUsage(input_tokens=230, output_tokens=60, total_tokens=290)
    # Repair request stays stateless, zero tools, temp 0.0, and does NOT echo broken output.
    repair_body = json.dumps(calls[1])
    assert "{not valid json" not in repair_body
    assert "tools" not in calls[1]
    assert calls[1]["generationConfig"]["temperature"] == 0.0


def test_schema_invalid_and_unexpected_pii_key_triggers_one_repair_without_leaking_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    formatter = JsonLogFormatter()
    calls: list[dict[str, Any]] = []
    bad_payload = _valid_json_dict()
    bad_payload["secret_9876543210_key"] = "unexpected"

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode("utf-8")))
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=_gemini_ok_envelope(json.dumps(bad_payload), in_tok=100, out_tok=30, total_tok=130),
            )
        # Second attempt also schema-invalid (invalid enum) -> must stop at attempts=2!
        still_bad = _valid_json_dict(intent="INVENTED_INTENT")
        return httpx.Response(
            200,
            json=_gemini_ok_envelope(json.dumps(still_bad), in_tok=110, out_tok=25, total_tok=135),
        )

    async def _run() -> AIExtractionResponse:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await GeminiStructuredExtractor(_make_config(), client=client).extract(_make_safe_input())

    resp = asyncio.run(_run())
    assert len(calls) == 2
    assert resp.outcome == AIProviderOutcome.SCHEMA_INVALID
    assert resp.result is None
    assert resp.attempts == 2
    assert resp.usage == TokenUsage(input_tokens=210, output_tokens=55, total_tokens=265)
    assert resp.error_code is not None
    assert "INVENTED_INTENT" not in resp.error_code
    assert "9876543210" not in resp.error_code
    assert "secret_9876543210_key" not in json.dumps(calls[1])
    assert "unexpected_field" in json.dumps(calls[1])

    logs = "\n".join(formatter.format(r) for r in caplog.records)
    assert "9876543210" not in logs
    assert "INVENTED_INTENT" not in logs


def test_repair_attempt_missing_usage_does_not_fabricate_partial_total() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_gemini_ok_envelope("not-json", in_tok=100, out_tok=20, total_tok=120),
            )
        return httpx.Response(
            200,
            json=_gemini_ok_envelope(json.dumps(_valid_json_dict()), in_tok=None, out_tok=None, total_tok=None),
        )

    async def _run() -> AIExtractionResponse:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await GeminiStructuredExtractor(_make_config(), client=client).extract(_make_safe_input())

    resp = asyncio.run(_run())
    assert calls == 2
    assert resp.outcome == AIProviderOutcome.OK
    assert resp.attempts == 2
    assert resp.usage is None


# --- 5. Zero retries on auth, 429, 5xx, timeout, connection, outer envelope errors ---
@pytest.mark.parametrize(
    ("status_code", "expected_outcome", "expected_code"),
    [
        (401, AIProviderOutcome.AUTH_OR_CONFIG_ERROR, "auth_failed"),
        (403, AIProviderOutcome.AUTH_OR_CONFIG_ERROR, "permission_denied"),
        (429, AIProviderOutcome.RATE_LIMITED, "rate_limited"),
        (500, AIProviderOutcome.PROVIDER_ERROR, "http_500"),
        (503, AIProviderOutcome.PROVIDER_ERROR, "http_503"),
        (408, AIProviderOutcome.TIMEOUT, "provider_timeout"),
        (504, AIProviderOutcome.TIMEOUT, "provider_timeout"),
    ],
)
def test_http_errors_are_never_retried(
    status_code: int,
    expected_outcome: AIProviderOutcome,
    expected_code: str,
) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, text=f"sensitive upstream {_TEST_API_KEY}")

    async def _run() -> AIExtractionResponse:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await GeminiStructuredExtractor(_make_config(), client=client).extract(_make_safe_input())

    resp = asyncio.run(_run())
    assert calls == 1
    assert resp.attempts == 1
    assert resp.outcome == expected_outcome
    assert resp.error_code == expected_code
    assert resp.result is None
    assert _TEST_API_KEY not in (resp.error_code or "")


def test_timeout_and_connection_errors_are_never_retried() -> None:
    timeout_calls = 0
    connect_calls = 0

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal timeout_calls
        timeout_calls += 1
        raise httpx.ReadTimeout("timed out reading upstream")

    def connect_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal connect_calls
        connect_calls += 1
        raise httpx.ConnectError("connection refused")

    async def _run() -> tuple[AIExtractionResponse, AIExtractionResponse]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as c1:
            t_resp = await GeminiStructuredExtractor(_make_config(), client=c1).extract(_make_safe_input())
        async with httpx.AsyncClient(transport=httpx.MockTransport(connect_handler)) as c2:
            c_resp = await GeminiStructuredExtractor(_make_config(), client=c2).extract(_make_safe_input())
        return t_resp, c_resp

    t_resp, c_resp = asyncio.run(_run())
    assert timeout_calls == 1
    assert t_resp.outcome == AIProviderOutcome.TIMEOUT
    assert t_resp.attempts == 1
    assert t_resp.error_code == "request_timeout"

    assert connect_calls == 1
    assert c_resp.outcome == AIProviderOutcome.PROVIDER_ERROR
    assert c_resp.attempts == 1
    assert c_resp.error_code == "connection_error"


def test_outer_malformed_envelope_is_not_retried() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"candidates": []})

    async def _run() -> AIExtractionResponse:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await GeminiStructuredExtractor(_make_config(), client=client).extract(_make_safe_input())

    resp = asyncio.run(_run())
    assert calls == 1
    assert resp.attempts == 1
    assert resp.outcome == AIProviderOutcome.MALFORMED_RESPONSE
    assert resp.error_code == "missing_candidate_text"


# --- 6. Shared total deadline enforcement ---
def test_total_deadline_shared_across_initial_and_repair_and_bounds_duration() -> None:
    import time as _time

    captured_timeouts: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        ext_timeout = request.extensions.get("timeout", {})
        captured_timeouts.append(float(ext_timeout.get("read", 0.0)))
        if len(captured_timeouts) == 1:
            # Consume most of the 0.35s deadline before returning invalid JSON.
            await asyncio.sleep(0.18)
            return httpx.Response(
                200,
                json=_gemini_ok_envelope("{bad", in_tok=50, out_tok=10, total_tok=60),
            )
        # Second attempt stalls past remaining deadline -> must time out promptly.
        await asyncio.sleep(0.60)
        return httpx.Response(200, json=_gemini_ok_envelope(json.dumps(_valid_json_dict())))

    async def _run() -> tuple[AIExtractionResponse, float]:
        t0 = _time.monotonic()
        cfg = _make_config(timeout_seconds=0.35)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            resp = await GeminiStructuredExtractor(cfg, client=client).extract(_make_safe_input())
        return resp, _time.monotonic() - t0

    resp, elapsed = asyncio.run(_run())
    assert len(captured_timeouts) == 2
    # Repair request received strictly less remaining time than the initial request!
    assert captured_timeouts[1] < captured_timeouts[0]
    assert resp.outcome == AIProviderOutcome.TIMEOUT
    assert resp.attempts == 2
    # Wall-clock duration stays bounded near 0.35s (never 0.18 + 0.35 + 0.60).
    assert elapsed < 0.75


def test_deadline_expired_before_repair_skips_second_network_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time as _real_time
    from types import SimpleNamespace

    from app.services.ai import gemini_client as gc

    real_monotonic = _real_time.monotonic
    offset = [0.0]
    monkeypatch.setattr(gc, "time", SimpleNamespace(monotonic=lambda: real_monotonic() + offset[0]))

    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        # Simulate attempt 1 consuming past the 0.3s total extraction deadline.
        offset[0] = 0.5
        return httpx.Response(
            200,
            json=_gemini_ok_envelope("{bad-json", in_tok=80, out_tok=15, total_tok=95),
        )

    async def _run() -> AIExtractionResponse:
        cfg = _make_config(timeout_seconds=0.3)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await GeminiStructuredExtractor(cfg, client=client).extract(_make_safe_input())

    resp = asyncio.run(_run())
    assert calls == 1
    assert resp.attempts == 1
    assert resp.outcome == AIProviderOutcome.TIMEOUT
    assert resp.error_code == "deadline_exceeded"
    assert resp.usage == TokenUsage(input_tokens=80, output_tokens=15, total_tokens=95)


# --- 7. Streaming bounded body & resource cleanup ---
class _TrackingAsyncStream(httpx.AsyncByteStream):
    def __init__(
        self,
        chunks: list[bytes],
        *,
        delay_seconds: float = 0.0,
        raise_cancel_on_chunk: int | None = None,
    ) -> None:
        self._chunks = chunks
        self._delay = delay_seconds
        self._raise_cancel_on_chunk = raise_cancel_on_chunk
        self.chunks_yielded = 0
        self.closed = False

    async def __aiter__(self):
        for idx, chunk in enumerate(self._chunks):
            if self._raise_cancel_on_chunk == idx:
                raise asyncio.CancelledError()
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            self.chunks_yielded += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


def test_streaming_size_boundary_and_early_abort_on_oversized_response() -> None:
    max_bytes = 1024
    # 1. Exact boundary payload (len == max_bytes) MUST be accepted and closed.
    base_json = json.dumps(_gemini_ok_envelope(json.dumps(_valid_json_dict()))).encode("utf-8")
    assert len(base_json) < max_bytes
    exact_payload = base_json + (b" " * (max_bytes - len(base_json)))
    assert len(exact_payload) == max_bytes
    exact_stream = _TrackingAsyncStream([exact_payload[:512], exact_payload[512:]])

    # 2. Oversized multi-chunk stream (no Content-Length) stops early without reading all chunks!
    big_chunks = [b"x" * 400 for _ in range(10)]  # 4000 bytes total > 1024
    big_stream = _TrackingAsyncStream(big_chunks)

    # 3. Parse failure stream closes cleanly.
    bad_json_stream = _TrackingAsyncStream([b"{not-valid-envelope"])

    # 4. Timeout stream closes cleanly.
    slow_stream = _TrackingAsyncStream([b"{"], delay_seconds=0.5)

    # 5. Cancellation propagates cleanly and closes stream.
    cancel_stream = _TrackingAsyncStream([b"{"], raise_cancel_on_chunk=0)

    streams = [exact_stream, big_stream, bad_json_stream, slow_stream, cancel_stream]
    call_idx = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        s = streams[call_idx]
        call_idx += 1
        return httpx.Response(200, stream=s)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            cfg = GeminiConfig(
                api_key=_TEST_API_KEY,
                model=_TEST_MODEL,
                timeout_seconds=0.15,
                max_response_bytes=max_bytes,
            )
            ext = GeminiStructuredExtractor(cfg, client=client)

            r_exact = await ext.extract(_make_safe_input())
            assert r_exact.outcome == AIProviderOutcome.OK
            assert exact_stream.closed is True

            r_big = await ext.extract(_make_safe_input())
            assert r_big.outcome == AIProviderOutcome.MALFORMED_RESPONSE
            assert r_big.error_code == "response_too_large"
            assert r_big.attempts == 1
            # 3 chunks * 400 = 1200 > 1024 -> aborted BEFORE consuming remaining 7 chunks!
            assert big_stream.chunks_yielded < len(big_chunks)
            assert big_stream.closed is True

            r_bad = await ext.extract(_make_safe_input())
            assert r_bad.outcome == AIProviderOutcome.MALFORMED_RESPONSE
            assert r_bad.error_code == "invalid_envelope_json"
            assert r_bad.attempts == 1
            assert bad_json_stream.closed is True

            r_timeout = await ext.extract(_make_safe_input())
            assert r_timeout.outcome == AIProviderOutcome.TIMEOUT
            assert r_timeout.attempts == 1
            assert slow_stream.closed is True

            with pytest.raises(asyncio.CancelledError):
                await ext.extract(_make_safe_input())
            assert cancel_stream.closed is True

    asyncio.run(_run())
