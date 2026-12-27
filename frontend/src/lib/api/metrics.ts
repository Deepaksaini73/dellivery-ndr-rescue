import { ApiClient, apiClient } from "@/lib/api/client";
import type {
  ActivityCategory,
  ActivityFeedResponse,
  AnalyticsWindow,
  BreakdownResponse,
  OverviewMetricsResponse,
  PerformanceMetricsResponse,
  TrendGranularity,
  TrendsResponse,
} from "@/types/metrics";

/**
 * Typed callers for the Phase 4.3B.2 Operations Dashboard analytics APIs.
 * Reuses the centralized `ApiClient` (HttpOnly cookie session, `cache: "no-store"`,
 * AbortSignal cancellation, and global 401 unauthorized handling).
 */

export interface ActivityQuery {
  page?: number;
  perPage?: number;
  category?: ActivityCategory;
}

export interface AnalyticsApiOptions {
  signal?: AbortSignal;
  client?: ApiClient;
}

function windowQuery(window: AnalyticsWindow) {
  return {
    from_at: window.from_at,
    to_at: window.to_at,
  };
}

export function fetchOverviewMetrics(
  window: AnalyticsWindow,
  options: AnalyticsApiOptions = {},
): Promise<OverviewMetricsResponse> {
  const client = options.client ?? apiClient;
  return client.get<OverviewMetricsResponse>("/api/v1/metrics/overview", {
    query: windowQuery(window),
    signal: options.signal,
  });
}

export function fetchPerformanceMetrics(
  window: AnalyticsWindow,
  options: AnalyticsApiOptions = {},
): Promise<PerformanceMetricsResponse> {
  const client = options.client ?? apiClient;
  return client.get<PerformanceMetricsResponse>("/api/v1/metrics/performance", {
    query: windowQuery(window),
    signal: options.signal,
  });
}

export function fetchTrendsMetrics(
  window: AnalyticsWindow,
  granularity: TrendGranularity,
  options: AnalyticsApiOptions = {},
): Promise<TrendsResponse> {
  const client = options.client ?? apiClient;
  return client.get<TrendsResponse>("/api/v1/metrics/trends", {
    query: {
      ...windowQuery(window),
      granularity,
    },
    signal: options.signal,
  });
}

export function fetchBreakdownMetrics(
  window: AnalyticsWindow,
  options: AnalyticsApiOptions = {},
): Promise<BreakdownResponse> {
  const client = options.client ?? apiClient;
  return client.get<BreakdownResponse>("/api/v1/metrics/breakdown", {
    query: windowQuery(window),
    signal: options.signal,
  });
}

export function fetchActivityFeed(
  query: ActivityQuery = {},
  options: AnalyticsApiOptions = {},
): Promise<ActivityFeedResponse> {
  const client = options.client ?? apiClient;
  return client.get<ActivityFeedResponse>("/api/v1/metrics/activity", {
    query: {
      page: query.page ?? 1,
      per_page: query.perPage ?? 20,
      category: query.category ?? "all",
    },
    signal: options.signal,
  });
}
