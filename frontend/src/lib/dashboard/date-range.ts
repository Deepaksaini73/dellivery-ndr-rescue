import type { AnalyticsWindow, DateRangePreset } from "@/types/metrics";

export const DEFAULT_DATE_RANGE_PRESET: DateRangePreset = "30d";
export const MAX_WINDOW_DAYS = 90;

export const DATE_RANGE_OPTIONS: readonly {
  value: DateRangePreset;
  label: string;
  days: number;
}[] = [
  { value: "7d", label: "Last 7 days", days: 7 },
  { value: "30d", label: "Last 30 days", days: 30 },
  { value: "90d", label: "Last 90 days", days: 90 },
] as const;

const PRESET_DAYS: Readonly<Record<DateRangePreset, number>> = {
  "7d": 7,
  "30d": 30,
  "90d": 90,
};

/**
 * Build a UTC half-open window `[from_at, to_at)` anchored cleanly to the
 * supplied UTC instant (never exceeds the backend's 90-day maximum).
 * Using exact millisecond subtraction guarantees zero DST or local-TZ drift.
 */
export function buildAnalyticsWindow(
  preset: DateRangePreset,
  now: Date = new Date(),
): AnalyticsWindow {
  const days = Math.min(PRESET_DAYS[preset], MAX_WINDOW_DAYS);
  const toMs = now.getTime();
  const fromMs = toMs - days * 24 * 60 * 60 * 1000;
  return {
    from_at: new Date(fromMs).toISOString(),
    to_at: new Date(toMs).toISOString(),
  };
}

export function getWindowKey(window: AnalyticsWindow): string {
  return `${window.from_at}|${window.to_at}`;
}

export function getPresetLabel(preset: DateRangePreset): string {
  const match = DATE_RANGE_OPTIONS.find((opt) => opt.value === preset);
  return match ? match.label : "Last 30 days";
}
