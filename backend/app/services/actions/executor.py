"""Fenced single-attempt TMS Action Executor (Subphase 2.4B.4).

Execution phases (zero DB lock or transaction held during HTTP I/O):
    - **Pre-TXN:** Resolve tenant-scoped metadata, decrypt phone in memory (non-OPT_OUT),
      compute rotated HMAC candidates, and run async TMS pincode check for
      ``ADDRESS_UPDATE`` outside any database transaction.
    - **Phase A (short DB txn, strict lock order):**
      ``phone_suppression_advisory_lock(s) [sorted] -> conversation_state -> action_requests``.
      Revalidate preflight invariants under lock, increment ``claim_token``, set lease
      (derived from total TMS deadline + commit safety margin), insert pre-committed
      ``ActionAttempt(outcome='UNKNOWN')``, flip action to ``IN_PROGRESS``, **COMMIT**.
    - **Phase B (no DB lock):** Pre-send lease guard; if insufficient lease remains,
      abort safely before calling TMS. Otherwise invoke the mapped ``TMSWriteService``
      method backed by a ``RetryPolicy(max_attempts=1)`` client using the exact
      persisted ``idempotency_key`` and frozen canonical payload.
    - **Phase C (short fenced DB txn):** Lock ``action_requests`` (ordered by UUID when
      superseding) and verify ``claim_token == my_token`` before mutating status or
      superseding prior revisions. Stale workers finalize only their own attempt row.

Safety guarantees:
    - Never claims exactly-once execution or atomic external cancellation after commit.
    - Never auto-retries ambiguous post-send failures or HTTP 5xx write responses.
    - Never fabricates or persists plaintext payment links.
    - Never logs PII, raw payloads, AWBs, pincodes, or idempotency keys.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.crypto import PIIEnvelopeCipher, PhoneHasher
from app.core.locks import acquire_suppression_advisory_locks
from app.models.action import ActionAttempt, ActionRequest
from app.models.conversation import Conversation, ConversationState
from app.models.enums import (
    ActionAttemptOutcome,
    ActionStatus,
    ActionType,
    ActionVerificationStatus,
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
from app.services.actions.revisions import (
    ActionPreflightValidator,
    _decrypt_customer_phone,
)
from app.services.actions.semantic_verifier import (
    EvidenceSource,
    verify_single_evidence,
)
from app.services.ops.automation import is_tenant_automation_enabled
from app.services.rules.pincode import PincodePolicy
from app.services.tms.client import TMSClient
from app.services.tms.exceptions import (
    TMSAuthenticationError,
    TMSClientError,
    TMSConfigurationError,
    TMSConnectionError,
    TMSError,
    TMSNotFoundError,
    TMSPermissionError,
    TMSRateLimitError,
    TMSResponseError,
    TMSServerError,
    TMSTimeoutError,
)
from app.services.tms.retry import RetryPolicy
from app.services.tms.write_models import (
    TMSAddressUpdateRequest,
    TMSPaymentModeRequest,
    TMSReattemptRequest,
    TMSRtoRequest,
    TMSWriteResponse,
)
from app.services.tms.writes import TMSWriteService

logger = logging.getLogger(__name__)

DEFAULT_COMMIT_SAFETY_MARGIN_SECONDS = 45.0
DEFAULT_INITIAL_RECONCILE_BACKOFF_SECONDS = 30.0
DEFAULT_MAX_PRESEND_RETRIES = 3

PRE_SEND_ABORT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "lease_insufficient_before_send",
        "lease_insufficient_before_send_fenced",
    }
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def compute_lease_duration_seconds(
    total_deadline_seconds: float,
    *,
    commit_safety_margin_seconds: float = DEFAULT_COMMIT_SAFETY_MARGIN_SECONDS,
) -> float:
    """Derive minimum safe lease duration from TMS total deadline + commit margin."""
    if total_deadline_seconds <= 0:
        raise ValueError("total_deadline_seconds must be > 0.")
    if commit_safety_margin_seconds <= 0:
        raise ValueError("commit_safety_margin_seconds must be > 0.")
    return float(total_deadline_seconds + commit_safety_margin_seconds)


class ExecutionOutcome(StrEnum):
    """High-level executor outcome codes."""

    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    RETRY_PENDING = "RETRY_PENDING"
    UNKNOWN = "UNKNOWN"
    PREFLIGHT_FAILED = "PREFLIGHT_FAILED"
    STALE_WORKER_FENCED = "STALE_WORKER_FENCED"
    LEASE_ABORTED_BEFORE_SEND = "LEASE_ABORTED_BEFORE_SEND"


class ActionExecutionResult(BaseModel):
    """Typed, PII-free result returned by :meth:`ActionExecutor.execute_action`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: ExecutionOutcome
    action_request_id: UUID
    action_attempt_id: UUID | None = None
    action_status: ActionStatus | None = None
    verification_status: ActionVerificationStatus | None = None
    claim_token: int | None = None
    reason_code: str
    http_called: bool = False
    superseded_action_id: UUID | None = None
    # Transient in-memory only; NEVER persisted in DB or printed via repr().
    payment_link: str | None = Field(default=None, repr=False)


class _ClaimedExecution:
    """Internal snapshot carried across Phase A -> Phase B -> Phase C (zero ORM objects)."""

    def __init__(
        self,
        *,
        tenant_id: UUID,
        action_request_id: UUID,
        action_attempt_id: UUID,
        ndr_event_id: UUID,
        shipment_id: UUID,
        awb: str,
        action_type: ActionType,
        revision_no: int,
        supersedes_action_id: UUID | None,
        payload_json: dict[str, Any],
        idempotency_key: str,
        claim_token: int,
        claim_expires_at: datetime,
        attempt_started_at: datetime,
    ) -> None:
        self.tenant_id = tenant_id
        self.action_request_id = action_request_id
        self.action_attempt_id = action_attempt_id
        self.ndr_event_id = ndr_event_id
        self.shipment_id = shipment_id
        self.awb = awb
        self.action_type = action_type
        self.revision_no = revision_no
        self.supersedes_action_id = supersedes_action_id
        self.payload_json = dict(payload_json)
        self.idempotency_key = idempotency_key
        self.claim_token = claim_token
        self.claim_expires_at = claim_expires_at
        self.attempt_started_at = attempt_started_at


def _resolve_total_deadline_seconds(client: TMSClient, override: float | None) -> float:
    if override is not None:
        return override
    cfg = getattr(client, "_config", None)
    retry_policy = getattr(cfg, "retry_policy", None)
    deadline = getattr(retry_policy, "max_total_deadline_seconds", None)
    if isinstance(deadline, (int, float)) and deadline > 0:
        return float(deadline)
    return RetryPolicy().max_total_deadline_seconds


class ActionExecutor:
    """Single-attempt, claim-token-fenced TMS action executor."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        tms_client: TMSClient,
        write_service: TMSWriteService,
        cipher: PIIEnvelopeCipher,
        phone_hasher: PhoneHasher,
        pincode_policy: PincodePolicy | None = None,
        worker_id: str = "action-executor",
        total_deadline_seconds: float | None = None,
        commit_safety_margin_seconds: float = DEFAULT_COMMIT_SAFETY_MARGIN_SECONDS,
        initial_reconcile_backoff_seconds: float = DEFAULT_INITIAL_RECONCILE_BACKOFF_SECONDS,
        max_presend_retries: int = DEFAULT_MAX_PRESEND_RETRIES,
        utc_clock: Callable[[], datetime] | None = None,
        before_send_hook: Callable[[_ClaimedExecution], None] | None = None,
    ) -> None:
        if tms_client.retry_max_attempts != 1:
            raise TMSConfigurationError(
                "ActionExecutor requires TMSClient configured with RetryPolicy(max_attempts=1)."
            )
        if getattr(write_service, "_client", None) is not tms_client:
            raise TMSConfigurationError(
                "ActionExecutor's write_service must use the exact same TMSClient instance."
            )
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be a non-empty string.")
        if max_presend_retries < 1:
            raise ValueError("max_presend_retries must be >= 1.")

        self._session_factory = session_factory
        self._tms_client = tms_client
        self._write_service = write_service
        self._cipher = cipher
        self._phone_hasher = phone_hasher
        self._pincode_policy = pincode_policy
        self._worker_id = worker_id.strip()
        self._total_deadline_seconds = _resolve_total_deadline_seconds(
            tms_client, total_deadline_seconds
        )
        self._lease_duration_seconds = compute_lease_duration_seconds(
            self._total_deadline_seconds,
            commit_safety_margin_seconds=commit_safety_margin_seconds,
        )
        self._initial_reconcile_backoff_seconds = initial_reconcile_backoff_seconds
        self._max_presend_retries = max_presend_retries
        self._utc_clock = utc_clock or _utcnow
        self._before_send_hook = before_send_hook
        self._preflight = ActionPreflightValidator(
            cipher=cipher,
            phone_hasher=phone_hasher,
            pincode_policy=pincode_policy,
            utc_clock=self._utc_clock,
        )

    @property
    def lease_duration_seconds(self) -> float:
        return self._lease_duration_seconds

    @property
    def total_deadline_seconds(self) -> float:
        return self._total_deadline_seconds

    async def execute_action(
        self,
        *,
        tenant_id: UUID,
        action_request_id: UUID,
    ) -> ActionExecutionResult:
        """Execute one persisted ActionRequest revision safely with fencing."""
        # --- Pre-TXN unlocked read & external policy checks (zero DB lock held!) ---
        candidate_hashes: tuple[str, ...] = ()
        invalid_action_type = False
        with self._session_factory() as session:
            action = session.execute(
                select(ActionRequest).where(
                    ActionRequest.tenant_id == tenant_id,
                    ActionRequest.id == action_request_id,
                )
            ).scalar_one_or_none()
            if action is None:
                raise ActionNotFoundError("action_not_found")
            try:
                action_type = ActionType(action.action_type)
            except ValueError:
                invalid_action_type = True
                payload_snapshot = {}
                action_status_snapshot = action.status
                phone_enc = None
            else:
                payload_snapshot = dict(action.payload_json)
                action_status_snapshot = action.status
                ndr_id_snapshot = action.ndr_event_id
                shipment = session.execute(
                    select(Shipment)
                    .join(NdrEvent, NdrEvent.shipment_id == Shipment.id)
                    .where(
                        NdrEvent.tenant_id == tenant_id,
                        NdrEvent.id == ndr_id_snapshot,
                        Shipment.tenant_id == tenant_id,
                    )
                ).scalar_one_or_none()
                phone_enc = shipment.customer_phone_enc if shipment is not None else None

        if invalid_action_type:
            with self._session_factory() as pf_session:
                self._preflight.record_preflight_failure(
                    pf_session,
                    tenant_id=tenant_id,
                    action_request_id=action_request_id,
                    error_code="unsupported_action_type",
                )
            return ActionExecutionResult(
                outcome=ExecutionOutcome.PREFLIGHT_FAILED,
                action_request_id=action_request_id,
                action_status=ActionStatus.FAILED,
                reason_code="unsupported_action_type",
            )

        if action_status_snapshot != ActionStatus.PENDING.value:
            raise ActionPreflightError("action_not_pending", "Action is not in PENDING status.")

        # External policy check (e.g. TMS pincode check for ADDRESS_UPDATE) OUTSIDE DB locks.
        try:
            await self._preflight.validate_external_policy(
                action_type=action_type,
                payload_json=payload_snapshot,
            )
        except (ActionValidationError, ActionHashMismatchError) as exc:
            with self._session_factory() as session:
                self._preflight.record_preflight_failure(
                    session,
                    tenant_id=tenant_id,
                    action_request_id=action_request_id,
                    error_code=exc.code,
                )
            return ActionExecutionResult(
                outcome=ExecutionOutcome.PREFLIGHT_FAILED,
                action_request_id=action_request_id,
                action_status=ActionStatus.FAILED,
                reason_code=exc.code,
            )

        # Decrypt customer phone in memory for non-OPT_OUT actions (fail closed!).
        if action_type != ActionType.OPT_OUT:
            try:
                raw_phone = _decrypt_customer_phone(
                    cipher=self._cipher,
                    tenant_id=tenant_id,
                    customer_phone_enc=phone_enc,
                )
                candidate_hashes = self._phone_hasher.hash_phone_candidates(raw_phone)
            except (ActionSuppressedError, ValueError) as exc:
                code = exc.code if isinstance(exc, ActionSuppressedError) else "phone_hash_failed"
                with self._session_factory() as session:
                    self._preflight.record_preflight_failure(
                        session,
                        tenant_id=tenant_id,
                        action_request_id=action_request_id,
                        error_code=code,
                    )
                return ActionExecutionResult(
                    outcome=ExecutionOutcome.PREFLIGHT_FAILED,
                    action_request_id=action_request_id,
                    action_status=ActionStatus.FAILED,
                    reason_code=code,
                )

        # --- Phase A: Atomic claim & pre-commit (strict lock order) ---
        claimed_or_result = self._phase_a_claim(
            tenant_id=tenant_id,
            action_request_id=action_request_id,
            action_type=action_type,
            candidate_hashes=candidate_hashes,
        )
        if isinstance(claimed_or_result, ActionExecutionResult):
            return claimed_or_result
        claimed = claimed_or_result

        # Optional deterministic test hook (e.g. simulate worker pause/lease expiry).
        if self._before_send_hook is not None:
            self._before_send_hook(claimed)

        # --- Phase B: Pre-send lease guard (zero DB lock held!) ---
        remaining_seconds = (claimed.claim_expires_at - self._utc_clock()).total_seconds()
        if remaining_seconds < self._total_deadline_seconds:
            return self._phase_b_abort_insufficient_lease(claimed)

        # --- Phase B: Single-attempt TMS write call (zero DB lock held!) ---
        call_started_mono = time.perf_counter()
        response: TMSWriteResponse | None = None
        call_error: BaseException | None = None
        try:
            response = await self._dispatch_tms_write(claimed)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            call_error = exc
        latency_ms = max(0, int((time.perf_counter() - call_started_mono) * 1000))

        # --- Phase C: Fenced outcome commit ---
        return self._phase_c_commit_outcome(
            claimed=claimed,
            response=response,
            call_error=call_error,
            latency_ms=latency_ms,
        )

    def _phase_a_claim(
        self,
        *,
        tenant_id: UUID,
        action_request_id: UUID,
        action_type: ActionType,
        candidate_hashes: tuple[str, ...],
    ) -> _ClaimedExecution | ActionExecutionResult:
        """Acquire locks in global order, revalidate preflight, and pre-commit UNKNOWN attempt."""
        preflight_error_code: str | None = None
        claimed: _ClaimedExecution | None = None

        with self._session_factory() as session:
            with session.begin():
                # Lock order step 1: shared tenant+phone advisory locks (sorted ascending).
                if action_type != ActionType.OPT_OUT:
                    acquire_suppression_advisory_locks(
                        session,
                        tenant_id=tenant_id,
                        candidate_hashes=candidate_hashes,
                    )

                # Resolve conversation_id for lock ordering without touching action_requests first.
                meta = session.execute(
                    select(ActionRequest.conversation_id)
                    .where(
                        ActionRequest.tenant_id == tenant_id,
                        ActionRequest.id == action_request_id,
                    )
                ).scalar_one_or_none()
                if meta is None:
                    raise ActionNotFoundError("action_not_found")

                # Lock order step 2: conversation_state.
                session.execute(
                    select(ConversationState.conversation_id)
                    .where(ConversationState.conversation_id == meta)
                    .with_for_update()
                ).scalar_one_or_none()

                # Lock order step 3: action_requests.
                action = session.execute(
                    select(ActionRequest)
                    .where(
                        ActionRequest.tenant_id == tenant_id,
                        ActionRequest.id == action_request_id,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if action is None:
                    raise ActionNotFoundError("action_not_found")

                try:
                    # GAP-17: Block autonomous TMS mutations when tenant automation is disabled
                    # (fails closed if tenant is missing; OPT_OUT remains allowed for legal compliance).
                    if action_type != ActionType.OPT_OUT and not is_tenant_automation_enabled(
                        session, tenant_id=tenant_id
                    ):
                        raise ActionPreflightError(
                            "automation_disabled",
                            "Tenant automation is disabled.",
                        )
                    pf = self._preflight.validate_row_sync(
                        session,
                        tenant_id=tenant_id,
                        action_request=action,
                        check_policy_without_tms=True,
                    )
                except (
                    ActionSuppressedError,
                    ActionHashMismatchError,
                    ActionValidationError,
                    ActionPreflightError,
                    ActionConflictError,
                ) as exc:
                    if isinstance(exc, ActionConflictError) or (
                        isinstance(exc, ActionPreflightError) and exc.code == "action_not_pending"
                    ):
                        # Never mutate an unrelated active action or non-PENDING row.
                        raise
                    preflight_error_code = exc.code
                else:
                    assert pf.awb is not None and pf.shipment_id is not None and pf.action_type is not None
                    now = self._utc_clock()
                    expires_at = now + timedelta(seconds=self._lease_duration_seconds)
                    new_token = action.claim_token + 1

                    max_attempt = session.execute(
                        select(func.coalesce(func.max(ActionAttempt.attempt_no), 0)).where(
                            ActionAttempt.tenant_id == tenant_id,
                            ActionAttempt.action_request_id == action.id,
                        )
                    ).scalar_one()
                    attempt_id = uuid.uuid4()
                    attempt = ActionAttempt(
                        id=attempt_id,
                        tenant_id=tenant_id,
                        action_request_id=action.id,
                        attempt_no=int(max_attempt) + 1,
                        payload_hash=action.payload_hash,
                        http_status=None,
                        error_code=None,
                        outcome=ActionAttemptOutcome.UNKNOWN.value,
                        latency_ms=None,
                        started_at=now,
                        finished_at=None,
                    )
                    session.add(attempt)

                    action.claim_token = new_token
                    action.claimed_by = self._worker_id
                    action.claim_expires_at = expires_at
                    action.status = ActionStatus.IN_PROGRESS.value
                    action.updated_at = now
                    session.flush()

                    claimed = _ClaimedExecution(
                        tenant_id=tenant_id,
                        action_request_id=action.id,
                        action_attempt_id=attempt_id,
                        ndr_event_id=pf.ndr_event_id,
                        shipment_id=pf.shipment_id,
                        awb=pf.awb,
                        action_type=pf.action_type,
                        revision_no=action.revision_no,
                        supersedes_action_id=action.supersedes_action_id,
                        payload_json=dict(action.payload_json),
                        idempotency_key=action.idempotency_key,
                        claim_token=new_token,
                        claim_expires_at=expires_at,
                        attempt_started_at=now,
                    )

        if preflight_error_code is not None:
            with self._session_factory() as session:
                self._preflight.record_preflight_failure(
                    session,
                    tenant_id=tenant_id,
                    action_request_id=action_request_id,
                    error_code=preflight_error_code,
                )
            return ActionExecutionResult(
                outcome=ExecutionOutcome.PREFLIGHT_FAILED,
                action_request_id=action_request_id,
                action_status=ActionStatus.FAILED,
                reason_code=preflight_error_code,
                http_called=False,
            )

        assert claimed is not None
        return claimed

    def _phase_b_abort_insufficient_lease(
        self,
        claimed: _ClaimedExecution,
    ) -> ActionExecutionResult:
        """Abort cleanly before sending HTTP when lease cannot cover TMS deadline."""
        now = self._utc_clock()
        elapsed_ms = max(0, int((now - claimed.attempt_started_at).total_seconds() * 1000))
        fenced = False

        with self._session_factory() as session:
            with session.begin():
                action = session.execute(
                    select(ActionRequest)
                    .where(
                        ActionRequest.tenant_id == claimed.tenant_id,
                        ActionRequest.id == claimed.action_request_id,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                attempt = session.execute(
                    select(ActionAttempt)
                    .where(
                        ActionAttempt.tenant_id == claimed.tenant_id,
                        ActionAttempt.id == claimed.action_attempt_id,
                    )
                    .with_for_update()
                ).scalar_one()

                if action is None or action.claim_token != claimed.claim_token:
                    fenced = True
                    attempt.outcome = ActionAttemptOutcome.RETRYABLE.value
                    attempt.http_status = None
                    attempt.error_code = "lease_insufficient_before_send_fenced"
                    attempt.finished_at = now
                    attempt.latency_ms = elapsed_ms
                    _record_stale_worker_audit(
                        session,
                        claimed=claimed,
                        now=now,
                        error_code="lease_insufficient_before_send_fenced",
                        worker_id=self._worker_id,
                    )
                else:
                    attempt.outcome = ActionAttemptOutcome.RETRYABLE.value
                    attempt.http_status = None
                    attempt.error_code = "lease_insufficient_before_send"
                    attempt.finished_at = now
                    attempt.latency_ms = elapsed_ms
                    action.status = ActionStatus.PENDING.value
                    action.claimed_by = None
                    action.claim_expires_at = None
                    action.error_code = "lease_insufficient_before_send"
                    action.updated_at = now
                session.flush()

        if fenced:
            logger.warning(
                "Stale worker fenced during pre-send lease abort",
                extra={"context": {"operation": "execute_action", "outcome": "stale_worker_fenced"}},
            )
            return ActionExecutionResult(
                outcome=ExecutionOutcome.STALE_WORKER_FENCED,
                action_request_id=claimed.action_request_id,
                action_attempt_id=claimed.action_attempt_id,
                claim_token=claimed.claim_token,
                reason_code="lease_insufficient_before_send_fenced",
                http_called=False,
            )
        return ActionExecutionResult(
            outcome=ExecutionOutcome.LEASE_ABORTED_BEFORE_SEND,
            action_request_id=claimed.action_request_id,
            action_attempt_id=claimed.action_attempt_id,
            action_status=ActionStatus.PENDING,
            claim_token=claimed.claim_token,
            reason_code="lease_insufficient_before_send",
            http_called=False,
        )

    async def _dispatch_tms_write(self, claimed: _ClaimedExecution) -> TMSWriteResponse:
        """Invoke the mapped TMSWriteService method with frozen payload & persisted key."""
        key = claimed.idempotency_key
        if claimed.action_type == ActionType.REATTEMPT:
            req = TMSReattemptRequest.model_validate(claimed.payload_json)
            return await self._write_service.schedule_reattempt(claimed.awb, req, idempotency_key=key)
        if claimed.action_type == ActionType.ADDRESS_UPDATE:
            req_addr = TMSAddressUpdateRequest.model_validate(claimed.payload_json)
            return await self._write_service.update_address(claimed.awb, req_addr, idempotency_key=key)
        if claimed.action_type == ActionType.PREPAID:
            req_prepaid = TMSPaymentModeRequest.model_validate(claimed.payload_json)
            return await self._write_service.convert_to_prepaid(claimed.awb, req_prepaid, idempotency_key=key)
        if claimed.action_type == ActionType.RTO:
            req_rto = TMSRtoRequest.model_validate(claimed.payload_json)
            return await self._write_service.mark_rto(claimed.awb, req_rto, idempotency_key=key)
        if claimed.action_type == ActionType.OPT_OUT:
            return await self._write_service.opt_out(claimed.awb, idempotency_key=key)
        raise ActionValidationError("unsupported_action_type")

    def _phase_c_commit_outcome(
        self,
        *,
        claimed: _ClaimedExecution,
        response: TMSWriteResponse | None,
        call_error: BaseException | None,
        latency_ms: int,
    ) -> ActionExecutionResult:
        """Persist fenced outcome; never overwrite a newer worker's claim_token."""
        now = self._utc_clock()
        superseded_id: UUID | None = None
        transient_payment_link: str | None = None

        with self._session_factory() as session:
            with session.begin():
                # Lock action_requests (and optional supersedes target) in ascending UUID order.
                lock_ids = [claimed.action_request_id]
                if claimed.supersedes_action_id is not None:
                    lock_ids.append(claimed.supersedes_action_id)
                locked_rows = {
                    row.id: row
                    for row in session.execute(
                        select(ActionRequest)
                        .where(
                            ActionRequest.tenant_id == claimed.tenant_id,
                            ActionRequest.id.in_(lock_ids),
                        )
                        .order_by(ActionRequest.id.asc())
                        .with_for_update()
                    ).scalars()
                }
                action = locked_rows.get(claimed.action_request_id)
                attempt = session.execute(
                    select(ActionAttempt)
                    .where(
                        ActionAttempt.tenant_id == claimed.tenant_id,
                        ActionAttempt.id == claimed.action_attempt_id,
                    )
                    .with_for_update()
                ).scalar_one()

                # Classify raw outcome for the worker's own attempt row.
                http_status: int | None = None
                attempt_outcome = ActionAttemptOutcome.UNKNOWN.value
                error_code: str | None = None
                target_status = ActionStatus.UNKNOWN
                target_ver = ActionVerificationStatus.UNVERIFIED
                exec_outcome = ExecutionOutcome.UNKNOWN
                reason_code = "unknown_outcome"

                if call_error is None and response is not None:
                    http_status = 204 if response.http_no_content else 200
                    ver = verify_single_evidence(
                        action_type=claimed.action_type,
                        requested_payload=claimed.payload_json,
                        evidence=response.payload,
                        evidence_source=EvidenceSource.WRITE_RESPONSE,
                        http_status=http_status,
                        expected_awb=claimed.awb,
                    )
                    if ver.verified and ver.status == ActionVerificationStatus.VERIFIED:
                        attempt_outcome = ActionAttemptOutcome.SUCCEEDED.value
                        target_status = ActionStatus.SUCCEEDED
                        target_ver = ActionVerificationStatus.VERIFIED
                        exec_outcome = ExecutionOutcome.SUCCEEDED
                        reason_code = ver.reason_code
                        error_code = None
                        if claimed.action_type == ActionType.PREPAID:
                            transient_payment_link = ver.payment_link
                    else:
                        attempt_outcome = ActionAttemptOutcome.UNKNOWN.value
                        target_status = ActionStatus.UNKNOWN
                        target_ver = ver.status
                        exec_outcome = ExecutionOutcome.UNKNOWN
                        reason_code = ver.reason_code
                        error_code = ver.reason_code
                elif isinstance(call_error, (TMSAuthenticationError, TMSPermissionError, TMSNotFoundError, TMSClientError)):
                    http_status = call_error.upstream_status
                    attempt_outcome = ActionAttemptOutcome.TERMINAL.value
                    target_status = ActionStatus.FAILED
                    exec_outcome = ExecutionOutcome.FAILED
                    reason_code = call_error.code
                    error_code = call_error.code
                elif isinstance(call_error, TMSRateLimitError) or (
                    isinstance(call_error, (TMSConnectionError, TMSTimeoutError))
                    and call_error.ambiguous is False
                ):
                    http_status = call_error.upstream_status
                    attempt_outcome = ActionAttemptOutcome.RETRYABLE.value
                    reason_code = call_error.code
                    error_code = call_error.code
                    # Count real HTTP/dispatch attempts excluding pre-send lease aborts.
                    dispatched_count = int(
                        session.execute(
                            select(func.count())
                            .select_from(ActionAttempt)
                            .where(
                                ActionAttempt.tenant_id == claimed.tenant_id,
                                ActionAttempt.action_request_id == claimed.action_request_id,
                                (
                                    ActionAttempt.error_code.is_(None)
                                    | ~ActionAttempt.error_code.in_(PRE_SEND_ABORT_ERROR_CODES)
                                ),
                            )
                        ).scalar_one()
                    )
                    if dispatched_count < self._max_presend_retries:
                        target_status = ActionStatus.PENDING
                        exec_outcome = ExecutionOutcome.RETRY_PENDING
                    else:
                        target_status = ActionStatus.FAILED
                        exec_outcome = ExecutionOutcome.FAILED
                        error_code = "presend_retries_exhausted"
                        reason_code = "presend_retries_exhausted"
                else:
                    # Ambiguous or server-side failure (5xx, read/write/pool timeout, parse error, etc.)
                    if isinstance(call_error, TMSError):
                        http_status = call_error.upstream_status
                        error_code = call_error.code
                        reason_code = call_error.code
                    else:
                        error_code = "unexpected_dispatch_error"
                        reason_code = "unexpected_dispatch_error"
                    attempt_outcome = ActionAttemptOutcome.UNKNOWN.value
                    target_status = ActionStatus.UNKNOWN
                    exec_outcome = ExecutionOutcome.UNKNOWN

                # Always finalize THIS worker's own ActionAttempt row.
                attempt.outcome = attempt_outcome
                attempt.http_status = http_status
                attempt.error_code = error_code
                attempt.finished_at = now
                attempt.latency_ms = latency_ms

                # FENCING CHECK: stale worker MUST NOT touch action_requests or supersede revisions.
                if action is None or action.claim_token != claimed.claim_token:
                    _record_stale_worker_audit(
                        session,
                        claimed=claimed,
                        now=now,
                        error_code="stale_worker_fenced",
                        worker_id=self._worker_id,
                    )
                    session.flush()
                    return ActionExecutionResult(
                        outcome=ExecutionOutcome.STALE_WORKER_FENCED,
                        action_request_id=claimed.action_request_id,
                        action_attempt_id=claimed.action_attempt_id,
                        claim_token=claimed.claim_token,
                        reason_code="stale_worker_fenced",
                        http_called=True,
                    )

                # Active lease holder: apply state transition cleanly.
                action.status = target_status.value
                action.verification_status = target_ver.value
                action.error_code = error_code
                action.claimed_by = None
                action.claim_expires_at = None
                action.updated_at = now

                if target_status == ActionStatus.SUCCEEDED:
                    action.next_reconcile_at = None
                    # Safe non-PII reference extracted only from response metadata if present.
                    action.tms_ref = _extract_safe_tms_ref(response)
                    if claimed.supersedes_action_id is not None:
                        prior = locked_rows.get(claimed.supersedes_action_id)
                        if prior is not None and prior.status == ActionStatus.SUCCEEDED.value:
                            prior.status = ActionStatus.SUPERSEDED.value
                            prior.updated_at = now
                            superseded_id = prior.id
                    session.add(
                        ShipmentTimeline(
                            id=uuid.uuid4(),
                            tenant_id=claimed.tenant_id,
                            shipment_id=claimed.shipment_id,
                            ndr_event_id=claimed.ndr_event_id,
                            event_type="ACTION_SUCCEEDED",
                            actor=TimelineActor.TMS.value,
                            summary=f"Action {claimed.action_type.value} rev {claimed.revision_no} verified.",
                            metadata_json={
                                "action_request_id": str(claimed.action_request_id),
                                "action_type": claimed.action_type.value,
                                "revision_no": claimed.revision_no,
                                "verification_status": target_ver.value,
                                "superseded_action_id": str(superseded_id) if superseded_id else None,
                            },
                            created_at=now,
                        )
                    )
                elif target_status == ActionStatus.UNKNOWN:
                    action.next_reconcile_at = now + timedelta(seconds=self._initial_reconcile_backoff_seconds)
                    session.add(
                        ShipmentTimeline(
                            id=uuid.uuid4(),
                            tenant_id=claimed.tenant_id,
                            shipment_id=claimed.shipment_id,
                            ndr_event_id=claimed.ndr_event_id,
                            event_type="ACTION_OUTCOME_UNKNOWN",
                            actor=TimelineActor.SYSTEM.value,
                            summary=f"Action {claimed.action_type.value} rev {claimed.revision_no} entered UNKNOWN ({reason_code}).",
                            metadata_json={
                                "action_request_id": str(claimed.action_request_id),
                                "action_type": claimed.action_type.value,
                                "revision_no": claimed.revision_no,
                                "verification_status": target_ver.value,
                                "error_code": error_code,
                            },
                            created_at=now,
                        )
                    )
                    session.add(
                        AuditLog(
                            id=uuid.uuid4(),
                            tenant_id=claimed.tenant_id,
                            actor_type=TimelineActor.SYSTEM.value,
                            actor_id=self._worker_id,
                            action="action_outcome_unknown",
                            entity_type="action_request",
                            entity_id=str(claimed.action_request_id),
                            diff_summary={
                                "old_status": ActionStatus.IN_PROGRESS.value,
                                "new_status": ActionStatus.UNKNOWN.value,
                                "verification_status": target_ver.value,
                                "reason_code": reason_code,
                            },
                            created_at=now,
                        )
                    )
                elif target_status == ActionStatus.FAILED:
                    action.next_reconcile_at = None
                    session.add(
                        ShipmentTimeline(
                            id=uuid.uuid4(),
                            tenant_id=claimed.tenant_id,
                            shipment_id=claimed.shipment_id,
                            ndr_event_id=claimed.ndr_event_id,
                            event_type="ACTION_FAILED",
                            actor=TimelineActor.TMS.value,
                            summary=f"Action {claimed.action_type.value} rev {claimed.revision_no} failed ({reason_code}).",
                            metadata_json={
                                "action_request_id": str(claimed.action_request_id),
                                "action_type": claimed.action_type.value,
                                "revision_no": claimed.revision_no,
                                "error_code": error_code,
                            },
                            created_at=now,
                        )
                    )

                session.flush()

        logger.info(
            "Action execution completed",
            extra={
                "context": {
                    "operation": "execute_action",
                    "action_type": claimed.action_type.value,
                    "outcome": exec_outcome.value,
                    "action_status": target_status.value,
                    "reason_code": reason_code,
                    "http_status": http_status,
                    "latency_ms": latency_ms,
                }
            },
        )
        return ActionExecutionResult(
            outcome=exec_outcome,
            action_request_id=claimed.action_request_id,
            action_attempt_id=claimed.action_attempt_id,
            action_status=target_status,
            verification_status=target_ver,
            claim_token=claimed.claim_token,
            reason_code=reason_code,
            http_called=True,
            superseded_action_id=superseded_id,
            payment_link=transient_payment_link,
        )


def _extract_safe_tms_ref(response: TMSWriteResponse | None) -> str | None:
    """Extract only safe non-PII status confirmation label (never URLs or AWBs)."""
    if response is None or not isinstance(response.payload, dict):
        return None
    raw_status = response.payload.get("status")
    if isinstance(raw_status, str) and raw_status.strip() and len(raw_status.strip()) <= 64:
        return raw_status.strip()
    return None


def _record_stale_worker_audit(
    session: Session,
    *,
    claimed: _ClaimedExecution,
    now: datetime,
    error_code: str,
    worker_id: str,
) -> None:
    session.add(
        AuditLog(
            id=uuid.uuid4(),
            tenant_id=claimed.tenant_id,
            actor_type=TimelineActor.SYSTEM.value,
            actor_id=worker_id,
            action="stale_worker_fenced",
            entity_type="action_request",
            entity_id=str(claimed.action_request_id),
            diff_summary={
                "action_attempt_id": str(claimed.action_attempt_id),
                "stale_claim_token": claimed.claim_token,
                "error_code": error_code,
            },
            created_at=now,
        )
    )
