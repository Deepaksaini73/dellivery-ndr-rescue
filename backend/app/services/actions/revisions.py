"""Immutable ActionRequest revision creator and preflight validator (Subphase 2.4B.3).

Design invariants:
    - Reuses existing TMS write request models (``.to_payload()``), Phase 2.1
      canonical hashing (``compute_payload_hash()`` / ``is_valid_sha256_hex()``),
      AES-256-GCM phone decryption + rotated HMAC candidates, and Phase 2.3
      deterministic policy checks.
    - Revision creation locks the parent ``ndr_events`` row (``FOR UPDATE``) and
      relies on PostgreSQL unique/partial indexes as final concurrency guards.
    - Previous ``SUCCEEDED`` revisions remain ``SUCCEEDED`` (with ``is_current=false``)
      until the new revision itself succeeds — never marked ``SUPERSEDED`` early.
    - Competing active-action check always excludes ``id != :action_request_id``.
    - ``OPT_OUT`` remains allowed even while locally suppressed; all other actions
      fail closed on suppression, ``OPTED_OUT``, or phone decryption/HMAC errors.
    - Never performs external HTTP calls while a database transaction or lock is open.
    - Never logs or echoes PII, payloads, AWBs, pincodes, or idempotency keys.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.crypto import CryptoError, PIIEnvelopeCipher, PhoneHasher
from app.core.hashing import compute_payload_hash, is_valid_sha256_hex
from app.models.action import ActionRequest
from app.models.conversation import Conversation, ConversationState
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    ConversationStateCode,
    TimelineActor,
)
from app.models.ops import AuditLog
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.services.actions.exceptions import (
    ActionConflictError,
    ActionHashMismatchError,
    ActionNotFoundError,
    ActionPreflightError,
    ActionSuppressedError,
    ActionValidationError,
)
from app.services.rules.address import validate_address_with_serviceability
from app.services.rules.models import RuleStatus
from app.services.rules.pincode import PincodePolicy
from app.services.rules.policy import evaluate_contact_eligibility, validate_reattempt_policy
from app.services.tms.write_models import (
    MAX_IDEMPOTENCY_KEY_LENGTH,
    TMSAddressUpdateRequest,
    TMSOptOutRequest,
    TMSPaymentModeRequest,
    TMSReattemptRequest,
    TMSRtoRequest,
    validate_idempotency_key,
)

logger = logging.getLogger(__name__)

ACTIVE_ACTION_STATUSES: tuple[str, ...] = (
    ActionStatus.PENDING.value,
    ActionStatus.IN_PROGRESS.value,
    ActionStatus.UNKNOWN.value,
)
MAX_BUSINESS_INTENT_ID_LENGTH = 128


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def generate_idempotency_key(tenant_id: UUID, action_id: UUID) -> str:
    """Mint an opaque, PII-free idempotency key unique per action revision."""
    key = f"act-{tenant_id.hex[:8]}-{action_id.hex}"
    return validate_idempotency_key(key)


def validate_business_intent_id(business_intent_id: str | None) -> str:
    """Validate non-blank bounded caller-supplied business intent identifier."""
    if not isinstance(business_intent_id, str):
        raise ActionValidationError("invalid_business_intent_id", "business_intent_id must be a string.")
    cleaned = business_intent_id.strip()
    if not cleaned:
        raise ActionValidationError("invalid_business_intent_id", "business_intent_id must not be blank.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ActionValidationError(
            "invalid_business_intent_id",
            "business_intent_id must not contain control characters.",
        )
    if len(cleaned) > MAX_BUSINESS_INTENT_ID_LENGTH:
        raise ActionValidationError(
            "invalid_business_intent_id",
            f"business_intent_id exceeds max length {MAX_BUSINESS_INTENT_ID_LENGTH}.",
        )
    return cleaned


def validate_and_canonicalize_action_payload(
    action_type: ActionType,
    raw_payload: Mapping[str, Any] | BaseModel,
) -> dict[str, Any]:
    """Validate payload with the existing TMS write model and return ``.to_payload()``."""
    model_map: dict[ActionType, type[BaseModel]] = {
        ActionType.REATTEMPT: TMSReattemptRequest,
        ActionType.ADDRESS_UPDATE: TMSAddressUpdateRequest,
        ActionType.PREPAID: TMSPaymentModeRequest,
        ActionType.RTO: TMSRtoRequest,
        ActionType.OPT_OUT: TMSOptOutRequest,
    }
    model_cls = model_map.get(action_type)
    if model_cls is None:
        raise ActionValidationError("unsupported_action_type", "Unsupported action type.")

    try:
        if isinstance(raw_payload, BaseModel):
            if not isinstance(raw_payload, model_cls):
                raise ActionValidationError("invalid_payload_model", "Payload model does not match action type.")
            validated = raw_payload
        elif isinstance(raw_payload, Mapping):
            validated = model_cls.model_validate(dict(raw_payload))
        else:
            raise ActionValidationError("invalid_payload_type", "Action payload must be a mapping or request model.")
    except ValidationError as exc:
        raise ActionValidationError("invalid_action_payload", "Action payload failed schema validation.") from exc

    canonical: dict[str, Any] = validated.to_payload()  # type: ignore[attr-defined]
    if action_type == ActionType.PREPAID and canonical != {"mode": "prepaid"}:
        raise ActionValidationError("invalid_prepaid_payload", "Prepaid payload must be {'mode': 'prepaid'}.")
    if action_type == ActionType.OPT_OUT and canonical != {}:
        raise ActionValidationError("invalid_opt_out_payload", "Opt-out payload must be an empty object.")
    return canonical


class ActionRevisionResult(BaseModel):
    """Typed PII-free result returned by revision creation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_request_id: UUID
    tenant_id: UUID
    ndr_event_id: UUID
    conversation_id: UUID
    action_type: ActionType
    business_intent_id: str
    revision_no: int
    supersedes_action_id: UUID | None
    payload_hash: str
    idempotency_key: str = Field(repr=False)
    status: ActionStatus
    is_current: bool
    created: bool


class PreflightResult(BaseModel):
    """Typed PII-free outcome returned by preflight validation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ok: bool
    reason_code: str
    action_request_id: UUID
    tenant_id: UUID
    ndr_event_id: UUID
    conversation_id: UUID
    shipment_id: UUID | None = None
    awb: str | None = None
    action_type: ActionType | None = None
    payload_hash: str | None = None
    suppressed: bool = False

    def __repr__(self) -> str:
        return (
            f"PreflightResult(ok={self.ok!r}, reason_code={self.reason_code!r}, "
            f"action_request_id={self.action_request_id!r}, action_type={self.action_type!r}, "
            f"suppressed={self.suppressed!r})"
        )


def _decrypt_customer_phone(
    *,
    cipher: PIIEnvelopeCipher,
    tenant_id: UUID,
    customer_phone_enc: str | None,
) -> str:
    """Decrypt customer phone strictly in memory using tenant+column AAD."""
    if not customer_phone_enc or not isinstance(customer_phone_enc, str):
        raise ActionSuppressedError("missing_encrypted_phone")
    try:
        phone = cipher.decrypt(customer_phone_enc, aad=f"{tenant_id}:customer_phone_enc")
    except CryptoError as exc:
        raise ActionSuppressedError("phone_decryption_failed") from exc
    if not phone or not phone.strip():
        raise ActionSuppressedError("missing_decrypted_phone")
    return phone


async def _validate_external_policy_for_payload(
    *,
    action_type: ActionType,
    canonical_payload: Mapping[str, Any],
    pincode_policy: PincodePolicy | None,
    now_utc: datetime,
) -> None:
    """Run deterministic policy checks (including async TMS pincode check OUTSIDE DB locks)."""
    if action_type == ActionType.REATTEMPT:
        decision = validate_reattempt_policy(
            target_date=canonical_payload.get("date"),
            slot=canonical_payload.get("slot"),
            now_utc=now_utc,
        )
        if not decision.allowed:
            raise ActionValidationError(decision.reason_code, decision.message)
        return

    if action_type == ActionType.ADDRESS_UPDATE:
        if pincode_policy is None:
            raise ActionValidationError(
                "pincode_policy_required",
                "Pincode serviceability policy is required for address updates.",
            )
        decision, _ = await validate_address_with_serviceability(
            pincode_policy,
            line1=canonical_payload.get("line1"),
            landmark=canonical_payload.get("landmark"),
            city=canonical_payload.get("city"),
            pincode=canonical_payload.get("pincode"),
        )
        if not decision.allowed:
            raise ActionValidationError(decision.reason_code, decision.message)
        return

    if action_type == ActionType.PREPAID:
        if dict(canonical_payload) != {"mode": "prepaid"}:
            raise ActionValidationError("invalid_prepaid_payload", "Prepaid payload must be {'mode': 'prepaid'}.")
        return

    if action_type == ActionType.RTO:
        reason = canonical_payload.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ActionValidationError("invalid_rto_reason", "RTO reason must be non-blank.")
        return

    if action_type == ActionType.OPT_OUT:
        if dict(canonical_payload) != {}:
            raise ActionValidationError("invalid_opt_out_payload", "Opt-out payload must be {}.")
        return

    raise ActionValidationError("unsupported_action_type", "Unsupported action type.")


def _check_suppression_gate(
    session: Session,
    *,
    tenant_id: UUID,
    conversation_state: ConversationState | None,
    customer_phone_enc: str | None,
    action_type: ActionType,
    cipher: PIIEnvelopeCipher,
    phone_hasher: PhoneHasher,
) -> None:
    """Enforce STOP/OPTED_OUT gate for every non-OPT_OUT action (fail closed)."""
    if action_type == ActionType.OPT_OUT:
        return
    if conversation_state is None:
        raise ActionSuppressedError("missing_conversation_state")
    if conversation_state.state == ConversationStateCode.OPTED_OUT.value:
        raise ActionSuppressedError("conversation_opted_out")

    raw_phone = _decrypt_customer_phone(
        cipher=cipher,
        tenant_id=tenant_id,
        customer_phone_enc=customer_phone_enc,
    )
    decision = evaluate_contact_eligibility(
        session,
        tenant_id=tenant_id,
        raw_phone=raw_phone,
        phone_hasher=phone_hasher,
    )
    if not decision.allowed:
        code = (
            decision.reason_code
            if decision.status in (RuleStatus.SUPPRESSED, RuleStatus.VERIFICATION_UNAVAILABLE, RuleStatus.VALIDATION_ERROR)
            else "customer_suppressed"
        )
        raise ActionSuppressedError(code)


def check_competing_active_action(
    session: Session,
    *,
    tenant_id: UUID,
    ndr_event_id: UUID,
    action_type: ActionType,
    exclude_action_id: UUID | None = None,
) -> bool:
    """Return True if another PENDING/IN_PROGRESS/UNKNOWN action exists for this NDR & type."""
    stmt = select(ActionRequest.id).where(
        ActionRequest.tenant_id == tenant_id,
        ActionRequest.ndr_event_id == ndr_event_id,
        ActionRequest.action_type == action_type.value,
        ActionRequest.status.in_(ACTIVE_ACTION_STATUSES),
    )
    if exclude_action_id is not None:
        stmt = stmt.where(ActionRequest.id != exclude_action_id)
    return session.execute(select(exists(stmt))).scalar() is True


class ActionPreflightValidator:
    """Reusable deterministic preflight validator for persisted ActionRequests."""

    def __init__(
        self,
        *,
        cipher: PIIEnvelopeCipher,
        phone_hasher: PhoneHasher,
        pincode_policy: PincodePolicy | None = None,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._cipher = cipher
        self._phone_hasher = phone_hasher
        self._pincode_policy = pincode_policy
        self._utc_clock = utc_clock or _utcnow

    def validate_row_sync(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        action_request: ActionRequest,
        check_policy_without_tms: bool = True,
    ) -> PreflightResult:
        """Run all DB-local preflight invariants (safe to call under row locks)."""
        if action_request.tenant_id != tenant_id:
            raise ActionNotFoundError("action_tenant_mismatch")

        # Validate relationships: NDR -> tenant, conversation -> (tenant, ndr), shipment -> (tenant, ndr.shipment_id).
        ndr = session.execute(
            select(NdrEvent).where(
                NdrEvent.tenant_id == tenant_id,
                NdrEvent.id == action_request.ndr_event_id,
            )
        ).scalar_one_or_none()
        if ndr is None:
            raise ActionNotFoundError("ndr_not_found")

        conv = session.execute(
            select(Conversation).where(
                Conversation.tenant_id == tenant_id,
                Conversation.id == action_request.conversation_id,
            )
        ).scalar_one_or_none()
        if conv is None or conv.ndr_event_id != ndr.id or conv.shipment_id != ndr.shipment_id:
            raise ActionNotFoundError("conversation_ndr_shipment_mismatch")

        shipment = session.execute(
            select(Shipment).where(
                Shipment.tenant_id == tenant_id,
                Shipment.id == ndr.shipment_id,
            )
        ).scalar_one_or_none()
        if shipment is None:
            raise ActionNotFoundError("shipment_not_found")

        # Executability / status.
        if action_request.status != ActionStatus.PENDING.value:
            raise ActionPreflightError("action_not_pending", "Action is not in PENDING status.")

        # Immutable revision identity checks.
        validate_business_intent_id(action_request.business_intent_id)
        try:
            key_clean = validate_idempotency_key(action_request.idempotency_key)
        except ValueError as exc:
            raise ActionPreflightError("invalid_idempotency_key", "Action idempotency key is invalid.") from exc
        if len(key_clean) > MAX_IDEMPOTENCY_KEY_LENGTH:
            raise ActionPreflightError("invalid_idempotency_key", "Action idempotency key is invalid.")
        if action_request.revision_no < 1:
            raise ActionPreflightError("invalid_revision_no", "Action revision_no must be >= 1.")

        try:
            action_type = ActionType(action_request.action_type)
        except ValueError as exc:
            raise ActionPreflightError("unsupported_action_type", "Unsupported action type.") from exc

        # Canonical payload & SHA-256 hash verification.
        if not is_valid_sha256_hex(action_request.payload_hash):
            raise ActionHashMismatchError("invalid_payload_hash_format")
        try:
            recomputed = compute_payload_hash(action_request.payload_json)
        except (TypeError, ValueError) as exc:
            raise ActionHashMismatchError("payload_not_canonicalizable") from exc
        if recomputed != action_request.payload_hash:
            raise ActionHashMismatchError("payload_hash_mismatch")

        # Revalidate canonical schema.
        canonical = validate_and_canonicalize_action_payload(action_type, action_request.payload_json)
        if canonical != dict(action_request.payload_json):
            raise ActionHashMismatchError("payload_not_canonical")

        # Competing active-action check (MUST exclude self!).
        if check_competing_active_action(
            session,
            tenant_id=tenant_id,
            ndr_event_id=ndr.id,
            action_type=action_type,
            exclude_action_id=action_request.id,
        ):
            raise ActionConflictError("conflicting_active_action", "Another active action exists for this NDR and type.")

        # Local deterministic policy check (IST reattempt window/slot, prepaid/rto/opt_out shapes).
        if check_policy_without_tms:
            if action_type == ActionType.REATTEMPT:
                decision = validate_reattempt_policy(
                    target_date=canonical.get("date"),
                    slot=canonical.get("slot"),
                    now_utc=self._utc_clock(),
                )
                if not decision.allowed:
                    raise ActionPreflightError(decision.reason_code, decision.message)
            elif action_type == ActionType.PREPAID and canonical != {"mode": "prepaid"}:
                raise ActionPreflightError("invalid_prepaid_payload", "Prepaid payload must be {'mode': 'prepaid'}.")
            elif action_type == ActionType.OPT_OUT and canonical != {}:
                raise ActionPreflightError("invalid_opt_out_payload", "Opt-out payload must be {}.")
            elif action_type == ActionType.RTO:
                reason = canonical.get("reason")
                if not isinstance(reason, str) or not reason.strip():
                    raise ActionPreflightError("invalid_rto_reason", "RTO reason must be non-blank.")

        # STOP & suppression gate (fail closed for all actions except OPT_OUT).
        conv_state = session.execute(
            select(ConversationState).where(ConversationState.conversation_id == conv.id)
        ).scalar_one_or_none()
        _check_suppression_gate(
            session,
            tenant_id=tenant_id,
            conversation_state=conv_state,
            customer_phone_enc=shipment.customer_phone_enc,
            action_type=action_type,
            cipher=self._cipher,
            phone_hasher=self._phone_hasher,
        )

        return PreflightResult(
            ok=True,
            reason_code="preflight_ok",
            action_request_id=action_request.id,
            tenant_id=tenant_id,
            ndr_event_id=ndr.id,
            conversation_id=conv.id,
            shipment_id=shipment.id,
            awb=shipment.awb,
            action_type=action_type,
            payload_hash=action_request.payload_hash,
            suppressed=False,
        )

    async def validate_external_policy(
        self,
        *,
        action_type: ActionType,
        payload_json: Mapping[str, Any],
    ) -> None:
        """Run external TMS policy validation (pincode serviceability) OUTSIDE DB locks."""
        canonical = validate_and_canonicalize_action_payload(action_type, payload_json)
        await _validate_external_policy_for_payload(
            action_type=action_type,
            canonical_payload=canonical,
            pincode_policy=self._pincode_policy,
            now_utc=self._utc_clock(),
        )

    def record_preflight_failure(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        action_request_id: UUID,
        error_code: str,
        actor: TimelineActor = TimelineActor.SYSTEM,
        allow_nested_savepoint: bool = False,
    ) -> None:
        """Mark a PENDING action FAILED on preflight failure (zero ActionAttempt created).

        Transaction durability guard:
            By default refuses to run inside an already-open outer transaction so a
            preflight failure cannot silently roll back when the caller exits.
            Pass a fresh session (recommended), or set ``allow_nested_savepoint=True``
            only when the caller intentionally manages outer commit.
        """
        if session.in_transaction():
            if not allow_nested_savepoint:
                raise RuntimeError(
                    "record_preflight_failure requires a fresh session without an open outer "
                    "transaction unless allow_nested_savepoint=True."
                )
            tx_ctx = session.begin_nested()
        else:
            tx_ctx = session.begin()
        with tx_ctx:
            action = session.execute(
                select(ActionRequest)
                .where(
                    ActionRequest.tenant_id == tenant_id,
                    ActionRequest.id == action_request_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if action is None or action.status != ActionStatus.PENDING.value:
                return
            # Never disturb an unrelated conflicting active action; record safely on THIS row only.
            now = self._utc_clock()
            action.status = ActionStatus.FAILED.value
            action.error_code = error_code
            action.claimed_by = None
            action.claim_expires_at = None
            action.updated_at = now

            ndr = session.execute(
                select(NdrEvent.shipment_id).where(
                    NdrEvent.tenant_id == tenant_id,
                    NdrEvent.id == action.ndr_event_id,
                )
            ).scalar_one_or_none()
            if ndr is not None:
                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        shipment_id=ndr,
                        ndr_event_id=action.ndr_event_id,
                        event_type="ACTION_PREFLIGHT_FAILED",
                        actor=actor.value,
                        summary=f"Action {action.action_type} rev {action.revision_no} failed preflight ({error_code}).",
                        metadata_json={
                            "action_request_id": str(action.id),
                            "action_type": action.action_type,
                            "revision_no": action.revision_no,
                            "error_code": error_code,
                        },
                        created_at=now,
                    )
                )
            session.add(
                AuditLog(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    actor_type=actor.value,
                    actor_id=None,
                    action="action_preflight_failed",
                    entity_type="action_request",
                    entity_id=str(action.id),
                    diff_summary={
                        "old_status": ActionStatus.PENDING.value,
                        "new_status": ActionStatus.FAILED.value,
                        "action_type": action.action_type,
                        "revision_no": action.revision_no,
                        "error_code": error_code,
                    },
                    created_at=now,
                )
            )
            session.flush()


class ActionRevisionCreator:
    """Creates immutable ActionRequest revisions enforcing tenant, hash, and lifecycle rules."""

    def __init__(
        self,
        *,
        cipher: PIIEnvelopeCipher,
        phone_hasher: PhoneHasher,
        pincode_policy: PincodePolicy | None = None,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._cipher = cipher
        self._phone_hasher = phone_hasher
        self._pincode_policy = pincode_policy
        self._utc_clock = utc_clock or _utcnow

    async def create_revision(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        ndr_event_id: UUID,
        conversation_id: UUID,
        expected_shipment_id: UUID | None = None,
        action_type: ActionType,
        raw_payload: Mapping[str, Any] | BaseModel,
        business_intent_id: str,
    ) -> ActionRevisionResult:
        """Validate policy outside DB locks, then atomically create an immutable revision."""
        clean_intent = validate_business_intent_id(business_intent_id)
        canonical = validate_and_canonicalize_action_payload(action_type, raw_payload)
        payload_hash = compute_payload_hash(canonical)
        if not is_valid_sha256_hex(payload_hash):
            raise ActionHashMismatchError("invalid_payload_hash_format")

        # Validate external policy (incl. async TMS pincode check) BEFORE opening any DB lock.
        await _validate_external_policy_for_payload(
            action_type=action_type,
            canonical_payload=canonical,
            pincode_policy=self._pincode_policy,
            now_utc=self._utc_clock(),
        )

        return self.create_revision_db_tx(
            session,
            tenant_id=tenant_id,
            ndr_event_id=ndr_event_id,
            conversation_id=conversation_id,
            expected_shipment_id=expected_shipment_id,
            action_type=action_type,
            canonical_payload=canonical,
            payload_hash=payload_hash,
            business_intent_id=clean_intent,
        )

    def create_revision_db_tx(
        self,
        session: Session,
        *,
        tenant_id: UUID,
        ndr_event_id: UUID,
        conversation_id: UUID,
        expected_shipment_id: UUID | None = None,
        action_type: ActionType,
        canonical_payload: Mapping[str, Any],
        payload_hash: str,
        business_intent_id: str,
    ) -> ActionRevisionResult:
        """DB transaction portion of revision creation (zero HTTP calls inside).

        Callers invoking this directly must have already run external policy
        validation (such as pincode serviceability for ``ADDRESS_UPDATE``).
        """
        clean_intent = validate_business_intent_id(business_intent_id)
        canonical = validate_and_canonicalize_action_payload(action_type, canonical_payload)
        recomputed_hash = compute_payload_hash(canonical)
        if not is_valid_sha256_hex(payload_hash) or recomputed_hash != payload_hash:
            raise ActionHashMismatchError("payload_hash_mismatch")

        tx_ctx = session.begin_nested() if session.in_transaction() else session.begin()
        try:
            with tx_ctx:
                # Strict lock order: ndr_events -> conversation_state -> action_requests.
                ndr = session.execute(
                    select(NdrEvent)
                    .where(
                        NdrEvent.tenant_id == tenant_id,
                        NdrEvent.id == ndr_event_id,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if ndr is None:
                    raise ActionNotFoundError("ndr_not_found")
                if expected_shipment_id is not None and ndr.shipment_id != expected_shipment_id:
                    raise ActionNotFoundError("shipment_ndr_mismatch")

                conv = session.execute(
                    select(Conversation).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.id == conversation_id,
                    )
                ).scalar_one_or_none()
                if conv is None or conv.ndr_event_id != ndr.id or conv.shipment_id != ndr.shipment_id:
                    raise ActionNotFoundError("conversation_ndr_shipment_mismatch")

                conv_state = session.execute(
                    select(ConversationState)
                    .where(ConversationState.conversation_id == conv.id)
                    .with_for_update()
                ).scalar_one_or_none()

                shipment = session.execute(
                    select(Shipment).where(
                        Shipment.tenant_id == tenant_id,
                        Shipment.id == ndr.shipment_id,
                    )
                ).scalar_one_or_none()
                if shipment is None:
                    raise ActionNotFoundError("shipment_not_found")

                # 1. Duplicate business_intent_id check -> idempotent return (no duplicate row/key).
                existing_intent = session.execute(
                    select(ActionRequest).where(
                        ActionRequest.tenant_id == tenant_id,
                        ActionRequest.ndr_event_id == ndr.id,
                        ActionRequest.business_intent_id == clean_intent,
                    )
                ).scalar_one_or_none()
                if existing_intent is not None:
                    if (
                        existing_intent.action_type != action_type.value
                        or existing_intent.payload_hash != payload_hash
                    ):
                        raise ActionConflictError(
                            "business_intent_payload_mismatch",
                            "Existing business intent has a different action type or payload.",
                        )
                    return _to_result(existing_intent, created=False)

                # 2. STOP / suppression gate (fail closed for all non-OPT_OUT actions).
                _check_suppression_gate(
                    session,
                    tenant_id=tenant_id,
                    conversation_state=conv_state,
                    customer_phone_enc=shipment.customer_phone_enc,
                    action_type=action_type,
                    cipher=self._cipher,
                    phone_hasher=self._phone_hasher,
                )

                # 3. Lock existing revisions for this (ndr_event_id, action_type).
                existing_rows = list(
                    session.execute(
                        select(ActionRequest)
                        .where(
                            ActionRequest.tenant_id == tenant_id,
                            ActionRequest.ndr_event_id == ndr.id,
                            ActionRequest.action_type == action_type.value,
                        )
                        .order_by(ActionRequest.revision_no.desc())
                        .with_for_update()
                    ).scalars()
                )

                # 4. Block competing active/ambiguous revision.
                for row in existing_rows:
                    if row.status in ACTIVE_ACTION_STATUSES:
                        raise ActionConflictError(
                            "action_already_active",
                            "An active or UNKNOWN action already exists for this NDR and action type.",
                        )

                # 5. Compute revision_no & supersedes_action_id (last SUCCEEDED, never FAILED).
                next_revision_no = (existing_rows[0].revision_no + 1) if existing_rows else 1
                last_succeeded = next(
                    (row for row in existing_rows if row.status == ActionStatus.SUCCEEDED.value),
                    None,
                )
                supersedes_id = last_succeeded.id if last_succeeded is not None else None

                # Flip previous is_current=true row(s) to false while KEEPING status intact!
                now = self._utc_clock()
                flipped_any = False
                for row in existing_rows:
                    if row.is_current:
                        row.is_current = False
                        row.updated_at = now
                        flipped_any = True
                if flipped_any:
                    session.flush()

                action_id = uuid.uuid4()
                idem_key = generate_idempotency_key(tenant_id, action_id)
                new_action = ActionRequest(
                    id=action_id,
                    tenant_id=tenant_id,
                    ndr_event_id=ndr.id,
                    conversation_id=conv.id,
                    action_type=action_type.value,
                    business_intent_id=clean_intent,
                    revision_no=next_revision_no,
                    supersedes_action_id=supersedes_id,
                    is_current=True,
                    payload_json=canonical,
                    payload_hash=payload_hash,
                    idempotency_key=idem_key,
                    status=ActionStatus.PENDING.value,
                    verification_status=ActionVerificationStatus.UNVERIFIED.value,
                    reconciliation_attempts=0,
                    claim_token=0,
                    created_at=now,
                    updated_at=now,
                )
                session.add(new_action)
                session.flush()

                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        shipment_id=ndr.shipment_id,
                        ndr_event_id=ndr.id,
                        event_type="ACTION_REVISION_CREATED",
                        actor=TimelineActor.SYSTEM.value,
                        summary=f"Action {action_type.value} revision {next_revision_no} queued.",
                        metadata_json={
                            "action_request_id": str(action_id),
                            "action_type": action_type.value,
                            "revision_no": next_revision_no,
                            "supersedes_action_id": str(supersedes_id) if supersedes_id else None,
                        },
                        created_at=now,
                    )
                )
                session.flush()

            logger.info(
                "Action revision created",
                extra={
                    "context": {
                        "operation": "create_action_revision",
                        "action_type": action_type.value,
                        "revision_no": next_revision_no,
                        "has_supersedes": supersedes_id is not None,
                    }
                },
            )
            return _to_result(new_action, created=True)
        except IntegrityError as exc:
            # Handle concurrent races deterministically using DB constraints.
            constraint_hint = str(getattr(exc.orig, "diag", None) and getattr(exc.orig.diag, "constraint_name", "") or "")
            if "business_intent" in constraint_hint:
                existing = session.execute(
                    select(ActionRequest).where(
                        ActionRequest.tenant_id == tenant_id,
                        ActionRequest.ndr_event_id == ndr_event_id,
                        ActionRequest.business_intent_id == clean_intent,
                    )
                ).scalar_one_or_none()
                if existing is not None and existing.action_type == action_type.value and existing.payload_hash == payload_hash:
                    return _to_result(existing, created=False)
                raise ActionConflictError("business_intent_payload_mismatch") from exc
            raise ActionConflictError("action_revision_conflict") from exc
        except SQLAlchemyError as exc:
            raise ActionConflictError("action_revision_db_error", "Database error creating action revision.") from exc


def _to_result(row: ActionRequest, *, created: bool) -> ActionRevisionResult:
    return ActionRevisionResult(
        action_request_id=row.id,
        tenant_id=row.tenant_id,
        ndr_event_id=row.ndr_event_id,
        conversation_id=row.conversation_id,
        action_type=ActionType(row.action_type),
        business_intent_id=row.business_intent_id,
        revision_no=row.revision_no,
        supersedes_action_id=row.supersedes_action_id,
        payload_hash=row.payload_hash,
        idempotency_key=row.idempotency_key,
        status=ActionStatus(row.status),
        is_current=row.is_current,
        created=created,
    )
