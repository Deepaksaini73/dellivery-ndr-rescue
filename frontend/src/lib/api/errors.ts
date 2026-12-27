export type ApiErrorKind =
  | "http"
  | "network"
  | "timeout"
  | "aborted"
  | "invalid_response"
  | "configuration";

export interface ApiErrorOptions {
  kind: ApiErrorKind;
  message: string;
  code: string;
  status?: number;
  requestId?: string;
}

/**
 * Normalized, client-safe API error.
 *
 * Security rule: NEVER attach raw response bodies, headers, credentials, or
 * arbitrary backend detail strings to this error object.
 */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly code: string;
  readonly status?: number;
  readonly requestId?: string;

  constructor({ kind, message, code, status, requestId }: ApiErrorOptions) {
    super(message);
    this.name = "ApiError";
    this.kind = kind;
    this.code = code;
    this.status = status;
    this.requestId = requestId;
  }

  get isAborted(): boolean {
    return this.kind === "aborted";
  }

  get isTimeout(): boolean {
    return this.kind === "timeout";
  }
}
