"use client";

import {
  BarChart3,
  LayoutDashboard,
  MessageSquare,
  PackageCheck,
  PackageX,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  Wrench,
  X,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect } from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { NAV_ITEMS } from "@/components/layout/nav-config";
import { Button } from "@/components/ui/button";
import { canAccessNavItem } from "@/lib/auth/permissions";
import { isNavItemActive } from "@/lib/operations/format";
import { cn } from "@/lib/utils";
import type { NavIconKey } from "@/types/navigation";

const ICON_MAP: Record<NavIconKey, LucideIcon> = {
  "layout-dashboard": LayoutDashboard,
  "package-x": PackageX,
  "message-square": MessageSquare,
  wrench: Wrench,
  "bar-chart-3": BarChart3,
  settings: Settings,
};

interface SidebarProps {
  collapsed: boolean;
  mobileOpen: boolean;
  onToggleCollapse: () => void;
  onCloseMobile: () => void;
}

export function Sidebar({
  collapsed,
  mobileOpen,
  onToggleCollapse,
  onCloseMobile,
}: SidebarProps) {
  const pathname = usePathname();
  const { user } = useAuth();
  const visibleItems = NAV_ITEMS.filter((item) => canAccessNavItem(user, item));

  useEffect(() => {
    if (!mobileOpen) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onCloseMobile();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [mobileOpen, onCloseMobile]);

  const renderNavContent = (isCompact: boolean, isMobileDrawer: boolean) => (
    <div className="flex h-full flex-col">
      {/* Brand header */}
      <div
        className={cn(
          "flex h-14 shrink-0 items-center border-b border-border px-3",
          isCompact ? "justify-center" : "justify-between px-4",
        )}
      >
        <Link
          href="/"
          onClick={isMobileDrawer ? onCloseMobile : undefined}
          className="flex min-w-0 items-center gap-2.5 rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          aria-label="Dellivery NDR Rescue home"
        >
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-primary text-primary-foreground">
            <PackageCheck className="h-4 w-4" aria-hidden="true" />
          </span>
          {!isCompact ? (
            <span className="flex min-w-0 flex-col leading-tight">
              <span className="truncate text-sm font-semibold tracking-tight text-foreground">
                Dellivery
              </span>
              <span className="truncate text-[11px] font-medium text-muted-foreground">
                NDR Rescue
              </span>
            </span>
          ) : null}
        </Link>

        {isMobileDrawer ? (
          <Button
            variant="ghost"
            size="icon"
            onClick={onCloseMobile}
            aria-label="Close navigation menu"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </Button>
        ) : null}
      </div>

      {/* Primary navigation */}
      <nav
        aria-label="Primary navigation"
        className="flex-1 space-y-1 overflow-y-auto px-2.5 py-3"
      >
        {!isCompact ? (
          <p className="px-2.5 pb-1.5 text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
            Operations
          </p>
        ) : null}

        {visibleItems.map((item) => {
          const Icon = ICON_MAP[item.icon];
          const isActive = isNavItemActive(item.href, item.status, pathname);

          if (item.status === "ready") {
            return (
              <Link
                key={item.id}
                href={item.href}
                onClick={isMobileDrawer ? onCloseMobile : undefined}
                aria-current={isActive ? "page" : undefined}
                title={isCompact ? item.label : undefined}
                className={cn(
                  "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  isCompact && "justify-center px-0",
                  isActive
                    ? "bg-primary/10 text-primary"
                    : "text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                {!isCompact ? <span className="truncate">{item.label}</span> : null}
              </Link>
            );
          }

          return (
            <button
              key={item.id}
              type="button"
              disabled
              aria-disabled="true"
              title={
                isCompact
                  ? `${item.label} — Planned (${item.plannedPhase ?? "Later"})`
                  : "Planned for a future Phase 4 subphase"
              }
              className={cn(
                "flex w-full cursor-not-allowed items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-sm font-medium text-muted-foreground/75",
                isCompact && "justify-center px-0",
              )}
            >
              <Icon className="h-4 w-4 shrink-0 opacity-70" aria-hidden="true" />
              {!isCompact ? (
                <>
                  <span className="flex-1 truncate">{item.label}</span>
                  <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                    Soon
                  </span>
                </>
              ) : null}
            </button>
          );
        })}
      </nav>

      {/* Public Customer Chat Demo shortcut */}
      <div className="shrink-0 border-t border-border p-2.5">
        <Link
          href="/chat"
          onClick={isMobileDrawer ? onCloseMobile : undefined}
          title={isCompact ? "Customer Chat Demo (/chat)" : undefined}
          className={cn(
            "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            isCompact && "justify-center px-0",
          )}
        >
          <MessageSquare className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
          {!isCompact ? <span className="truncate">Customer Chat (/chat)</span> : null}
        </Link>
      </div>

      {/* Desktop collapse toggle */}
      {!isMobileDrawer ? (
        <div className="shrink-0 border-t border-border p-2.5">
          <Button
            variant="ghost"
            size="sm"
            onClick={onToggleCollapse}
            aria-expanded={!isCompact}
            aria-label={isCompact ? "Expand sidebar" : "Collapse sidebar"}
            className={cn("w-full", isCompact ? "justify-center px-0" : "justify-start")}
          >
            {isCompact ? (
              <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
            ) : (
              <>
                <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
                <span>Collapse sidebar</span>
              </>
            )}
          </Button>
        </div>
      ) : null}
    </div>
  );

  return (
    <>
      {/* Desktop persistent sidebar */}
      <aside
        className={cn(
          "hidden shrink-0 border-r border-border bg-surface transition-[width] duration-200 md:sticky md:top-0 md:flex md:h-screen md:flex-col",
          collapsed ? "md:w-16" : "md:w-60",
        )}
      >
        {renderNavContent(collapsed, false)}
      </aside>

      {/* Mobile slide-over drawer */}
      {mobileOpen ? (
        <div
          className="fixed inset-0 z-40 flex md:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="Navigation menu"
        >
          <button
            type="button"
            className="fixed inset-0 bg-foreground/30 backdrop-blur-[1px]"
            aria-label="Close navigation overlay"
            onClick={onCloseMobile}
          />
          <aside className="relative z-50 flex h-full w-64 max-w-[82vw] flex-col border-r border-border bg-surface shadow-lg">
            {renderNavContent(false, true)}
          </aside>
        </div>
      ) : null}
    </>
  );
}
