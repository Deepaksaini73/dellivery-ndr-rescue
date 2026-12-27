import type { AuthState, AuthUser } from "@/types/auth";

export type AuthAction =
  | { type: "HYDRATE_START" }
  | { type: "AUTHENTICATED"; user: AuthUser }
  | { type: "UNAUTHENTICATED"; errorMessage?: string | null }
  | { type: "SESSION_EXPIRED" }
  | { type: "ERROR"; message: string };

export const INITIAL_AUTH_STATE: AuthState = {
  status: "loading",
  user: null,
  errorMessage: null,
};

export function authReducer(state: AuthState, action: AuthAction): AuthState {
  switch (action.type) {
    case "HYDRATE_START":
      return {
        status: "loading",
        user: state.user,
        errorMessage: null,
      };
    case "AUTHENTICATED":
      return {
        status: "authenticated",
        user: action.user,
        errorMessage: null,
      };
    case "UNAUTHENTICATED":
      return {
        status: "unauthenticated",
        user: null,
        errorMessage: action.errorMessage ?? null,
      };
    case "SESSION_EXPIRED":
      return {
        status: "unauthenticated",
        user: null,
        errorMessage: "Your session expired. Please sign in again.",
      };
    case "ERROR":
      return {
        status: "error",
        user: null,
        errorMessage: action.message,
      };
  }
}

export function shouldRedirectToLogin(
  status: AuthState["status"],
  pathname: string,
): boolean {
  return status === "unauthenticated" && pathname !== "/login";
}

export function shouldRedirectFromLogin(
  status: AuthState["status"],
  pathname: string,
): boolean {
  return status === "authenticated" && pathname === "/login";
}
