/**
 * Strict TypeScript DTO contracts matching backend/app/schemas/conversation.py
 * (read-only subset for Phase 4.5C — no mutation requests).
 */

import type { DecimalLike, PaginationMeta } from "@/types/metrics";
import type { ActionRequestSummary } from "@/types/shipments";

export type ConversationOwner = "AI" | "HUMAN";

export type ConversationStateCode =
  | "NDR_CREATED"
  | "CONTACT_PENDING"
  | "WAITING_FOR_CUSTOMER"
  | "COLLECTING_INFORMATION"
  | "VALIDATING_INFORMATION"
  | "ACTION_PENDING"
  | "ACTION_IN_PROGRESS"
  | "RESOLVED"
  | "NO_REPLY"
  | "HUMAN_HANDOFF"
  | "OPTED_OUT"
  | "RTO_CONFIRMED"
  | "CLOSED";

export type OptOutConfirmationStatus =
  | "NONE"
  | "CLAIMED"
  | "DISPATCHED"
  | "DELIVERY_FAILED"
  | "UNKNOWN_DISPATCH";

export type MessageSenderType = "customer" | "ai" | "human" | "system";

export type MessagePurpose =
  | "INBOUND"
  | "NORMAL_RECOVERY"
  | "REMINDER"
  | "HUMAN_REPLY"
  | "OPT_OUT_CONFIRMATION"
  | "SYSTEM_NOTICE";

export type DispatchStatus =
  | "DRAFT"
  | "READY_TO_DISPATCH"
  | "CLAIMED"
  | "DISPATCH_STARTED"
  | "DISPATCHED"
  | "DISPATCH_FAILED"
  | "CANCELLED_BY_TAKEOVER"
  | "CANCELLED_BY_OPT_OUT"
  | "UNKNOWN_DISPATCH";

export interface ConversationStateSnapshot {
  state: ConversationStateCode;
  owner: ConversationOwner;
  owner_version: number;
  reminder_count: number;
  opt_out_confirmation_status: OptOutConfirmationStatus;
  updated_at: string;
}

export interface ConversationMessageResponse {
  id: string;
  sender_type: MessageSenderType;
  message_purpose: MessagePurpose;
  /** Redacted text only (`body_raw` is never returned by the backend). */
  text: string | null;
  language: string | null;
  dispatch_status: DispatchStatus | null;
  token_cost_inr: DecimalLike | null;
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  awb: string;
  brand_name: string;
  reason_code: string;
  detected_language: string | null;
  state: ConversationStateCode;
  owner: ConversationOwner;
  owner_version: number;
  started_at: string;
  resolved_at: string | null;
}

export interface ConversationDetailResponse {
  id: string;
  awb: string;
  ndr_id: string;
  brand_name: string;
  reason_code: string;
  detected_language: string | null;
  state_snapshot: ConversationStateSnapshot;
  messages: ConversationMessageResponse[];
  latest_action: ActionRequestSummary | null;
  started_at: string;
  resolved_at: string | null;
}

export interface ConversationListResponse {
  items: ConversationSummary[];
  pagination: PaginationMeta;
}

export interface ConversationListQuery {
  page?: number;
  perPage?: number;
  state?: ConversationStateCode;
  owner?: ConversationOwner;
}
