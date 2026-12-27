"""Read-only domain service for the Dellivery TMS API (Phase 1.3).

Reuses the Phase 1.1/1.2 ``TMSClient`` exclusively — no second HTTP client,
no duplicated auth, rate-limiting, or retry logic.

Scope (read-only):
    - ``GET /v1/ndr`` (single page & bounded 2-page discovery)
    - ``GET /v1/shipments/{awb}``
    - ``GET /v1/pincodes/{pincode}``

All write endpoints (reattempt, address, payment-mode, rto, opt-out) are
explicitly out of scope for Phase 1.3.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

from app.services.tms.client import TMSClient
from app.services.tms.exceptions import TMSResponseError
from app.services.tms.read_models import (
    DEFAULT_DISCOVERY_MAX_PAGES,
    DEFAULT_NDR_PER_PAGE,
    NDR_LIST_ENVELOPE_KEYS,
    NdrStatus,
    TMSNdrDiscoveryResult,
    TMSNdrItem,
    TMSNdrPage,
    TMSNdrQuery,
    TMSPincodeResponse,
    TMSShipmentResponse,
    validate_awb,
    validate_max_pages,
    validate_pincode,
)

logger = logging.getLogger(__name__)


def _parse_next_page(raw_envelope: dict[str, Any]) -> int | None:
    """Validate optional ``next_page`` field from a ``GET /v1/ndr`` envelope."""
    if "next_page" not in raw_envelope or raw_envelope["next_page"] is None:
        return None
    value = raw_envelope["next_page"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise TMSResponseError(upstream_status=200)
    return value


def _parse_ndr_page(
    payload: Any,
    *,
    requested_page: int,
    per_page: int,
) -> TMSNdrPage:
    """Apply domain-level validation to a parsed JSON ``GET /v1/ndr`` payload."""
    items_key: str | None = None
    raw_items: Any = None
    raw_envelope: dict[str, Any] | None = None
    next_page: int | None = None

    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        raw_envelope = dict(payload)
        for candidate in NDR_LIST_ENVELOPE_KEYS:
            if candidate in payload:
                items_key = candidate
                raw_items = payload[candidate]
                break
        if items_key is None:
            raise TMSResponseError(upstream_status=200)
        next_page = _parse_next_page(payload)
    else:
        raise TMSResponseError(upstream_status=200)

    if not isinstance(raw_items, list):
        raise TMSResponseError(upstream_status=200)

    items: list[TMSNdrItem] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            raise TMSResponseError(upstream_status=200)
        items.append(TMSNdrItem.model_validate(entry))

    return TMSNdrPage(
        items=tuple(items),
        next_page=next_page,
        requested_page=requested_page,
        per_page=per_page,
        items_key=items_key,
        raw_envelope=raw_envelope,
    )


def _parse_shipment_response(payload: Any, *, requested_awb: str) -> TMSShipmentResponse:
    """Apply domain-level validation to a ``GET /v1/shipments/{awb}`` JSON payload."""
    if not isinstance(payload, dict) or not payload:
        raise TMSResponseError(upstream_status=200)

    awb_value: str | None = None
    if "awb" in payload and payload["awb"] is not None:
        raw_awb = payload["awb"]
        if not isinstance(raw_awb, str) or not raw_awb.strip():
            raise TMSResponseError(upstream_status=200)
        awb_value = raw_awb.strip()

    return TMSShipmentResponse(
        requested_awb=requested_awb,
        awb=awb_value,
        payload=dict(payload),
    )


def _parse_pincode_response(payload: Any, *, requested_pincode: str) -> TMSPincodeResponse:
    """Apply domain-level validation to a ``GET /v1/pincodes/{pincode}`` JSON payload."""
    if not isinstance(payload, dict) or not payload:
        raise TMSResponseError(upstream_status=200)

    pincode_value: str | None = None
    if "pincode" in payload and payload["pincode"] is not None:
        raw_pincode = payload["pincode"]
        if not isinstance(raw_pincode, str) or not raw_pincode.strip():
            raise TMSResponseError(upstream_status=200)
        pincode_value = raw_pincode.strip()

    serviceable_value: bool | None = None
    if "serviceable" in payload and payload["serviceable"] is not None:
        raw_serviceable = payload["serviceable"]
        if not isinstance(raw_serviceable, bool):
            raise TMSResponseError(upstream_status=200)
        serviceable_value = raw_serviceable

    valid_value: bool | None = None
    if "valid" in payload and payload["valid"] is not None:
        raw_valid = payload["valid"]
        if not isinstance(raw_valid, bool):
            raise TMSResponseError(upstream_status=200)
        valid_value = raw_valid

    return TMSPincodeResponse(
        requested_pincode=requested_pincode,
        pincode=pincode_value,
        serviceable=serviceable_value,
        valid=valid_value,
        payload=dict(payload),
    )


class TMSReadService:
    """Read-only Dellivery TMS domain client backed by :class:`TMSClient`."""

    def __init__(self, client: TMSClient) -> None:
        self._client = client

    async def fetch_ndr_page(self, query: TMSNdrQuery | None = None) -> TMSNdrPage:
        """Fetch and validate one page from ``GET /v1/ndr``."""
        validated_query = query if isinstance(query, TMSNdrQuery) else TMSNdrQuery()
        payload = await self._client.request(
            "GET",
            "/v1/ndr",
            params=validated_query.to_params(),
        )
        page = _parse_ndr_page(
            payload,
            requested_page=validated_query.page,
            per_page=validated_query.per_page,
        )
        logger.info(
            "TMS NDR page fetched",
            extra={
                "context": {
                    "operation": "fetch_ndr_page",
                    "status_filter": validated_query.status,
                    "has_awb_filter": validated_query.awb is not None,
                    "page": validated_query.page,
                    "per_page": validated_query.per_page,
                    "item_count": len(page.items),
                    "has_more": page.has_more,
                }
            },
        )
        return page

    async def discover_ndrs(
        self,
        *,
        status: NdrStatus | None = None,
        start_page: int = 1,
        per_page: int = DEFAULT_NDR_PER_PAGE,
        awb: str | None = None,
        max_pages: int = DEFAULT_DISCOVERY_MAX_PAGES,
    ) -> TMSNdrDiscoveryResult:
        """Discover NDR records across at most ``max_pages`` (hard cap: 2 pages)."""
        allowed_max_pages = validate_max_pages(max_pages)
        current_query = TMSNdrQuery(
            status=status,
            page=start_page,
            per_page=per_page,
            awb=awb,
        )

        pages: list[TMSNdrPage] = []
        items: list[TMSNdrItem] = []

        while True:
            page = await self.fetch_ndr_page(current_query)
            pages.append(page)
            items.extend(page.items)

            if page.next_page is None or len(pages) >= allowed_max_pages:
                break

            if page.next_page <= current_query.page:
                # Guard against malformed upstream pagination loops.
                raise TMSResponseError(upstream_status=200)

            current_query = TMSNdrQuery(
                status=status,
                page=page.next_page,
                per_page=per_page,
                awb=awb,
            )

        last_next_page = pages[-1].next_page
        truncated = last_next_page is not None and len(pages) >= allowed_max_pages
        logger.info(
            "TMS NDR discovery completed",
            extra={
                "context": {
                    "operation": "discover_ndrs",
                    "status_filter": status,
                    "has_awb_filter": awb is not None,
                    "pages_fetched": len(pages),
                    "max_pages": allowed_max_pages,
                    "item_count": len(items),
                    "has_more": last_next_page is not None,
                    "truncated": truncated,
                }
            },
        )
        return TMSNdrDiscoveryResult(
            items=tuple(items),
            pages=tuple(pages),
            pages_fetched=len(pages),
            max_pages=allowed_max_pages,
            next_page=last_next_page,
            truncated=truncated,
        )

    async def get_shipment(self, awb: str) -> TMSShipmentResponse:
        """Fetch and validate shipment details from ``GET /v1/shipments/{awb}``."""
        clean_awb = validate_awb(awb)
        encoded_awb = quote(clean_awb, safe="")
        payload = await self._client.request("GET", f"/v1/shipments/{encoded_awb}")
        result = _parse_shipment_response(payload, requested_awb=clean_awb)
        logger.info(
            "TMS shipment fetched",
            extra={
                "context": {
                    "operation": "get_shipment",
                    "outcome": "ok",
                    "has_awb_field": result.awb is not None,
                }
            },
        )
        return result

    async def check_pincode(self, pincode: str) -> TMSPincodeResponse:
        """Validate a 6-digit pincode locally and query ``GET /v1/pincodes/{pincode}``."""
        clean_pincode = validate_pincode(pincode)
        payload = await self._client.request("GET", f"/v1/pincodes/{clean_pincode}")
        result = _parse_pincode_response(payload, requested_pincode=clean_pincode)
        logger.info(
            "TMS pincode checked",
            extra={
                "context": {
                    "operation": "check_pincode",
                    "outcome": "ok",
                    "serviceable": result.serviceable,
                }
            },
        )
        return result
