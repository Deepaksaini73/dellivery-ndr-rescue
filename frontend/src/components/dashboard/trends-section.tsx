"use client";

import { useState } from "react";
import { BarChart3 } from "lucide-react";

import { SectionError } from "@/components/dashboard/section-error";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { formatBucketLabel, formatCount } from "@/lib/dashboard/format";
import type {
  DashboardSectionState,
  TrendGranularity,
  TrendPoint,
  TrendsResponse,
} from "@/types/metrics";

export interface TrendsSectionProps {
  state: DashboardSectionState<TrendsResponse>;
  granularity: TrendGranularity;
  onGranularityChange: (g: TrendGranularity) => void;
  onRetry: () => void;
}

const SERIES = [
  { key: "total_ndrs", label: "Total NDRs", color: "bg-primary" },
  {
    key: "verified_recovery_actions",
    label: "Verified recovery",
    color: "bg-success",
  },
  { key: "confirmed_rtos", label: "Confirmed RTO", color: "bg-destructive" },
  { key: "opted_out", label: "Opted out", color: "bg-warning" },
] as const;

export function TrendsSection({
  state,
  granularity,
  onGranularityChange,
  onRetry,
}: TrendsSectionProps) {
  const [hovered, setHovered] = useState<TrendPoint | null>(null);

  const points = state.data?.points ?? [];
  const hasAnyValue = points.some(
    (p) =>
      p.total_ndrs > 0 ||
      p.verified_recovery_actions > 0 ||
      p.confirmed_rtos > 0 ||
      p.opted_out > 0,
  );
  const maxValue = Math.max(
    1,
    ...points.map((p) =>
      Math.max(
        p.total_ndrs,
        p.verified_recovery_actions,
        p.confirmed_rtos,
        p.opted_out,
      ),
    ),
  );

  // Pick a readable subset of X-axis labels when many daily buckets are shown.
  const labelEvery =
    points.length > 45 ? 10 : points.length > 20 ? 5 : points.length > 12 ? 2 : 1;

  return (
    <Card className={state.status === "loading" && state.data ? "opacity-70 transition-opacity" : undefined}>
      <CardHeader className="gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="space-y-1">
          <CardTitle className="text-base">NDR Volume &amp; Outcomes Trend</CardTitle>
          <CardDescription className="text-xs">
            Grouped (non-stacked) UTC buckets. NDR volume uses attempt time;
            outcome series use conversation start time and are not mutually
            exclusive.
          </CardDescription>
        </div>
        <div
          role="group"
          aria-label="Trend granularity"
          className="inline-flex shrink-0 rounded-md border border-border bg-muted p-0.5"
        >
          {(["day", "week"] as const).map((g) => (
            <Button
              key={g}
              size="sm"
              variant={granularity === g ? "default" : "ghost"}
              onClick={() => onGranularityChange(g)}
              aria-pressed={granularity === g}
              className="h-7 px-3 text-xs capitalize"
            >
              {g === "day" ? "Daily" : "Weekly"}
            </Button>
          ))}
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        {state.status === "loading" && !state.data ? (
          <Skeleton className="h-56 w-full rounded-md" />
        ) : state.status === "error" ? (
          <SectionError
            title="Could not load trend data"
            message={state.error ?? "Please retry loading trend metrics."}
            onRetry={onRetry}
          />
        ) : !hasAnyValue ? (
          <EmptyState
            icon={<BarChart3 className="h-5 w-5" />}
            title="No trend data for this period"
            description="No NDR events or conversation outcomes were recorded in the selected UTC reporting window."
            className="py-10"
          />
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
                {SERIES.map((s) => (
                  <span
                    key={s.key}
                    className="inline-flex items-center gap-1.5 text-muted-foreground"
                  >
                    <span
                      className={`inline-block h-2.5 w-2.5 rounded-sm ${s.color}`}
                      aria-hidden="true"
                    />
                    {s.label}
                  </span>
                ))}
              </div>
              <div className="min-h-[18px] text-xs text-muted-foreground tabular-nums">
                {hovered ? (
                  <span>
                    <strong className="font-medium text-foreground">
                      {formatBucketLabel(hovered.bucket_start, granularity)} (UTC):
                    </strong>{" "}
                    NDRs {formatCount(hovered.total_ndrs)} · Verified{" "}
                    {formatCount(hovered.verified_recovery_actions)} · RTO{" "}
                    {formatCount(hovered.confirmed_rtos)} · Opt-out{" "}
                    {formatCount(hovered.opted_out)}
                  </span>
                ) : (
                  <span>Hover or focus a bucket to inspect counts</span>
                )}
              </div>
            </div>

            <div className="overflow-x-auto pb-1">
              <div
                className="flex items-stretch gap-2"
                style={{ minWidth: points.length > 14 ? `${points.length * 36}px` : "100%" }}
              >
                <div
                  className="flex shrink-0 flex-col justify-between pb-6 pr-2 text-right text-[10px] text-muted-foreground tabular-nums"
                  aria-hidden="true"
                >
                  <span>{formatCount(maxValue)}</span>
                  <span>{formatCount(Math.round(maxValue / 2))}</span>
                  <span>0</span>
                </div>

                <div
                  className="grid flex-1 items-end gap-1 border-b border-l border-border pl-2"
                  style={{
                    gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))`,
                  }}
                >
                  {points.map((pt, idx) => {
                    const label = formatBucketLabel(pt.bucket_start, granularity);
                    const showLabel = idx % labelEvery === 0 || idx === points.length - 1;
                    return (
                      <button
                        key={pt.bucket_start}
                        type="button"
                        onMouseEnter={() => setHovered(pt)}
                        onMouseLeave={() => setHovered(null)}
                        onFocus={() => setHovered(pt)}
                        onBlur={() => setHovered(null)}
                        aria-label={`${label}: ${pt.total_ndrs} NDRs, ${pt.verified_recovery_actions} verified recoveries, ${pt.confirmed_rtos} confirmed RTOs, ${pt.opted_out} opted out`}
                        className="group flex flex-col items-center rounded-sm pt-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        <div className="flex h-40 w-full items-end justify-center gap-[2px] px-[1px]">
                          {SERIES.map((s) => {
                            const val = pt[s.key];
                            const pct = val > 0 ? Math.max(4, (val / maxValue) * 100) : 0;
                            return (
                              <span
                                key={s.key}
                                className={`block w-full max-w-[10px] rounded-t-[2px] transition-opacity group-hover:opacity-90 ${s.color}`}
                                style={{ height: `${pct}%` }}
                              />
                            );
                          })}
                        </div>
                        <span className="mt-1.5 h-4 whitespace-nowrap text-[10px] text-muted-foreground">
                          {showLabel ? label : ""}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
