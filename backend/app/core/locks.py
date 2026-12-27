"""Shared PostgreSQL transaction-scoped advisory locks for STOP serialization.

Both the STOP/suppression writer (Phase 2.5) and outbound action/message gates
(Subphase 2.4B.4 / Phase 2.5) MUST use this exact helper so concurrent STOP
events serialize cleanly across all conversations belonging to the same
``(tenant_id, phone_hash)`` even before any ``customer_suppressions`` row exists.

Design invariants:
    - Key derivation: ``SHA256("ndr_suppression_lock:<tenant_id>:<phone_hash>")``,
      first 8 bytes interpreted as signed big-endian int64.
    - Deduplicated and acquired in strictly ascending numeric order to prevent
      deadlocks when phone HMAC pepper rotation yields multiple candidate hashes.
    - Transaction-scoped (``pg_advisory_xact_lock``): automatically released on
      ``COMMIT`` or ``ROLLBACK`` — never held across external HTTP calls.
    - Contains zero plaintext phone numbers in lock keys, logs, or exceptions.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session


def derive_suppression_lock_key(tenant_id: UUID, phone_hash: str) -> int:
    """Derive a stable signed 64-bit advisory lock key for ``(tenant_id, phone_hash)``."""
    if not isinstance(tenant_id, UUID):
        raise TypeError("tenant_id must be a UUID.")
    if not isinstance(phone_hash, str) or not phone_hash.strip():
        raise ValueError("phone_hash must be a non-empty string.")
    material = f"ndr_suppression_lock:{tenant_id}:{phone_hash.strip()}".encode("utf-8")
    digest = hashlib.sha256(material).digest()
    return int(struct.unpack(">q", digest[:8])[0])


def derive_suppression_lock_keys(
    tenant_id: UUID,
    candidate_hashes: Iterable[str],
) -> tuple[int, ...]:
    """Return deduplicated ascending-sorted advisory lock keys for all candidates."""
    keys = {derive_suppression_lock_key(tenant_id, h) for h in candidate_hashes}
    return tuple(sorted(keys))


def acquire_suppression_advisory_locks(
    session: Session,
    *,
    tenant_id: UUID,
    candidate_hashes: Iterable[str],
) -> tuple[int, ...]:
    """Acquire ``pg_advisory_xact_lock`` for all candidate phone hashes in sorted order."""
    sorted_keys = derive_suppression_lock_keys(tenant_id, candidate_hashes)
    if not sorted_keys:
        raise ValueError("At least one candidate phone hash is required for suppression locking.")
    for lock_key in sorted_keys:
        session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_key)"),
            {"lock_key": lock_key},
        )
    return sorted_keys
