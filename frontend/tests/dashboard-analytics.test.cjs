const assert = require("node:assert/strict");
const { describe, it } = require("node:test");

const { ApiClient, CSRF_HEADER_NAME } = require("../.test-dist/lib/api/client.js");
const { ApiError } = require("../.test-dist/lib/api/errors.js");
const {
  fetchActivityFeed,
  fetchBreakdownMetrics,
  fetchOverviewMetrics,
  fetchPerformanceMetrics,
  fetchTrendsMetrics,
} = require("../.test-dist/lib/api/metrics.js");
const {
  DATE_RANGE_OPTIONS,
  DEFAULT_DATE_RANGE_PRESET,
  MAX_WINDOW_DAYS,
  buildAnalyticsWindow,
  getPresetLabel,
  getWindowKey,
} = require("../.test-dist/lib/dashboard/date-range.js");
const {
  computeDistributionShare,
  formatBucketLabel,
  formatCount,
  formatCoveragePercent,
  formatInr,
  formatLanguageLabel,
  formatMinutes,
  formatPercent,
  formatTimestamp,
  formatUtcDateRange,
  getActivityCategoryMeta,
  getCostStatusDisplay,
  humanizeCode,
  isLatestRequest,
  parseDecimal,
  sanitizeActivityItem,
} = require("../.test-dist/lib/dashboard/format.js");

describe("Dashboard date-range helpers", () => {
  it("defaults to 30d and builds exact UTC half-open windows <= 90 days", () => {
    assert.equal(DEFAULT_DATE_RANGE_PRESET, "30d");
    assert.deepEqual(
      DATE_RANGE_OPTIONS.map((o) => o.value),
      ["7d", "30d", "90d"],
    );
    assert.equal(getPresetLabel("7d"), "Last 7 days");
    assert.equal(getPresetLabel("30d"), "Last 30 days");
    assert.equal(getPresetLabel("90d"), "Last 90 days");

    const now = new Date("2026-12-25T12:00:00.000Z");
    for (const [preset, expectedDays] of [
      ["7d", 7],
      ["30d", 30],
      ["90d", 90],
    ]) {
      const win = buildAnalyticsWindow(preset, now);
      const diffDays =
        (new Date(win.to_at).getTime() - new Date(win.from_at).getTime()) /
        (24 * 60 * 60 * 1000);
      assert.equal(diffDays, expectedDays);
      assert.ok(diffDays <= MAX_WINDOW_DAYS);
      assert.equal(win.to_at, "2026-12-25T12:00:00.000Z");
      assert.ok(getWindowKey(win).includes("|"));
    }
  });
});

describe("Analytics formatters & nullable semantics", () => {
  it("never renders null/undefined/NaN metrics as zero or ₹0", () => {
    assert.equal(formatCount(null), "—");
    assert.equal(formatCount(undefined), "—");
    assert.equal(formatCount(Number.NaN), "—");
    assert.equal(formatCount(0), "0");
    assert.equal(formatCount(1250), "1,250");

    assert.equal(formatPercent(null), "—");
    assert.equal(formatPercent(undefined), "—");
    assert.equal(formatPercent(0), "0.0%");
    assert.equal(formatPercent(0.6321), "63.2%");

    assert.equal(formatCoveragePercent(null), "—");
    assert.equal(formatCoveragePercent(50), "50.0%");

    assert.equal(formatMinutes(null), "—");
    assert.equal(formatMinutes(14.26), "14.3 min");

    assert.equal(parseDecimal(null), null);
    assert.equal(parseDecimal(undefined), null);
    assert.equal(parseDecimal("not-a-number"), null);
    assert.equal(parseDecimal("1.2500"), 1.25);

    assert.equal(formatInr(null), "—");
    assert.equal(formatInr(undefined), "—");
    assert.equal(formatInr("1.2500"), "₹1.25");
    assert.equal(formatInr(10), "₹10.00");
  });

  it("discloses complete, partial, and unavailable AI cost statuses accurately", () => {
    const complete = getCostStatusDisplay("complete");
    assert.equal(complete.variant, "success");
    assert.equal(complete.disclosure, null);

    const partial = getCostStatusDisplay("partial");
    assert.equal(partial.variant, "warning");
    assert.ok(partial.disclosure?.toLowerCase().includes("partial estimate"));
    assert.ok(partial.disclosure?.includes("₹0"));

    const unavailable = getCostStatusDisplay("unavailable");
    assert.equal(unavailable.variant, "outline");
    assert.ok(unavailable.disclosure?.toLowerCase().includes("unavailable"));
  });

  it("formats UTC bucket labels, ranges, timestamps, languages & shares cleanly", () => {
    assert.equal(formatBucketLabel("2026-12-18T00:00:00Z", "day"), "18 Dec");
    assert.equal(formatBucketLabel("2026-12-14T00:00:00Z", "week"), "Wk 14 Dec");
    assert.ok(
      formatUtcDateRange("2026-12-01T00:00:00Z", "2026-12-31T00:00:00Z").endsWith(
        "(UTC)",
      ),
    );
    assert.ok(formatTimestamp("2026-12-18T09:05:00Z").endsWith("IST"));
    assert.ok(formatTimestamp("2026-12-18T09:05:00Z").includes("02:35"));
    assert.equal(formatLanguageLabel("hinglish"), "Hinglish");
    assert.equal(formatLanguageLabel("unknown"), "Unknown");
    assert.equal(humanizeCode("ADDRESS_ISSUE"), "Address Issue");
    assert.equal(computeDistributionShare(1, 0), null);
    assert.equal(computeDistributionShare(2, 4), 0.5);
    assert.equal(getActivityCategoryMeta("opt_out").label, "Opt-out");
  });

  it("strips arbitrary undeclared metadata from ActivityItem objects", () => {
    const dirty = {
      id: "evt-1",
      occurred_at: "2026-12-20T10:00:00Z",
      category: "action",
      event_type: "ACTION_SUCCEEDED",
      actor_type: "system",
      entity_type: "shipment",
      entity_ref: "AWB123456",
      summary: "TMS action succeeded.",
      phone: "9876543210",
      raw_message: "Please deliver tomorrow",
      diff_summary: { secret: "DO_NOT_LEAK" },
    };
    const safe = sanitizeActivityItem(dirty);
    assert.deepEqual(Object.keys(safe).sort(), [
      "actor_type",
      "category",
      "entity_ref",
      "entity_type",
      "event_type",
      "id",
      "occurred_at",
      "summary",
    ]);
    assert.equal(JSON.stringify(safe).includes("9876543210"), false);
    assert.equal(JSON.stringify(safe).includes("DO_NOT_LEAK"), false);
  });

  it("detects stale request IDs correctly", () => {
    assert.equal(isLatestRequest(3, 3), true);
    assert.equal(isLatestRequest(2, 3), false);
  });
});

describe("Analytics API client integration", () => {
  it("requests all 5 endpoints with consistent UTC params, credentials, and no-store", async () => {
    const originalFetch = globalThis.fetch;
    const calls = [];
    globalThis.fetch = async (url, init) => {
      calls.push({ url: new URL(String(url)), init });
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      client.setCsrfToken("mem-csrf-token");
      const win = {
        from_at: "2026-11-25T12:00:00.000Z",
        to_at: "2026-12-25T12:00:00.000Z",
      };

      await Promise.all([
        fetchOverviewMetrics(win, { client }),
        fetchPerformanceMetrics(win, { client }),
        fetchTrendsMetrics(win, "week", { client }),
        fetchBreakdownMetrics(win, { client }),
        fetchActivityFeed({ page: 2, perPage: 20, category: "action" }, { client }),
      ]);

      assert.equal(calls.length, 5);
      for (const c of calls) {
        assert.equal(c.init.credentials, "include");
        assert.equal(c.init.cache, "no-store");
        // Safe GETs must never send CSRF header.
        assert.equal(new Headers(c.init.headers).get(CSRF_HEADER_NAME), null);
      }

      const byPath = new Map(calls.map((c) => [c.url.pathname, c.url.searchParams]));
      for (const path of [
        "/api/v1/metrics/overview",
        "/api/v1/metrics/performance",
        "/api/v1/metrics/trends",
        "/api/v1/metrics/breakdown",
      ]) {
        const sp = byPath.get(path);
        assert.ok(sp, `Missing call to ${path}`);
        assert.equal(sp.get("from_at"), win.from_at);
        assert.equal(sp.get("to_at"), win.to_at);
        // Never sends tenant_id from client!
        assert.equal(sp.get("tenant_id"), null);
      }
      assert.equal(byPath.get("/api/v1/metrics/trends").get("granularity"), "week");

      const actSp = byPath.get("/api/v1/metrics/activity");
      assert.equal(actSp.get("page"), "2");
      assert.equal(actSp.get("per_page"), "20");
      assert.equal(actSp.get("category"), "action");
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it("triggers unauthorized callback on 401 and surfaces safe ApiError on 500/abort", async () => {
    const originalFetch = globalThis.fetch;
    let unauthorizedCount = 0;

    globalThis.fetch = async (url, init) => {
      const s = String(url);
      if (s.includes("/overview")) {
        return new Response(
          JSON.stringify({ error: { code: "http_401", message: "Authentication required." } }),
          { status: 401, headers: { "content-type": "application/json" } },
        );
      }
      if (s.includes("/breakdown")) {
        return new Response(
          JSON.stringify({ error: { code: "internal_server_error", message: "An unexpected error occurred." } }),
          { status: 500, headers: { "content-type": "application/json" } },
        );
      }
      if (init?.signal?.aborted) {
        throw new DOMException("Aborted", "AbortError");
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    };

    try {
      const client = new ApiClient({ baseUrl: "http://localhost:8000" });
      client.setUnauthorizedHandler(() => {
        unauthorizedCount += 1;
      });
      const win = buildAnalyticsWindow("30d", new Date("2026-12-25T12:00:00.000Z"));

      await assert.rejects(() => fetchOverviewMetrics(win, { client }), ApiError);
      assert.equal(unauthorizedCount, 1);

      await assert.rejects(
        () => fetchBreakdownMetrics(win, { client }),
        (err) => {
          assert.ok(err instanceof ApiError);
          assert.equal(err.status, 500);
          return true;
        },
      );

      const controller = new AbortController();
      controller.abort();
      await assert.rejects(
        () => fetchTrendsMetrics(win, "day", { client, signal: controller.signal }),
        (err) => {
          assert.ok(err instanceof ApiError);
          assert.equal(err.kind, "aborted");
          return true;
        },
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
