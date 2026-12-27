import type { NavItem } from "@/types/navigation";

export const NAV_ITEMS: readonly NavItem[] = [
  {
    id: "overview",
    label: "Overview",
    href: "/",
    icon: "layout-dashboard",
    status: "ready",
    requiredPermission: "view_metrics",
  },
  {
    id: "shipments",
    label: "NDR Shipments",
    href: "/shipments",
    icon: "package-x",
    status: "ready",
    requiredPermission: "view_shipments",
  },
  {
    id: "conversations",
    label: "Conversations",
    href: "/conversations",
    icon: "message-square",
    status: "ready",
    requiredPermission: "view_conversations",
  },
  {
    id: "actions",
    label: "Recovery Actions",
    href: "/actions",
    icon: "wrench",
    status: "ready",
    requiredPermission: "resolve_unknown",
  },
  {
    id: "settings",
    label: "Settings",
    href: "/settings",
    icon: "settings",
    status: "ready",
    requiredPermission: "manage_operators",
  },
] as const;
