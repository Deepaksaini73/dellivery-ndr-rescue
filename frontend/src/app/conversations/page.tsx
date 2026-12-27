import { Suspense } from "react";

import { ProtectedRoute } from "@/components/auth/protected-route";
import { ConversationsListView } from "@/components/operations/conversations-list";
import { Skeleton } from "@/components/ui/skeleton";

export default function ConversationsPage() {
  return (
    <ProtectedRoute requiredPermission="view_conversations">
      <Suspense fallback={<Skeleton className="h-64 w-full" />}>
        <ConversationsListView />
      </Suspense>
    </ProtectedRoute>
  );
}
