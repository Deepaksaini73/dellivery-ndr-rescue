"""Isolated deterministic unit tests for Phase 1.3 TMS read operations.

Uses ``httpx.MockTransport``, fake monotonic clock, fake sleeper, and strictly
synthetic identifiers/payloads — zero live TMS calls and zero real waits.
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from pydantic import ValidationError

from app.core.logging import JsonLogFormatter
from app.services.tms import (
    DEFAULT_TMS_BASE_URL,
    KeyedRateLimiterRegistry,
    RetryPolicy,
    TMSAuthenticationError,
    TMSClient,
    TMSClientConfig,
    TMSNotFoundError,
    TMSPermissionError,
    TMSRateLimitError,
    TMSReadService,
    TMSResponseError,
    TMSServerError,
    TMSTimeoutError,
    TMSNdrQuery,
)

SYNTHETIC_KEY = "syn-tms-read-key-001"
SYNTHETIC_AWB = "SYNAWB000000123"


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


# 1. Successful NDR discovery preserving original upstream fields.
def test_successful_ndr_discovery_preserves_upstream_fields() -> None:
    captured_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "ndr_id": "NDR-SYN-1",
                        "awb": SYNTHETIC_AWB,
                        "reason_code": "ADDRESS_ISSUE",
                        "unverified_extra_field": "keep-me",
                    }
                ],
                "total": 1,
                "next_page": None,
            },
        )

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            result = await service.discover_ndrs(status="open")
            assert result.pages_fetched == 1
            assert result.has_more is False
            assert result.truncated is False
            assert result.next_page is None
            assert len(result.items) == 1
            assert result.items[0].model_dump() == {
                "ndr_id": "NDR-SYN-1",
                "awb": SYNTHETIC_AWB,
                "reason_code": "ADDRESS_ISSUE",
                "unverified_extra_field": "keep-me",
            }
            assert result.pages[0].items_key == "items"
            assert result.pages[0].raw_envelope is not None
            assert result.pages[0].raw_envelope["total"] == 1

    asyncio.run(run())
    assert captured_urls == [f"{DEFAULT_TMS_BASE_URL}/v1/ndr?page=1&per_page=50&status=open"]


# 2. Open and closed NDR filters (and invalid filter rejection).
@pytest.mark.parametrize("status_filter", ["open", "closed"])
def test_ndr_open_and_closed_filters(status_filter: str) -> None:
    seen_status: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_status.append(request.url.params.get("status"))
        return httpx.Response(200, json={"data": [], "next_page": None})

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            result = await service.discover_ndrs(status=status_filter)  # type: ignore[arg-type]
            assert result.pages[0].items_key == "data"
            assert result.items == ()

    asyncio.run(run())
    assert seen_status == [status_filter]


def test_ndr_query_rejects_invalid_inputs() -> None:
    with pytest.raises(ValidationError):
        TMSNdrQuery(status="pending")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TMSNdrQuery(page=0)
    with pytest.raises(ValidationError):
        TMSNdrQuery(page=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TMSNdrQuery(per_page=0)
    with pytest.raises(ValidationError):
        TMSNdrQuery(per_page=101)
    with pytest.raises(ValidationError):
        TMSNdrQuery(per_page=False)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TMSNdrQuery(awb="../evil")


# 3 & 4. Pagination with next_page and null next_page.
def test_ndr_pagination_follows_next_page_until_null() -> None:
    seen_pages: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page_num = request.url.params.get("page")
        seen_pages.append(page_num)
        if page_num == "1":
            return httpx.Response(
                200,
                json={"items": [{"ndr_id": "N1"}], "next_page": 2},
            )
        return httpx.Response(
            200,
            json={"items": [{"ndr_id": "N2"}], "next_page": None},
        )

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            result = await service.discover_ndrs(status="open", per_page=25)
            assert result.pages_fetched == 2
            assert result.has_more is False
            assert result.truncated is False
            assert result.next_page is None
            assert [item.model_dump()["ndr_id"] for item in result.items] == ["N1", "N2"]

    asyncio.run(run())
    assert seen_pages == ["1", "2"]


# 4b. Missing next_page (omitted) and bare JSON list behave cleanly as single page.
def test_ndr_missing_next_page_and_bare_list() -> None:
    responses = [
        httpx.Response(200, json={"results": [{"ndr_id": "N1"}]}),
        httpx.Response(200, json=[{"ndr_id": "N2"}]),
    ]
    idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        resp = responses[idx]
        idx += 1
        return resp

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            r1 = await service.discover_ndrs(status="open")
            assert r1.pages_fetched == 1
            assert r1.next_page is None
            assert r1.pages[0].items_key == "results"

            r2 = await service.discover_ndrs(status="open")
            assert r2.pages_fetched == 1
            assert r2.next_page is None
            assert r2.pages[0].items_key is None
            assert r2.items[0].model_dump()["ndr_id"] == "N2"

    asyncio.run(run())


# 5. Empty NDR results.
def test_empty_ndr_results() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [], "next_page": None})

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            result = await service.discover_ndrs(status="closed")
            assert result.items == ()
            assert result.pages_fetched == 1
            assert result.has_more is False
            assert result.truncated is False

    asyncio.run(run())


# 6. Maximum two-page discovery limit (stops at 2 and rejects >2).
def test_ndr_discovery_enforces_max_two_pages() -> None:
    seen_pages: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page_num = request.url.params.get("page")
        seen_pages.append(page_num)
        nxt = int(page_num or "1") + 1
        return httpx.Response(
            200,
            json={"items": [{"ndr_id": f"N-{page_num}"}], "next_page": nxt},
        )

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            result = await service.discover_ndrs(status="open")
            assert result.pages_fetched == 2
            assert result.max_pages == 2
            assert result.next_page == 3
            assert result.has_more is True
            assert result.truncated is True
            assert len(result.items) == 2

            with pytest.raises(ValueError):
                await service.discover_ndrs(status="open", max_pages=3)
            with pytest.raises(ValueError):
                await service.discover_ndrs(status="open", max_pages=0)
            with pytest.raises(ValueError):
                await service.discover_ndrs(status="open", max_pages=True)  # type: ignore[arg-type]

    asyncio.run(run())
    assert seen_pages == ["1", "2"]


# 7. AWB lookup query parameter on GET /v1/ndr.
def test_ndr_awb_lookup() -> None:
    captured_params: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_params.update(dict(request.url.params))
        return httpx.Response(
            200,
            json={"items": [{"ndr_id": "N-AWB", "awb": SYNTHETIC_AWB}], "next_page": None},
        )

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            result = await service.discover_ndrs(awb=f"  {SYNTHETIC_AWB}  ")
            assert len(result.items) == 1

    asyncio.run(run())
    assert captured_params["awb"] == SYNTHETIC_AWB
    assert "status" not in captured_params


# 8. Successful shipment details preserving full upstream payload.
def test_successful_shipment_details() -> None:
    captured_path: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_path.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "awb": SYNTHETIC_AWB,
                "status": "NDR",
                "timeline": [{"event": "attempted"}],
                "custom_meta": {"hub": "MUM-01"},
            },
        )

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            res = await service.get_shipment(f" {SYNTHETIC_AWB} ")
            assert res.requested_awb == SYNTHETIC_AWB
            assert res.awb == SYNTHETIC_AWB
            assert res.payload["status"] == "NDR"
            assert res.payload["timeline"] == [{"event": "attempted"}]
            assert res.payload["custom_meta"] == {"hub": "MUM-01"}

    asyncio.run(run())
    assert captured_path == [f"/v1/shipments/{SYNTHETIC_AWB}"]


# 8b. Invalid AWB rejected before any HTTP call.
@pytest.mark.parametrize("bad_awb", ["", "   ", "../secret", "AWB/123", "AWB?x=1", "A" * 65])
def test_invalid_awb_rejected_without_http_call(bad_awb: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Transport must not be called for invalid AWB")

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            with pytest.raises(ValueError) as exc_info:
                await service.get_shipment(bad_awb)
            if bad_awb.strip():
                assert bad_awb not in str(exc_info.value)

    asyncio.run(run())


# 9. Shipment not found (404 -> TMSNotFoundError).
def test_shipment_not_found() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found secret-body")

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            with pytest.raises(TMSNotFoundError) as exc_info:
                await service.get_shipment(SYNTHETIC_AWB)
            assert exc_info.value.upstream_status == 404
            assert "secret-body" not in str(exc_info.value)

    asyncio.run(run())


# 10. Successful pincode lookup (with and without explicit serviceable field).
def test_successful_pincode_lookup() -> None:
    responses = [
        httpx.Response(200, json={"pincode": "400001", "serviceable": True, "valid": True}),
        httpx.Response(200, json={"pincode": "110001", "is_deliverable": False}),
    ]
    idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        resp = responses[idx]
        idx += 1
        return resp

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            r1 = await service.check_pincode(" 400001 ")
            assert r1.requested_pincode == "400001"
            assert r1.pincode == "400001"
            assert r1.serviceable is True
            assert r1.valid is True
            assert r1.payload["valid"] is True

            # Does not invent `serviceable` or `valid` when upstream omits them.
            r2 = await service.check_pincode("110001")
            assert r2.serviceable is None
            assert r2.valid is None
            assert r2.payload["is_deliverable"] is False

    asyncio.run(run())


def test_pincode_not_found_raises_not_found_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="unknown pincode")

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            with pytest.raises(TMSNotFoundError):
                await service.check_pincode("999999")

    asyncio.run(run())


# 11. Invalid pincode rejected locally with zero HTTP requests.
@pytest.mark.parametrize(
    "bad_pincode",
    ["", "   ", "40002", "4000012", "40000A", "400-01", "४००००१", "400/01", "../400"],
)
def test_invalid_pincode_rejected_locally(bad_pincode: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Transport must not be called for invalid pincode")

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            with pytest.raises(ValueError) as exc_info:
                await service.check_pincode(bad_pincode)
            if bad_pincode.strip():
                assert bad_pincode not in str(exc_info.value)

    asyncio.run(run())


# 12. Malformed JSON raises TMSResponseError without leaking body.
def test_malformed_json_raises_response_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>broken-secret-body</html>")

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            with pytest.raises(TMSResponseError) as exc_info:
                await service.discover_ndrs(status="open")
            assert "broken-secret-body" not in str(exc_info.value)

    asyncio.run(run())


# 13. Unexpected response shapes fail domain validation cleanly.
@pytest.mark.parametrize(
    ("op", "body"),
    [
        ("ndr", {"unknown_wrapper": []}),
        ("ndr", {"items": "not-a-list"}),
        ("ndr", {"items": ["not-a-dict"]}),
        ("ndr", {"items": [], "next_page": True}),
        ("ndr", {"items": [], "next_page": 0}),
        ("ndr", {"items": [], "next_page": "cursor-token"}),
        ("shipment", {}),
        ("shipment", [{"awb": SYNTHETIC_AWB}]),
        ("shipment", {"awb": 12345}),
        ("pincode", {}),
        ("pincode", ["400001"]),
        ("pincode", {"serviceable": "yes"}),
        ("pincode", {"valid": "yes"}),
        ("pincode", {"pincode": ""}),
    ],
)
def test_unexpected_response_shapes_raise_response_error(op: str, body: object) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            with pytest.raises(TMSResponseError):
                if op == "ndr":
                    await service.discover_ndrs(status="open")
                elif op == "shipment":
                    await service.get_shipment(SYNTHETIC_AWB)
                else:
                    await service.check_pincode("400001")

    asyncio.run(run())


def test_ndr_pagination_loop_guard_raises_response_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [{"ndr_id": "LOOP"}], "next_page": 1})

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            with pytest.raises(TMSResponseError):
                await service.discover_ndrs(status="open")

    asyncio.run(run())


# 14. Existing Phase 1.2 retry & typed error passthrough (no duplicate retry loop).
def test_read_service_reuses_client_retry_behavior() -> None:
    clock = FakeClock()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="temporary outage")
        return httpx.Response(200, json={"pincode": "400001", "serviceable": True})

    async def run() -> None:
        async with _make_client(handler, max_attempts=3, clock=clock) as client:
            service = TMSReadService(client)
            res = await service.check_pincode("400001")
            assert res.serviceable is True

    asyncio.run(run())
    assert calls == 2
    assert clock.sleeps == [pytest.approx(0.5)]


@pytest.mark.parametrize(
    ("status_code", "expected_exc"),
    [
        (401, TMSAuthenticationError),
        (403, TMSPermissionError),
        (429, TMSRateLimitError),
        (500, TMSServerError),
    ],
)
def test_read_service_preserves_client_error_classification(
    status_code: int,
    expected_exc: type[Exception],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"Retry-After": "3"} if status_code == 429 else {}
        return httpx.Response(status_code, headers=headers, text="raw-upstream-err")

    async def run() -> None:
        async with _make_client(handler, max_attempts=1) as client:
            service = TMSReadService(client)
            with pytest.raises(expected_exc):
                await service.get_shipment(SYNTHETIC_AWB)

    asyncio.run(run())


def test_read_service_propagates_timeout_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("upstream slow")

    async def run() -> None:
        async with _make_client(handler, max_attempts=1) as client:
            service = TMSReadService(client)
            with pytest.raises(TMSTimeoutError):
                await service.get_shipment(SYNTHETIC_AWB)

    asyncio.run(run())


# 15. No sensitive data (API key, customer PII, raw bodies) in service/client logs.
def test_read_logging_contains_no_sensitive_data(caplog: pytest.LogCaptureFixture) -> None:
    formatter = JsonLogFormatter()
    caplog.set_level(logging.INFO, logger="app.services.tms")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "ndr_id": "N-SAFE",
                            "customer_name": "Synthetic Customer",
                            "phone": "9876543210",
                            "address": "Flat 42 Secret Lane",
                        }
                    ],
                    "next_page": None,
                },
            )
        if path.startswith("/v1/shipments/"):
            return httpx.Response(
                200,
                json={
                    "awb": SYNTHETIC_AWB,
                    "customer_name": "Synthetic Customer",
                    "phone": "9876543210",
                    "address": "Flat 42 Secret Lane",
                },
            )
        return httpx.Response(200, json={"pincode": "400001", "serviceable": True})

    async def run() -> None:
        async with _make_client(handler) as client:
            service = TMSReadService(client)
            await service.discover_ndrs(status="open", awb=SYNTHETIC_AWB)
            await service.get_shipment(SYNTHETIC_AWB)
            await service.check_pincode("400001")

    asyncio.run(run())
    formatted = "\n".join(formatter.format(r) for r in caplog.records)
    for forbidden in [
        SYNTHETIC_KEY,
        SYNTHETIC_AWB,
        "400001",
        "Bearer ",
        "Synthetic Customer",
        "9876543210",
        "Flat 42 Secret Lane",
    ]:
        assert forbidden not in formatted

    read_logs = [
        json.loads(formatter.format(r))
        for r in caplog.records
        if r.name == "app.services.tms.reads"
    ]
    assert len(read_logs) == 4
    client_paths = [
        json.loads(formatter.format(r))["context"]["path"]
        for r in caplog.records
        if r.name == "app.services.tms.client"
    ]
    assert "/v1/ndr" in client_paths
    assert "/v1/shipments/{awb}" in client_paths
    assert "/v1/pincodes/{pincode}" in client_paths
