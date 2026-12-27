"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  type ReactNode,
} from "react";

import {
  ApiError,
  apiClient,
  fetchCurrentUser,
  loginWithPassword,
  logoutSession,
} from "@/lib/api";
import { hasPermission } from "@/lib/auth/permissions";
import { INITIAL_AUTH_STATE, authReducer } from "@/lib/auth/session-state";
import type {
  AuthState,
  AuthUser,
  LoginRequest,
  Permission,
} from "@/types/auth";

export interface AuthContextValue extends AuthState {
  login: (credentials: LoginRequest) => Promise<AuthUser>;
  logout: () => Promise<void>;
  refreshSession: () => Promise<void>;
  can: (permission: Permission | string) => boolean;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(authReducer, INITIAL_AUTH_STATE);

  const hydrate = useCallback(async (signal?: AbortSignal) => {
    dispatch({ type: "HYDRATE_START" });
    try {
      const user = await fetchCurrentUser({ signal });
      if (signal?.aborted) {
        return;
      }
      dispatch({ type: "AUTHENTICATED", user });
    } catch (error) {
      if (error instanceof ApiError && error.isAborted) {
        return;
      }
      if (signal?.aborted) {
        return;
      }
      if (error instanceof ApiError && error.status === 401) {
        apiClient.setCsrfToken(null);
        dispatch({ type: "UNAUTHENTICATED" });
        return;
      }
      const message =
        error instanceof ApiError
          ? error.message
          : "Unable to verify your session right now.";
      dispatch({ type: "ERROR", message });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void hydrate(controller.signal);
    return () => controller.abort();
  }, [hydrate]);

  useEffect(() => {
    apiClient.setUnauthorizedHandler(() => {
      dispatch({ type: "SESSION_EXPIRED" });
    });
    return () => {
      apiClient.setUnauthorizedHandler(null);
    };
  }, []);

  const login = useCallback(async (credentials: LoginRequest) => {
    const user = await loginWithPassword(credentials);
    dispatch({ type: "AUTHENTICATED", user });
    return user;
  }, []);

  const logout = useCallback(async () => {
    try {
      await logoutSession();
    } catch {
      // Clear local session state even if network failed during logout.
    } finally {
      apiClient.setCsrfToken(null);
      dispatch({ type: "UNAUTHENTICATED" });
    }
  }, []);

  const refreshSession = useCallback(async () => {
    await hydrate();
  }, [hydrate]);

  const can = useCallback(
    (permission: Permission | string) => hasPermission(state.user, permission),
    [state.user],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login,
      logout,
      refreshSession,
      can,
    }),
    [state, login, logout, refreshSession, can],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside <AuthProvider>.");
  }
  return ctx;
}
