import type {
  ActivityItem,
  ActivityItemCategory,
  CostStatus,
  DecimalLike,
  TrendGranularity,
} from "@/types/metrics";

/** Render integer counts safely without hiding invalid/null values as zero. */
export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return new Intl.NumberFormat("en-IN").format(value);
}

/** Render ratios in [0, 1] as percentages; null strictly renders as "—". */
export function formatPercent(
  ratio: number | null | undefined,
  decimals = 1,
): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) {
    return "—";
  }
  return `${(ratio * 100).toFixed(decimals)}%`;
}

/** Render percentages already in [0, 100]; null strictly renders as "—". */
export function formatCoveragePercent(
  pct: number | null | undefined,
): string {
  if (pct === null || pct === undefined || !Number.isFinite(pct)) {
    return "—";
  }
  return `${pct.toFixed(1)}%`;
}

/** Render minutes; null strictly renders as "—". */
export function formatMinutes(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return `${value.toFixed(1)} min`;
}

/**
 * Parse Pydantic Decimal JSON payloads safely.
 * Unavailable / null values NEVER render as ₹0.
 */
export function parseDecimal(
  value: DecimalLike | null | undefined,
): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  const num = typeof value === "number" ? value : Number(value);
  return Number.isFinite(num) ? num : null;
}

export function formatInr(value: DecimalLike | null | undefined): string {
  const num = parseDecimal(value);
  if (num === null) {
    return "—";
  }
  return `₹${num.toFixed(2)}`;
}

export function formatBucketLabel(
  iso: string,
  granularity: TrendGranularity,
): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  const label = new Intl.DateTimeFormat("en-IN", {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  }).format(date);
  return granularity === "week" ? `Wk ${label}` : label;
}

export function formatUtcDateRange(fromIso: string, toIso: string): string {
  const from = new Date(fromIso);
  const to = new Date(toIso);
  if (Number.isNaN(from.getTime()) || Number.isNaN(to.getTime())) {
    return "UTC window";
  }
  const fmt = new Intl.DateTimeFormat("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
  return `${fmt.format(from)} – ${fmt.format(to)} (UTC)`;
}

export function formatTimestamp(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return (
    new Intl.DateTimeFormat("en-IN", {
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: true,
      timeZone: "Asia/Kolkata",
    }).format(date) + " IST"
  );
}

export function humanizeCode(raw: string): string {
  if (!raw || raw.trim() === "") {
    return "Unknown";
  }
  return raw
    .replaceAll("_", " ")
    .toLowerCase()
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

const LANGUAGE_LABELS: Readonly<Record<string, string>> = {
  en: "English",
  hi: "Hindi",
  hinglish: "Hinglish",
  ta: "Tamil",
  unknown: "Unknown",
};

export function formatLanguageLabel(code: string): string {
  const normalized = code.trim().toLowerCase();
  return LANGUAGE_LABELS[normalized] ?? humanizeCode(normalized);
}

export function getCostStatusDisplay(status: CostStatus): {
  label: string;
  variant: "success" | "warning" | "outline";
  disclosure: string | null;
} {
  if (status === "complete") {
    return {
      label: "Complete coverage",
      variant: "success",
      disclosure: null,
    };
  }
  if (status === "partial") {
    return {
      label: "Partial estimate",
      variant: "warning",
      disclosure:
        "Partial estimate: computed from priced AI turns only; unpriced turns are excluded and never treated as ₹0.",
    };
  }
  return {
    label: "Unavailable",
    variant: "outline",
    disclosure:
      "AI token cost is unavailable for this period because no priced AI turns were recorded.",
  };
}

const ACTIVITY_CATEGORY_META: Readonly<
  Record<
    ActivityItemCategory,
    { label: string; variant: "outline" | "default" | "warning" | "error" | "secondary" }
  >
> = {
  ndr: { label: "NDR", variant: "outline" },
  action: { label: "Action", variant: "default" },
  handoff: { label: "Handoff", variant: "warning" },
  opt_out: { label: "Opt-out", variant: "error" },
  operator: { label: "Operator", variant: "secondary" },
};

export function getActivityCategoryMeta(category: ActivityItemCategory) {
  return ACTIVITY_CATEGORY_META[category];
}

/**
 * Project an ActivityItem strictly onto its approved display fields so
 * arbitrary/unexpected backend metadata can never leak into the UI.
 */
export function sanitizeActivityItem(item: ActivityItem): ActivityItem {
  return {
    id: String(item.id),
    occurred_at: String(item.occurred_at),
    category: item.category,
    event_type: String(item.event_type),
    actor_type: String(item.actor_type),
    entity_type: item.entity_type,
    entity_ref: String(item.entity_ref),
    summary: String(item.summary),
  };
}

/**
 * Helper to determine if an async response belongs to the latest active request.
 * Prevents stale responses from overwriting newer date-range/granularity selections.
 */
export function isLatestRequest(
  requestId: number,
  currentRequestId: number,
): boolean {
  return requestId === currentRequestId;
}

/** Safe percentage share inside a complete distribution returned by the same response. */
export function computeDistributionShare(
  count: number,
  total: number,
): number | null {
  if (!Number.isFinite(count) || !Number.isFinite(total) || total <= 0) {
    return null;
  }
  return count / total;
}
