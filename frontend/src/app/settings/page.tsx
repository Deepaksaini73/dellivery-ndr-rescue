import { ProtectedRoute } from "@/components/auth/protected-route";
import { SettingsOverviewView } from "@/components/operations/settings-overview";

export default function SettingsPage() {
  return (
    <ProtectedRoute requiredPermission="manage_operators">
      <SettingsOverviewView />
    </ProtectedRoute>
  );
}
