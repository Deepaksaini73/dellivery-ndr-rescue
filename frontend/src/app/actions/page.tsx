import { ProtectedRoute } from "@/components/auth/protected-route";
import { ActionsQueueView } from "@/components/operations/actions-queue";

export default function RecoveryActionsPage() {
  return (
    <ProtectedRoute requiredPermission="resolve_unknown">
      <ActionsQueueView />
    </ProtectedRoute>
  );
}
