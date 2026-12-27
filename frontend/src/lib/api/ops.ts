import { apiClient } from "@/lib/api/client";
import type { ReadApiOptions } from "@/lib/api/shipments";

export type ActionStatusFilter =
  | "ALL"
  | "UNKNOWN"
  | "FAILED"
  | "SUCCEEDED"
  | "PENDING"
  | "IN_PROGRESS";

export interface ActionQueueItem {
  id: string;
  awb: string;
  conversation_id: string;
  action_type: string;
  revision_no: number;
  is_current: boolean;
  status: string;
  verification_status: string;
  error_code: string | null;
  reconciliation_attempts: number;
  updated_at: string;
}

export interface ActionQueueListResponse {
  items: ActionQueueItem[];
  counts: Record<string, number>;
  pagination: {
    page: number;
    per_page: number;
    total: number;
    total_pages: number;
  };
}

export interface OpsObservabilityResponse {
  queue_depth: number;
  oldest_pending_job_age_seconds: number | null;
  job_status_counts: Record<string, number>;
  dead_letter_jobs: number;
  unknown_actions: number;
  unknown_dispatches: number;
  worker_heartbeat: {
    worker_count: number;
    worker_heartbeat_fresh: boolean | null;
    worker_heartbeat_age_seconds: number | null;
    latest_heartbeat_at: string | null;
  };
  tms_errors: number;
  tms_429_responses: number;
  tms_5xx_responses: number;
  gemini_errors: number;
  gemini_fallbacks: number;
  stop_processing_failures: number;
  captured_at: string;
}

export interface SuppressionSummaryItem {
  id: string;
  source: string;
  tms_opt_out_status: string;
  created_at: string;
}

export function fetchActionQueue(
  query: { status?: ActionStatusFilter; page?: number; perPage?: number } = {},
  options: ReadApiOptions = {},
): Promise<ActionQueueListResponse> {
  const client = options.client ?? apiClient;
  return client.get<ActionQueueListResponse>("/api/v1/actions", {
    query: {
      page: query.page ?? 1,
      per_page: query.perPage ?? 25,
      ...(query.status && query.status !== "ALL" ? { status: query.status } : {}),
    },
    signal: options.signal,
  });
}

export function fetchOpsObservability(
  options: ReadApiOptions = {},
): Promise<OpsObservabilityResponse> {
  const client = options.client ?? apiClient;
  return client.get<OpsObservabilityResponse>("/api/v1/ops/observability", {
    signal: options.signal,
  });
}

export function fetchSuppressions(
  options: ReadApiOptions = {},
): Promise<SuppressionSummaryItem[]> {
  const client = options.client ?? apiClient;
  return client.get<SuppressionSummaryItem[]>("/api/v1/suppressions", {
    signal: options.signal,
  });
}

export interface EvalViewerActionSummary {
  action_type: string;
  revision_no: number;
  status: string;
  verification_status: string;
  error_code: string | null;
  updated_at: string;
}

export interface EvalViewerConversationItem {
  id: string;
  awb: string;
  brand_name: string | null;
  ndr_reason_code: string;
  attempt_no: number;
  payment_mode: string;
  state: string;
  owner: string;
  detected_language: string | null;
  latest_action: EvalViewerActionSummary | null;
  message_count: number;
  started_at: string;
  updated_at: string;
}

export interface EvalViewerListResponse {
  items: EvalViewerConversationItem[];
  pagination: {
    page: number;
    per_page: number;
    total: number;
    total_pages: number;
    has_next: boolean;
  };
}

export interface EvalViewerMessageItem {
  id: string;
  sender_type: string;
  text: string;
  language: string | null;
  created_at: string;
}

export interface EvalViewerDetailResponse {
  id: string;
  awb: string;
  brand_name: string | null;
  ndr_reason_code: string;
  attempt_no: number;
  payment_mode: string;
  city: string | null;
  pincode_masked: string | null;
  state: string;
  owner: string;
  detected_language: string | null;
  started_at: string;
  updated_at: string;
  latest_action: EvalViewerActionSummary | null;
  actions: EvalViewerActionSummary[];
  messages: EvalViewerMessageItem[];
}

export function fetchEvalConversations(
  query: { awb?: string; page?: number; perPage?: number } = {},
  options: ReadApiOptions = {},
): Promise<EvalViewerListResponse> {
  const client = options.client ?? apiClient;
  return client.get<EvalViewerListResponse>("/api/v1/ops/eval-conversations", {
    query: {
      page: query.page ?? 1,
      per_page: query.perPage ?? 20,
      ...(query.awb?.trim() ? { awb: query.awb.trim() } : {}),
    },
    signal: options.signal,
  });
}

export function fetchEvalConversationDetail(
  conversationId: string,
  options: ReadApiOptions = {},
): Promise<EvalViewerDetailResponse> {
  const client = options.client ?? apiClient;
  return client.get<EvalViewerDetailResponse>(
    `/api/v1/ops/eval-conversations/${encodeURIComponent(conversationId.trim())}`,
    { signal: options.signal },
  );
}
