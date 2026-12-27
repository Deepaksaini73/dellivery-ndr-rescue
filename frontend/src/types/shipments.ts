/**
 * Strict TypeScript DTO contracts matching backend/app/schemas/shipment.py
 * after Phase 4.5B hardening (G1, G2, G3, G4, G6).
 *
 * Security invariants:
 * - No raw phone, phone hash, customer name, or encrypted street address.
 * - No raw timeline `summary` or `metadata_json`.
 * - No `payload_json`, `payload_hash`, `idempotency_key`, or claim tokens.
 */

import type { DecimalLike, PaginationMeta } from "@/types/metrics";

export type NdrSource = "webhook" | "poll" | "sandbox" | "eval";

export type ActionType =
  | "reattempt"
  | "address_update"
  | "prepaid"
  | "rto"
  | "opt_out";

export type ActionStatus =
  | "PENDING"
  | "IN_PROGRESS"
  | "SUCCEEDED"
  | "FAILED"
  | "UNKNOWN"
  | "SUPERSEDED";

export type ActionVerificationStatus =
  | "UNVERIFIED"
  | "VERIFIED"
  | "MISMATCH"
  | "RECONCILED_FROM_READ"
  | "MANUALLY_VERIFIED";

export interface NdrEventSummary {
  id: string;
  ndr_id: string;
  reason_code: string;
  courier_remark: string | null;
  attempt_no: number;
  attempted_at: string;
  source: NdrSource;
}

export interface ActionRequestSummary {
  id: string;
  action_type: ActionType;
  revision_no: number;
  is_current: boolean;
  status: ActionStatus;
  verification_status: ActionVerificationStatus | null;
  error_code: string | null;
  reconciliation_attempts: number | null;
  tms_ref: string | null;
  updated_at: string;
}

export interface ShipmentSummary {
  id: string;
  awb: string;
  brand_name: string;
  payment_mode: string;
  cod_amount_inr: number;
  city: string | null;
  pincode_masked: string | null;
  preferred_language: string | null;
  latest_ndr: NdrEventSummary | null;
}

export interface ShipmentDetailResponse extends ShipmentSummary {
  customer_phone_masked: string | null;
  /** Live conversation belonging strictly to `latest_ndr` (never an older NDR). */
  latest_ndr_conversation_id: string | null;
  latest_action: ActionRequestSummary | null;
  updated_at: string;
}

/** Allowlisted, PII-free timeline event (backend omits raw summary & metadata_json). */
export interface ShipmentTimelineItem {
  id: string;
  event_type: string;
  description: string;
  actor: string;
  created_at: string;
}

export interface ShipmentListResponse {
  items: ShipmentSummary[];
  pagination: PaginationMeta;
}

export interface ShipmentListQuery {
  page?: number;
  perPage?: number;
  search?: string;
  reasonCode?: string;
  paymentMode?: string;
}

export type { DecimalLike };
