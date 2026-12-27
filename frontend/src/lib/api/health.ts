import { apiClient } from "@/lib/api/client";
import type { HealthResponse } from "@/types/api";

/** Check FastAPI process liveness (`GET /health`). */
export function getBackendHealth(options?: {
  signal?: AbortSignal;
}): Promise<HealthResponse> {
  return apiClient.get<HealthResponse>("/health", { signal: options?.signal });
}

/** Check versioned FastAPI router liveness (`GET /api/v1/health`). */
export function getBackendV1Health(options?: {
  signal?: AbortSignal;
}): Promise<HealthResponse> {
  return apiClient.get<HealthResponse>("/api/v1/health", {
    signal: options?.signal,
  });
}
