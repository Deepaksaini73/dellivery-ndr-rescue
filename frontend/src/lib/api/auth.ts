import { apiClient } from "@/lib/api/client";
import type { AuthUser, LoginRequest } from "@/types/auth";

export async function loginWithPassword(
  credentials: LoginRequest,
  options?: { signal?: AbortSignal },
): Promise<AuthUser> {
  return apiClient.post<AuthUser>("/api/v1/auth/login", credentials, {
    signal: options?.signal,
    skipAuthCallback: true,
  });
}

export async function logoutSession(options?: {
  signal?: AbortSignal;
}): Promise<void> {
  try {
    await apiClient.post<{ status: string }>("/api/v1/auth/logout", undefined, {
      signal: options?.signal,
      skipAuthCallback: true,
    });
  } finally {
    apiClient.setCsrfToken(null);
  }
}

export async function fetchCurrentUser(options?: {
  signal?: AbortSignal;
}): Promise<AuthUser> {
  return apiClient.get<AuthUser>("/api/v1/auth/me", {
    signal: options?.signal,
    skipAuthCallback: true,
  });
}
