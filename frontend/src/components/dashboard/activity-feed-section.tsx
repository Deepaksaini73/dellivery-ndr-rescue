"use client";

import { Activity, ChevronLeft, ChevronRight } from "lucide-react";

import { SectionError } from "@/components/dashboard/section-error";
import { Badge } from "@/components/ui/badge";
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
import {
  formatCount,
  formatTimestamp,
  getActivityCategoryMeta,
  humanizeCode,
  sanitizeActivityItem,
} from "@/lib/dashboard/format";
import type {
  ActivityCategory,
  ActivityFeedResponse,
  DashboardSectionState,
} from "@/types/metrics";

export interface ActivityFeedSectionProps {
  state: DashboardSectionState<ActivityFeedResponse>;
  category: ActivityCategory;
  page: number;
  onCategoryChange: (category: ActivityCategory) => void;
  onPageChange: (page: number) => void;
  onRetry: () => void;
}

const CATEGORY_FILTERS: readonly { value: ActivityCategory; label: string }[] =
  [
    { value: "all", label: "All" },
    { value: "ndr", label: "NDR" },
    { value: "action", label: "Actions" },
    { value: "handoff", label: "Handoff" },
    { value: "opt_out", label: "Opt-out" },
    { value: "operator", label: "Operator" },
  ] as const;

export function ActivityFeedSection({
  state,
  category,
  page,
  onCategoryChange,
  onPageChange,
  onRetry,
}: ActivityFeedSectionProps) {
  const safeItems = (state.data?.items ?? []).map(sanitizeActivityItem);
  const pagination = state.data?.pagination;
  const totalPages = pagination
    ? Math.max(1, Math.ceil(pagination.total / pagination.per_page))
    : 1;

  return (
    <Card className={state.status === "loading" && state.data ? "opacity-70 transition-opacity" : undefined}>
      <CardHeader className="gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="space-y-1">
          <CardTitle className="text-base">Recent Operational Activity</CardTitle>
          <CardDescription className="text-xs">
            Allowlisted, PII-free live events using static server templates
            (independent of reporting date filter).
          </CardDescription>
        </div>

        <div
          role="group"
          aria-label="Filter activity by category"
          className="flex flex-wrap gap-1.5"
        >
          {CATEGORY_FILTERS.map((opt) => (
            <Button
              key={opt.value}
              size="sm"
              variant={category === opt.value ? "default" : "outline"}
              onClick={() => onCategoryChange(opt.value)}
              aria-pressed={category === opt.value}
              className="h-7 px-2.5 text-xs"
            >
              {opt.label}
            </Button>
          ))}
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        {state.status === "loading" && !state.data ? (
          <div className="space-y-2.5" aria-busy="true">
            {Array.from({ length: 5 }).map((_, i) => (
              <Skeleton key={i} className="h-10 w-full" />
            ))}
          </div>
        ) : state.status === "error" ? (
          <SectionError
            title="Could not load recent activity"
            message={state.error ?? "Please retry loading the activity feed."}
            onRetry={onRetry}
          />
        ) : safeItems.length === 0 ? (
          <EmptyState
            icon={<Activity className="h-5 w-5" />}
            title="No recovery activity yet"
            description="No allowlisted live events match the selected category filter."
            className="py-10"
          />
        ) : (
          <>
            {/* Desktop semantic table */}
            <div className="hidden overflow-x-auto md:block">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-border text-[11px] uppercase tracking-wide text-muted-foreground">
                    <th className="py-2 pr-4 font-medium">Time</th>
                    <th className="py-2 pr-4 font-medium">Category</th>
                    <th className="py-2 pr-4 font-medium">Event</th>
                    <th className="py-2 pr-4 font-medium">Reference</th>
                    <th className="py-2 font-medium">Actor</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {safeItems.map((item) => {
                    const meta = getActivityCategoryMeta(item.category);
                    return (
                      <tr key={item.id}>
                        <td className="whitespace-nowrap py-2.5 pr-4 text-muted-foreground tabular-nums">
                          {formatTimestamp(item.occurred_at)}
                        </td>
                        <td className="py-2.5 pr-4">
                          <Badge variant={meta.variant}>{meta.label}</Badge>
                        </td>
                        <td className="py-2.5 pr-4 text-foreground">
                          <p className="font-medium">{item.summary}</p>
                          <p className="text-[11px] text-muted-foreground">
                            {humanizeCode(item.event_type)}
                          </p>
                        </td>
                        <td className="max-w-[180px] truncate py-2.5 pr-4 font-mono text-[11px] text-muted-foreground">
                          {item.entity_ref}
                        </td>
                        <td className="whitespace-nowrap py-2.5 text-muted-foreground">
                          {humanizeCode(item.actor_type)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            {/* Mobile stacked cards (zero viewport overflow) */}
            <ul className="space-y-2.5 md:hidden">
              {safeItems.map((item) => {
                const meta = getActivityCategoryMeta(item.category);
                return (
                  <li
                    key={item.id}
                    className="space-y-1.5 rounded-md border border-border bg-background p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <Badge variant={meta.variant}>{meta.label}</Badge>
                      <span className="text-[11px] text-muted-foreground tabular-nums">
                        {formatTimestamp(item.occurred_at)}
                      </span>
                    </div>
                    <p className="font-medium text-foreground">{item.summary}</p>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                      <span className="max-w-[200px] truncate font-mono">
                        {item.entity_ref}
                      </span>
                      <span>{humanizeCode(item.actor_type)}</span>
                    </div>
                  </li>
                );
              })}
            </ul>
          </>
        )}

        {pagination && pagination.total > 0 ? (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-xs text-muted-foreground">
            <span className="tabular-nums">
              Page <strong className="text-foreground">{pagination.page}</strong>{" "}
              of <strong className="text-foreground">{totalPages}</strong> ·{" "}
              {formatCount(pagination.total)} events
            </span>
            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={page <= 1}
                onClick={() => onPageChange(Math.max(1, page - 1))}
              >
                <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                Previous
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={!pagination.has_next}
                onClick={() => onPageChange(page + 1)}
              >
                Next
                <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
              </Button>
            </div>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
