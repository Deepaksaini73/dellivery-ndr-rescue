"use client";

import { ChevronRight, LogOut, Menu, UserRound } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ROLE_LABELS } from "@/lib/auth/permissions";

interface HeaderProps {
  pageTitle: string;
  sectionLabel: string;
  onOpenMobileMenu: () => void;
}

export function Header({
  pageTitle,
  sectionLabel,
  onOpenMobileMenu,
}: HeaderProps) {
  const { user, logout } = useAuth();
  const router = useRouter();
  const [signingOut, setSigningOut] = useState(false);

  async function handleLogout() {
    setSigningOut(true);
    try {
      await logout();
      router.replace("/login");
    } finally {
      setSigningOut(false);
    }
  }

  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center justify-between gap-4 border-b border-border bg-surface/95 px-4 backdrop-blur sm:px-6">
      <div className="flex min-w-0 items-center gap-3">
        <Button
          variant="ghost"
          size="icon"
          className="md:hidden"
          onClick={onOpenMobileMenu}
          aria-label="Open navigation menu"
        >
          <Menu className="h-5 w-5" aria-hidden="true" />
        </Button>

        <div className="flex min-w-0 flex-col">
          <nav
            aria-label="Breadcrumb"
            className="hidden items-center gap-1 text-xs text-muted-foreground sm:flex"
          >
            <span>Dellivery NDR Rescue</span>
            <ChevronRight className="h-3 w-3" aria-hidden="true" />
            <span>{sectionLabel}</span>
          </nav>
          <span className="truncate text-sm font-semibold tracking-tight text-foreground sm:text-[15px]">
            {pageTitle}
          </span>
        </div>
      </div>

      {user ? (
        <div className="flex shrink-0 items-center gap-2 sm:gap-3">
          <div className="flex items-center gap-2.5 rounded-md border border-border bg-muted/40 px-2.5 py-1">
            <span className="flex h-6 w-6 items-center justify-center rounded-full bg-surface text-muted-foreground ring-1 ring-border">
              <UserRound className="h-3.5 w-3.5" aria-hidden="true" />
            </span>
            <div className="hidden flex-col leading-tight sm:flex">
              <span className="max-w-[160px] truncate text-xs font-medium text-foreground">
                {user.full_name}
              </span>
              <span className="max-w-[160px] truncate text-[10px] text-muted-foreground">
                {user.email}
              </span>
            </div>
            <Badge variant="outline" className="hidden md:inline-flex">
              {ROLE_LABELS[user.role]}
            </Badge>
          </div>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void handleLogout()}
            disabled={signingOut}
            aria-label="Sign out"
          >
            <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">Sign out</span>
          </Button>
        </div>
      ) : null}
    </header>
  );
}
