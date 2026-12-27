"""Idempotent write-operation domain service for the Dellivery TMS API (Phase 1.4).

Reuses the Phase 1.1/1.2 ``TMSClient`` exclusively — no second HTTP client,
no duplicated auth, rate-limiting, or retry logic.

Write-safety invariants enforced on every method:
    1. A caller-supplied, persistent ``idempotency_key`` is REQUIRED (never auto-generated).
    2. Requests pass ``retry_safe=True`` and ``idempotency_key=<same key>`` so Phase 1.2
       retries only pre-send/5xx/429 transient errors with the exact same key and payload.
    3. ``retry_on_ambiguous_timeout=False`` is ALWAYS enforced so lost-response post-send
       timeouts/drops surface ``ambiguous=True`` errors for ``UNKNOWN`` reconciliation rather
       than blindly retrying.
    4. Never logs customer PII, address fields, notes, reasons, raw AWBs, or idempotency keys.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from app.services.tms.client import TMSClient
from app.services.tms.exceptions import TMSResponseError
from app.services.tms.read_models import validate_awb
from app.services.tms.write_models import (
    TMSAddressUpdateRequest,
    TMSOptOutRequest,
    TMSPaymentModeRequest,
    TMSReattemptRequest,
    TMSRtoRequest,
    TMSWriteResponse,
    WriteOperation,
    validate_idempotency_key,
    validate_reattempt_date,
)

logger = logging.getLogger(__name__)


def _parse_write_response(
    payload: Any,
    *,
    operation: WriteOperation,
    requested_awb: str,
) -> TMSWriteResponse:
    """Validate write response shape without discarding upstream fields or inventing keys."""
    if payload is None:
        return TMSWriteResponse(
            operation=operation,
            requested_awb=requested_awb,
            payload=None,
            http_no_content=True,
        )
    if not isinstance(payload, dict):
        raise TMSResponseError(upstream_status=200)
    payment_link: str | None = None
    if operation == "payment_mode":
        raw_link = payload.get("payment_link")
        if isinstance(raw_link, str) and raw_link.strip().startswith(("http://", "https://")):
            payment_link = raw_link.strip()
    return TMSWriteResponse(
        operation=operation,
        requested_awb=requested_awb,
        payload=dict(payload),
        http_no_content=False,
        payment_link=payment_link,
    )


class TMSWriteService:
    """Idempotent Dellivery TMS write boundary backed by :class:`TMSClient`."""

    def __init__(
        self,
        client: TMSClient,
        *,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self._utc_clock = utc_clock or (lambda: datetime.now(timezone.utc))

    async def _post_write(
        self,
        *,
        operation: WriteOperation,
        awb: str,
        suffix: str,
        body: dict[str, Any],
        idempotency_key: str,
    ) -> TMSWriteResponse:
        clean_awb = validate_awb(awb)
        clean_key = validate_idempotency_key(idempotency_key)
        encoded_awb = quote(clean_awb, safe="")
        raw_payload = await self._client.request(
            "POST",
            f"/v1/shipments/{encoded_awb}/{suffix}",
            json=body,
            retry_safe=True,
            idempotency_key=clean_key,
            retry_on_ambiguous_timeout=False,
        )
        result = _parse_write_response(
            raw_payload,
            operation=operation,
            requested_awb=clean_awb,
        )
        logger.info(
            "TMS write operation completed",
            extra={
                "context": {
                    "operation": operation,
                    "outcome": "ok_no_content" if result.http_no_content else "ok",
                    "has_payload": result.payload is not None,
                }
            },
        )
        return result

    async def schedule_reattempt(
        self,
        awb: str,
        request: TMSReattemptRequest,
        *,
        idempotency_key: str,
    ) -> TMSWriteResponse:
        """Schedule a reattempt (IST today..+3 days, excluding Sunday)."""
        validate_reattempt_date(request.date, now_utc=self._utc_clock())
        return await self._post_write(
            operation="reattempt",
            awb=awb,
            suffix="reattempt",
            body=request.to_payload(),
            idempotency_key=idempotency_key,
        )

    async def update_address(
        self,
        awb: str,
        request: TMSAddressUpdateRequest,
        *,
        idempotency_key: str,
    ) -> TMSWriteResponse:
        """Update shipment delivery address (caller must check pincode serviceability first)."""
        return await self._post_write(
            operation="address_update",
            awb=awb,
            suffix="address",
            body=request.to_payload(),
            idempotency_key=idempotency_key,
        )

    async def convert_to_prepaid(
        self,
        awb: str,
        request: TMSPaymentModeRequest | None = None,
        *,
        idempotency_key: str,
    ) -> TMSWriteResponse:
        """Switch shipment payment mode to prepaid (never fabricates a payment URL)."""
        validated = request if request is not None else TMSPaymentModeRequest()
        return await self._post_write(
            operation="payment_mode",
            awb=awb,
            suffix="payment-mode",
            body=validated.to_payload(),
            idempotency_key=idempotency_key,
        )

    async def mark_rto(
        self,
        awb: str,
        request: TMSRtoRequest,
        *,
        idempotency_key: str,
    ) -> TMSWriteResponse:
        """Mark shipment Return to Origin (RTO)."""
        return await self._post_write(
            operation="rto",
            awb=awb,
            suffix="rto",
            body=request.to_payload(),
            idempotency_key=idempotency_key,
        )

    async def opt_out(
        self,
        awb: str,
        *,
        idempotency_key: str,
    ) -> TMSWriteResponse:
        """Record customer opt-out in TMS using an empty JSON object payload."""
        return await self._post_write(
            operation="opt_out",
            awb=awb,
            suffix="opt-out",
            body=TMSOptOutRequest().to_payload(),
            idempotency_key=idempotency_key,
        )
