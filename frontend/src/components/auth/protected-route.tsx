"use client";

import { AlertTriangle, RefreshCw, ShieldAlert } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { shouldRedirectToLogin } from "@/lib/auth/session-state";
import type { Permission } from "@/types/auth";

interface ProtectedRouteProps {
  children: ReactNode;
  requiredPermission?: Permission;
}

export function ProtectedRoute({
  children,
  requiredPermission,
}: ProtectedRouteProps) {
  const { status, errorMessage, refreshSession, can } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  useEffect(() => {
    if (shouldRedirectToLogin(status, pathname)) {
      router.replace("/login");
    }
  }, [status, pathname, router]);

  if (status === "loading" || status === "unauthenticated") {
    return (
      <div
        className="space-y-4 py-4"
        role="status"
        aria-live="polite"
        aria-label="Verifying session"
      >
        <Skeleton className="h-7 w-56" />
        <Skeleton className="h-4 w-80 max-w-full" />
        <div className="grid gap-4 pt-2 sm:grid-cols-2">
          <Skeleton className="h-32 w-full" />
          <Skeleton className="h-32 w-full" />
        </div>
      </div>
    );
  }

  if (status === "error") {
    return (
      <EmptyState
        icon={<AlertTriangle className="h-5 w-5" />}
        title="Unable to verify session"
        description={
          errorMessage ??
          "Could not reach the authentication service. Confirm the backend is running and try again."
        }
        action={
          <Button variant="outline" size="sm" onClick={() => void refreshSession()}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Retry
          </Button>
        }
      />
    );
  }

  if (requiredPermission && !can(requiredPermission)) {
    return (
      <EmptyState
        icon={<ShieldAlert className="h-5 w-5" />}
        title="Access denied"
        description="Your current role does not have permission to view this section. Contact an administrator if you need access."
      />
    );
  }

  return <>{children}</>;
}
