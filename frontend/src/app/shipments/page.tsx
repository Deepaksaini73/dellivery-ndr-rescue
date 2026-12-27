import { Suspense } from "react";

import { ProtectedRoute } from "@/components/auth/protected-route";
import { ShipmentsListView } from "@/components/operations/shipments-list";
import { Skeleton } from "@/components/ui/skeleton";

export default function ShipmentsPage() {
  return (
    <ProtectedRoute requiredPermission="view_shipments">
      <Suspense fallback={<Skeleton className="h-64 w-full" />}>
        <ShipmentsListView />
      </Suspense>
    </ProtectedRoute>
  );
}
