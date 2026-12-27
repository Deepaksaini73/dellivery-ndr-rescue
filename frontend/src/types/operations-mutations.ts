/**
 * Strict TypeScript request/response DTOs for Phase 4.6 operational mutations:
 * - Phase 4.6B: conversation controls (backend/app/schemas/conversation.py)
 * - Phase 4.6C.2: manual UNKNOWN action resolution (backend/app/api/v1/actions.py)
 */

import type {
  ConversationOwner,
  ConversationStateCode,
} from "@/types/conversations";
import type {
  ActionStatus,
  ActionVerificationStatus,
} from "@/types/shipments";

export interface HumanTakeoverRequest {
  reason?: string | null;
}

export interface HumanTakeoverResponse {
  conversation_id: string;
  owner: ConversationOwner;
  owner_version: number;
  state: ConversationStateCode;
  cancelled_job_count: number;
  cancelled_outbox_message_count: number;
  /** True when a DISPATCH_STARTED AI message was already in flight during takeover. */
  in_flight_ai_message_warning: boolean;
  taken_over_at: string;
}

/** Backend currently ignores `reason` on release — Phase 4.6B sends `{}`. */
export interface HumanReleaseRequest {
  reason?: string | null;
}

export interface HumanReleaseResponse {
  conversation_id: string;
  owner: ConversationOwner;
  owner_version: number;
  state: ConversationStateCode;
  released_at: string;
}

export interface OperatorMessageRequest {
  text: string;
}

export type ManualResolutionCategory =
  | "VERIFIED_APPLIED"
  | "STILL_INCONCLUSIVE"
  | "CONFIRMED_NOT_APPLIED";

/**
 * Matches backend ResolveUnknownActionRequest (StrictRequestModel).
 * - Never send empty `reason_code`; omit to let backend default to `"human_review"`.
 * - `reschedule_reconcile_at` must be explicit UTC ISO-8601 when provided.
 */
export interface ResolveUnknownActionRequest {
  category: ManualResolutionCategory;
  evidence_type: string;
  evidence_ref?: string | null;
  reason_code?: string;
  resolution_reason: string;
  confirmed_not_applied?: boolean;
  reschedule_reconcile_at?: string | null;
}

/** Matches backend ResolveUnknownActionResponse (SafeResponseModel). */
export interface ResolveUnknownActionResponse {
  action_request_id: string;
  category: ManualResolutionCategory;
  action_status: ActionStatus;
  verification_status: ActionVerificationStatus;
  error_code: string | null;
  superseded_action_id: string | null;
}
