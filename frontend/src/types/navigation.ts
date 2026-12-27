import type { Permission } from "@/types/auth";

export type NavIconKey =
  | "layout-dashboard"
  | "package-x"
  | "message-square"
  | "wrench"
  | "bar-chart-3"
  | "settings";

export interface NavItem {
  id: string;
  label: string;
  href: string;
  icon: NavIconKey;
  /** Only implemented routes are active; planned routes stay disabled placeholders. */
  status: "ready" | "planned";
  plannedPhase?: string;
  /** Optional UI visibility gate (backend independently enforces authorization). */
  requiredPermission?: Permission;
}
