import { ProtectedRoute } from "@/components/auth/protected-route";
import { OperationsDashboard } from "@/components/dashboard/operations-dashboard";

export default function OverviewPage() {
  return (
    <ProtectedRoute requiredPermission="view_metrics">
      <OperationsDashboard />
    </ProtectedRoute>
  );
}
