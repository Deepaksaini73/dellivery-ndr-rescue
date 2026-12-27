import {
  CheckCircle2,
  Clock,
  HelpCircle,
  PackageX,
  RotateCcw,
  ShieldOff,
  XCircle,
} from "lucide-react";

import { SectionError } from "@/components/dashboard/section-error";
import { Card, CardContent } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { formatCount } from "@/lib/dashboard/format";
import type {
  DashboardSectionState,
  OverviewMetricsResponse,
} from "@/types/metrics";

export interface KpiCardsProps {
  state: DashboardSectionState<OverviewMetricsResponse>;
  onRetry: () => void;
}

export function KpiCards({ state, onRetry }: KpiCardsProps) {
  if (state.status === "loading" && !state.data) {
    return (
      <section aria-label="NDR overview metrics" aria-busy="true" className="space-y-3">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <Card key={i}>
              <CardContent className="space-y-3 p-5">
                <Skeleton className="h-4 w-28" />
                <Skeleton className="h-8 w-20" />
                <Skeleton className="h-3 w-40" />
              </CardContent>
            </Card>
          ))}
        </div>
        <Skeleton className="h-11 w-full rounded-lg" />
      </section>
    );
  }

  if (state.status === "error") {
    return (
      <section aria-label="NDR overview metrics">
        <SectionError
          title="Could not load KPI overview"
          message={state.error ?? "Please retry loading overview metrics."}
          onRetry={onRetry}
        />
      </section>
    );
  }

  const data = state.data;
  if (!data) {
    return null;
  }

  const primaryCards = [
    {
      label: "Total NDRs",
      value: formatCount(data.total_ndrs),
      detail: "Distinct live NDR events in window",
      icon: PackageX,
    },
    {
      label: "Open Cases",
      value: formatCount(data.open_cases),
      detail: `${formatCount(data.active_ai_cases)} active AI · ${formatCount(data.human_handoff_queue)} handoff`,
      icon: Clock,
    },
    {
      label: "Verified Recovery Actions",
      value: formatCount(data.verified_recovery_actions),
      detail: "TMS instruction verified (not doorstep delivery)",
      icon: CheckCircle2,
    },
    {
      label: "Confirmed RTOs",
      value: formatCount(data.confirmed_rtos),
      detail: "Verified RTO instructions only",
      icon: RotateCcw,
    },
  ] as const;

  const secondaryStats = [
    {
      label: "Closed cases",
      value: formatCount(data.closed_cases),
      icon: CheckCircle2,
    },
    {
      label: "Opted out (STOP)",
      value: formatCount(data.opted_out),
      icon: ShieldOff,
    },
    {
      label: "UNKNOWN actions",
      value: formatCount(data.unknown_actions),
      icon: HelpCircle,
    },
    {
      label: "Failed reattempt writes",
      value: formatCount(data.failed_reattempt_writes),
      icon: XCircle,
    },
  ] as const;

  return (
    <section
      aria-label="NDR overview metrics"
      className={state.status === "loading" ? "space-y-3 opacity-70 transition-opacity" : "space-y-3"}
    >
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {primaryCards.map((card) => {
          const Icon = card.icon;
          return (
            <Card key={card.label}>
              <CardContent className="p-5">
                <div className="flex items-start justify-between gap-2">
                  <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                    {card.label}
                  </p>
                  <Icon
                    className="h-4 w-4 shrink-0 text-muted-foreground"
                    aria-hidden="true"
                  />
                </div>
                <p className="mt-2 text-2xl font-semibold tracking-tight text-foreground tabular-nums">
                  {card.value}
                </p>
                <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                  {card.detail}
                </p>
              </CardContent>
            </Card>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border border-border bg-surface px-4 py-2.5 text-xs text-muted-foreground">
        {secondaryStats.map((stat) => {
          const Icon = stat.icon;
          return (
            <span key={stat.label} className="inline-flex items-center gap-1.5">
              <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{stat.label}:</span>
              <span className="font-semibold text-foreground tabular-nums">
                {stat.value}
              </span>
            </span>
          );
        })}
        <span className="inline-flex items-center gap-1.5 sm:ml-auto">
          <span>Physical deliveries confirmed:</span>
          <span className="font-medium text-foreground">
            {data.physical_deliveries_confirmed === null
              ? "Unavailable"
              : formatCount(data.physical_deliveries_confirmed)}
          </span>
        </span>
      </div>
    </section>
  );
}
