"use client";

import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";

import { Header } from "@/components/layout/header";
import { NAV_ITEMS } from "@/components/layout/nav-config";
import { Sidebar } from "@/components/layout/sidebar";
import { appConfig } from "@/lib/config/env";
import { isNavItemActive } from "@/lib/operations/format";

interface AppShellProps {
  children: ReactNode;
}

export function AppShell({ children }: AppShellProps) {
  const pathname = usePathname();
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  if (pathname === "/login" || pathname === "/chat") {
    return <>{children}</>;
  }

  const activeNav = NAV_ITEMS.find((item) =>
    isNavItemActive(item.href, item.status, pathname),
  );
  const pageTitle = activeNav?.label ?? "Operations Console";

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-50 focus:rounded-md focus:bg-primary focus:px-3 focus:py-2 focus:text-sm focus:font-medium focus:text-primary-foreground focus:outline-none focus:ring-2 focus:ring-ring"
      >
        Skip to main content
      </a>

      <Sidebar
        collapsed={sidebarCollapsed}
        mobileOpen={mobileMenuOpen}
        onToggleCollapse={() => setSidebarCollapsed((prev) => !prev)}
        onCloseMobile={() => setMobileMenuOpen(false)}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <Header
          pageTitle={pageTitle}
          sectionLabel="Operations"
          onOpenMobileMenu={() => setMobileMenuOpen(true)}
        />

        <main
          id="main-content"
          className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6 lg:py-8"
        >
          {children}
        </main>

        <footer className="border-t border-border bg-surface">
          <div className="mx-auto flex max-w-6xl flex-col gap-1 px-4 py-3 text-xs text-muted-foreground sm:flex-row sm:items-center sm:justify-between sm:px-6">
            <span>Dellivery NDR Rescue — Operations Platform</span>
            <span>
              {appConfig.demoBadgeEnabled
                ? "Operations console · Pilot demo dataset (eval chats isolated)"
                : "Operations console · Live tenant traffic only"}
            </span>
          </div>
        </footer>
      </div>
    </div>
  );
}
