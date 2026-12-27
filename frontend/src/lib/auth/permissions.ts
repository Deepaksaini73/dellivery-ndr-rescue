import type { AuthUser, OperatorRole, Permission } from "@/types/auth";
import type { NavItem } from "@/types/navigation";

export const ROLE_LABELS: Readonly<Record<OperatorRole, string>> = {
  ADMIN: "Administrator",
  MANAGER: "Manager",
  OPERATOR: "Operator",
};

/**
 * Check whether the authenticated user holds a specific permission.
 * Default-deny: returns false if user is missing, inactive, or permission is absent.
 * Supplementary UI check only — the FastAPI backend independently enforces RBAC.
 */
export function hasPermission(
  user: AuthUser | null | undefined,
  permission: Permission | string,
): boolean {
  if (!user || !user.is_active || !Array.isArray(user.permissions)) {
    return false;
  }
  return user.permissions.includes(permission as Permission);
}

export function hasAnyPermission(
  user: AuthUser | null | undefined,
  permissions: readonly (Permission | string)[],
): boolean {
  return permissions.some((permission) => hasPermission(user, permission));
}

export function canAccessNavItem(
  user: AuthUser | null | undefined,
  item: NavItem,
): boolean {
  if (!item.requiredPermission) {
    return true;
  }
  return hasPermission(user, item.requiredPermission);
}
