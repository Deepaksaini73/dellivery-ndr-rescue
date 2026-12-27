"""UNKNOWN action reconciler, expired-lease recovery & manual resolution (Subphase 2.4B.5).

Safety invariants:
    - Expired ``IN_PROGRESS`` leases are NEVER blindly replayed; they transition to
      ``UNKNOWN`` with incremented ``claim_token`` and reconcile via read-only ``GET``.
    - A missing/stale/failed ``GET /v1/shipments/{awb}`` NEVER proves a write failed
      and NEVER transitions ``UNKNOWN`` to ``FAILED``.
    - ``allow_ambiguous_replay`` defaults strictly to ``False`` (ambiguous automatic
      replay is disabled because TMS idempotency TTL & read consistency are unverified).
    - Zero DB locks or open transactions are held during ``TMSReadService.get_shipment()``.
    - **Internal-only** manual resolution: callers (e.g. a future authenticated
      operator API route) MUST enforce real authentication and role-based
      authorization before invoking ``resolve_unknown_manually()``. This service
      method does NOT perform authentication itself and must not be exposed on
      an unauthenticated endpoint. Records zero-PII ``audit_logs`` +
      ``shipment_timeline`` events, increments ``claim_token`` to fence any
      in-flight reconciler, and uses ``MANUALLY_VERIFIED`` for
      ``UNKNOWN -> SUCCEEDED`` (never ``RECONCILED_FROM_READ``).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.hashing import compute_payload_hash, is_valid_sha256_hex
from app.models.action import ActionRequest
from app.models.enums import (
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
    TimelineActor,
)
from app.models.ops import AuditLog
from app.models.shipment import NdrEvent, Shipment, ShipmentTimeline
from app.services.actions.exceptions import (
    ActionConflictError,
    ActionNotFoundError,
    ActionValidationError,
)
from app.services.actions.semantic_verifier import (
    EvidenceSource,
    verify_single_evidence,
)
from app.services.tms.exceptions import TMSError
from app.services.tms.reads import TMSReadService

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ReconciliationConfig(BaseModel):
    """Configuration for bounded UNKNOWN reconciliation (replay disabled by default)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_reconcile_attempts: int = Field(default=5, ge=1, le=50)
    base_backoff_seconds: float = Field(default=30.0, gt=0)
    max_backoff_seconds: float = Field(default=300.0, gt=0)
    lease_duration_seconds: float = Field(default=90.0, gt=0)
    allow_ambiguous_replay: bool = False
    ambiguous_replay_contract_attestation: str | None = None

    @model_validator(mode="after")
    def guard_ambiguous_replay(self) -> ReconciliationConfig:
        if self.max_backoff_seconds < self.base_backoff_seconds:
            raise ValueError("max_backoff_seconds must be >= base_backoff_seconds.")
        if self.allow_ambiguous_replay and not (
            self.ambiguous_replay_contract_attestation
            and self.ambiguous_replay_contract_attestation.strip()
        ):
            raise ValueError(
                "allow_ambiguous_replay=True is blocked without documented TMS contract attestation."
            )
        return self


class ClaimedReconciliation(BaseModel):
    """Detached claim metadata carried between claim txn, HTTP GET, and fenced commit."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: UUID
    action_request_id: UUID
    ndr_event_id: UUID
    shipment_id: UUID
    awb: str = Field(repr=False)
    action_type: ActionType
    revision_no: int
    supersedes_action_id: UUID | None
    payload_json: dict[str, Any] = Field(repr=False)
    payload_hash: str
    claim_token: int
    claim_expires_at: datetime
    recovered_from_expired_lease: bool = False


class ReconciliationOutcome(StrEnum):
    RECONCILED_SUCCEEDED = "RECONCILED_SUCCEEDED"
    STILL_UNKNOWN = "STILL_UNKNOWN"
    EXHAUSTED_NEEDS_HUMAN = "EXHAUSTED_NEEDS_HUMAN"
    STALE_WORKER_FENCED = "STALE_WORKER_FENCED"
    HASH_MISMATCH = "HASH_MISMATCH"


class ReconciliationResult(BaseModel):
    """Typed, PII-free result of one reconciliation pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: ReconciliationOutcome
    action_request_id: UUID
    action_status: ActionStatus | None = None
    verification_status: ActionVerificationStatus | None = None
    reconciliation_attempts: int | None = None
    next_reconcile_at: datetime | None = None
    reason_code: str
    superseded_action_id: UUID | None = None


class ManualResolutionCategory(StrEnum):
    VERIFIED_APPLIED = "VERIFIED_APPLIED"
    STILL_INCONCLUSIVE = "STILL_INCONCLUSIVE"
    CONFIRMED_NOT_APPLIED = "CONFIRMED_NOT_APPLIED"


class ManualResolutionResult(BaseModel):
    """Typed, PII-free outcome of authorized human resolution of an UNKNOWN action."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_request_id: UUID
    category: ManualResolutionCategory
    action_status: ActionStatus
    verification_status: ActionVerificationStatus
    error_code: str | None = None
    superseded_action_id: UUID | None = None


class ActionReconciler:
    """Read-only UNKNOWN reconciler, expired-lease reclaimer, and manual resolver."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        read_service: TMSReadService,
        worker_id: str = "action-reconciler",
        config: ReconciliationConfig | None = None,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string.")
        self._session_factory = session_factory
        self._read_service = read_service
        self._worker_id = worker_id.strip()
        self._config = config or ReconciliationConfig()
        self._utc_clock = utc_clock or _utcnow

    @property
    def allow_ambiguous_replay(self) -> bool:
        return self._config.allow_ambiguous_replay

    def _compute_backoff(self, attempts_after_increment: int) -> float:
        exponent = max(0, attempts_after_increment - 1)
        return float(
            min(
                self._config.max_backoff_seconds,
                self._config.base_backoff_seconds * (2 ** exponent),
            )
        )

    def recover_expired_in_progress(
        self,
        *,
        tenant_id: UUID | None = None,
        limit: int = 10,
    ) -> list[ClaimedReconciliation]:
        """Atomically reclaim expired IN_PROGRESS leases into UNKNOWN for GET-only check."""
        now = self._utc_clock()
        expires_at = now + timedelta(seconds=self._config.lease_duration_seconds)
        claims: list[ClaimedReconciliation] = []

        with self._session_factory() as session:
            with session.begin():
                stmt = (
                    select(ActionRequest)
                    .where(
                        ActionRequest.status == ActionStatus.IN_PROGRESS.value,
                        ActionRequest.claim_expires_at.is_not(None),
                        ActionRequest.claim_expires_at < now,
                    )
                    .order_by(ActionRequest.claim_expires_at.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                if tenant_id is not None:
                    stmt = stmt.where(ActionRequest.tenant_id == tenant_id)

                rows = list(session.execute(stmt).scalars())
                for action in rows:
                    action.claim_token = action.claim_token + 1
                    action.claimed_by = self._worker_id
                    action.claim_expires_at = expires_at
                    action.status = ActionStatus.UNKNOWN.value
                    action.error_code = action.error_code or "expired_lease_recovered"
                    action.next_reconcile_at = now
                    action.updated_at = now

                    shipment_info = session.execute(
                        select(Shipment.id, Shipment.awb)
                        .join(NdrEvent, NdrEvent.shipment_id == Shipment.id)
                        .where(
                            NdrEvent.tenant_id == action.tenant_id,
                            NdrEvent.id == action.ndr_event_id,
                            Shipment.tenant_id == action.tenant_id,
                        )
                    ).one()

                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=action.tenant_id,
                            actor_type=TimelineActor.SYSTEM.value,
                            actor_id=self._worker_id,
                            action="expired_lease_recovered",
                            entity_type="action_request",
                            entity_id=str(action.id),
                            diff_summary={
                                "old_status": ActionStatus.IN_PROGRESS.value,
                                "new_status": ActionStatus.UNKNOWN.value,
                                "claim_token": action.claim_token,
                            },
                            created_at=now,
                        )
                    )
                    claims.append(
                        ClaimedReconciliation(
                            tenant_id=action.tenant_id,
                            action_request_id=action.id,
                            ndr_event_id=action.ndr_event_id,
                            shipment_id=shipment_info.id,
                            awb=shipment_info.awb,
                            action_type=ActionType(action.action_type),
                            revision_no=action.revision_no,
                            supersedes_action_id=action.supersedes_action_id,
                            payload_json=dict(action.payload_json),
                            payload_hash=action.payload_hash,
                            claim_token=action.claim_token,
                            claim_expires_at=expires_at,
                            recovered_from_expired_lease=True,
                        )
                    )
                session.flush()
        return claims

    def claim_due_unknown(
        self,
        *,
        tenant_id: UUID | None = None,
        limit: int = 10,
    ) -> list[ClaimedReconciliation]:
        """Atomically claim due UNKNOWN rows using ``FOR UPDATE SKIP LOCKED``."""
        now = self._utc_clock()
        expires_at = now + timedelta(seconds=self._config.lease_duration_seconds)
        claims: list[ClaimedReconciliation] = []

        with self._session_factory() as session:
            with session.begin():
                stmt = (
                    select(ActionRequest)
                    .where(
                        ActionRequest.status == ActionStatus.UNKNOWN.value,
                        ActionRequest.next_reconcile_at.is_not(None),
                        ActionRequest.next_reconcile_at <= now,
                        (
                            ActionRequest.claim_expires_at.is_(None)
                            | (ActionRequest.claim_expires_at < now)
                        ),
                    )
                    .order_by(ActionRequest.next_reconcile_at.asc())
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
                if tenant_id is not None:
                    stmt = stmt.where(ActionRequest.tenant_id == tenant_id)

                rows = list(session.execute(stmt).scalars())
                for action in rows:
                    action.claim_token = action.claim_token + 1
                    action.claimed_by = self._worker_id
                    action.claim_expires_at = expires_at
                    action.updated_at = now

                    shipment_info = session.execute(
                        select(Shipment.id, Shipment.awb)
                        .join(NdrEvent, NdrEvent.shipment_id == Shipment.id)
                        .where(
                            NdrEvent.tenant_id == action.tenant_id,
                            NdrEvent.id == action.ndr_event_id,
                            Shipment.tenant_id == action.tenant_id,
                        )
                    ).one()

                    claims.append(
                        ClaimedReconciliation(
                            tenant_id=action.tenant_id,
                            action_request_id=action.id,
                            ndr_event_id=action.ndr_event_id,
                            shipment_id=shipment_info.id,
                            awb=shipment_info.awb,
                            action_type=ActionType(action.action_type),
                            revision_no=action.revision_no,
                            supersedes_action_id=action.supersedes_action_id,
                            payload_json=dict(action.payload_json),
                            payload_hash=action.payload_hash,
                            claim_token=action.claim_token,
                            claim_expires_at=expires_at,
                            recovered_from_expired_lease=False,
                        )
                    )
                session.flush()
        return claims

    async def reconcile_claimed_action(
        self,
        claim: ClaimedReconciliation,
    ) -> ReconciliationResult:
        """Verify payload hash, call GET outside DB lock, and commit fenced result."""
        # Re-verify canonical payload hash before trusting GET comparison.
        if (
            not is_valid_sha256_hex(claim.payload_hash)
            or compute_payload_hash(claim.payload_json) != claim.payload_hash
        ):
            return self._commit_hash_mismatch(claim)

        # External GET strictly outside any DB transaction/lock!
        snapshot_payload: dict[str, Any] | None = None
        get_error_code: str | None = None
        try:
            shipment_resp = await self._read_service.get_shipment(claim.awb)
            snapshot_payload = dict(shipment_resp.payload)
        except TMSError as exc:
            get_error_code = exc.code
        except Exception:
            get_error_code = "reconcile_get_failed"

        verified = False
        reason_code = get_error_code or "reconcile_inconclusive"
        ver_status = ActionVerificationStatus.UNVERIFIED
        if get_error_code is None and snapshot_payload is not None:
            ver = verify_single_evidence(
                action_type=claim.action_type,
                requested_payload=claim.payload_json,
                evidence=snapshot_payload,
                evidence_source=EvidenceSource.SHIPMENT_SNAPSHOT,
                http_status=200,
                expected_awb=claim.awb,
            )
            verified = ver.verified and ver.status == ActionVerificationStatus.RECONCILED_FROM_READ
            ver_status = ver.status
            reason_code = ver.reason_code

        now = self._utc_clock()
        superseded_id: UUID | None = None
        with self._session_factory() as session:
            with session.begin():
                lock_ids = [claim.action_request_id]
                if claim.supersedes_action_id is not None:
                    lock_ids.append(claim.supersedes_action_id)
                locked_rows = {
                    row.id: row
                    for row in session.execute(
                        select(ActionRequest)
                        .where(
                            ActionRequest.tenant_id == claim.tenant_id,
                            ActionRequest.id.in_(lock_ids),
                        )
                        .order_by(ActionRequest.id.asc())
                        .with_for_update()
                    ).scalars()
                }
                action = locked_rows.get(claim.action_request_id)
                if action is None or action.claim_token != claim.claim_token:
                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=claim.tenant_id,
                            actor_type=TimelineActor.SYSTEM.value,
                            actor_id=self._worker_id,
                            action="stale_reconciler_fenced",
                            entity_type="action_request",
                            entity_id=str(claim.action_request_id),
                            diff_summary={"stale_claim_token": claim.claim_token},
                            created_at=now,
                        )
                    )
                    session.flush()
                    return ReconciliationResult(
                        outcome=ReconciliationOutcome.STALE_WORKER_FENCED,
                        action_request_id=claim.action_request_id,
                        reason_code="stale_worker_fenced",
                    )

                action.reconciliation_attempts = action.reconciliation_attempts + 1
                action.last_reconciled_at = now
                action.claimed_by = None
                action.claim_expires_at = None
                action.updated_at = now

                if verified:
                    action.status = ActionStatus.SUCCEEDED.value
                    action.verification_status = ActionVerificationStatus.RECONCILED_FROM_READ.value
                    action.next_reconcile_at = None
                    action.error_code = None
                    if claim.supersedes_action_id is not None:
                        prior = locked_rows.get(claim.supersedes_action_id)
                        if prior is not None and prior.status == ActionStatus.SUCCEEDED.value:
                            prior.status = ActionStatus.SUPERSEDED.value
                            prior.updated_at = now
                            superseded_id = prior.id
                    session.add(
                        ShipmentTimeline(
                            id=uuid.uuid4(),
                            tenant_id=claim.tenant_id,
                            shipment_id=claim.shipment_id,
                            ndr_event_id=claim.ndr_event_id,
                            event_type="ACTION_RECONCILED_SUCCEEDED",
                            actor=TimelineActor.SYSTEM.value,
                            summary=f"Action {claim.action_type.value} rev {claim.revision_no} reconciled from read.",
                            metadata_json={
                                "action_request_id": str(claim.action_request_id),
                                "action_type": claim.action_type.value,
                                "revision_no": claim.revision_no,
                                "reconciliation_attempts": action.reconciliation_attempts,
                                "superseded_action_id": str(superseded_id) if superseded_id else None,
                            },
                            created_at=now,
                        )
                    )
                    session.flush()
                    return ReconciliationResult(
                        outcome=ReconciliationOutcome.RECONCILED_SUCCEEDED,
                        action_request_id=claim.action_request_id,
                        action_status=ActionStatus.SUCCEEDED,
                        verification_status=ActionVerificationStatus.RECONCILED_FROM_READ,
                        reconciliation_attempts=action.reconciliation_attempts,
                        next_reconcile_at=None,
                        reason_code=reason_code,
                        superseded_action_id=superseded_id,
                    )

                # Not verified / MISMATCH / GET failed -> NEVER transition UNKNOWN to FAILED!
                action.status = ActionStatus.UNKNOWN.value
                action.verification_status = ver_status.value
                if action.reconciliation_attempts >= self._config.max_reconcile_attempts:
                    action.next_reconcile_at = None
                    action.error_code = "reconciliation_exhausted_needs_human"
                    session.add(
                        ShipmentTimeline(
                            id=uuid.uuid4(),
                            tenant_id=claim.tenant_id,
                            shipment_id=claim.shipment_id,
                            ndr_event_id=claim.ndr_event_id,
                            event_type="ACTION_RECONCILIATION_EXHAUSTED",
                            actor=TimelineActor.SYSTEM.value,
                            summary=f"Action {claim.action_type.value} rev {claim.revision_no} requires human review.",
                            metadata_json={
                                "action_request_id": str(claim.action_request_id),
                                "reconciliation_attempts": action.reconciliation_attempts,
                                "error_code": action.error_code,
                            },
                            created_at=now,
                        )
                    )
                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=claim.tenant_id,
                            actor_type=TimelineActor.SYSTEM.value,
                            actor_id=self._worker_id,
                            action="reconciliation_exhausted_needs_human",
                            entity_type="action_request",
                            entity_id=str(claim.action_request_id),
                            diff_summary={
                                "reconciliation_attempts": action.reconciliation_attempts,
                                "verification_status": ver_status.value,
                                "reason_code": reason_code,
                            },
                            created_at=now,
                        )
                    )
                    session.flush()
                    return ReconciliationResult(
                        outcome=ReconciliationOutcome.EXHAUSTED_NEEDS_HUMAN,
                        action_request_id=claim.action_request_id,
                        action_status=ActionStatus.UNKNOWN,
                        verification_status=ver_status,
                        reconciliation_attempts=action.reconciliation_attempts,
                        next_reconcile_at=None,
                        reason_code="reconciliation_exhausted_needs_human",
                    )

                backoff_s = self._compute_backoff(action.reconciliation_attempts)
                next_at = now + timedelta(seconds=backoff_s)
                action.next_reconcile_at = next_at
                action.error_code = reason_code
                session.flush()
                return ReconciliationResult(
                    outcome=ReconciliationOutcome.STILL_UNKNOWN,
                    action_request_id=claim.action_request_id,
                    action_status=ActionStatus.UNKNOWN,
                    verification_status=ver_status,
                    reconciliation_attempts=action.reconciliation_attempts,
                    next_reconcile_at=next_at,
                    reason_code=reason_code,
                )

    def _commit_hash_mismatch(self, claim: ClaimedReconciliation) -> ReconciliationResult:
        now = self._utc_clock()
        with self._session_factory() as session:
            with session.begin():
                action = session.execute(
                    select(ActionRequest)
                    .where(
                        ActionRequest.tenant_id == claim.tenant_id,
                        ActionRequest.id == claim.action_request_id,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if action is None or action.claim_token != claim.claim_token:
                    return ReconciliationResult(
                        outcome=ReconciliationOutcome.STALE_WORKER_FENCED,
                        action_request_id=claim.action_request_id,
                        reason_code="stale_worker_fenced",
                    )
                action.claimed_by = None
                action.claim_expires_at = None
                action.next_reconcile_at = None
                action.error_code = "payload_hash_mismatch"
                action.updated_at = now
                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=claim.tenant_id,
                        actor_type=TimelineActor.SYSTEM.value,
                        actor_id=self._worker_id,
                        action="reconcile_hash_mismatch",
                        entity_type="action_request",
                        entity_id=str(claim.action_request_id),
                        diff_summary={"error_code": "payload_hash_mismatch"},
                        created_at=now,
                    )
                )
                session.flush()
        return ReconciliationResult(
            outcome=ReconciliationOutcome.HASH_MISMATCH,
            action_request_id=claim.action_request_id,
            action_status=ActionStatus.UNKNOWN,
            reason_code="payload_hash_mismatch",
        )

    def resolve_unknown_manually(
        self,
        *,
        tenant_id: UUID,
        action_request_id: UUID,
        operator_id: str,
        category: ManualResolutionCategory,
        evidence_type: str,
        evidence_ref: str | None,
        reason_code: str,
        resolution_reason: str,
        confirmed_not_applied: bool = False,
        reschedule_reconcile_at: datetime | None = None,
    ) -> ManualResolutionResult:
        """Internal-only manual resolution for an UNKNOWN action (never AI/worker).

        Authorization boundary:
            This method does NOT authenticate or authorize callers itself. It must
            only be invoked by trusted internal code or a future API endpoint after
            real authentication and operator-role permission checks succeed.

        Concurrency fencing:
            Atomically increments ``claim_token`` under row lock for ALL three
            resolution categories so any already-running reconciler ``GET`` returning
            later is fenced out (``STALE_WORKER_FENCED``) and cannot overwrite the
            operator's manual resolution.
        """
        if not isinstance(operator_id, str) or not operator_id.strip():
            raise ActionValidationError("invalid_operator_id", "operator_id is required.")
        if not isinstance(evidence_type, str) or not evidence_type.strip():
            raise ActionValidationError("invalid_evidence_type", "evidence_type is required.")
        if not isinstance(resolution_reason, str) or not resolution_reason.strip():
            raise ActionValidationError("invalid_resolution_reason", "resolution_reason is required.")

        clean_op = operator_id.strip()
        clean_ev_type = evidence_type.strip()
        clean_ev_ref = evidence_ref.strip() if isinstance(evidence_ref, str) and evidence_ref.strip() else None
        clean_reason_code = reason_code.strip() if isinstance(reason_code, str) and reason_code.strip() else "human_review"
        clean_reason = resolution_reason.strip()

        if category in (
            ManualResolutionCategory.VERIFIED_APPLIED,
            ManualResolutionCategory.CONFIRMED_NOT_APPLIED,
        ) and clean_ev_ref is None:
            raise ActionValidationError("missing_evidence_ref", "evidence_ref is required for terminal resolution.")

        if category == ManualResolutionCategory.CONFIRMED_NOT_APPLIED and not confirmed_not_applied:
            raise ActionValidationError(
                "missing_non_application_attestation",
                "Explicit confirmed_not_applied=True is required to mark UNKNOWN as FAILED.",
            )

        now = self._utc_clock()
        superseded_id: UUID | None = None
        with self._session_factory() as session:
            with session.begin():
                # Pre-read optional supersedes target ID, then lock rows in ascending UUID order.
                supersedes_lookup = session.execute(
                    select(ActionRequest.supersedes_action_id).where(
                        ActionRequest.tenant_id == tenant_id,
                        ActionRequest.id == action_request_id,
                    )
                ).one_or_none()
                if supersedes_lookup is None:
                    raise ActionNotFoundError("action_not_found")
                lock_ids = [action_request_id]
                if (
                    category == ManualResolutionCategory.VERIFIED_APPLIED
                    and supersedes_lookup.supersedes_action_id is not None
                ):
                    lock_ids.append(supersedes_lookup.supersedes_action_id)
                locked_rows = {
                    row.id: row
                    for row in session.execute(
                        select(ActionRequest)
                        .where(
                            ActionRequest.tenant_id == tenant_id,
                            ActionRequest.id.in_(lock_ids),
                        )
                        .order_by(ActionRequest.id.asc())
                        .with_for_update()
                    ).scalars()
                }
                target = locked_rows.get(action_request_id)
                if target is None:
                    raise ActionNotFoundError("action_not_found")
                if target.status != ActionStatus.UNKNOWN.value:
                    raise ActionConflictError("action_not_unknown", "Only UNKNOWN actions can be manually resolved.")

                prior: ActionRequest | None = (
                    locked_rows.get(target.supersedes_action_id)
                    if category == ManualResolutionCategory.VERIFIED_APPLIED
                    and target.supersedes_action_id is not None
                    else None
                )

                shipment_id = session.execute(
                    select(NdrEvent.shipment_id).where(
                        NdrEvent.tenant_id == tenant_id,
                        NdrEvent.id == target.ndr_event_id,
                    )
                ).scalar_one()

                old_status = target.status
                prior_claim_token = target.claim_token
                # Fence out any in-flight reconciler holding the previous claim_token across ALL categories.
                target.claim_token = prior_claim_token + 1
                if category == ManualResolutionCategory.VERIFIED_APPLIED:
                    target.status = ActionStatus.SUCCEEDED.value
                    target.verification_status = ActionVerificationStatus.MANUALLY_VERIFIED.value
                    target.error_code = None
                    target.next_reconcile_at = None
                    target.claimed_by = None
                    target.claim_expires_at = None
                    target.updated_at = now
                    if prior is not None and prior.status == ActionStatus.SUCCEEDED.value:
                        prior.status = ActionStatus.SUPERSEDED.value
                        prior.updated_at = now
                        superseded_id = prior.id
                    timeline_event = "ACTION_MANUALLY_RESOLVED_SUCCEEDED"
                elif category == ManualResolutionCategory.CONFIRMED_NOT_APPLIED:
                    target.status = ActionStatus.FAILED.value
                    target.error_code = "manually_confirmed_not_applied"
                    target.next_reconcile_at = None
                    target.claimed_by = None
                    target.claim_expires_at = None
                    target.updated_at = now
                    timeline_event = "ACTION_MANUALLY_RESOLVED_FAILED"
                else:
                    target.next_reconcile_at = reschedule_reconcile_at
                    target.claimed_by = None
                    target.claim_expires_at = None
                    target.updated_at = now
                    timeline_event = "ACTION_HUMAN_REVIEW_STILL_UNKNOWN"

                session.add(
                    AuditLog(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        actor_type=TimelineActor.HUMAN.value,
                        actor_id=clean_op,
                        action="resolve_unknown_action",
                        entity_type="action_request",
                        entity_id=str(target.id),
                        diff_summary={
                            "old_status": old_status,
                            "new_status": target.status,
                            "verification_status": target.verification_status,
                            "invalidated_prior_claim_token": prior_claim_token,
                            "new_claim_token": target.claim_token,
                            "evidence_type": clean_ev_type,
                            "evidence_ref": clean_ev_ref,
                            "reason_code": clean_reason_code,
                            "resolution_reason": clean_reason,
                            "superseded_action_id": str(superseded_id) if superseded_id else None,
                        },
                        created_at=now,
                    )
                )
                session.add(
                    ShipmentTimeline(
                        id=uuid.uuid4(),
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        ndr_event_id=target.ndr_event_id,
                        event_type=timeline_event,
                        actor=TimelineActor.HUMAN.value,
                        summary=f"Human resolution recorded for {target.action_type} rev {target.revision_no}.",
                        metadata_json={
                            "action_request_id": str(target.id),
                            "category": category.value,
                            "new_status": target.status,
                            "verification_status": target.verification_status,
                            "reason_code": clean_reason_code,
                        },
                        created_at=now,
                    )
                )
                session.flush()

                return ManualResolutionResult(
                    action_request_id=target.id,
                    category=category,
                    action_status=ActionStatus(target.status),
                    verification_status=ActionVerificationStatus(target.verification_status),
                    error_code=target.error_code,
                    superseded_action_id=superseded_id,
                )
