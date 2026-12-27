/**
 * Strict TypeScript DTO contracts matching backend/app/schemas/analytics.py
 * (Phase 4.3B.1–4.3B.3). No undeclared or raw PII fields.
 */

export type CostStatus = "complete" | "partial" | "unavailable";
export type TrendGranularity = "day" | "week";
export type ActivityCategory =
  | "all"
  | "ndr"
  | "action"
  | "handoff"
  | "opt_out"
  | "operator";
export type ActivityItemCategory = Exclude<ActivityCategory, "all">;
export type DateRangePreset = "7d" | "30d" | "90d";

/** Pydantic v2 serializes Decimal values as strings (or numbers if coerced). */
export type DecimalLike = string | number;

export interface AnalyticsWindow {
  from_at: string;
  to_at: string;
}

export interface RatioMetric {
  value: number | null;
  numerator: number;
  denominator: number;
  denominator_definition: string;
  scope: string | null;
}

export interface AICostMetrics {
  total_ai_token_cost_inr: DecimalLike | null;
  cost_per_verified_recovery_inr: DecimalLike | null;
  cost_target_inr: DecimalLike;
  priced_ai_turns: number;
  unpriced_ai_turns: number;
  total_ai_turns: number;
  pricing_coverage_pct: number | null;
  status: CostStatus;
  scope_note: string;
}

export interface OverviewMetricsResponse {
  generated_at: string;
  window: AnalyticsWindow;
  total_ndrs: number;
  open_cases: number;
  active_ai_cases: number;
  human_handoff_queue: number;
  closed_cases: number;
  verified_recovery_actions: number;
  confirmed_rtos: number;
  failed_reattempt_writes: number;
  unknown_actions: number;
  opted_out: number;
  physical_deliveries_confirmed: number | null;
  unavailable_metrics: Record<string, string>;
}

export interface PerformanceMetricsResponse {
  generated_at: string;
  window: AnalyticsWindow;
  verified_recovery_action_rate_terminal: RatioMetric;
  reattempt_action_success_rate: RatioMetric;
  contact_rate: RatioMetric;
  response_rate: RatioMetric;
  avg_chat_resolution_minutes: number | null;
  median_chat_resolution_minutes: number | null;
  avg_time_to_dispatch_initiation_minutes: number | null;
  avg_time_to_dispatch_initiation_unavailable_reason: string | null;
  ai_cost: AICostMetrics;
  disclosures: string[];
}

export interface TrendPoint {
  bucket_start: string;
  total_ndrs: number;
  verified_recovery_actions: number;
  confirmed_rtos: number;
  opted_out: number;
}

export interface TrendsResponse {
  generated_at: string;
  window: AnalyticsWindow;
  granularity: TrendGranularity;
  points: TrendPoint[];
}

export interface BreakdownItem {
  key: string;
  count: number;
}

export interface ActionOutcomeBreakdownItem {
  action_type: string;
  status: string;
  verified: boolean;
  count: number;
}

export interface UnavailableBreakdown {
  available: boolean;
  reason: string;
  items: BreakdownItem[];
}

export interface BreakdownResponse {
  generated_at: string;
  window: AnalyticsWindow;
  by_reason: BreakdownItem[];
  by_language: BreakdownItem[];
  by_conversation_state: BreakdownItem[];
  by_action_outcome: ActionOutcomeBreakdownItem[];
  by_shipment_status: UnavailableBreakdown;
}

export interface PaginationMeta {
  page: number;
  per_page: number;
  total: number;
  has_next: boolean;
}

export interface ActivityItem {
  id: string;
  occurred_at: string;
  category: ActivityItemCategory;
  event_type: string;
  actor_type: string;
  entity_type: "shipment" | "conversation" | "action_request";
  entity_ref: string;
  summary: string;
}

export interface ActivityFeedResponse {
  items: ActivityItem[];
  pagination: PaginationMeta;
}

export interface DashboardSectionState<T> {
  status: "loading" | "success" | "error";
  data: T | null;
  error: string | null;
  windowKey: string | null;
}
