"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Calendar, MessageSquare, RefreshCw } from "lucide-react";
import Link from "next/link";

import { ActivityFeedSection } from "@/components/dashboard/activity-feed-section";
import { BreakdownSection } from "@/components/dashboard/breakdown-section";
import { KpiCards } from "@/components/dashboard/kpi-cards";
import { PerformanceSection } from "@/components/dashboard/performance-section";
import { TrendsSection } from "@/components/dashboard/trends-section";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { InlineLoadingBar } from "@/components/ui/loading-bar";
import { ApiError } from "@/lib/api/errors";
import { appConfig } from "@/lib/config/env";
import {
  fetchActivityFeed,
  fetchBreakdownMetrics,
  fetchOverviewMetrics,
  fetchPerformanceMetrics,
  fetchTrendsMetrics,
} from "@/lib/api/metrics";
import {
  buildAnalyticsWindow,
  DATE_RANGE_OPTIONS,
  DEFAULT_DATE_RANGE_PRESET,
  getWindowKey,
} from "@/lib/dashboard/date-range";
import {
  formatTimestamp,
  formatUtcDateRange,
  isLatestRequest,
} from "@/lib/dashboard/format";
import type {
  ActivityCategory,
  ActivityFeedResponse,
  AnalyticsWindow,
  BreakdownResponse,
  DashboardSectionState,
  DateRangePreset,
  OverviewMetricsResponse,
  PerformanceMetricsResponse,
  TrendGranularity,
  TrendsResponse,
} from "@/types/metrics";

function toSafeErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    return err.message;
  }
  return "Unable to load this section right now. Please try again.";
}

function isAbortError(err: unknown): boolean {
  return err instanceof ApiError && err.kind === "aborted";
}

function makeInitialState<T>(): DashboardSectionState<T> {
  return { status: "loading", data: null, error: null, windowKey: null };
}

export function OperationsDashboard() {
  const [preset, setPreset] = useState<DateRangePreset>(
    DEFAULT_DATE_RANGE_PRESET,
  );
  const [granularity, setGranularity] = useState<TrendGranularity>("day");
  const [activityCategory, setActivityCategory] =
    useState<ActivityCategory>("all");
  const [activityPage, setActivityPage] = useState<number>(1);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  // Anchor a single shared UTC half-open window `[from_at, to_at)` per preset/refresh.
  const activeWindow = useMemo<AnalyticsWindow>(() => {
    void refreshTick;
    return buildAnalyticsWindow(preset, new Date());
  }, [preset, refreshTick]);

  const windowKey = useMemo(
    () => getWindowKey(activeWindow),
    [activeWindow],
  );

  const [lastUpdated, setLastUpdated] = useState<string | null>(null);

  const [overviewState, setOverviewState] = useState<
    DashboardSectionState<OverviewMetricsResponse>
  >(() => makeInitialState());
  const [performanceState, setPerformanceState] = useState<
    DashboardSectionState<PerformanceMetricsResponse>
  >(() => makeInitialState());
  const [trendsState, setTrendsState] = useState<
    DashboardSectionState<TrendsResponse>
  >(() => makeInitialState());
  const [breakdownState, setBreakdownState] = useState<
    DashboardSectionState<BreakdownResponse>
  >(() => makeInitialState());
  const [activityState, setActivityState] = useState<
    DashboardSectionState<ActivityFeedResponse>
  >(() => makeInitialState());

  // Monotonic request IDs guarantee stale responses never overwrite newer selections.
  const reqIds = useRef({
    overview: 0,
    performance: 0,
    trends: 0,
    breakdown: 0,
    activity: 0,
  });

  const loadOverview = useCallback(
    async (win: AnalyticsWindow, key: string, signal?: AbortSignal) => {
      const id = ++reqIds.current.overview;
      setOverviewState((prev) => ({
        status: "loading",
        data: prev.windowKey === key ? prev.data : null,
        error: null,
        windowKey: key,
      }));
      try {
        const data = await fetchOverviewMetrics(win, { signal });
        if (!isLatestRequest(id, reqIds.current.overview)) return;
        setOverviewState({
          status: "success",
          data,
          error: null,
          windowKey: key,
        });
        setLastUpdated(data.generated_at);
      } catch (err) {
        if (isAbortError(err) || !isLatestRequest(id, reqIds.current.overview)) {
          return;
        }
        setOverviewState({
          status: "error",
          data: null,
          error: toSafeErrorMessage(err),
          windowKey: key,
        });
      }
    },
    [],
  );

  const loadPerformance = useCallback(
    async (win: AnalyticsWindow, key: string, signal?: AbortSignal) => {
      const id = ++reqIds.current.performance;
      setPerformanceState((prev) => ({
        status: "loading",
        data: prev.windowKey === key ? prev.data : null,
        error: null,
        windowKey: key,
      }));
      try {
        const data = await fetchPerformanceMetrics(win, { signal });
        if (!isLatestRequest(id, reqIds.current.performance)) return;
        setPerformanceState({
          status: "success",
          data,
          error: null,
          windowKey: key,
        });
      } catch (err) {
        if (
          isAbortError(err) ||
          !isLatestRequest(id, reqIds.current.performance)
        ) {
          return;
        }
        setPerformanceState({
          status: "error",
          data: null,
          error: toSafeErrorMessage(err),
          windowKey: key,
        });
      }
    },
    [],
  );

  const loadTrends = useCallback(
    async (
      win: AnalyticsWindow,
      key: string,
      gran: TrendGranularity,
      signal?: AbortSignal,
    ) => {
      const id = ++reqIds.current.trends;
      const trendKey = `${key}|${gran}`;
      setTrendsState((prev) => ({
        status: "loading",
        data: prev.windowKey === trendKey ? prev.data : null,
        error: null,
        windowKey: trendKey,
      }));
      try {
        const data = await fetchTrendsMetrics(win, gran, { signal });
        if (!isLatestRequest(id, reqIds.current.trends)) return;
        setTrendsState({
          status: "success",
          data,
          error: null,
          windowKey: trendKey,
        });
      } catch (err) {
        if (isAbortError(err) || !isLatestRequest(id, reqIds.current.trends)) {
          return;
        }
        setTrendsState({
          status: "error",
          data: null,
          error: toSafeErrorMessage(err),
          windowKey: trendKey,
        });
      }
    },
    [],
  );

  const loadBreakdown = useCallback(
    async (win: AnalyticsWindow, key: string, signal?: AbortSignal) => {
      const id = ++reqIds.current.breakdown;
      setBreakdownState((prev) => ({
        status: "loading",
        data: prev.windowKey === key ? prev.data : null,
        error: null,
        windowKey: key,
      }));
      try {
        const data = await fetchBreakdownMetrics(win, { signal });
        if (!isLatestRequest(id, reqIds.current.breakdown)) return;
        setBreakdownState({
          status: "success",
          data,
          error: null,
          windowKey: key,
        });
      } catch (err) {
        if (
          isAbortError(err) ||
          !isLatestRequest(id, reqIds.current.breakdown)
        ) {
          return;
        }
        setBreakdownState({
          status: "error",
          data: null,
          error: toSafeErrorMessage(err),
          windowKey: key,
        });
      }
    },
    [],
  );

  const loadActivity = useCallback(
    async (cat: ActivityCategory, pg: number, signal?: AbortSignal) => {
      const id = ++reqIds.current.activity;
      const actKey = `${cat}|${pg}`;
      setActivityState((prev) => ({
        status: "loading",
        data: prev.windowKey === actKey ? prev.data : null,
        error: null,
        windowKey: actKey,
      }));
      try {
        const data = await fetchActivityFeed(
          { category: cat, page: pg, perPage: 20 },
          { signal },
        );
        if (!isLatestRequest(id, reqIds.current.activity)) return;
        setActivityState({
          status: "success",
          data,
          error: null,
          windowKey: actKey,
        });
      } catch (err) {
        if (isAbortError(err) || !isLatestRequest(id, reqIds.current.activity)) {
          return;
        }
        setActivityState({
          status: "error",
          data: null,
          error: toSafeErrorMessage(err),
          windowKey: actKey,
        });
      }
    },
    [],
  );

  // Shared window effect for overview, performance & breakdown.
  useEffect(() => {
    const controller = new AbortController();
    void loadOverview(activeWindow, windowKey, controller.signal);
    void loadPerformance(activeWindow, windowKey, controller.signal);
    void loadBreakdown(activeWindow, windowKey, controller.signal);
    return () => controller.abort();
  }, [activeWindow, windowKey, loadOverview, loadPerformance, loadBreakdown]);

  // Trends depend on the shared window plus granularity toggle.
  useEffect(() => {
    const controller = new AbortController();
    void loadTrends(activeWindow, windowKey, granularity, controller.signal);
    return () => controller.abort();
  }, [activeWindow, windowKey, granularity, loadTrends]);

  // Activity feed refreshes on category/page changes or manual dashboard refresh.
  useEffect(() => {
    const controller = new AbortController();
    void loadActivity(activityCategory, activityPage, controller.signal);
    return () => controller.abort();
  }, [activityCategory, activityPage, refreshTick, loadActivity]);

  const isAnyLoading =
    overviewState.status === "loading" ||
    performanceState.status === "loading" ||
    trendsState.status === "loading" ||
    breakdownState.status === "loading" ||
    activityState.status === "loading";

  const handleCategoryChange = (next: ActivityCategory) => {
    if (next === activityCategory) return;
    setActivityCategory(next);
    setActivityPage(1);
  };

  const handleRefresh = () => {
    setRefreshTick((n) => n + 1);
  };

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-4 border-b border-border pb-5 lg:flex-row lg:items-end lg:justify-between">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center gap-2">
            {appConfig.demoBadgeEnabled ? (
              <Badge
                variant="outline"
                className="border-amber-300 bg-amber-50 text-amber-900"
              >
                Pilot Demo Data (is_eval chats isolated)
              </Badge>
            ) : (
              <Badge variant="outline">Live traffic only</Badge>
            )}
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
              <Calendar className="h-3.5 w-3.5" aria-hidden="true" />
              {formatUtcDateRange(activeWindow.from_at, activeWindow.to_at)}
            </span>
          </div>
          <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
            Operations Dashboard
          </h1>
          <p className="max-w-2xl text-sm leading-relaxed text-muted-foreground">
            Tenant-scoped NDR recovery metrics, operational performance, trends,
            breakdowns, and allowlisted recent activity. Live{" "}
            <Link href="/chat" className="font-medium text-primary hover:underline">
              /chat
            </Link>{" "}
            sessions run in isolated <code className="rounded bg-muted px-1 py-0.5 text-[11px]">is_eval=true</code>{" "}
            tenants and never mix with these KPIs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div
            role="group"
            aria-label="Reporting date range"
            className="inline-flex rounded-md border border-border bg-muted p-0.5"
          >
            {DATE_RANGE_OPTIONS.map((opt) => (
              <Button
                key={opt.value}
                size="sm"
                variant={preset === opt.value ? "default" : "ghost"}
                onClick={() => setPreset(opt.value)}
                aria-pressed={preset === opt.value}
                className="h-7 px-2.5 text-xs"
              >
                {opt.label}
              </Button>
            ))}
          </div>

          <Button
            variant="outline"
            size="sm"
            onClick={handleRefresh}
            disabled={isAnyLoading}
            className="h-8"
          >
            <RefreshCw
              className={isAnyLoading ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
              aria-hidden="true"
            />
            Refresh
          </Button>

          <Link
            href="/chat"
            className="inline-flex h-8 items-center gap-1.5 rounded-md border border-border-strong bg-surface px-3 text-xs font-medium text-foreground transition-colors hover:bg-muted"
          >
            <MessageSquare className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
            Customer Chat
          </Link>

          {lastUpdated ? (
            <span className="w-full text-[11px] text-muted-foreground lg:w-auto lg:text-right">
              Updated {formatTimestamp(lastUpdated)}
            </span>
          ) : null}
        </div>
      </header>

      <InlineLoadingBar loading={isAnyLoading} label="Refreshing dashboard metrics…" />

      <KpiCards
        state={overviewState}
        onRetry={() => void loadOverview(activeWindow, windowKey)}
      />

      <PerformanceSection
        state={performanceState}
        onRetry={() => void loadPerformance(activeWindow, windowKey)}
      />

      <TrendsSection
        state={trendsState}
        granularity={granularity}
        onGranularityChange={setGranularity}
        onRetry={() =>
          void loadTrends(activeWindow, windowKey, granularity)
        }
      />

      <BreakdownSection
        state={breakdownState}
        onRetry={() => void loadBreakdown(activeWindow, windowKey)}
      />

      <ActivityFeedSection
        state={activityState}
        category={activityCategory}
        page={activityPage}
        onCategoryChange={handleCategoryChange}
        onPageChange={setActivityPage}
        onRetry={() => void loadActivity(activityCategory, activityPage)}
      />
    </div>
  );
}
