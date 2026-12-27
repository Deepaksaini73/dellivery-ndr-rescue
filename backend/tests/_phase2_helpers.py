"""Shared synthetic fixtures & helpers for Phase 2 PostgreSQL integration tests."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.models.conversation import Conversation, ConversationState
from app.models.enums import (
    ConversationOwner,
    ConversationStateCode,
    NdrSource,
    OptOutConfirmationStatus,
)
from app.models.shipment import NdrEvent, Shipment
from app.models.tenant import Tenant
from app.services.tms.client import TMSClient
from app.services.tms.config import TMSClientConfig
from app.services.tms.rate_limiter import KeyedRateLimiterRegistry
from app.services.tms.retry import RetryPolicy

SYN_BASE_URL = "https://tms.example.test"
SYN_API_KEY = "syn-test-key-00000000"
FIXED_NOW_UTC = datetime(2026, 12, 23, 6, 0, 0, tzinfo=timezone.utc)  # Wednesday 11:30 IST
VALID_REATTEMPT_DATE = "2026-12-24"  # Thursday IST (+1 day)
VALID_REATTEMPT_DATE_2 = "2026-12-25"  # Friday IST (+2 days)
VALID_ADDRESS = {
    "line1": "Flat 12B Sample Tower",
    "landmark": "Near Demo Park",
    "city": "Mumbai",
    "pincode": "400001",
}


def make_crypto(*, pepper_version: str = "v1", pepper_byte: bytes = b"p" * 32, previous_peppers: dict[str, bytes] | None = None) -> tuple[PIIEnvelopeCipher, PhoneHasher]:
    cipher = PIIEnvelopeCipher(active_key=bytes([9]) * 32, key_version="v1")
    hasher = PhoneHasher(pepper=pepper_byte, key_version=pepper_version, previous_peppers=previous_peppers)
    return cipher, hasher


def make_single_attempt_client(
    handler,
    *,
    max_attempts: int = 1,
    total_deadline_seconds: float = 45.0,
) -> TMSClient:
    cfg = TMSClientConfig(
        base_url=SYN_BASE_URL,
        api_key=SYN_API_KEY,
        connect_timeout_seconds=5.0,
        read_timeout_seconds=5.0,
        total_timeout_seconds=10.0,
        retry_policy=RetryPolicy(
            max_attempts=max_attempts,
            max_total_deadline_seconds=total_deadline_seconds,
        ),
    )
    return TMSClient(
        cfg,
        transport=httpx.MockTransport(handler),
        rate_limiter_registry=KeyedRateLimiterRegistry(),
    )


def seed_chain(
    engine,
    *,
    cipher: PIIEnvelopeCipher,
    phone_hasher: PhoneHasher,
    tenant_id: uuid.UUID | None = None,
    phone: str = "9876543210",
    awb: str | None = None,
    ndr_id: str | None = None,
    state: ConversationStateCode = ConversationStateCode.WAITING_FOR_CUSTOMER,
    owner: ConversationOwner = ConversationOwner.AI,
    owner_version: int = 1,
    customer_phone_enc_override: str | None = None,
    use_null_phone_enc: bool = False,
) -> dict[str, uuid.UUID | str]:
    """Create tenant (if new) + shipment + ndr + conversation + conversation_state."""
    tid = tenant_id or uuid.uuid4()
    sid = uuid.uuid4()
    nid = uuid.uuid4()
    cid = uuid.uuid4()
    awb_val = awb or f"SYNAWB{sid.hex[:10].upper()}"
    ndr_val = ndr_id or f"NDR-{nid.hex[:10].upper()}"

    if use_null_phone_enc:
        phone_enc = None
    elif customer_phone_enc_override is not None:
        phone_enc = customer_phone_enc_override
    else:
        phone_enc = cipher.encrypt(f"+91{phone[-10:]}", aad=f"{tid}:customer_phone_enc")
    phone_hash = phone_hasher.hash_phone(phone)

    with Session(engine) as session:
        with session.begin():
            existing_tenant = session.get(Tenant, tid)
            if existing_tenant is None:
                session.add(Tenant(id=tid, name=f"p2-tenant-{tid}", is_eval_tenant=False))
                session.flush()
            session.add(
                Shipment(
                    id=sid,
                    tenant_id=tid,
                    awb=awb_val,
                    brand_name="DemoBrand",
                    payment_mode="COD",
                    cod_amount_inr=900,
                    customer_name=None,
                    customer_phone_hash=phone_hash,
                    customer_phone_enc=phone_enc,
                    city="Mumbai",
                    pincode="400001",
                    preferred_language="en",
                )
            )
            session.flush()
            session.add(
                NdrEvent(
                    id=nid,
                    tenant_id=tid,
                    shipment_id=sid,
                    ndr_id=ndr_val,
                    reason_code="CUSTOMER_UNAVAILABLE",
                    attempt_no=1,
                    attempted_at=FIXED_NOW_UTC,
                    source=NdrSource.POLL.value,
                )
            )
            session.flush()
            session.add(
                Conversation(
                    id=cid,
                    tenant_id=tid,
                    ndr_event_id=nid,
                    shipment_id=sid,
                    channel="chat",
                    detected_language="en",
                    is_eval=False,
                    started_at=FIXED_NOW_UTC,
                )
            )
            session.flush()
            session.add(
                ConversationState(
                    conversation_id=cid,
                    state=state.value,
                    owner=owner.value,
                    owner_version=owner_version,
                    reminder_count=0,
                    low_conf_count=0,
                    opt_out_confirmation_status=OptOutConfirmationStatus.NONE.value,
                    updated_at=FIXED_NOW_UTC,
                )
            )
    return {
        "tenant_id": tid,
        "shipment_id": sid,
        "ndr_event_id": nid,
        "conversation_id": cid,
        "awb": awb_val,
        "ndr_id": ndr_val,
    }


def cleanup_tenant(engine, tenant_id: uuid.UUID) -> None:
    """Clean committed synthetic rows in FK-safe order."""
    with engine.begin() as conn:
        for stmt in [
            "DELETE FROM audit_logs WHERE tenant_id = :t",
            "DELETE FROM background_jobs WHERE tenant_id = :t",
            "DELETE FROM human_assignments WHERE tenant_id = :t",
            "DELETE FROM messages WHERE tenant_id = :t",
            "DELETE FROM action_attempts WHERE tenant_id = :t",
            "DELETE FROM action_requests WHERE tenant_id = :t",
            "DELETE FROM shipment_timeline WHERE tenant_id = :t",
            "DELETE FROM conversation_state WHERE conversation_id IN (SELECT id FROM conversations WHERE tenant_id = :t)",
            "DELETE FROM conversations WHERE tenant_id = :t",
            "DELETE FROM ndr_events WHERE tenant_id = :t",
            "DELETE FROM shipments WHERE tenant_id = :t",
            "DELETE FROM customer_suppressions WHERE tenant_id = :t",
            "DELETE FROM tenants WHERE id = :t",
        ]:
            conn.execute(text(stmt), {"t": tenant_id})
