import { SectionError } from "@/components/dashboard/section-error";
import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  computeDistributionShare,
  formatCount,
  formatLanguageLabel,
  formatPercent,
  humanizeCode,
} from "@/lib/dashboard/format";
import type {
  BreakdownItem,
  BreakdownResponse,
  DashboardSectionState,
} from "@/types/metrics";

export interface BreakdownSectionProps {
  state: DashboardSectionState<BreakdownResponse>;
  onRetry: () => void;
}

function DistributionCard({
  title,
  description,
  items,
  labelFormatter,
  barClass,
}: {
  title: string;
  description: string;
  items: BreakdownItem[];
  labelFormatter: (key: string) => string;
  barClass: string;
}) {
  const total = items.reduce((sum, item) => sum + item.count, 0);

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm">{title}</CardTitle>
        <CardDescription className="text-xs">{description}</CardDescription>
      </CardHeader>
      <CardContent>
        {items.length === 0 ? (
          <p className="py-6 text-center text-xs text-muted-foreground">
            No records in this period.
          </p>
        ) : (
          <ul className="space-y-3">
            {items.map((item) => {
              const share = computeDistributionShare(item.count, total);
              const widthPct = share !== null ? Math.max(2, share * 100) : 0;
              return (
                <li key={item.key} className="space-y-1">
                  <div className="flex items-baseline justify-between gap-2 text-xs">
                    <span className="truncate font-medium text-foreground">
                      {labelFormatter(item.key)}
                    </span>
                    <span className="shrink-0 text-muted-foreground tabular-nums">
                      {formatCount(item.count)} ({formatPercent(share)})
                    </span>
                  </div>
                  <div
                    className="h-2 w-full overflow-hidden rounded-full bg-surface-subtle"
                    aria-hidden="true"
                  >
                    <div
                      className={`h-full rounded-full ${barClass}`}
                      style={{ width: `${widthPct}%` }}
                    />
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

export function BreakdownSection({ state, onRetry }: BreakdownSectionProps) {
  if (state.status === "loading" && !state.data) {
    return (
      <section aria-label="Breakdowns" aria-busy="true" className="grid gap-4 lg:grid-cols-2">
        {Array.from({ length: 4 }).map((_, i) => (
          <Card key={i}>
            <CardContent className="space-y-3 p-5">
              <Skeleton className="h-4 w-40" />
              <Skeleton className="h-3 w-full" />
              <Skeleton className="h-3 w-4/5" />
              <Skeleton className="h-3 w-3/5" />
            </CardContent>
          </Card>
        ))}
      </section>
    );
  }

  if (state.status === "error") {
    return (
      <section aria-label="Breakdowns">
        <SectionError
          title="Could not load breakdown metrics"
          message={state.error ?? "Please retry loading breakdown distributions."}
          onRetry={onRetry}
        />
      </section>
    );
  }

  const data = state.data;
  if (!data) {
    return null;
  }

  return (
    <section
      aria-label="Breakdowns"
      className={state.status === "loading" ? "grid gap-4 opacity-70 transition-opacity lg:grid-cols-2" : "grid gap-4 lg:grid-cols-2"}
    >
      <DistributionCard
        title="NDR Failure Reasons"
        description="Distribution across live cohort NDR events."
        items={data.by_reason}
        labelFormatter={humanizeCode}
        barClass="bg-primary"
      />
      <DistributionCard
        title="Detected Languages"
        description="Includes explicit Unknown bucket when undetected."
        items={data.by_language}
        labelFormatter={formatLanguageLabel}
        barClass="bg-success"
      />
      <DistributionCard
        title="Conversation States"
        description="Current lifecycle state distribution for live cases."
        items={data.by_conversation_state}
        labelFormatter={humanizeCode}
        barClass="bg-warning"
      />

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Action Outcomes</CardTitle>
          <CardDescription className="text-xs">
            Current action requests by type, status, and verification state.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {data.by_action_outcome.length === 0 ? (
            <p className="py-6 text-center text-xs text-muted-foreground">
              No action requests recorded in this period.
            </p>
          ) : (
            <ul className="divide-y divide-border">
              {data.by_action_outcome.map((item) => (
                <li
                  key={`${item.action_type}-${item.status}-${String(item.verified)}`}
                  className="flex items-center justify-between gap-2 py-2.5 text-xs first:pt-0 last:pb-0"
                >
                  <div className="min-w-0 flex flex-wrap items-center gap-1.5">
                    <span className="font-medium text-foreground">
                      {humanizeCode(item.action_type)}
                    </span>
                    <Badge
                      variant={
                        item.verified
                          ? "success"
                          : item.status === "UNKNOWN"
                            ? "warning"
                            : item.status === "FAILED"
                              ? "error"
                              : "outline"
                      }
                    >
                      {humanizeCode(item.status)}
                    </Badge>
                    {item.verified ? (
                      <Badge variant="outline">Verified</Badge>
                    ) : null}
                  </div>
                  <span className="shrink-0 font-semibold text-foreground tabular-nums">
                    {formatCount(item.count)}
                  </span>
                </li>
              ))}
            </ul>
          )}

          {!data.by_shipment_status.available ? (
            <p className="rounded-md border border-border bg-muted px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
              Physical TMS shipment delivery status distribution is unavailable
              ({data.by_shipment_status.reason.replaceAll("_", " ")}).
            </p>
          ) : null}
        </CardContent>
      </Card>
    </section>
  );
}
