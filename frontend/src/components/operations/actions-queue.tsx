"use client";

import { AlertTriangle, CheckCircle2, Clock, RefreshCw, ShieldAlert, XCircle } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { InlineLoadingBar } from "@/components/ui/loading-bar";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/errors";
import {
  fetchActionQueue,
  type ActionQueueListResponse,
  type ActionStatusFilter,
} from "@/lib/api/ops";
import { formatTimestamp } from "@/lib/dashboard/format";

const FILTER_OPTIONS: Array<{ value: ActionStatusFilter; label: string }> = [
  { value: "ALL", label: "All" },
  { value: "UNKNOWN", label: "UNKNOWN" },
  { value: "FAILED", label: "FAILED" },
  { value: "SUCCEEDED", label: "SUCCEEDED" },
  { value: "PENDING", label: "PENDING" },
  { value: "IN_PROGRESS", label: "IN_PROGRESS" },
];

function statusBadgeClasses(status: string): string {
  switch (status) {
    case "UNKNOWN":
      return "border-amber-300 bg-amber-50 text-amber-900";
    case "FAILED":
      return "border-red-300 bg-red-50 text-red-900";
    case "SUCCEEDED":
      return "border-emerald-300 bg-emerald-50 text-emerald-900";
    case "PENDING":
    case "IN_PROGRESS":
      return "border-sky-300 bg-sky-50 text-sky-900";
    default:
      return "border-border bg-muted text-foreground";
  }
}

export function ActionsQueueView() {
  const [filter, setFilter] = useState<ActionStatusFilter>("ALL");
  const [data, setData] = useState<ActionQueueListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (activeFilter: ActionStatusFilter, signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchActionQueue({ status: activeFilter, page: 1, perPage: 50 }, { signal });
      setData(res);
    } catch (err) {
      if (err instanceof ApiError && err.isAborted) return;
      setError(
        err instanceof ApiError
          ? err.message
          : "Unable to load recovery actions right now. Please try again.",
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(filter, controller.signal);
    return () => controller.abort();
  }, [filter, load]);

  const counts = data?.counts ?? {};
  const unknownCount = counts.UNKNOWN ?? 0;
  const failedCount = counts.FAILED ?? 0;
  const succeededCount = counts.SUCCEEDED ?? 0;
  const inFlightCount = (counts.PENDING ?? 0) + (counts.IN_PROGRESS ?? 0);

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-3 border-b border-border pb-5 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-1">
          <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
            Recovery Actions &amp; Reconciliation
          </h1>
          <p className="text-sm text-muted-foreground">
            Tenant-scoped TMS write revisions (evaluation traffic excluded). Open any{" "}
            <span className="font-medium text-foreground">UNKNOWN</span> action&apos;s conversation
            to perform authorized manual reconciliation.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => void load(filter)}
          disabled={loading}
        >
          <RefreshCw className={loading ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"} aria-hidden="true" />
          Refresh
        </Button>
      </header>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center gap-1.5 text-xs uppercase tracking-wide">
              <AlertTriangle className="h-3.5 w-3.5 text-amber-600" aria-hidden="true" />
              UNKNOWN (Review)
            </CardDescription>
            <CardTitle className="text-2xl tabular-nums">{unknownCount}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center gap-1.5 text-xs uppercase tracking-wide">
              <XCircle className="h-3.5 w-3.5 text-red-600" aria-hidden="true" />
              Failed Writes
            </CardDescription>
            <CardTitle className="text-2xl tabular-nums">{failedCount}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center gap-1.5 text-xs uppercase tracking-wide">
              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" aria-hidden="true" />
              Succeeded
            </CardDescription>
            <CardTitle className="text-2xl tabular-nums">{succeededCount}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription className="flex items-center gap-1.5 text-xs uppercase tracking-wide">
              <Clock className="h-3.5 w-3.5 text-sky-600" aria-hidden="true" />
              Pending / Active
            </CardDescription>
            <CardTitle className="text-2xl tabular-nums">{inFlightCount}</CardTitle>
          </CardHeader>
        </Card>
      </div>

      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter actions by status">
        {FILTER_OPTIONS.map((opt) => (
          <Button
            key={opt.value}
            size="sm"
            variant={filter === opt.value ? "default" : "outline"}
            onClick={() => setFilter(opt.value)}
            aria-pressed={filter === opt.value}
            className="h-8 text-xs"
          >
            {opt.label}
          </Button>
        ))}
      </div>

      {error ? (
        <div
          role="alert"
          className="flex items-center gap-2 rounded-lg border border-destructive/30 bg-destructive-soft px-4 py-3 text-sm text-destructive-foreground"
        >
          <ShieldAlert className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{error}</span>
        </div>
      ) : null}

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-base">Current TMS Action Revisions</CardTitle>
          <CardDescription>
            Showing PII-free metadata only (no idempotency keys, payloads, or addresses).
          </CardDescription>
        </CardHeader>
        <CardContent>
          <InlineLoadingBar loading={loading && Boolean(data)} label="Loading recovery actions…" />
          {loading && !data ? (
            <div className="space-y-2.5">
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-10 w-full" />
            </div>
          ) : !data || data.items.length === 0 ? (
            <p className="py-8 text-center text-sm text-muted-foreground">
              No recovery actions match the selected filter.
            </p>
          ) : (
            <div className={loading ? "overflow-x-auto opacity-65 transition-opacity" : "overflow-x-auto"}>
              <table className="w-full min-w-[700px] text-left text-sm">
                <thead className="border-b border-border text-xs uppercase tracking-wide text-muted-foreground">
                  <tr>
                    <th className="py-2.5 pr-3 font-medium">AWB</th>
                    <th className="py-2.5 pr-3 font-medium">Action</th>
                    <th className="py-2.5 pr-3 font-medium">Status</th>
                    <th className="py-2.5 pr-3 font-medium">Verification</th>
                    <th className="py-2.5 pr-3 font-medium">Error / Note</th>
                    <th className="py-2.5 pr-3 font-medium">Updated</th>
                    <th className="py-2.5 text-right font-medium">Open</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {data.items.map((item) => (
                    <tr key={item.id} className="hover:bg-muted/40">
                      <td className="py-3 pr-3 font-mono text-xs font-medium text-foreground">
                        <Link
                          href={`/shipments/${encodeURIComponent(item.awb)}`}
                          className="hover:underline"
                        >
                          {item.awb}
                        </Link>
                      </td>
                      <td className="py-3 pr-3 text-xs capitalize text-foreground">
                        {item.action_type.replace(/_/g, " ")} (r{item.revision_no})
                      </td>
                      <td className="py-3 pr-3">
                        <Badge variant="outline" className={statusBadgeClasses(item.status)}>
                          {item.status}
                        </Badge>
                      </td>
                      <td className="py-3 pr-3 text-xs text-muted-foreground">
                        {item.verification_status}
                      </td>
                      <td className="py-3 pr-3 font-mono text-[11px] text-muted-foreground">
                        {item.error_code ?? "—"}
                      </td>
                      <td className="py-3 pr-3 text-xs text-muted-foreground">
                        {formatTimestamp(item.updated_at)}
                      </td>
                      <td className="py-3 text-right">
                        <Link
                          href={`/conversations/${encodeURIComponent(item.conversation_id)}`}
                          className="inline-flex items-center rounded-md border border-border-strong bg-surface px-2.5 py-1 text-xs font-medium text-foreground hover:bg-muted"
                        >
                          {item.status === "UNKNOWN" ? "Resolve →" : "View →"}
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
