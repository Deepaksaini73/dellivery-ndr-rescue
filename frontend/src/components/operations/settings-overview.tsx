"use client";

import { Activity, Database, RefreshCw, ShieldCheck, UserCheck } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { InlineLoadingBar } from "@/components/ui/loading-bar";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/errors";
import {
  fetchOpsObservability,
  fetchSuppressions,
  type OpsObservabilityResponse,
} from "@/lib/api/ops";
import { hasPermission } from "@/lib/auth/permissions";
import { appConfig } from "@/lib/config/env";
import { formatTimestamp } from "@/lib/dashboard/format";

export function SettingsOverviewView() {
  const { user } = useAuth();
  const [obs, setObs] = useState<OpsObservabilityResponse | null>(null);
  const [suppressionCount, setSuppressionCount] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const canViewSuppressions = hasPermission(user, "view_suppressions");

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const obsRes = await fetchOpsObservability({ signal });
        setObs(obsRes);
        if (canViewSuppressions) {
          const sups = await fetchSuppressions({ signal });
          setSuppressionCount(sups.length);
        } else {
          setSuppressionCount(null);
        }
      } catch (err) {
        if (err instanceof ApiError && err.isAborted) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to load operational diagnostics right now.",
        );
      } finally {
        setLoading(false);
      }
    },
    [canViewSuppressions],
  );

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const hb = obs?.worker_heartbeat;
  const hbLabel =
    hb?.worker_heartbeat_fresh === true
      ? "Healthy"
      : hb?.worker_heartbeat_fresh === false
        ? "Stale"
        : "Not active (API-only mode)";

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-3 border-b border-border pb-5 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-1">
          <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
            Settings &amp; System Health
          </h1>
          <p className="text-sm text-muted-foreground">
            Read-only tenant diagnostics, queue health, worker heartbeat, and isolation status.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
          <RefreshCw className={loading ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"} aria-hidden="true" />
          Refresh
        </Button>
      </header>

      <InlineLoadingBar loading={loading} label="Refreshing system diagnostics…" />

      {error ? (
        <div
          role="alert"
          className="rounded-lg border border-destructive/30 bg-destructive-soft px-4 py-3 text-sm text-destructive-foreground"
        >
          {error}
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <UserCheck className="h-4 w-4 text-primary" aria-hidden="true" />
              Active Operator &amp; Tenant
            </CardTitle>
            <CardDescription>RBAC scope enforced server-side on every request.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            <dl className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <div>
                <dt className="text-xs text-muted-foreground">Operator</dt>
                <dd className="font-medium text-foreground">{user?.full_name ?? "—"}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted-foreground">Role</dt>
                <dd>
                  <Badge variant="outline">{user?.role ?? "—"}</Badge>
                </dd>
              </div>
              <div className="sm:col-span-2">
                <dt className="text-xs text-muted-foreground">Email</dt>
                <dd className="font-mono text-xs text-foreground">{user?.email ?? "—"}</dd>
              </div>
              <div className="sm:col-span-2">
                <dt className="text-xs text-muted-foreground">Permissions</dt>
                <dd className="mt-1 flex flex-wrap gap-1">
                  {(user?.permissions ?? []).map((p) => (
                    <Badge key={p} variant="secondary" className="font-mono text-[10px]">
                      {p}
                    </Badge>
                  ))}
                </dd>
              </div>
            </dl>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <Activity className="h-4 w-4 text-primary" aria-hidden="true" />
              Queue &amp; Worker Status
            </CardTitle>
            <CardDescription>Live PostgreSQL SKIP LOCKED queue snapshot (no PII).</CardDescription>
          </CardHeader>
          <CardContent>
            {loading && !obs ? (
              <div className="space-y-2">
                <Skeleton className="h-6 w-full" />
                <Skeleton className="h-6 w-2/3" />
              </div>
            ) : obs ? (
              <dl className="grid grid-cols-2 gap-3 text-sm">
                <div>
                  <dt className="text-xs text-muted-foreground">Worker heartbeat</dt>
                  <dd className="font-medium text-foreground">{hbLabel}</dd>
                </div>
                <div>
                  <dt className="text-xs text-muted-foreground">Queue depth</dt>
                  <dd className="font-medium tabular-nums text-foreground">{obs.queue_depth}</dd>
                </div>
                <div>
                  <dt className="text-xs text-muted-foreground">UNKNOWN actions</dt>
                  <dd className="font-medium tabular-nums text-foreground">{obs.unknown_actions}</dd>
                </div>
                <div>
                  <dt className="text-xs text-muted-foreground">Dead-letter jobs</dt>
                  <dd className="font-medium tabular-nums text-foreground">{obs.dead_letter_jobs}</dd>
                </div>
                <div>
                  <dt className="text-xs text-muted-foreground">TMS 429 / 5xx</dt>
                  <dd className="font-medium tabular-nums text-foreground">
                    {obs.tms_429_responses} / {obs.tms_5xx_responses}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-muted-foreground">STOP suppressions</dt>
                  <dd className="font-medium tabular-nums text-foreground">
                    {suppressionCount ?? "Restricted"}
                  </dd>
                </div>
                <div className="col-span-2 text-[11px] text-muted-foreground">
                  Snapshot captured {formatTimestamp(obs.captured_at)}
                </div>
              </dl>
            ) : null}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Database className="h-4 w-4 text-primary" aria-hidden="true" />
            Data Mode &amp; Evaluator Isolation
          </CardTitle>
          <CardDescription>
            Why live /chat test sessions do not appear inside this tenant&apos;s KPIs.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-sm text-muted-foreground">
          <div className="flex flex-wrap items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-primary" aria-hidden="true" />
            <span className="font-medium text-foreground">
              {appConfig.demoBadgeEnabled
                ? "Pilot Demo Data mode enabled (NEXT_PUBLIC_SHOW_DEMO_BADGE=true)"
                : "Standard live-tenant mode"}
            </span>
          </div>
          <p className="leading-relaxed">
            The public{" "}
            <Link href="/chat" className="font-medium text-primary hover:underline">
              Customer Chat (/chat)
            </Link>{" "}
            uses <code className="rounded bg-muted px-1 py-0.5 text-xs">POST /api/eval/*</code> and
            writes strictly to isolated{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">is_eval=true</code> tenants so
            evaluator tests never pollute Operations Console metrics or real customer records.
          </p>
        </CardContent>
      </Card>
    </div>
  );
}
