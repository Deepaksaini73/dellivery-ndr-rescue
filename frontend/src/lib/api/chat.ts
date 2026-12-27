import { ApiClient } from "@/lib/api/client";
import type {
  EvalConversationContextResponse,
  EvalConversationCreateRequest,
  EvalConversationCreateResponse,
  EvalMessageRequest,
  EvalMessageResponse,
} from "@/types/chat";

/**
 * Isolated public API client for the customer `/chat` flow.
 *
 * Security invariants:
 * - `credentials: "omit"`: never sends operator session cookies or CSRF headers.
 * - Never triggers operator login redirects on HTTP 401.
 * - Never stores `tms_api_key` in localStorage, sessionStorage, URLs, or logs.
 * - Uses `cache: "no-store"` (enforced by ApiClient).
 * - Timeout set to 25s because `/api/eval/*` runs real Gemini + TMS I/O synchronously.
 */
export const publicChatApiClient = new ApiClient({
  credentials: "omit",
  defaultTimeoutMs: 25_000,
});

export async function startEvalConversation(
  payload: EvalConversationCreateRequest,
  options?: { signal?: AbortSignal },
): Promise<EvalConversationCreateResponse> {
  return publicChatApiClient.post<EvalConversationCreateResponse>(
    "/api/eval/conversations",
    {
      awb: payload.awb.trim(),
      tms_api_key: payload.tms_api_key.trim(),
    },
    {
      skipAuthCallback: true,
      signal: options?.signal,
    },
  );
}

export async function sendEvalMessage(
  conversationId: string,
  payload: EvalMessageRequest,
  options?: { signal?: AbortSignal },
): Promise<EvalMessageResponse> {
  const safeId = encodeURIComponent(conversationId.trim());
  return publicChatApiClient.post<EvalMessageResponse>(
    `/api/eval/conversations/${safeId}/messages`,
    {
      text: payload.text.trim(),
    },
    {
      skipAuthCallback: true,
      signal: options?.signal,
    },
  );
}

export async function fetchEvalConversationContext(
  conversationId: string,
  options?: { signal?: AbortSignal },
): Promise<EvalConversationContextResponse> {
  const safeId = encodeURIComponent(conversationId.trim());
  return publicChatApiClient.get<EvalConversationContextResponse>(
    `/api/eval/conversations/${safeId}/context`,
    {
      skipAuthCallback: true,
      signal: options?.signal,
    },
  );
}
