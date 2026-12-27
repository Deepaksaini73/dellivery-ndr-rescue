"""Tenant-scoped, atomic, idempotent NDR ingestion service (Subphase 2.2).

Guarantees:
    - Single atomic DB transaction (or savepoint when nested in a caller transaction).
    - PostgreSQL ``ON CONFLICT`` deduplication on ``(tenant_id, awb)`` for shipments,
      ``(tenant_id, ndr_id)`` for NDR events, and ``(tenant_id, dedup_key)`` (active)
      for ``background_jobs`` — safe under concurrent duplicate ingestion.
    - Existing ``customer_suppressions`` records are never deleted or weakened;
      suppressed customers transition directly to ``OPTED_OUT`` with zero contact
      job enqueued.
    - Plaintext phone numbers and street addresses are NEVER persisted or logged;
      AES-256-GCM (w/ tenant+column AAD) encrypts ``*_enc`` columns and versioned
      HMAC-SHA256 hashes phones for suppression matching.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.models.conversation import Conversation, ConversationState
from app.models.enums import (
    BackgroundJobStatus,
    ConversationOwner,
    ConversationStateCode,
    NdrSource,
    OptOutConfirmationStatus,
    TimelineActor,
)
from app.models.ops import BackgroundJob
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.models.tenant import CustomerSuppression, Tenant
from app.services.ingestion.models import (
    IngestionOutcome,
    IngestionResult,
    IngestionValidationError,
    NormalizedNdrPayload,
    TenantContext,
    parse_tms_ndr_event,
)
from app.services.tms.read_models import TMSNdrItem

logger = logging.getLogger(__name__)

INITIATE_CONTACT_JOB_TYPE = "INITIATE_CONTACT"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class NdrIngestionService:
    """Atomic, tenant-scoped NDR ingestion service backed by PostgreSQL."""

    def __init__(
        self,
        *,
        phone_hasher: PhoneHasher,
        cipher: PIIEnvelopeCipher,
    ) -> None:
        self._phone_hasher = phone_hasher
        self._cipher = cipher

    def ingest_event(
        self,
        session: Session,
        *,
        tenant: TenantContext,
        raw_event: Mapping[str, Any] | TMSNdrItem,
        source: NdrSource,
    ) -> IngestionResult:
        """Atomically validate, deduplicate, and persist one incoming TMS NDR event."""
        try:
            event = parse_tms_ndr_event(raw_event)
        except IngestionValidationError as exc:
            logger.warning(
                "NDR ingestion rejected",
                extra={
                    "context": {
                        "operation": "ingest_ndr",
                        "outcome": IngestionOutcome.REJECTED.value,
                        "source": source.value,
                        "rejection_code": exc.code,
                    }
                },
            )
            return IngestionResult(
                outcome=IngestionOutcome.REJECTED,
                tenant_id=tenant.tenant_id,
                source=source,
                rejection_code=exc.code,
                rejection_reason=exc.safe_message,
            )

        tx_ctx = session.begin_nested() if session.in_transaction() else session.begin()
        with tx_ctx:
            db_tenant = session.execute(
                select(Tenant.id, Tenant.is_eval_tenant).where(Tenant.id == tenant.tenant_id)
            ).one_or_none()
            if db_tenant is None:
                return self._reject(
                    tenant_id=tenant.tenant_id,
                    source=source,
                    code="tenant_not_found",
                    reason="Tenant context does not exist.",
                )
            if db_tenant.is_eval_tenant and not tenant.is_eval:
                return self._reject(
                    tenant_id=tenant.tenant_id,
                    source=source,
                    code="tenant_eval_mismatch",
                    reason="Eval tenant events must be marked is_eval=true.",
                )

            phone_hash = self._phone_hasher.hash_phone(event.customer_phone_normalized)
            shipment_id = self._get_or_create_shipment(
                session,
                tenant_id=tenant.tenant_id,
                event=event,
                phone_hash=phone_hash,
            )
            ndr_event_id, inserted_new = self._insert_ndr_if_new(
                session,
                tenant_id=tenant.tenant_id,
                shipment_id=shipment_id,
                event=event,
                source=source,
            )

            if not inserted_new:
                existing_conv = session.execute(
                    select(Conversation.id, ConversationState.state)
                    .outerjoin(
                        ConversationState,
                        ConversationState.conversation_id == Conversation.id,
                    )
                    .where(
                        Conversation.tenant_id == tenant.tenant_id,
                        Conversation.ndr_event_id == ndr_event_id,
                    )
                ).one_or_none()
                existing_conv_id = existing_conv.id if existing_conv else None
                existing_state = (
                    ConversationStateCode(existing_conv.state)
                    if existing_conv and existing_conv.state is not None
                    else None
                )
                self._log_result(
                    outcome=IngestionOutcome.DUPLICATE,
                    source=source,
                    is_eval=tenant.is_eval,
                    suppressed=(existing_state == ConversationStateCode.OPTED_OUT),
                    contact_eligible=False,
                    event=event,
                )
                return IngestionResult(
                    outcome=IngestionOutcome.DUPLICATE,
                    tenant_id=tenant.tenant_id,
                    source=source,
                    shipment_id=shipment_id,
                    ndr_event_id=ndr_event_id,
                    conversation_id=existing_conv_id,
                    conversation_state=existing_state,
                    suppressed=(existing_state == ConversationStateCode.OPTED_OUT),
                    contact_eligible=False,
                )

            suppression_id = session.execute(
                select(CustomerSuppression.id).where(
                    CustomerSuppression.tenant_id == tenant.tenant_id,
                    CustomerSuppression.phone_hash == phone_hash,
                )
            ).scalar_one_or_none()
            is_suppressed = suppression_id is not None

            target_state = (
                ConversationStateCode.OPTED_OUT
                if is_suppressed
                else ConversationStateCode.CONTACT_PENDING
            )
            conversation_id = uuid.uuid4()
            now = _utcnow()
            session.add(
                Conversation(
                    id=conversation_id,
                    tenant_id=tenant.tenant_id,
                    ndr_event_id=ndr_event_id,
                    shipment_id=shipment_id,
                    channel=tenant.channel,
                    detected_language=event.preferred_language,
                    is_eval=tenant.is_eval,
                    started_at=now,
                )
            )
            session.flush()
            session.add(
                ConversationState(
                    conversation_id=conversation_id,
                    state=target_state.value,
                    owner=ConversationOwner.AI.value,
                    owner_version=1,
                    reminder_count=0,
                    low_conf_count=0,
                    opt_out_confirmation_status=OptOutConfirmationStatus.NONE.value,
                    updated_at=now,
                )
            )
            session.add(
                ShipmentTimeline(
                    id=uuid.uuid4(),
                    tenant_id=tenant.tenant_id,
                    shipment_id=shipment_id,
                    ndr_event_id=ndr_event_id,
                    event_type="NDR_INGESTED",
                    actor=TimelineActor.SYSTEM.value,
                    # Strictly PII-free summary & metadata.
                    summary=(
                        "NDR ingested; contact suppressed due to existing opt-out."
                        if is_suppressed
                        else f"NDR ingested (attempt {event.attempt_no}, reason {event.reason_code})."
                    ),
                    metadata_json={
                        "reason_code": event.reason_code,
                        "attempt_no": event.attempt_no,
                        "source": source.value,
                        "suppressed": is_suppressed,
                    },
                    created_at=now,
                )
            )

            job_id: uuid.UUID | None = None
            if not is_suppressed:
                dedup_key = f"initiate_contact:{ndr_event_id}"
                job_stmt = (
                    pg_insert(BackgroundJob)
                    .values(
                        id=uuid.uuid4(),
                        tenant_id=tenant.tenant_id,
                        conversation_id=conversation_id,
                        job_type=INITIATE_CONTACT_JOB_TYPE,
                        dedup_key=dedup_key,
                        payload_json={
                            "conversation_id": str(conversation_id),
                            "ndr_event_id": str(ndr_event_id),
                            "shipment_id": str(shipment_id),
                        },
                        status=BackgroundJobStatus.PENDING.value,
                        run_at=now,
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["tenant_id", "dedup_key"],
                        index_where=text("status IN ('PENDING', 'RUNNING')"),
                    )
                    .returning(BackgroundJob.id)
                )
                job_id = session.execute(job_stmt).scalar_one_or_none()

            session.flush()

        outcome = IngestionOutcome.SUPPRESSED if is_suppressed else IngestionOutcome.INGESTED
        self._log_result(
            outcome=outcome,
            source=source,
            is_eval=tenant.is_eval,
            suppressed=is_suppressed,
            contact_eligible=(not is_suppressed),
            event=event,
        )
        return IngestionResult(
            outcome=outcome,
            tenant_id=tenant.tenant_id,
            source=source,
            shipment_id=shipment_id,
            ndr_event_id=ndr_event_id,
            conversation_id=conversation_id,
            conversation_state=target_state,
            background_job_id=job_id,
            suppressed=is_suppressed,
            contact_eligible=(not is_suppressed),
        )

    def _get_or_create_shipment(
        self,
        session: Session,
        *,
        tenant_id: uuid.UUID,
        event: NormalizedNdrPayload,
        phone_hash: str,
    ) -> uuid.UUID:
        now = _utcnow()
        phone_enc = self._cipher.encrypt(
            event.customer_phone_normalized,
            aad=f"{tenant_id}:customer_phone_enc",
        )
        address_enc = (
            self._cipher.encrypt(
                event.address_line1,
                aad=f"{tenant_id}:address_line1_enc",
            )
            if event.address_line1
            else None
        )
        insert_stmt = (
            pg_insert(Shipment)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                awb=event.awb,
                brand_name=event.brand_name,
                payment_mode=event.payment_mode,
                cod_amount_inr=event.cod_amount_inr,
                customer_name=None,  # PII minimization: never store plaintext name.
                customer_phone_hash=phone_hash,
                customer_phone_enc=phone_enc,
                city=event.city,
                pincode=event.pincode,
                address_line1_enc=address_enc,
                preferred_language=event.preferred_language,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "awb"])
            .returning(Shipment.id)
        )
        created_id = session.execute(insert_stmt).scalar_one_or_none()
        if created_id is not None:
            return created_id
        existing_id = session.execute(
            select(Shipment.id).where(
                Shipment.tenant_id == tenant_id,
                Shipment.awb == event.awb,
            )
        ).scalar_one()
        return existing_id

    def _insert_ndr_if_new(
        self,
        session: Session,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        event: NormalizedNdrPayload,
        source: NdrSource,
    ) -> tuple[uuid.UUID, bool]:
        insert_stmt = (
            pg_insert(NdrEvent)
            .values(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                ndr_id=event.ndr_id,
                reason_code=event.reason_code,
                courier_remark=event.courier_remark,
                attempt_no=event.attempt_no,
                attempted_at=event.attempted_at,
                source=source.value,
                items_json=event.items_json,
                created_at=_utcnow(),
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "ndr_id"])
            .returning(NdrEvent.id)
        )
        created_id = session.execute(insert_stmt).scalar_one_or_none()
        if created_id is not None:
            return created_id, True
        existing_id = session.execute(
            select(NdrEvent.id).where(
                NdrEvent.tenant_id == tenant_id,
                NdrEvent.ndr_id == event.ndr_id,
            )
        ).scalar_one()
        return existing_id, False

    @staticmethod
    def _reject(
        *,
        tenant_id: uuid.UUID,
        source: NdrSource,
        code: str,
        reason: str,
    ) -> IngestionResult:
        logger.warning(
            "NDR ingestion rejected",
            extra={
                "context": {
                    "operation": "ingest_ndr",
                    "outcome": IngestionOutcome.REJECTED.value,
                    "source": source.value,
                    "rejection_code": code,
                }
            },
        )
        return IngestionResult(
            outcome=IngestionOutcome.REJECTED,
            tenant_id=tenant_id,
            source=source,
            rejection_code=code,
            rejection_reason=reason,
        )

    @staticmethod
    def _log_result(
        *,
        outcome: IngestionOutcome,
        source: NdrSource,
        is_eval: bool,
        suppressed: bool,
        contact_eligible: bool,
        event: NormalizedNdrPayload,
    ) -> None:
        logger.info(
            "NDR ingestion processed",
            extra={
                "context": {
                    "operation": "ingest_ndr",
                    "outcome": outcome.value,
                    "source": source.value,
                    "is_eval": is_eval,
                    "suppressed": suppressed,
                    "contact_eligible": contact_eligible,
                    "reason_code": event.reason_code,
                    "attempt_no": event.attempt_no,
                }
            },
        )
