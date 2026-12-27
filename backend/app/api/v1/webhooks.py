"""TMS webhook ingestion endpoint (Phase 3.5).

HONEST CONTRACT LIMITATION (from ``docs/TMS_LIVE_CONTRACT.md`` §3):
    Webhook delivery payload schema and HMAC/signing headers remain ``[UNVERIFIED]``
    on the live Dellivery sandbox TMS. This endpoint therefore:
    - Does NOT invent or claim signature verification exists.
    - Validates strictly against supported ``ndr.created`` shapes.
    - Deduplicates idempotently via ``webhook_events (tenant_id, external_event_id)``
      and ``NdrIngestionService`` ``ON CONFLICT (tenant_id, ndr_id)``.
    - Never treats webhook events as proof of a successful TMS write.
    - Relies on polling/reconciliation as the documented fallback for missed webhooks.
"""

from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import RuntimeCrypto, get_runtime_crypto, get_runtime_session_factory
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.models.enums import NdrSource
from app.models.ops import WebhookEvent
from app.models.tenant import Tenant
from app.schemas.common import SafeResponseModel, StrictRequestModel
from app.services.ingestion.models import IngestionOutcome, TenantContext
from app.services.ingestion.service import NdrIngestionService

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def get_webhook_settings() -> Settings:
    """Injectable settings dependency for webhook enablement gating (GAP-01)."""
    return get_settings()


class TmsWebhookRequest(StrictRequestModel):
    """Minimal validated webhook envelope (signing header remains [UNVERIFIED])."""

    tenant_id: UUID
    event_type: str = Field(min_length=1, max_length=64)
    external_event_id: str | None = Field(default=None, max_length=128)
    data: dict[str, Any]


class TmsWebhookResponse(SafeResponseModel):
    status: str
    duplicate: bool = False
    signature_verified: bool = False
    ndr_event_id: UUID | None = None


@router.post(
    "/tms",
    response_model=TmsWebhookResponse,
    status_code=status.HTTP_200_OK,
)
async def ingest_tms_webhook(
    body: TmsWebhookRequest,
    settings: Settings = Depends(get_webhook_settings),
    session_factory: sessionmaker[Session] = Depends(get_runtime_session_factory),
    crypto: RuntimeCrypto = Depends(get_runtime_crypto),
) -> TmsWebhookResponse:
    """Idempotently ingest a supported ``ndr.created`` webhook event.

    GAP-01 fail-closed gate:
        Because the live TMS webhook signing contract remains ``[UNVERIFIED]``,
        unsigned webhook ingestion is **disabled by default** and **forbidden**
        in staging/production. Never trust request-body ``tenant_id`` as proof
        of tenant identity. Use scheduled TMS polling until a real signed
        contract is verified and implemented.
    """
    if settings.app_env in ("production", "staging") or not settings.allow_unverified_webhooks:
        raise AppError(
            "Webhook ingestion is disabled until the TMS signing contract is verified.",
            code="webhook_disabled_unverified_contract",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if body.event_type != "ndr.created":
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)

    with session_factory() as session:
        tenant = session.execute(
            select(Tenant.id, Tenant.is_eval_tenant).where(Tenant.id == body.tenant_id)
        ).one_or_none()
        if tenant is None or tenant.is_eval_tenant:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

    # Deduplicate external_event_id atomically when provided.
    if body.external_event_id:
        with session_factory() as session:
            with session.begin():
                ev_id = session.execute(
                    pg_insert(WebhookEvent)
                    .values(
                        id=uuid.uuid4(),
                        tenant_id=body.tenant_id,
                        event_type=body.event_type,
                        external_event_id=body.external_event_id,
                        ndr_id=str(body.data.get("ndr_id")) if body.data.get("ndr_id") else None,
                        processed_status="RECEIVED",
                    )
                    .on_conflict_do_nothing(
                        index_elements=["tenant_id", "external_event_id"],
                        index_where=(WebhookEvent.external_event_id.is_not(None)),
                    )
                    .returning(WebhookEvent.id)
                ).scalar_one_or_none()
                if ev_id is None:
                    return TmsWebhookResponse(
                        status="duplicate",
                        duplicate=True,
                        signature_verified=False,
                    )

    ing = NdrIngestionService(phone_hasher=crypto.phone_hasher, cipher=crypto.cipher)
    with session_factory() as session:
        res = ing.ingest_event(
            session,
            tenant=TenantContext(tenant_id=body.tenant_id, is_eval=False, channel="chat"),
            raw_event=body.data,
            source=NdrSource.WEBHOOK,
        )
    if res.outcome == IngestionOutcome.REJECTED:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)

    return TmsWebhookResponse(
        status="duplicate" if res.outcome == IngestionOutcome.DUPLICATE else "ingested",
        duplicate=(res.outcome == IngestionOutcome.DUPLICATE),
        signature_verified=False,
        ndr_event_id=res.ndr_event_id,
    )
