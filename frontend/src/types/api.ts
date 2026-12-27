/**
 * Shared API foundation types aligned with the existing FastAPI contracts
 * (`backend/app/schemas/health.py` and `backend/app/core/exceptions.py`).
 */

export interface HealthResponse {
  status: string;
  service: string;
  environment: string;
  api_version?: string | null;
}

/** Standard error envelope returned by FastAPI exception handlers. */
export interface BackendErrorDetail {
  code: string;
  message: string;
  request_id?: string;
}

export interface BackendErrorEnvelope {
  error: BackendErrorDetail;
}

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export interface ApiRequestOptions {
  method?: HttpMethod;
  headers?: HeadersInit;
  body?: unknown;
  query?: Record<string, string | number | boolean | null | undefined>;
  signal?: AbortSignal;
  timeoutMs?: number;
}
