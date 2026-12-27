export type OperatorRole = "ADMIN" | "MANAGER" | "OPERATOR";

export type Permission =
  | "view_shipments"
  | "view_conversations"
  | "view_metrics"
  | "view_suppressions"
  | "takeover"
  | "reply"
  | "release_takeover"
  | "resolve_unknown"
  | "manage_operators";

export interface AuthUser {
  id: string;
  tenant_id: string;
  email: string;
  full_name: string;
  role: OperatorRole;
  is_active: boolean;
  permissions: Permission[];
  last_login_at?: string | null;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export type AuthStatus =
  | "loading"
  | "authenticated"
  | "unauthenticated"
  | "error";

export interface AuthState {
  status: AuthStatus;
  user: AuthUser | null;
  errorMessage: string | null;
}
