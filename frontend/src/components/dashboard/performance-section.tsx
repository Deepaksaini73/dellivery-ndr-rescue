import { Info } from "lucide-react";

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
  formatCount,
  formatCoveragePercent,
  formatInr,
  formatMinutes,
  formatPercent,
  getCostStatusDisplay,
} from "@/lib/dashboard/format";
import type {
  DashboardSectionState,
  PerformanceMetricsResponse,
  RatioMetric,
} from "@/types/metrics";

export interface PerformanceSectionProps {
  state: DashboardSectionState<PerformanceMetricsResponse>;
  onRetry: () => void;
}

function RatioCard({
  label,
  metric,
  note,
}: {
  label: string;
  metric: RatioMetric;
  note: string;
}) {
  return (
    <Card>
      <CardContent className="p-5">
        <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
          {label}
        </p>
        <p className="mt-2 text-2xl font-semibold tracking-tight text-foreground tabular-nums">
          {formatPercent(metric.value)}
        </p>
        <p className="mt-1 text-xs font-medium text-muted-foreground tabular-nums">
          {metric.denominator > 0
            ? `${formatCount(metric.numerator)} / ${formatCount(metric.denominator)}`
            : "No eligible records"}
        </p>
        <p className="mt-1.5 text-xs leading-relaxed text-muted-foreground">
          {note}
        </p>
      </CardContent>
    </Card>
  );
}

export function PerformanceSection({
  state,
  onRetry,
}: PerformanceSectionProps) {
  if (state.status === "loading" && !state.data) {
    return (
      <section aria-label="Operational performance" aria-busy="true" className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Card key={i}>
              <CardContent className="space-y-3 p-5">
                <Skeleton className="h-4 w-32" />
                <Skeleton className="h-8 w-20" />
                <Skeleton className="h-3 w-44" />
              </CardContent>
            </Card>
          ))}
        </div>
        <div className="grid gap-4 lg:grid-cols-2">
          <Skeleton className="h-36 rounded-lg" />
          <Skeleton className="h-36 rounded-lg" />
        </div>
      </section>
    );
  }

  if (state.status === "error") {
    return (
      <section aria-label="Operational performance">
        <SectionError
          title="Could not load performance metrics"
          message={state.error ?? "Please retry loading performance metrics."}
          onRetry={onRetry}
        />
      </section>
    );
  }

  const data = state.data;
  if (!data) {
    return null;
  }

  const costMeta = getCostStatusDisplay(data.ai_cost.status);

  return (
    <section
      aria-label="Operational performance"
      className={state.status === "loading" ? "space-y-4 opacity-70 transition-opacity" : "space-y-4"}
    >
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <RatioCard
          label="Verified Recovery Action Rate (terminal)"
          metric={data.verified_recovery_action_rate_terminal}
          note="Verified TMS recovery instructions within terminal cases — not physical doorstep delivery."
        />
        <RatioCard
          label="Reattempt Action Success Rate"
          metric={data.reattempt_action_success_rate}
          note="Completed reattempt writes excluding UNKNOWN outcomes."
        />
        <RatioCard
          label="Contact Rate"
          metric={data.contact_rate}
          note="Distinct NDRs with dispatched AI/HUMAN recovery outreach (excl. opt-out confirmation & system notices)."
        />
        <RatioCard
          label="Response Rate"
          metric={data.response_rate}
          note="Inbound customer messages strictly after first eligible AI/HUMAN dispatch."
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm">Latency &amp; Resolution</CardTitle>
            <CardDescription className="text-xs">
              Dispatch initiation measures backend send start, not customer
              receipt or doorstep delivery.
            </CardDescription>
          </CardHeader>
          <CardContent className="grid gap-4 sm:grid-cols-2">
            <div>
              <p className="text-xs text-muted-foreground">
                Avg. time to dispatch initiation
              </p>
              <p className="mt-1 text-xl font-semibold text-foreground tabular-nums">
                {formatMinutes(data.avg_time_to_dispatch_initiation_minutes)}
              </p>
              <p className="mt-0.5 text-[11px] text-muted-foreground">
                {data.avg_time_to_dispatch_initiation_minutes === null
                  ? "No eligible dispatched outreach with send timestamp"
                  : "NDR attempt to first dispatch_started_at"}
              </p>
            </div>
            <div>
              <p className="text-xs text-muted-foreground">
                Median chat resolution time
              </p>
              <p className="mt-1 text-xl font-semibold text-foreground tabular-nums">
                {formatMinutes(data.median_chat_resolution_minutes)}
              </p>
              <p className="mt-0.5 text-[11px] text-muted-foreground">
                {data.avg_chat_resolution_minutes === null
                  ? "No resolved chats in window"
                  : `Avg ${formatMinutes(data.avg_chat_resolution_minutes)} · chat-to-action duration`}
              </p>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-sm">AI Token Cost</CardTitle>
              <Badge variant={costMeta.variant}>{costMeta.label}</Badge>
            </div>
            <CardDescription className="text-xs">
              {data.ai_cost.scope_note}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid gap-4 sm:grid-cols-3">
              <div>
                <p className="text-xs text-muted-foreground">Total AI cost</p>
                <p className="mt-1 text-xl font-semibold text-foreground tabular-nums">
                  {formatInr(data.ai_cost.total_ai_token_cost_inr)}
                </p>
              </div>
              <div>
                <p className="text-xs text-muted-foreground">
                  Per verified recovery
                </p>
                <p className="mt-1 text-xl font-semibold text-foreground tabular-nums">
                  {formatInr(data.ai_cost.cost_per_verified_recovery_inr)}
                </p>
                <p className="mt-0.5 text-[11px] text-muted-foreground">
                  Target {formatInr(data.ai_cost.cost_target_inr)}
                </p>
              </div>
              <div>
                <p className="text-xs text-muted-foreground">Pricing coverage</p>
                <p className="mt-1 text-xl font-semibold text-foreground tabular-nums">
                  {formatCoveragePercent(data.ai_cost.pricing_coverage_pct)}
                </p>
                <p className="mt-0.5 text-[11px] text-muted-foreground tabular-nums">
                  {formatCount(data.ai_cost.priced_ai_turns)} priced ·{" "}
                  {formatCount(data.ai_cost.unpriced_ai_turns)} unpriced
                </p>
              </div>
            </div>
            {costMeta.disclosure ? (
              <p className="rounded-md border border-border bg-muted px-3 py-2 text-xs text-muted-foreground">
                {costMeta.disclosure}
              </p>
            ) : null}
          </CardContent>
        </Card>
      </div>

      {data.disclosures.length > 0 ? (
        <details className="rounded-lg border border-border bg-surface px-4 py-2.5 text-xs text-muted-foreground">
          <summary className="flex cursor-pointer items-center gap-1.5 font-medium text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded">
            <Info className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            Metric definitions &amp; disclosures ({data.disclosures.length})
          </summary>
          <ul className="mt-2 list-disc space-y-1 pl-5 leading-relaxed">
            {data.disclosures.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}
