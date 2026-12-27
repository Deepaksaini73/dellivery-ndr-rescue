"""Approved status and enum constants matching ARCHITECTURE.md."""

from enum import StrEnum


class NdrSource(StrEnum):
    WEBHOOK = "webhook"
    POLL = "poll"
    SANDBOX = "sandbox"
    EVAL = "eval"


class ConversationOwner(StrEnum):
    AI = "AI"
    HUMAN = "HUMAN"


class ConversationStateCode(StrEnum):
    NDR_CREATED = "NDR_CREATED"
    CONTACT_PENDING = "CONTACT_PENDING"
    WAITING_FOR_CUSTOMER = "WAITING_FOR_CUSTOMER"
    COLLECTING_INFORMATION = "COLLECTING_INFORMATION"
    VALIDATING_INFORMATION = "VALIDATING_INFORMATION"
    ACTION_PENDING = "ACTION_PENDING"
    ACTION_IN_PROGRESS = "ACTION_IN_PROGRESS"
    RESOLVED = "RESOLVED"
    NO_REPLY = "NO_REPLY"
    HUMAN_HANDOFF = "HUMAN_HANDOFF"
    OPTED_OUT = "OPTED_OUT"
    RTO_CONFIRMED = "RTO_CONFIRMED"
    CLOSED = "CLOSED"


class OptOutConfirmationStatus(StrEnum):
    NONE = "NONE"
    CLAIMED = "CLAIMED"
    DISPATCHED = "DISPATCHED"
    DELIVERY_FAILED = "DELIVERY_FAILED"
    UNKNOWN_DISPATCH = "UNKNOWN_DISPATCH"


class TmsOptOutStatus(StrEnum):
    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    UNKNOWN = "UNKNOWN"
    FAILED_NEEDS_REVIEW = "FAILED_NEEDS_REVIEW"


class MessageSenderType(StrEnum):
    CUSTOMER = "customer"
    AI = "ai"
    HUMAN = "human"
    SYSTEM = "system"


class MessagePurpose(StrEnum):
    INBOUND = "INBOUND"
    NORMAL_RECOVERY = "NORMAL_RECOVERY"
    REMINDER = "REMINDER"
    HUMAN_REPLY = "HUMAN_REPLY"
    OPT_OUT_CONFIRMATION = "OPT_OUT_CONFIRMATION"
    SYSTEM_NOTICE = "SYSTEM_NOTICE"


class DispatchStatus(StrEnum):
    DRAFT = "DRAFT"
    READY_TO_DISPATCH = "READY_TO_DISPATCH"
    CLAIMED = "CLAIMED"
    DISPATCH_STARTED = "DISPATCH_STARTED"
    DISPATCHED = "DISPATCHED"
    DISPATCH_FAILED = "DISPATCH_FAILED"
    CANCELLED_BY_TAKEOVER = "CANCELLED_BY_TAKEOVER"
    CANCELLED_BY_OPT_OUT = "CANCELLED_BY_OPT_OUT"
    UNKNOWN_DISPATCH = "UNKNOWN_DISPATCH"


class ActionType(StrEnum):
    REATTEMPT = "reattempt"
    ADDRESS_UPDATE = "address_update"
    PREPAID = "prepaid"
    RTO = "rto"
    OPT_OUT = "opt_out"


class ActionStatus(StrEnum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"
    SUPERSEDED = "SUPERSEDED"


class ActionAttemptOutcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    RETRYABLE = "RETRYABLE"
    TERMINAL = "TERMINAL"
    UNKNOWN = "UNKNOWN"


class ActionVerificationStatus(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    MISMATCH = "MISMATCH"
    RECONCILED_FROM_READ = "RECONCILED_FROM_READ"
    MANUALLY_VERIFIED = "MANUALLY_VERIFIED"


class TimelineActor(StrEnum):
    SYSTEM = "system"
    AI = "ai"
    HUMAN = "human"
    TMS = "tms"
    CUSTOMER = "customer"


class BackgroundJobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    DONE = "DONE"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


def sql_in_values(enum_cls: type[StrEnum]) -> str:
    """Format StrEnum values as a safe SQL IN (...) literal list."""
    return ", ".join(f"'{member.value}'" for member in enum_cls)
