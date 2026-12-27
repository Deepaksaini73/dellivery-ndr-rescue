/**
 * Validated public frontend runtime configuration.
 *
 * Security rule: ONLY public (`NEXT_PUBLIC_*`) values belong here.
 * NEVER expose API keys, signing secrets, database URLs, or operator tokens
 * to browser code.
 */

const DEFAULT_API_BASE_URL = "http://localhost:8000";

function normalizeApiBaseUrl(rawValue: string | undefined): {
  url: string;
  isValid: boolean;
  usesDefault: boolean;
} {
  const trimmed = rawValue?.trim();
  const isProd = process.env.NODE_ENV === "production";
  if (!trimmed) {
    // Never silently fall back to localhost:8000 in production builds.
    if (isProd) {
      return {
        url: "",
        isValid: false,
        usesDefault: false,
      };
    }
    return {
      url: DEFAULT_API_BASE_URL,
      isValid: true,
      usesDefault: true,
    };
  }

  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      throw new Error("Unsupported protocol");
    }
    // Reject embedded credentials in the API base URL.
    if (parsed.username || parsed.password) {
      throw new Error("Credentials not allowed in API base URL");
    }
    const cleaned = `${parsed.origin}${parsed.pathname}`.replace(/\/+$/, "");
    return {
      url: cleaned,
      isValid: true,
      usesDefault: false,
    };
  } catch {
    return {
      url: isProd ? "" : DEFAULT_API_BASE_URL,
      isValid: false,
      usesDefault: !isProd,
    };
  }
}

const resolvedApiBase = normalizeApiBaseUrl(
  process.env.NEXT_PUBLIC_API_BASE_URL,
);

const useSameOriginProxy =
  process.env.NEXT_PUBLIC_USE_SAME_ORIGIN_PROXY === "true" ||
  (process.env.NODE_ENV === "production" &&
    process.env.NEXT_PUBLIC_USE_SAME_ORIGIN_PROXY !== "false");

export const appConfig = {
  appName: "Dellivery NDR Rescue",
  apiBaseUrl: resolvedApiBase.url,
  apiBaseUrlValid: resolvedApiBase.isValid,
  apiBaseUrlUsesDefault: resolvedApiBase.usesDefault,
  apiRequestTimeoutMs: 30_000,
  demoBadgeEnabled: process.env.NEXT_PUBLIC_SHOW_DEMO_BADGE === "true",
  useSameOriginProxy,
} as const;
