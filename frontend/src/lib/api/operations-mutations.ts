import { ApiClient, apiClient } from "@/lib/api/client";
import { ApiError } from "@/lib/api/errors";
import type { ConversationMessageResponse } from "@/types/conversations";
import type {
  HumanReleaseRequest,
  HumanReleaseResponse,
  HumanTakeoverRequest,
  HumanTakeoverResponse,
  OperatorMessageRequest,
  ResolveUnknownActionRequest,
  ResolveUnknownActionResponse,
} from "@/types/operations-mutations";

const IDEMPOTENCY_KEY_RE = /^[A-Za-z0-9._:-]{16,128}$/;

export interface MutationApiOptions {
  signal?: AbortSignal;
  client?: ApiClient;
}

export interface SendOperatorReplyOptions extends MutationApiOptions {
  /** Mandatory client-generated idempotency key (16-128 chars matching backend contract). */
  idempotencyKey: string;
}

/**
 * Strictly scoped Phase 4.6 mutation callers reusing centralized `ApiClient`.
 * - Sends `credentials: "include"`, `cache: "no-store"`, and in-memory `X-CSRF-Token`.
 * - Never sends a client-supplied `tenant_id`.
 * - Never automatically retries mutations.
 */

export function takeoverConversation(
  conversationId: string,
  payload: HumanTakeoverRequest = {},
  options: MutationApiOptions = {},
): Promise<HumanTakeoverResponse> {
  const client = options.client ?? apiClient;
  const trimmedReason = payload.reason?.trim();
  return client.post<HumanTakeoverResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId.trim())}/takeover`,
    trimmedReason ? { reason: trimmedReason } : {},
    { signal: options.signal },
  );
}

/**
 * Release conversation ownership back to AI.
 * Sends optional trimmed `reason` (backend persists safe metadata only, never free-form text).
 */
export function releaseConversation(
  conversationId: string,
  payload: HumanReleaseRequest = {},
  options: MutationApiOptions = {},
): Promise<HumanReleaseResponse> {
  const client = options.client ?? apiClient;
  const trimmedReason = payload.reason?.trim();
  return client.post<HumanReleaseResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId.trim())}/release`,
    trimmedReason ? { reason: trimmedReason } : {},
    { signal: options.signal },
  );
}

/**
 * Enqueue an operator reply (`READY_TO_DISPATCH`).
 * - `options.idempotencyKey` is MANDATORY (Phase 4.6D-R2) and validated before any HTTP call.
 * - Never auto-retry on timeout/network failure and never log message text.
 */
export function sendOperatorReply(
  conversationId: string,
  payload: OperatorMessageRequest,
  options: SendOperatorReplyOptions,
): Promise<ConversationMessageResponse> {
  const rawKey = options?.idempotencyKey;
  const trimmedKey = typeof rawKey === "string" ? rawKey.trim() : "";
  if (!trimmedKey || !IDEMPOTENCY_KEY_RE.test(trimmedKey)) {
    return Promise.reject(
      new ApiError({
        kind: "configuration",
        code: "invalid_idempotency_key",
        message:
          "A valid Idempotency-Key (16-128 safe characters) is required before sending an operator reply.",
      }),
    );
  }
  const client = options.client ?? apiClient;
  return client.post<ConversationMessageResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId.trim())}/messages`,
    { text: payload.text.trim() },
    {
      signal: options.signal,
      headers: { "Idempotency-Key": trimmedKey },
    },
  );
}

/**
 * Manually resolve an `UNKNOWN` action request (`MANAGER` / `ADMIN` only).
 * - Strictly DB-only on backend (never calls TMS).
 * - Never sends empty `reason_code` (omitted when blank so backend defaults to `"human_review"`).
 * - Never auto-retries on timeout or network failure.
 * - Never logs evidence references or resolution reasons.
 */
export function resolveUnknownAction(
  actionRequestId: string,
  payload: ResolveUnknownActionRequest,
  options: MutationApiOptions = {},
): Promise<ResolveUnknownActionResponse> {
  const client = options.client ?? apiClient;
  const trimmedEvidenceRef = payload.evidence_ref?.trim();
  const trimmedReasonCode = payload.reason_code?.trim();
  const trimmedReschedule = payload.reschedule_reconcile_at?.trim();

  const body: Record<string, unknown> = {
    category: payload.category,
    evidence_type: payload.evidence_type.trim(),
    resolution_reason: payload.resolution_reason.trim(),
    confirmed_not_applied:
      payload.category === "CONFIRMED_NOT_APPLIED"
        ? Boolean(payload.confirmed_not_applied)
        : false,
  };

  if (trimmedEvidenceRef) {
    body.evidence_ref = trimmedEvidenceRef;
  }
  if (trimmedReasonCode) {
    body.reason_code = trimmedReasonCode;
  }
  if (payload.category === "STILL_INCONCLUSIVE" && trimmedReschedule) {
    body.reschedule_reconcile_at = trimmedReschedule;
  }

  return client.post<ResolveUnknownActionResponse>(
    `/api/v1/actions/${encodeURIComponent(actionRequestId.trim())}/resolve-unknown`,
    body,
    { signal: options.signal },
  );
}
