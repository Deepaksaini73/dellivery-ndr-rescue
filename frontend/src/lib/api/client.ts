import { ApiError } from "@/lib/api/errors";
import { appConfig } from "@/lib/config/env";
import type { ApiRequestOptions, BackendErrorEnvelope } from "@/types/api";

const SAFE_HTTP_STATUS_MESSAGES: Readonly<Record<number, string>> = {
  400: "The request could not be accepted.",
  401: "Authentication is required.",
  403: "You do not have permission to perform this action.",
  404: "The requested resource was not found.",
  405: "This request method is not allowed.",
  409: "The request conflicted with the current state.",
  422: "Some request fields were invalid.",
  429: "Too many requests. Please try again shortly.",
  500: "The server encountered an unexpected error.",
  502: "The backend service is temporarily unavailable.",
  503: "The backend service is temporarily unavailable.",
  504: "The backend service timed out.",
};

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
export const CSRF_HEADER_NAME = "X-CSRF-Token";

function isErrorEnvelope(value: unknown): value is BackendErrorEnvelope {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const maybeError = (value as Record<string, unknown>).error;
  if (typeof maybeError !== "object" || maybeError === null) {
    return false;
  }
  const record = maybeError as Record<string, unknown>;
  return typeof record.code === "string" && typeof record.message === "string";
}

function buildRequestUrl(
  baseUrl: string,
  path: string,
  query?: ApiRequestOptions["query"],
): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  if (normalizedPath.includes("://") || normalizedPath.startsWith("//")) {
    throw new ApiError({
      kind: "configuration",
      code: "invalid_api_path",
      message: "API requests must use relative backend paths.",
    });
  }

  const url = new URL(`${baseUrl}${normalizedPath}`);
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null) {
        url.searchParams.set(key, String(value));
      }
    }
  }
  return url.toString();
}

function mergeAbortSignals(
  callerSignal: AbortSignal | undefined,
  timeoutMs: number,
): { signal: AbortSignal; cleanup: () => void; didTimeout: () => boolean } {
  const controller = new AbortController();
  let timedOut = false;

  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort(new DOMException("Request timed out", "TimeoutError"));
  }, timeoutMs);

  const onCallerAbort = () => {
    controller.abort(callerSignal?.reason);
  };

  if (callerSignal) {
    if (callerSignal.aborted) {
      controller.abort(callerSignal.reason);
    } else {
      callerSignal.addEventListener("abort", onCallerAbort, { once: true });
    }
  }

  const cleanup = () => {
    clearTimeout(timer);
    if (callerSignal) {
      callerSignal.removeEventListener("abort", onCallerAbort);
    }
  };

  return {
    signal: controller.signal,
    cleanup,
    didTimeout: () => timedOut,
  };
}

async function parseJsonSafely(response: Response): Promise<unknown> {
  if (response.status === 204 || response.status === 205) {
    return undefined;
  }
  const contentType = response.headers.get("content-type") ?? "";
  if (!contentType.toLowerCase().includes("application/json")) {
    return null;
  }
  try {
    return await response.json();
  } catch {
    throw new ApiError({
      kind: "invalid_response",
      code: "invalid_json_response",
      status: response.status,
      message: "The backend returned an unreadable JSON response.",
    });
  }
}

export interface ApiClientConfig {
  baseUrl?: string;
  defaultTimeoutMs?: number;
  credentials?: RequestCredentials;
  useSameOriginProxy?: boolean;
}

export interface InternalApiRequestOptions extends ApiRequestOptions {
  /** Skip the global onUnauthorized handler (used by /auth/login and /auth/me). */
  skipAuthCallback?: boolean;
  /** Optional observer for safe response headers (e.g. X-CSRF-Token). */
  onResponseHeaders?: (headers: Headers) => void;
}

/**
 * Centralized fetch-based API client for the Dellivery NDR Rescue FastAPI backend.
 *
 * Security invariants:
 * - Base URL comes strictly from validated public environment config (`NEXT_PUBLIC_API_BASE_URL`).
 * - Sends HttpOnly session cookies via `credentials: "include"`.
 * - Keeps the CSRF token strictly in memory (NEVER localStorage/sessionStorage).
 * - Attaches `X-CSRF-Token` automatically on non-safe methods (POST/PUT/PATCH/DELETE).
 * - Supports `AbortSignal` cancellation plus bounded request timeouts.
 * - Never logs secrets, headers, request bodies, or raw error response payloads.
 */
export class ApiClient {
  private readonly baseUrl: string;
  private readonly baseUrlValid: boolean;
  private readonly defaultTimeoutMs: number;
  private readonly credentials: RequestCredentials;
  private readonly useSameOriginProxy: boolean;
  private csrfToken: string | null = null;
  private onUnauthorized: (() => void) | null = null;

  constructor(config: ApiClientConfig = {}) {
    if (config.baseUrl !== undefined) {
      try {
        const parsed = new URL(config.baseUrl.trim());
        const ok =
          (parsed.protocol === "http:" || parsed.protocol === "https:") &&
          !parsed.username &&
          !parsed.password;
        this.baseUrl = `${parsed.origin}${parsed.pathname}`.replace(/\/+$/, "");
        this.baseUrlValid = ok;
      } catch {
        this.baseUrl = "";
        this.baseUrlValid = false;
      }
      this.useSameOriginProxy = config.useSameOriginProxy ?? false;
    } else {
      this.baseUrl = appConfig.apiBaseUrl;
      this.baseUrlValid = appConfig.apiBaseUrlValid;
      this.useSameOriginProxy =
        config.useSameOriginProxy ?? appConfig.useSameOriginProxy;
    }
    this.defaultTimeoutMs =
      config.defaultTimeoutMs ?? appConfig.apiRequestTimeoutMs;
    this.credentials = config.credentials ?? "include";
  }

  setCsrfToken(token: string | null): void {
    const trimmed = token?.trim();
    this.csrfToken = trimmed ? trimmed : null;
  }

  getCsrfToken(): string | null {
    return this.csrfToken;
  }

  setUnauthorizedHandler(handler: (() => void) | null): void {
    this.onUnauthorized = handler;
  }

  async request<TResponse>(
    path: string,
    options: InternalApiRequestOptions = {},
  ): Promise<TResponse> {
    if (!this.baseUrlValid) {
      throw new ApiError({
        kind: "configuration",
        code: "invalid_api_base_url",
        message:
          "Frontend API base URL configuration is invalid. Check NEXT_PUBLIC_API_BASE_URL.",
      });
    }

    const effectiveBaseUrl =
      this.useSameOriginProxy && typeof window !== "undefined"
        ? window.location.origin
        : this.baseUrl;
    const url = buildRequestUrl(effectiveBaseUrl, path, options.query);
    const method = (options.method ?? "GET").toUpperCase();
    const headers = new Headers(options.headers);
    if (!headers.has("Accept")) {
      headers.set("Accept", "application/json");
    }
    if (!SAFE_METHODS.has(method) && this.csrfToken && !headers.has(CSRF_HEADER_NAME)) {
      headers.set(CSRF_HEADER_NAME, this.csrfToken);
    }

    let body: BodyInit | undefined;
    if (options.body !== undefined) {
      if (!headers.has("Content-Type")) {
        headers.set("Content-Type", "application/json");
      }
      body = JSON.stringify(options.body);
    }

    const timeoutMs = options.timeoutMs ?? this.defaultTimeoutMs;
    const { signal, cleanup, didTimeout } = mergeAbortSignals(
      options.signal,
      timeoutMs,
    );

    let response: Response;
    let parsed: unknown;
    try {
      try {
        response = await fetch(url, {
          method,
          headers,
          body,
          signal,
          credentials: this.credentials,
          cache: "no-store",
        });
      } catch {
        if (options.signal?.aborted) {
          throw new ApiError({
            kind: "aborted",
            code: "request_aborted",
            message: "The request was cancelled.",
          });
        }
        if (didTimeout()) {
          throw new ApiError({
            kind: "timeout",
            code: "request_timeout",
            message: "The backend request timed out.",
          });
        }
        throw new ApiError({
          kind: "network",
          code: "network_error",
          message: "Unable to reach the backend service.",
        });
      }

      parsed = await parseJsonSafely(response);
    } finally {
      cleanup();
    }

    // Capture rotated/hydrated CSRF token strictly in memory if backend sent one.
    const nextCsrf = response.headers.get(CSRF_HEADER_NAME);
    if (nextCsrf && nextCsrf.trim()) {
      this.setCsrfToken(nextCsrf);
    }
    options.onResponseHeaders?.(response.headers);

    if (!response.ok) {
      if (response.status === 401 && !options.skipAuthCallback) {
        this.setCsrfToken(null);
        this.onUnauthorized?.();
      }
      if (isErrorEnvelope(parsed)) {
        throw new ApiError({
          kind: "http",
          code: parsed.error.code,
          status: response.status,
          requestId: parsed.error.request_id,
          message:
            SAFE_HTTP_STATUS_MESSAGES[response.status] ??
            "The backend request could not be completed.",
        });
      }
      throw new ApiError({
        kind: "http",
        code: `http_${response.status}`,
        status: response.status,
        message:
          SAFE_HTTP_STATUS_MESSAGES[response.status] ??
          "The backend request could not be completed.",
      });
    }

    if (response.status === 204 || response.status === 205) {
      return undefined as TResponse;
    }

    if (parsed === null) {
      throw new ApiError({
        kind: "invalid_response",
        code: "unexpected_content_type",
        status: response.status,
        message: "The backend returned an unexpected response format.",
      });
    }

    return parsed as TResponse;
  }

  get<TResponse>(
    path: string,
    options: Omit<InternalApiRequestOptions, "method" | "body"> = {},
  ): Promise<TResponse> {
    return this.request<TResponse>(path, { ...options, method: "GET" });
  }

  post<TResponse>(
    path: string,
    body?: unknown,
    options: Omit<InternalApiRequestOptions, "method" | "body"> = {},
  ): Promise<TResponse> {
    return this.request<TResponse>(path, { ...options, method: "POST", body });
  }

  patch<TResponse>(
    path: string,
    body?: unknown,
    options: Omit<InternalApiRequestOptions, "method" | "body"> = {},
  ): Promise<TResponse> {
    return this.request<TResponse>(path, { ...options, method: "PATCH", body });
  }

  delete<TResponse>(
    path: string,
    options: Omit<InternalApiRequestOptions, "method" | "body"> = {},
  ): Promise<TResponse> {
    return this.request<TResponse>(path, { ...options, method: "DELETE" });
  }
}

export const apiClient = new ApiClient();
