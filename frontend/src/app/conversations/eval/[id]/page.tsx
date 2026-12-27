import { ProtectedRoute } from "@/components/auth/protected-route";
import { EvalConversationDetailView } from "@/components/operations/eval-conversation-detail";

export default async function EvalConversationDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return (
    <ProtectedRoute requiredPermission="manage_operators">
      <EvalConversationDetailView conversationId={id} />
    </ProtectedRoute>
  );
}
