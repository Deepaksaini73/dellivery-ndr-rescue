import { apiClient } from "@/lib/api/client";
import type {
  ConversationDetailResponse,
  ConversationListQuery,
  ConversationListResponse,
} from "@/types/conversations";
import type { ReadApiOptions } from "@/lib/api/shipments";

export function fetchConversations(
  query: ConversationListQuery = {},
  options: ReadApiOptions = {},
): Promise<ConversationListResponse> {
  const client = options.client ?? apiClient;
  return client.get<ConversationListResponse>("/api/v1/conversations", {
    query: {
      page: query.page ?? 1,
      per_page: query.perPage ?? 20,
      ...(query.state ? { state: query.state } : {}),
      ...(query.owner ? { owner: query.owner } : {}),
    },
    signal: options.signal,
  });
}

export function fetchConversationDetail(
  conversationId: string,
  options: ReadApiOptions = {},
): Promise<ConversationDetailResponse> {
  const client = options.client ?? apiClient;
  return client.get<ConversationDetailResponse>(
    `/api/v1/conversations/${encodeURIComponent(conversationId.trim())}`,
    { signal: options.signal },
  );
}
