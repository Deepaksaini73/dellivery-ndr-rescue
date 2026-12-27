import { ProtectedRoute } from "@/components/auth/protected-route";
import { ConversationDetailView } from "@/components/operations/conversation-detail";

export default async function ConversationDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return (
    <ProtectedRoute requiredPermission="view_conversations">
      <ConversationDetailView conversationId={decodeURIComponent(id)} />
    </ProtectedRoute>
  );
}
