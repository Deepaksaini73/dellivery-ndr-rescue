import type { NextConfig } from "next";

function resolveApiProxyTarget(): string | null {
  const raw =
    process.env.API_PROXY_TARGET?.trim() ||
    process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  if (!raw) {
    return null;
  }
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return null;
    }
    if (parsed.username || parsed.password) {
      return null;
    }
    // Guard against self-referential rewrite loops on Vercel.
    const selfHosts = [
      process.env.VERCEL_URL,
      process.env.VERCEL_PROJECT_PRODUCTION_URL,
    ]
      .filter((h): h is string => Boolean(h?.trim()))
      .map((h) => h.trim().toLowerCase());
    if (selfHosts.includes(parsed.host.toLowerCase())) {
      return null;
    }
    return `${parsed.origin}${parsed.pathname}`.replace(/\/+$/, "");
  } catch {
    return null;
  }
}

const nextConfig: NextConfig = {
  reactStrictMode: true,
  async rewrites() {
    const target = resolveApiProxyTarget();
    if (!target) {
      return [];
    }
    return [
      {
        source: "/api/:path*",
        destination: `${target}/api/:path*`,
      },
      {
        source: "/health",
        destination: `${target}/health`,
      },
      {
        source: "/ready",
        destination: `${target}/ready`,
      },
    ];
  },
};

export default nextConfig;
