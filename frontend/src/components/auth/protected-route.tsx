"use client";

import { AlertTriangle, Loader2, MessageSquare, RefreshCw, ShieldAlert } from "lucide-react";
import Link from "next/link";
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
        className="flex min-h-[60vh] flex-col items-center justify-center gap-3 py-12 text-center"
        role="status"
        aria-live="polite"
        aria-label={status === "unauthenticated" ? "Redirecting to sign in" : "Verifying session"}
      >
        <div className="flex h-11 w-11 items-center justify-center rounded-full border border-border bg-surface shadow-sm">
          <Loader2 className="h-5 w-5 animate-spin text-primary" aria-hidden="true" />
        </div>
        <div className="space-y-1">
          <p className="text-sm font-medium text-foreground">
            {status === "unauthenticated"
              ? "Redirecting to Operator Sign In…"
              : "Connecting to Operations Console…"}
          </p>
          <p className="text-xs text-muted-foreground">
            {status === "unauthenticated"
              ? "Taking you to /login"
              : "First request after idle sleep can take a few seconds."}
          </p>
        </div>
        {status === "unauthenticated" ? (
          <Link
            href="/login"
            className="mt-1 text-xs font-medium text-primary hover:underline"
          >
            Go to /login now →
          </Link>
        ) : null}
        <div className="w-full max-w-md space-y-2 pt-4">
          <Skeleton className="h-3 w-full" />
          <Skeleton className="mx-auto h-3 w-3/4" />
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
          "Could not reach the authentication service. The backend may be waking up — retry or head straight to sign in or Customer Chat."
        }
        action={
          <div className="flex flex-wrap items-center justify-center gap-2">
            <Button variant="outline" size="sm" onClick={() => void refreshSession()}>
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Retry
            </Button>
            <Link href="/login">
              <Button size="sm">Go to Sign In</Button>
            </Link>
            <Link href="/chat">
              <Button variant="outline" size="sm">
                <MessageSquare className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                Customer Chat
              </Button>
            </Link>
          </div>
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
