"""Isolated deterministic unit tests for Phase 1.4 TMS write operations.

Uses ``httpx.MockTransport``, fixed UTC clocks, fake monotonic clocks/sleepers,
and strictly synthetic identifiers/payloads — zero live TMS calls and zero waits.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timezone

import httpx
import pytest
from pydantic import ValidationError

from app.core.logging import JsonLogFormatter
from app.services.tms import (
    DEFAULT_TMS_BASE_URL,
    KeyedRateLimiterRegistry,
    RetryPolicy,
    TMSAddressUpdateRequest,
    TMSAuthenticationError,
    TMSClient,
    TMSClientConfig,
    TMSClientError,
    TMSNotFoundError,
    TMSPaymentModeRequest,
    TMSPermissionError,
    TMSRateLimitError,
    TMSReattemptRequest,
    TMSResponseError,
    TMSRtoRequest,
    TMSServerError,
    TMSTimeoutError,
    TMSWriteService,
    validate_reattempt_date,
)

SYNTHETIC_KEY = "syn-tms-write-key-001"
SYNTHETIC_AWB = "SYNAWB000000789"
SYNTHETIC_IDEM = "idem-syn-write-001"

# 2026-12-22 is Tuesday (IST).
FIXED_TUE_UTC = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def _make_client(
    handler: object,
    *,
    max_attempts: int = 1,
    clock: FakeClock | None = None,
) -> TMSClient:
    clk = clock or FakeClock()
    cfg = TMSClientConfig(
        base_url=DEFAULT_TMS_BASE_URL,
        api_key=SYNTHETIC_KEY,
        retry_policy=RetryPolicy(
            max_attempts=max_attempts,
            base_backoff_seconds=0.5,
            max_backoff_seconds=5.0,
            jitter_ratio=0.0,
        ),
    )
    return TMSClient(
        cfg,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        rate_limiter_registry=KeyedRateLimiterRegistry(),
        clock=clk,
        sleeper=clk.sleep,
        rng=lambda: 1.0,
    )


# 1. Reattempt scheduling (with & without note) + Idempotency-Key forwarding.
def test_schedule_reattempt_success_and_headers() -> None:
    captured: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "method": request.method,
                "path": request.url.path,
                "idem": request.headers.get("Idempotency-Key"),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"scheduled": True, "tms_ref": "REF-1"})

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client, utc_clock=lambda: FIXED_TUE_UTC)
            r1 = await service.schedule_reattempt(
                f" {SYNTHETIC_AWB} ",
                TMSReattemptRequest(date=date(2026, 12, 23), slot="evening", note="Call first"),
                idempotency_key=f" {SYNTHETIC_IDEM} ",
            )
            assert r1.operation == "reattempt"
            assert r1.requested_awb == SYNTHETIC_AWB
            assert r1.http_no_content is False
            assert r1.payload == {"scheduled": True, "tms_ref": "REF-1"}

            r2 = await service.schedule_reattempt(
                SYNTHETIC_AWB,
                TMSReattemptRequest(date=date(2026, 12, 25), slot="morning"),
                idempotency_key="idem-syn-write-002",
            )
            assert r2.operation == "reattempt"

    asyncio.run(run())
    assert captured == [
        {
            "method": "POST",
            "path": f"/v1/shipments/{SYNTHETIC_AWB}/reattempt",
            "idem": SYNTHETIC_IDEM,
            "body": {"date": "2026-12-23", "slot": "evening", "note": "Call first"},
        },
        {
            "method": "POST",
            "path": f"/v1/shipments/{SYNTHETIC_AWB}/reattempt",
            "idem": "idem-syn-write-002",
            "body": {"date": "2026-12-25", "slot": "morning"},
        },
    ]


# 2. IST date window & Sunday exclusion (including UTC/IST midnight crossover!).
def test_reattempt_date_ist_window_and_sunday_rules() -> None:
    # 2026-12-19 19:00 UTC == 2026-12-20 00:30 IST (SUNDAY!).
    sat_utc_is_sun_ist = datetime(2026, 12, 19, 19, 0, tzinfo=timezone.utc)
    # Sunday IST (today) MUST be rejected; Monday..Wednesday allowed; Thursday rejected.
    with pytest.raises(ValueError, match="Sunday"):
        validate_reattempt_date(date(2026, 12, 20), now_utc=sat_utc_is_sun_ist)
    assert validate_reattempt_date(date(2026, 12, 21), now_utc=sat_utc_is_sun_ist) == date(
        2026, 12, 21
    )
    assert validate_reattempt_date(date(2026, 12, 23), now_utc=sat_utc_is_sun_ist) == date(
        2026, 12, 23
    )
    with pytest.raises(ValueError, match="today and \\+3"):
        validate_reattempt_date(date(2026, 12, 24), now_utc=sat_utc_is_sun_ist)
    with pytest.raises(ValueError, match="today and \\+3"):
        validate_reattempt_date(date(2026, 12, 19), now_utc=sat_utc_is_sun_ist)

    # Naive UTC datetime treated as UTC.
    naive_sat = datetime(2026, 12, 19, 19, 0)
    with pytest.raises(ValueError, match="Sunday"):
        validate_reattempt_date(date(2026, 12, 20), now_utc=naive_sat)

    # datetime object rejected where calendar date is required.
    with pytest.raises(ValueError):
        TMSReattemptRequest(date=FIXED_TUE_UTC, slot="morning")  # type: ignore[arg-type]

    # Invalid slot rejected.
    with pytest.raises(ValidationError):
        TMSReattemptRequest(date=date(2026, 12, 23), slot="midnight")  # type: ignore[arg-type]


# 3. Address update validation & exact JSON payload.
def test_update_address_success_and_validation() -> None:
    captured: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "path": request.url.path,
                "idem": request.headers.get("Idempotency-Key"),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json={"updated": True})

    req = TMSAddressUpdateRequest(
        line1="  Flat 12B, Sample Tower ",
        landmark=" Near Demo Park ",
        city=" Mumbai ",
        pincode=" 400001 ",
    )
    # Sensitive fields excluded from repr().
    assert "Sample Tower" not in repr(req)
    assert "Demo Park" not in repr(req)
    assert "Mumbai" not in repr(req)
    assert "400001" not in repr(req)

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client)
            res = await service.update_address(SYNTHETIC_AWB, req, idempotency_key=SYNTHETIC_IDEM)
            assert res.operation == "address_update"
            assert res.payload == {"updated": True}

    asyncio.run(run())
    assert captured == [
        {
            "path": f"/v1/shipments/{SYNTHETIC_AWB}/address",
            "idem": SYNTHETIC_IDEM,
            "body": {
                "line1": "Flat 12B, Sample Tower",
                "landmark": "Near Demo Park",
                "city": "Mumbai",
                "pincode": "400001",
            },
        }
    ]

    with pytest.raises(ValidationError):
        TMSAddressUpdateRequest(line1="   ", landmark="Near Park", city="Mumbai", pincode="400001")
    with pytest.raises(ValidationError):
        TMSAddressUpdateRequest(line1="Flat 1", landmark="", city="Mumbai", pincode="400001")
    with pytest.raises(ValidationError):
        TMSAddressUpdateRequest(line1="Flat 1", landmark="Near Park", city=" ", pincode="400001")
    with pytest.raises(ValidationError):
        TMSAddressUpdateRequest(line1="Flat 1", landmark="Near Park", city="Mumbai", pincode="40002")
    with pytest.raises(ValidationError):
        TMSAddressUpdateRequest(
            line1="Flat 1\nBad", landmark="Near Park", city="Mumbai", pincode="400001"
        )


# 4. Payment mode conversion preserves upstream payload without inventing payment URLs.
def test_convert_to_prepaid_preserves_payload_without_fabricating_url() -> None:
    captured: list[dict[str, object]] = []
    responses = [
        httpx.Response(200, json={"mode": "prepaid", "status": "ok"}),
        httpx.Response(
            200,
            json={"mode": "prepaid", "payment_link": "https://tms.example/pay/real-123"},
        ),
    ]
    idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        captured.append(
            {
                "path": request.url.path,
                "body": json.loads(request.content.decode("utf-8")),
                "idem": request.headers.get("Idempotency-Key"),
            }
        )
        resp = responses[idx]
        idx += 1
        return resp

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client)
            r1 = await service.convert_to_prepaid(SYNTHETIC_AWB, idempotency_key="idem-pay-1")
            assert r1.payload == {"mode": "prepaid", "status": "ok"}
            assert r1.payment_link is None
            assert "payment_url" not in r1.payload

            r2 = await service.convert_to_prepaid(
                SYNTHETIC_AWB,
                TMSPaymentModeRequest(mode="prepaid"),
                idempotency_key="idem-pay-2",
            )
            assert r2.payment_link == "https://tms.example/pay/real-123"
            assert "real-123" not in repr(r2)
            assert r2.payload == {
                "mode": "prepaid",
                "payment_link": "https://tms.example/pay/real-123",
            }

    asyncio.run(run())
    assert all(c["body"] == {"mode": "prepaid"} for c in captured)

    with pytest.raises(ValidationError):
        TMSPaymentModeRequest(mode="cod")  # type: ignore[arg-type]


# 5. RTO & Opt-Out (including 204 No Content handling).
def test_mark_rto_and_opt_out_including_204() -> None:
    captured: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "path": request.url.path,
                "idem": request.headers.get("Idempotency-Key"),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        if request.url.path.endswith("/opt-out"):
            return httpx.Response(204)
        return httpx.Response(200, json={"rto": True})

    rto_req = TMSRtoRequest(reason="  Customer refused order  ")
    assert "refused" not in repr(rto_req)

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client)
            rto_res = await service.mark_rto(
                SYNTHETIC_AWB,
                rto_req,
                idempotency_key="idem-rto-1",
            )
            assert rto_res.operation == "rto"
            assert rto_res.http_no_content is False
            assert rto_res.payload == {"rto": True}

            opt_res = await service.opt_out(SYNTHETIC_AWB, idempotency_key="idem-opt-1")
            assert opt_res.operation == "opt_out"
            assert opt_res.http_no_content is True
            assert opt_res.payload is None

    asyncio.run(run())
    assert captured == [
        {
            "path": f"/v1/shipments/{SYNTHETIC_AWB}/rto",
            "idem": "idem-rto-1",
            "body": {"reason": "Customer refused order"},
        },
        {
            "path": f"/v1/shipments/{SYNTHETIC_AWB}/opt-out",
            "idem": "idem-opt-1",
            "body": {},
        },
    ]

    with pytest.raises(ValidationError):
        TMSRtoRequest(reason="   ")


# 6. Invalid AWB & invalid Idempotency-Key rejected before any HTTP call.
@pytest.mark.parametrize("bad_key", ["", "   ", "bad\nkey", "k" * 129])
def test_invalid_idempotency_key_rejected_without_http_call(bad_key: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Transport must not be called for invalid idempotency key")

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client)
            with pytest.raises(ValueError) as exc_info:
                await service.opt_out(SYNTHETIC_AWB, idempotency_key=bad_key)
            if bad_key.strip():
                assert bad_key not in str(exc_info.value)

    asyncio.run(run())


def test_invalid_awb_rejected_without_http_call() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Transport must not be called for invalid AWB")

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client)
            with pytest.raises(ValueError):
                await service.opt_out("../evil", idempotency_key=SYNTHETIC_IDEM)

    asyncio.run(run())


# 7. Write retry safety: 503 retries with EXACT SAME Idempotency-Key & payload;
#    ambiguous ReadTimeout does NOT auto-retry!
def test_write_retries_503_reusing_same_idempotency_key() -> None:
    clock = FakeClock()
    seen_keys: list[str] = []
    seen_bodies: list[bytes] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_keys.append(request.headers.get("Idempotency-Key", ""))
        seen_bodies.append(request.content)
        if calls == 1:
            return httpx.Response(503, text="flaky upstream")
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        async with _make_client(handler, max_attempts=3, clock=clock) as client:
            service = TMSWriteService(client, utc_clock=lambda: FIXED_TUE_UTC)
            res = await service.schedule_reattempt(
                SYNTHETIC_AWB,
                TMSReattemptRequest(date=date(2026, 12, 23), slot="afternoon"),
                idempotency_key=SYNTHETIC_IDEM,
            )
            assert res.payload == {"ok": True}

    asyncio.run(run())
    assert calls == 2
    assert seen_keys == [SYNTHETIC_IDEM, SYNTHETIC_IDEM]
    assert len(set(seen_bodies)) == 1
    assert clock.sleeps == [pytest.approx(0.5)]


def test_write_does_not_auto_retry_after_ambiguous_read_timeout() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("lost response post-send")

    async def run() -> None:
        async with _make_client(handler, max_attempts=4, clock=clock) as client:
            service = TMSWriteService(client, utc_clock=lambda: FIXED_TUE_UTC)
            with pytest.raises(TMSTimeoutError) as exc_info:
                await service.convert_to_prepaid(SYNTHETIC_AWB, idempotency_key=SYNTHETIC_IDEM)
            assert exc_info.value.ambiguous is True
            assert exc_info.value.attempts == 1

    asyncio.run(run())
    assert calls == 1
    assert clock.sleeps == []


# 8. Unexpected write response shape (list instead of dict/204) raises TMSResponseError.
def test_unexpected_write_response_shape_raises_response_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["unexpected-list"])

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client)
            with pytest.raises(TMSResponseError):
                await service.opt_out(SYNTHETIC_AWB, idempotency_key=SYNTHETIC_IDEM)

    asyncio.run(run())


# 9. Permanent error classification preserved with zero retries.
@pytest.mark.parametrize(
    ("status_code", "expected_exc"),
    [
        (400, TMSClientError),
        (401, TMSAuthenticationError),
        (403, TMSPermissionError),
        (404, TMSNotFoundError),
        (429, TMSRateLimitError),
        (500, TMSServerError),
    ],
)
def test_write_preserves_client_error_classification(
    status_code: int,
    expected_exc: type[Exception],
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        headers = {"Retry-After": "4"} if status_code == 429 else {}
        return httpx.Response(status_code, headers=headers, text="raw-upstream-secret")

    async def run() -> None:
        async with _make_client(handler, max_attempts=1) as client:
            service = TMSWriteService(client)
            with pytest.raises(expected_exc) as exc_info:
                await service.opt_out(SYNTHETIC_AWB, idempotency_key=SYNTHETIC_IDEM)
            assert "raw-upstream-secret" not in str(exc_info.value)

    asyncio.run(run())
    assert calls == 1


# 10. Zero PII, secrets, payloads, or idempotency keys in logs.
def test_write_logging_contains_no_pii_secrets_or_keys(
    caplog: pytest.LogCaptureFixture,
) -> None:
    formatter = JsonLogFormatter()
    caplog.set_level(logging.INFO, logger="app.services.tms")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"customer_phone": "9876543210", "ok": True})

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSWriteService(client, utc_clock=lambda: FIXED_TUE_UTC)
            await service.schedule_reattempt(
                SYNTHETIC_AWB,
                TMSReattemptRequest(
                    date=date(2026, 12, 23),
                    slot="evening",
                    note="Secret gate note",
                ),
                idempotency_key="secret-write-idem-999",
            )
            await service.update_address(
                SYNTHETIC_AWB,
                TMSAddressUpdateRequest(
                    line1="Flat 99 Secret Residency",
                    landmark="Opp Synthetic Mall",
                    city="Bengaluru",
                    pincode="560001",
                ),
                idempotency_key="secret-write-idem-998",
            )
            await service.mark_rto(
                SYNTHETIC_AWB,
                TMSRtoRequest(reason="Secret refusal remark"),
                idempotency_key="secret-write-idem-997",
            )
            await service.opt_out(SYNTHETIC_AWB, idempotency_key="secret-write-idem-996")

    asyncio.run(run())
    combined = "\n".join(formatter.format(r) for r in caplog.records)
    for forbidden in [
        SYNTHETIC_KEY,
        SYNTHETIC_AWB,
        "Bearer ",
        "secret-write-idem-",
        "Secret gate note",
        "Flat 99 Secret Residency",
        "Opp Synthetic Mall",
        "Bengaluru",
        "560001",
        "Secret refusal remark",
        "9876543210",
    ]:
        assert forbidden not in combined

    write_logs = [
        json.loads(formatter.format(r))
        for r in caplog.records
        if r.name == "app.services.tms.writes"
    ]
    assert len(write_logs) == 4
    client_paths = [
        json.loads(formatter.format(r))["context"]["path"]
        for r in caplog.records
        if r.name == "app.services.tms.client"
    ]
    assert client_paths == [
        "/v1/shipments/{awb}/reattempt",
        "/v1/shipments/{awb}/address",
        "/v1/shipments/{awb}/rto",
        "/v1/shipments/{awb}/opt-out",
    ]
