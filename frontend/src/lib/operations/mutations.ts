import { ApiError } from "@/lib/api/errors";
import type {
  ConversationOwner,
  ConversationStateCode,
  DispatchStatus,
} from "@/types/conversations";
import type {
  HumanReleaseResponse,
  HumanTakeoverResponse,
  ManualResolutionCategory,
  ResolveUnknownActionRequest,
  ResolveUnknownActionResponse,
} from "@/types/operations-mutations";
import type { ActionRequestSummary } from "@/types/shipments";

export const OPERATOR_REPLY_MIN_LEN = 1;
export const OPERATOR_REPLY_MAX_LEN = 4000;
export const TAKEOVER_REASON_MAX_LEN = 500;
export const RELEASE_REASON_MAX_LEN = 500;

/** Generate a stable client Idempotency-Key matching backend `^[A-Za-z0-9._:-]{16,128}$`. */
export function generateReplyIdempotencyKey(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") {
    return `op-reply-${c.randomUUID()}`;
  }
  const bytes = new Uint8Array(16);
  if (c && typeof c.getRandomValues === "function") {
    c.getRandomValues(bytes);
  } else {
    throw new Error("Secure random generator unavailable for Idempotency-Key.");
  }
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `op-reply-${hex}`;
}

export const UNCERTAIN_SEND_MESSAGE =
  "Send status is uncertain. Refresh the conversation before sending again to avoid a duplicate message.";

export const REFRESH_FAILED_WARNING =
  "Action succeeded, but refreshing the latest conversation details failed. Use Refresh to load the updated state.";

export type MutationWithRefreshResult<T> =
  | {
      ok: true;
      data: T;
      mutationError: null;
      refreshFailed: boolean;
    }
  | {
      ok: false;
      data: null;
      mutationError: unknown;
      refreshFailed: false;
    };

/**
 * Execute a mutation strictly separated from the follow-up authoritative refresh.
 * - If `mutate()` succeeds, returns `ok: true` with the confirmed payload even if
 *   `refresh()` throws or resolves to `false`.
 * - Never calls `mutate()` more than once.
 */
export async function executeMutationWithRefresh<T>(args: {
  mutate: () => Promise<T>;
  refresh: () => Promise<boolean | void>;
}): Promise<MutationWithRefreshResult<T>> {
  let data: T;
  try {
    data = await args.mutate();
  } catch (err) {
    return {
      ok: false,
      data: null,
      mutationError: err,
      refreshFailed: false,
    };
  }

  let refreshFailed = false;
  try {
    const refreshed = await args.refresh();
    if (refreshed === false) {
      refreshFailed = true;
    }
  } catch {
    refreshFailed = true;
  }

  return {
    ok: true,
    data,
    mutationError: null,
    refreshFailed,
  };
}

export const OPERATOR_REPLY_PRIVACY_WARNING =
  "Do not include passwords, OTPs, payment credentials, or unnecessary personal information. Transcripts are masked for common sensitive patterns, while the intended message is sent to the customer.";

export const IN_FLIGHT_AI_WARNING_TEXT =
  "Warning: An AI message was already in flight when you took over and may still reach the customer. Takeover cannot cancel an external message once dispatch has started.";

export function validateOperatorReplyText(raw: string): {
  valid: boolean;
  trimmed: string;
  length: number;
  error: string | null;
} {
  const trimmed = raw.trim();
  const length = trimmed.length;
  if (length < OPERATOR_REPLY_MIN_LEN) {
    return {
      valid: false,
      trimmed,
      length,
      error: "Reply message cannot be empty.",
    };
  }
  if (length > OPERATOR_REPLY_MAX_LEN) {
    return {
      valid: false,
      trimmed,
      length,
      error: `Reply message must be ${OPERATOR_REPLY_MAX_LEN} characters or fewer.`,
    };
  }
  return { valid: true, trimmed, length, error: null };
}

export function validateTakeoverReason(raw: string): {
  valid: boolean;
  trimmed: string | null;
  error: string | null;
} {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { valid: true, trimmed: null, error: null };
  }
  if (trimmed.length > TAKEOVER_REASON_MAX_LEN) {
    return {
      valid: false,
      trimmed,
      error: `Reason must be ${TAKEOVER_REASON_MAX_LEN} characters or fewer.`,
    };
  }
  return { valid: true, trimmed, error: null };
}

export function getConversationControlVisibility(input: {
  canTakeover: boolean;
  canRelease: boolean;
  canReply: boolean;
  owner: ConversationOwner;
  state: ConversationStateCode;
}): {
  showTakeover: boolean;
  showRelease: boolean;
  canSendReply: boolean;
  replyDisabledReason: string | null;
} {
  const isOptedOut = input.state === "OPTED_OUT";
  const showTakeover =
    input.canTakeover && input.owner === "AI" && !isOptedOut;
  const showRelease =
    input.canRelease && input.owner === "HUMAN" && !isOptedOut;
  const canSendReply =
    input.canReply && input.owner === "HUMAN" && !isOptedOut;

  let replyDisabledReason: string | null = null;
  if (isOptedOut) {
    replyDisabledReason =
      "Customer has opted out (STOP suppression active). Sending replies is disabled.";
  } else if (!input.canReply) {
    replyDisabledReason =
      "You do not have permission to send replies on this conversation.";
  } else if (input.owner !== "HUMAN") {
    replyDisabledReason =
      "Take over this conversation before sending a reply.";
  }

  return {
    showTakeover,
    showRelease,
    canSendReply,
    replyDisabledReason,
  };
}

export interface ReplyAmbiguityState {
  isAmbiguous: boolean;
  reconciledByRefresh: boolean;
  idempotencyKey: string | null;
  lockedText: string | null;
}

export const INITIAL_REPLY_AMBIGUITY_STATE: ReplyAmbiguityState = {
  isAmbiguous: false,
  reconciledByRefresh: false,
  idempotencyKey: null,
  lockedText: null,
};

/**
 * Pure state transitions governing safe operator-reply ambiguity handling (Phase 4.6D-R1):
 * - Timeout/network error locks the exact draft and Idempotency-Key.
 * - Failed manual refresh preserves ambiguity, draft, and Idempotency-Key.
 * - Successful manual refresh unlocks Start New Reply while STILL keeping the
 *   draft and key intact so the operator decides explicitly (never auto-retries).
 * - Confirmed POST success (including replay) clears draft, key, and ambiguity
 *   even if the subsequent GET refresh fails.
 */
export function markReplyAmbiguous(
  idempotencyKey: string,
  text: string,
): ReplyAmbiguityState {
  return {
    isAmbiguous: true,
    reconciledByRefresh: false,
    idempotencyKey,
    lockedText: text,
  };
}

export function applyReplyRefreshResult(
  state: ReplyAmbiguityState,
  refreshSucceeded: boolean,
): ReplyAmbiguityState {
  if (!state.isAmbiguous) {
    return state;
  }
  if (!refreshSucceeded) {
    return {
      ...state,
      isAmbiguous: true,
      reconciledByRefresh: false,
    };
  }
  return {
    ...state,
    isAmbiguous: true,
    reconciledByRefresh: true,
  };
}

export function canStartNewReplyAfterAmbiguity(
  state: ReplyAmbiguityState,
): boolean {
  return !state.isAmbiguous || state.reconciledByRefresh;
}

/**
 * Honest dispatch-status copy distinguishing queue acceptance from provider acceptance
 * and never claiming device delivery.
 */
export function getDispatchOutcomeExplanation(
  status: DispatchStatus | null,
): string | null {
  switch (status) {
    case "READY_TO_DISPATCH":
      return "Request confirmed queued for dispatch (READY_TO_DISPATCH). Dispatch has not started and customer delivery is not confirmed.";
    case "CLAIMED":
    case "DISPATCH_STARTED":
      return "Dispatch started. Provider acceptance and customer delivery are not yet confirmed.";
    case "DISPATCHED":
      return "Accepted by messaging provider (DISPATCHED). Customer device delivery is NOT confirmed (delivery receipts unavailable).";
    case "DISPATCH_FAILED":
      return "Messaging provider rejected dispatch (DISPATCH_FAILED). Not sent.";
    case "UNKNOWN_DISPATCH":
      return "Dispatch outcome is unknown (UNKNOWN_DISPATCH). Do not blindly resend.";
    case "CANCELLED_BY_TAKEOVER":
      return "Cancelled before send due to human takeover.";
    case "CANCELLED_BY_OPT_OUT":
      return "Cancelled before send due to customer opt-out.";
    default:
      return null;
  }
}

export function classifyMutationError(
  err: unknown,
  options: { isReply?: boolean } = {},
): {
  message: string;
  shouldRefresh: boolean;
  isAmbiguous: boolean;
  preserveDraft: boolean;
} {
  if (err instanceof ApiError) {
    if (err.kind === "timeout" || err.kind === "network") {
      return {
        message: options.isReply
          ? UNCERTAIN_SEND_MESSAGE
          : "Request outcome is uncertain due to a network or timeout error. Refresh the conversation before retrying.",
        shouldRefresh: false,
        isAmbiguous: true,
        preserveDraft: true,
      };
    }
    if (err.status === 401) {
      return {
        message: "Your session expired. Please sign in again.",
        shouldRefresh: false,
        isAmbiguous: false,
        preserveDraft: true,
      };
    }
    if (err.status === 403) {
      return {
        message:
          "Access denied or security verification failed. Refresh the page and verify your permissions.",
        shouldRefresh: false,
        isAmbiguous: false,
        preserveDraft: true,
      };
    }
    if (err.status === 404) {
      return {
        message: "This conversation is not available in your tenant.",
        shouldRefresh: false,
        isAmbiguous: false,
        preserveDraft: true,
      };
    }
    if (err.status === 409) {
      if (err.code === "idempotency_key_payload_mismatch") {
        return {
          message:
            "This idempotency key was already used with a different message. Refresh the conversation or start a new reply.",
          shouldRefresh: false,
          isAmbiguous: false,
          preserveDraft: true,
        };
      }
      if (err.code === "customer_opted_out") {
        return {
          message:
            "Customer has opted out (STOP suppression active). No reply can be sent.",
          shouldRefresh: true,
          isAmbiguous: false,
          preserveDraft: true,
        };
      }
      if (err.code === "owner_not_human") {
        return {
          message:
            "Conversation ownership is no longer HUMAN. Refreshing the latest state.",
          shouldRefresh: true,
          isAmbiguous: false,
          preserveDraft: true,
        };
      }
      return {
        message:
          "The conversation state changed before this action completed. Refreshing latest state.",
        shouldRefresh: true,
        isAmbiguous: false,
        preserveDraft: true,
      };
    }
    if (err.status === 422) {
      if (
        err.code === "invalid_idempotency_key" ||
        err.code === "missing_idempotency_key"
      ) {
        return {
          message:
            "A valid request idempotency key is required. Refresh or start a new reply and try again.",
          shouldRefresh: false,
          isAmbiguous: false,
          preserveDraft: true,
        };
      }
      if (err.code === "invalid_release_reason") {
        return {
          message:
            "Release reason contains invalid characters or exceeds the maximum length.",
          shouldRefresh: false,
          isAmbiguous: false,
          preserveDraft: true,
        };
      }
      return {
        message: "Some input values were rejected. Please check and try again.",
        shouldRefresh: false,
        isAmbiguous: false,
        preserveDraft: true,
      };
    }
  }
  return {
    message: options.isReply
      ? UNCERTAIN_SEND_MESSAGE
      : "The action could not be completed. Please refresh and try again.",
    shouldRefresh: false,
    isAmbiguous: true,
    preserveDraft: true,
  };
}

export function formatTakeoverOutcome(res: HumanTakeoverResponse): {
  summary: string;
  inFlightWarning: string | null;
} {
  return {
    summary: `Conversation taken over (owner v${res.owner_version}). Cancelled ${res.cancelled_job_count} pending job(s) and ${res.cancelled_outbox_message_count} queued outbound message(s).`,
    inFlightWarning: res.in_flight_ai_message_warning
      ? IN_FLIGHT_AI_WARNING_TEXT
      : null,
  };
}

export function formatReleaseOutcome(res: HumanReleaseResponse): string {
  return `Ownership returned to AI (owner v${res.owner_version}). Conversation state remains ${res.state}. Cancelled jobs and messages were not revived, and no immediate AI reply is guaranteed.`;
}

// ---------------------------------------------------------------------------
// Phase 4.6C.2 — Manual UNKNOWN action resolution helpers & validators
// ---------------------------------------------------------------------------

export const EVIDENCE_TYPE_MAX_LEN = 64;
export const EVIDENCE_REF_MAX_LEN = 128;
export const REASON_CODE_MAX_LEN = 64;
export const RESOLUTION_REASON_MAX_LEN = 500;
export const DEFAULT_RESOLUTION_REASON_CODE = "human_review";

export const EVIDENCE_TYPE_SUGGESTIONS = [
  "tms_portal_check",
  "carrier_ops_confirmation",
  "manual_audit_log",
] as const;

export const MANUAL_RESOLUTION_PRIVACY_WARNING =
  "Manual resolution changes the recorded action state. Only submit a resolution when supported by reliable operational evidence. Never include credentials, OTPs, raw customer PII, or unnecessary personal data in evidence references or resolution reasons.";

export const UNKNOWN_RESOLUTION_UNCERTAIN_MESSAGE =
  "Resolution status is uncertain. Refresh the record before trying again.";

export const ACTION_REFRESH_FAILED_WARNING =
  "Manual resolution succeeded, but refreshing the latest record details failed. Use Refresh to load the updated state.";

export const MANUAL_RESOLUTION_CATEGORIES: readonly ManualResolutionCategory[] =
  ["VERIFIED_APPLIED", "CONFIRMED_NOT_APPLIED", "STILL_INCONCLUSIVE"] as const;

const VALID_RESOLUTION_CATEGORIES = new Set<string>(
  MANUAL_RESOLUTION_CATEGORIES,
);

export interface ManualResolutionCategoryMeta {
  category: ManualResolutionCategory;
  label: string;
  shortDescription: string;
  consequenceSummary: string;
  resultingStatus: string;
  resultingVerification: string;
  requiresEvidenceRef: boolean;
  requiresNonApplicationAttestation: boolean;
  allowsReschedule: boolean;
}

export const MANUAL_RESOLUTION_CATEGORY_META: Record<
  ManualResolutionCategory,
  ManualResolutionCategoryMeta
> = {
  VERIFIED_APPLIED: {
    category: "VERIFIED_APPLIED",
    label: "Verified Applied",
    shortDescription:
      "Authoritative evidence confirms the TMS instruction was applied.",
    consequenceSummary:
      "Marks action SUCCEEDED and verification MANUALLY_VERIFIED (never RECONCILED_FROM_READ, and NOT proof of physical doorstep delivery). Clears any active lease/reconcile schedule. If this revision supersedes a prior SUCCEEDED action, that prior action becomes SUPERSEDED.",
    resultingStatus: "SUCCEEDED",
    resultingVerification: "MANUALLY_VERIFIED",
    requiresEvidenceRef: true,
    requiresNonApplicationAttestation: false,
    allowsReschedule: false,
  },
  CONFIRMED_NOT_APPLIED: {
    category: "CONFIRMED_NOT_APPLIED",
    label: "Confirmed Not Applied",
    shortDescription:
      "Authoritative evidence proves the TMS instruction did NOT happen.",
    consequenceSummary:
      "A missing or stale TMS read is NOT sufficient proof. Marks action FAILED with error code manually_confirmed_not_applied and clears any active lease/reconcile schedule. Does NOT automatically retry or create a replacement action.",
    resultingStatus: "FAILED",
    resultingVerification: "Unchanged",
    requiresEvidenceRef: true,
    requiresNonApplicationAttestation: true,
    allowsReschedule: false,
  },
  STILL_INCONCLUSIVE: {
    category: "STILL_INCONCLUSIVE",
    label: "Still Inconclusive",
    shortDescription:
      "Outcome remains uncertain after review; keep action UNKNOWN.",
    consequenceSummary:
      "Keeps action UNKNOWN and increments claim_token to fence stale reconciler reads. Optionally updates next_reconcile_at — leaving it blank clears next_reconcile_at and stops automatic polling. Does NOT enqueue a background job.",
    resultingStatus: "UNKNOWN",
    resultingVerification: "Unchanged",
    requiresEvidenceRef: false,
    requiresNonApplicationAttestation: false,
    allowsReschedule: true,
  },
};

export type ResolveUnknownVisibility = "hidden" | "read_only" | "editable";

export function getResolveUnknownVisibility(input: {
  action: Pick<ActionRequestSummary, "status"> | null | undefined;
  canResolve: boolean;
}): ResolveUnknownVisibility {
  if (!input.action || input.action.status !== "UNKNOWN") {
    return "hidden";
  }
  return input.canResolve ? "editable" : "read_only";
}

// Strict ISO-8601 datetime requiring explicit timezone (`Z` or `±HH:MM`).
const EXPLICIT_TZ_ISO_RE =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|z|([+-])(\d{2}):(\d{2}))$/;

function isValidCalendarDate(year: number, month: number, day: number): boolean {
  if (month < 1 || month > 12 || day < 1 || day > 31) {
    return false;
  }
  const probe = new Date(Date.UTC(year, month - 1, day));
  return (
    probe.getUTCFullYear() === year &&
    probe.getUTCMonth() === month - 1 &&
    probe.getUTCDate() === day
  );
}

/**
 * Validate an optional reschedule timestamp and normalize to explicit UTC ISO-8601.
 * - Blank/whitespace returns `{ valid: true, value: null, error: null }`.
 * - Rejects naive/local timestamps without `Z` or `±HH:MM` so browser-local time
 *   is never silently interpreted as UTC.
 * - Rejects impossible calendar dates (e.g., 2026-02-30).
 */
export function validateRescheduleTimestampUtc(raw: string): {
  valid: boolean;
  value: string | null;
  error: string | null;
} {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { valid: true, value: null, error: null };
  }
  const match = EXPLICIT_TZ_ISO_RE.exec(trimmed);
  if (!match) {
    return {
      valid: false,
      value: null,
      error:
        "Enter an ISO-8601 timestamp with an explicit timezone (for example, 2026-12-26T14:30:00Z or 2026-12-26T20:00:00+05:30).",
    };
  }

  const year = Number.parseInt(match[1], 10);
  const month = Number.parseInt(match[2], 10);
  const day = Number.parseInt(match[3], 10);
  const hour = Number.parseInt(match[4], 10);
  const minute = Number.parseInt(match[5], 10);
  const second = match[6] ? Number.parseInt(match[6], 10) : 0;
  const tzSign = match[9];
  const tzHour = match[10] ? Number.parseInt(match[10], 10) : 0;
  const tzMin = match[11] ? Number.parseInt(match[11], 10) : 0;

  if (
    !isValidCalendarDate(year, month, day) ||
    hour > 23 ||
    minute > 59 ||
    second > 59 ||
    (tzSign && (tzHour > 23 || tzMin > 59))
  ) {
    return {
      valid: false,
      value: null,
      error: "Enter a valid calendar date and time with explicit timezone.",
    };
  }

  const parsedMs = Date.parse(trimmed);
  if (!Number.isFinite(parsedMs)) {
    return {
      valid: false,
      value: null,
      error: "Timestamp could not be parsed. Use explicit UTC ISO-8601 format.",
    };
  }

  return {
    valid: true,
    value: new Date(parsedMs).toISOString(),
    error: null,
  };
}

export interface ManualResolutionFormInput {
  category: string;
  evidenceType: string;
  evidenceRef: string;
  reasonCode?: string;
  resolutionReason: string;
  confirmedNotApplied: boolean;
  rescheduleReconcileAt: string;
}

export type ManualResolutionFieldErrors = Partial<
  Record<
    | "category"
    | "evidenceType"
    | "evidenceRef"
    | "reasonCode"
    | "resolutionReason"
    | "confirmedNotApplied"
    | "rescheduleReconcileAt",
    string
  >
>;

export function validateManualResolutionInput(
  input: ManualResolutionFormInput,
): {
  valid: boolean;
  errors: ManualResolutionFieldErrors;
  payload: ResolveUnknownActionRequest | null;
} {
  const errors: ManualResolutionFieldErrors = {};

  if (!VALID_RESOLUTION_CATEGORIES.has(input.category)) {
    errors.category = "Select a valid manual resolution category.";
  }

  const evidenceType = input.evidenceType.trim();
  if (!evidenceType) {
    errors.evidenceType = "Evidence type is required.";
  } else if (evidenceType.length > EVIDENCE_TYPE_MAX_LEN) {
    errors.evidenceType = `Evidence type must be ${EVIDENCE_TYPE_MAX_LEN} characters or fewer.`;
  }

  const evidenceRef = input.evidenceRef.trim();
  const isTerminal =
    input.category === "VERIFIED_APPLIED" ||
    input.category === "CONFIRMED_NOT_APPLIED";
  if (isTerminal && !evidenceRef) {
    errors.evidenceRef =
      "A non-blank evidence reference is required for this resolution category.";
  } else if (evidenceRef.length > EVIDENCE_REF_MAX_LEN) {
    errors.evidenceRef = `Evidence reference must be ${EVIDENCE_REF_MAX_LEN} characters or fewer.`;
  }

  const reasonCode = (input.reasonCode ?? "").trim();
  if (reasonCode.length > REASON_CODE_MAX_LEN) {
    errors.reasonCode = `Reason code must be ${REASON_CODE_MAX_LEN} characters or fewer.`;
  }

  const resolutionReason = input.resolutionReason.trim();
  if (!resolutionReason) {
    errors.resolutionReason = "Resolution reason is required.";
  } else if (resolutionReason.length > RESOLUTION_REASON_MAX_LEN) {
    errors.resolutionReason = `Resolution reason must be ${RESOLUTION_REASON_MAX_LEN} characters or fewer.`;
  }

  if (
    input.category === "CONFIRMED_NOT_APPLIED" &&
    !input.confirmedNotApplied
  ) {
    errors.confirmedNotApplied =
      "You must explicitly confirm that authoritative evidence proves the action was not applied.";
  }

  let normalizedReschedule: string | null = null;
  if (input.category === "STILL_INCONCLUSIVE") {
    const tsResult = validateRescheduleTimestampUtc(input.rescheduleReconcileAt);
    if (!tsResult.valid) {
      errors.rescheduleReconcileAt =
        tsResult.error ?? "Invalid reschedule timestamp.";
    } else {
      normalizedReschedule = tsResult.value;
    }
  }

  if (Object.keys(errors).length > 0) {
    return { valid: false, errors, payload: null };
  }

  const category = input.category as ManualResolutionCategory;
  const payload: ResolveUnknownActionRequest = {
    category,
    evidence_type: evidenceType,
    resolution_reason: resolutionReason,
    confirmed_not_applied:
      category === "CONFIRMED_NOT_APPLIED" ? true : false,
  };
  if (evidenceRef) {
    payload.evidence_ref = evidenceRef;
  }
  // Never send empty reason_code; omit when blank so backend defaults to "human_review".
  if (reasonCode) {
    payload.reason_code = reasonCode;
  }
  if (category === "STILL_INCONCLUSIVE" && normalizedReschedule) {
    payload.reschedule_reconcile_at = normalizedReschedule;
  }

  return { valid: true, errors: {}, payload };
}

const SAFE_RESOLUTION_ERROR_MESSAGES: Readonly<Record<string, string>> = {
  action_not_unknown:
    "This action is no longer UNKNOWN (it may have already been reconciled or resolved by another operator). Refreshing the latest state.",
  action_not_found:
    "This action record is not available in your tenant. Refreshing the latest state.",
  missing_evidence_ref:
    "A non-blank evidence reference is required for this resolution category.",
  missing_non_application_attestation:
    "Explicit non-application attestation is required to mark an UNKNOWN action as FAILED.",
  invalid_evidence_type: "Evidence type is required and must be valid.",
  invalid_resolution_reason:
    "Resolution reason is required and must be valid.",
  invalid_operator_id: "Operator identity could not be verified.",
  manual_resolution_unauthorized:
    "Access denied. Manual resolution requires Manager or Admin permission.",
};

export function classifyResolutionError(err: unknown): {
  message: string;
  shouldRefresh: boolean;
  isAmbiguous: boolean;
  preserveForm: boolean;
} {
  if (err instanceof ApiError) {
    if (err.kind === "timeout" || err.kind === "network") {
      return {
        message: UNKNOWN_RESOLUTION_UNCERTAIN_MESSAGE,
        shouldRefresh: false,
        isAmbiguous: true,
        preserveForm: true,
      };
    }
    if (err.status === 401) {
      return {
        message: "Your session expired. Please sign in again.",
        shouldRefresh: false,
        isAmbiguous: false,
        preserveForm: true,
      };
    }
    if (err.status === 403) {
      return {
        message:
          SAFE_RESOLUTION_ERROR_MESSAGES[err.code] ??
          "Access denied or security verification failed. Manual resolution requires Manager or Admin permission.",
        shouldRefresh: false,
        isAmbiguous: false,
        preserveForm: true,
      };
    }
    if (err.status === 404) {
      return {
        message:
          SAFE_RESOLUTION_ERROR_MESSAGES[err.code] ??
          "This action record is not available in your tenant. Refreshing the latest state.",
        shouldRefresh: true,
        isAmbiguous: false,
        preserveForm: true,
      };
    }
    if (err.status === 409) {
      return {
        message:
          SAFE_RESOLUTION_ERROR_MESSAGES[err.code] ??
          "This action is no longer UNKNOWN (it may have already been reconciled or resolved by another operator). Refreshing the latest state.",
        shouldRefresh: true,
        isAmbiguous: false,
        preserveForm: true,
      };
    }
    if (err.status === 422) {
      return {
        message:
          SAFE_RESOLUTION_ERROR_MESSAGES[err.code] ??
          "The resolution details were rejected by server validation. Verify required fields and try again.",
        shouldRefresh: false,
        isAmbiguous: false,
        preserveForm: true,
      };
    }
  }
  return {
    message: UNKNOWN_RESOLUTION_UNCERTAIN_MESSAGE,
    shouldRefresh: false,
    isAmbiguous: true,
    preserveForm: true,
  };
}

export interface FormattedManualResolutionOutcome {
  headline: string;
  actionStatus: string;
  verificationStatus: string;
  errorCode: string | null;
  supersededActionId: string | null;
  note: string;
}

export function formatManualResolutionOutcome(
  res: ResolveUnknownActionResponse,
): FormattedManualResolutionOutcome {
  if (res.category === "VERIFIED_APPLIED") {
    return {
      headline: "Manual resolution recorded: Verified Applied.",
      actionStatus: res.action_status,
      verificationStatus: res.verification_status,
      errorCode: res.error_code,
      supersededActionId: res.superseded_action_id,
      note: res.superseded_action_id
        ? `Prior SUCCEEDED action ${res.superseded_action_id} was marked SUPERSEDED. This confirms manual verification of the TMS instruction only — not physical doorstep delivery.`
        : "This confirms manual verification of the TMS instruction only — not physical doorstep delivery.",
    };
  }
  if (res.category === "CONFIRMED_NOT_APPLIED") {
    return {
      headline: "Manual resolution recorded: Confirmed Not Applied.",
      actionStatus: res.action_status,
      verificationStatus: res.verification_status,
      errorCode: res.error_code,
      supersededActionId: res.superseded_action_id,
      note: "No automatic retry or replacement action was created.",
    };
  }
  return {
    headline: "Manual review recorded: Still Inconclusive.",
    actionStatus: res.action_status,
    verificationStatus: res.verification_status,
    errorCode: res.error_code,
    supersededActionId: res.superseded_action_id,
    note: "Action remains UNKNOWN. No background reconciliation job was enqueued.",
  };
}
