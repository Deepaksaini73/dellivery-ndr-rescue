"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ChevronLeft,
  ChevronRight,
  PackageX,
  RefreshCw,
  Search,
  X,
} from "lucide-react";

import { SectionError } from "@/components/dashboard/section-error";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { InlineLoadingBar } from "@/components/ui/loading-bar";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/errors";
import { fetchShipments } from "@/lib/api/shipments";
import {
  formatCount,
  formatLanguageLabel,
  formatTimestamp,
  humanizeCode,
  isLatestRequest,
} from "@/lib/dashboard/format";
import {
  buildShipmentListSearchParams,
  formatCodAmount,
  parseShipmentListParams,
  PAYMENT_MODE_OPTIONS,
} from "@/lib/operations/format";
import type { ShipmentListResponse } from "@/types/shipments";

const PER_PAGE = 20;

export function ShipmentsListView() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const parsed = useMemo(
    () => parseShipmentListParams(new URLSearchParams(searchParams.toString())),
    [searchParams],
  );

  const [searchDraft, setSearchDraft] = useState(parsed.search);
  const [reasonDraft, setReasonDraft] = useState(parsed.reasonCode);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [data, setData] = useState<ShipmentListResponse | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const reqIdRef = useRef(0);

  useEffect(() => {
    setSearchDraft(parsed.search);
    setReasonDraft(parsed.reasonCode);
  }, [parsed.search, parsed.reasonCode]);

  const navigateWith = useCallback(
    (next: {
      page?: number;
      search?: string;
      reasonCode?: string;
      paymentMode?: string;
    }) => {
      const qs = buildShipmentListSearchParams({
        page: next.page ?? parsed.page,
        search: next.search ?? parsed.search,
        reasonCode: next.reasonCode ?? parsed.reasonCode,
        paymentMode: next.paymentMode ?? parsed.paymentMode,
      });
      router.replace(`/shipments${qs}`, { scroll: false });
    },
    [parsed, router],
  );

  const loadData = useCallback(
    async (signal?: AbortSignal) => {
      const id = ++reqIdRef.current;
      setLoading(true);
      setError(null);
      setErrorStatus(null);
      try {
        const res = await fetchShipments(
          {
            page: parsed.page,
            perPage: PER_PAGE,
            search: parsed.search,
            reasonCode: parsed.reasonCode,
            paymentMode: parsed.paymentMode,
          },
          { signal },
        );
        if (!isLatestRequest(id, reqIdRef.current)) return;
        setData(res);
      } catch (err) {
        if (err instanceof ApiError && err.kind === "aborted") return;
        if (!isLatestRequest(id, reqIdRef.current)) return;
        setData(null);
        setErrorStatus(err instanceof ApiError ? (err.status ?? null) : null);
        setError(
          err instanceof ApiError
            ? err.status === 403
              ? "You do not have permission to view shipments for this tenant."
              : err.message
            : "Unable to load shipments right now.",
        );
      } finally {
        if (isLatestRequest(id, reqIdRef.current)) {
          setLoading(false);
        }
      }
    },
    [parsed.page, parsed.search, parsed.reasonCode, parsed.paymentMode],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadData(controller.signal);
    return () => controller.abort();
  }, [loadData, refreshTick]);

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    navigateWith({
      page: 1,
      search: searchDraft,
      reasonCode: reasonDraft,
    });
  };

  const handleResetFilters = () => {
    setSearchDraft("");
    setReasonDraft("");
    router.replace("/shipments", { scroll: false });
  };

  const hasFilters = Boolean(
    parsed.search || parsed.reasonCode || parsed.paymentMode,
  );
  const pagination = data?.pagination;
  const totalPages = pagination
    ? Math.max(1, Math.ceil(pagination.total / pagination.per_page))
    : 1;

  return (
    <div className="space-y-5">
      <header className="flex flex-col gap-3 border-b border-border pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="outline">Read-only</Badge>
            <Badge variant="outline">Live traffic only</Badge>
          </div>
          <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
            NDR Shipments
          </h1>
          <p className="max-w-2xl text-sm text-muted-foreground">
            Tenant-scoped live shipments ordered by most recently updated. Shows
            latest NDR snapshot only (not complete historical NDR list).
          </p>
        </div>

        <Button
          variant="outline"
          size="sm"
          onClick={() => setRefreshTick((n) => n + 1)}
          disabled={loading}
          className="w-fit"
        >
          <RefreshCw
            className={loading ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
            aria-hidden="true"
          />
          Refresh
        </Button>
      </header>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Search &amp; Filters</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <form
            onSubmit={handleSearchSubmit}
            className="grid gap-3 md:grid-cols-[1fr_1fr_auto_auto]"
          >
            <div className="space-y-1">
              <label
                htmlFor="shipment-search"
                className="text-xs font-medium text-muted-foreground"
              >
                AWB search
              </label>
              <div className="relative">
                <Search
                  className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground"
                  aria-hidden="true"
                />
                <Input
                  id="shipment-search"
                  value={searchDraft}
                  onChange={(e) => setSearchDraft(e.target.value)}
                  placeholder="Enter AWB..."
                  maxLength={64}
                  className="pl-8"
                />
              </div>
            </div>

            <div className="space-y-1">
              <label
                htmlFor="shipment-reason"
                className="text-xs font-medium text-muted-foreground"
              >
                Reason code (exact)
              </label>
              <Input
                id="shipment-reason"
                value={reasonDraft}
                onChange={(e) => setReasonDraft(e.target.value)}
                placeholder="e.g. ADDRESS_ISSUE"
                maxLength={64}
              />
            </div>

            <div className="space-y-1">
              <label
                htmlFor="shipment-payment"
                className="text-xs font-medium text-muted-foreground"
              >
                Payment mode
              </label>
              <select
                id="shipment-payment"
                value={parsed.paymentMode}
                onChange={(e) =>
                  navigateWith({ page: 1, paymentMode: e.target.value })
                }
                className="flex h-9 w-full rounded-md border border-border-strong bg-surface px-3 py-1 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <option value="">All modes</option>
                {PAYMENT_MODE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex items-end gap-2">
              <Button type="submit" size="md">
                Apply
              </Button>
              {hasFilters ? (
                <Button
                  type="button"
                  variant="outline"
                  size="md"
                  onClick={handleResetFilters}
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                  Clear
                </Button>
              ) : null}
            </div>
          </form>

          {hasFilters ? (
            <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
              <span>Active filters:</span>
              {parsed.search ? (
                <Badge variant="secondary">AWB: {parsed.search}</Badge>
              ) : null}
              {parsed.reasonCode ? (
                <Badge variant="secondary">Reason: {parsed.reasonCode}</Badge>
              ) : null}
              {parsed.paymentMode ? (
                <Badge variant="secondary">
                  Payment: {parsed.paymentMode}
                </Badge>
              ) : null}
            </div>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="pt-5">
          <InlineLoadingBar loading={loading && Boolean(data)} label="Filtering shipments…" />
          {loading && !data ? (
            <div className="space-y-2.5" aria-busy="true">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="h-12 w-full" />
              ))}
            </div>
          ) : error ? (
            <SectionError
              title={
                errorStatus === 403
                  ? "Access denied"
                  : "Could not load shipments"
              }
              message={error}
              onRetry={() => setRefreshTick((n) => n + 1)}
            />
          ) : !data || data.items.length === 0 ? (
            <EmptyState
              icon={<PackageX className="h-5 w-5" />}
              title={
                hasFilters
                  ? "No live shipments match your filters"
                  : "No live shipments in this tenant yet"
              }
              description={
                hasFilters
                  ? "No live shipments in your tenant matched your AWB, reason code, or payment mode filters. Note: /chat evaluation sessions are isolated in a separate eval tenant and excluded from live traffic."
                  : "Ingested live NDR shipments for your tenant will appear here. Customer /chat sessions run in an isolated eval tenant so test runs never mix into live pilot metrics."
              }
              action={
                hasFilters ? (
                  <Button variant="outline" size="sm" onClick={handleResetFilters}>
                    Reset filters
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <div className={loading ? "space-y-4 opacity-70 transition-opacity" : "space-y-4"}>
              {/* Desktop table */}
              <div className="hidden overflow-x-auto md:block">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b border-border text-[11px] uppercase tracking-wide text-muted-foreground">
                      <th className="py-2 pr-4 font-medium">AWB / Brand</th>
                      <th className="py-2 pr-4 font-medium">Payment / COD</th>
                      <th className="py-2 pr-4 font-medium">Location</th>
                      <th className="py-2 pr-4 font-medium">Language</th>
                      <th className="py-2 pr-4 font-medium">Latest NDR</th>
                      <th className="py-2 font-medium">Attempted</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {data.items.map((ship) => (
                      <tr key={ship.id} className="hover:bg-muted/40">
                        <td className="py-3 pr-4">
                          <Link
                            href={`/shipments/${encodeURIComponent(ship.awb)}`}
                            className="font-mono text-xs font-semibold text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
                          >
                            {ship.awb}
                          </Link>
                          <p className="text-[11px] text-muted-foreground">
                            {ship.brand_name}
                          </p>
                        </td>
                        <td className="py-3 pr-4 tabular-nums">
                          <Badge variant="outline">{ship.payment_mode}</Badge>
                          <p className="mt-1 text-[11px] text-muted-foreground">
                            {formatCodAmount(ship.cod_amount_inr)}
                          </p>
                        </td>
                        <td className="py-3 pr-4 text-muted-foreground">
                          <p className="text-foreground">{ship.city ?? "—"}</p>
                          <p className="font-mono text-[11px]">
                            {ship.pincode_masked ?? "—"}
                          </p>
                        </td>
                        <td className="py-3 pr-4 text-foreground">
                          {ship.preferred_language
                            ? formatLanguageLabel(ship.preferred_language)
                            : "Unknown"}
                        </td>
                        <td className="py-3 pr-4">
                          {ship.latest_ndr ? (
                            <div className="space-y-0.5">
                              <p className="font-medium text-foreground">
                                {humanizeCode(ship.latest_ndr.reason_code)}
                              </p>
                              <p className="text-[11px] text-muted-foreground">
                                Attempt #{ship.latest_ndr.attempt_no} ·{" "}
                                {ship.latest_ndr.source}
                              </p>
                            </div>
                          ) : (
                            <span className="text-muted-foreground">No NDR</span>
                          )}
                        </td>
                        <td className="whitespace-nowrap py-3 text-muted-foreground tabular-nums">
                          {ship.latest_ndr
                            ? formatTimestamp(ship.latest_ndr.attempted_at)
                            : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {/* Mobile cards */}
              <ul className="space-y-2.5 md:hidden">
                {data.items.map((ship) => (
                  <li key={ship.id}>
                    <Link
                      href={`/shipments/${encodeURIComponent(ship.awb)}`}
                      className="block space-y-2 rounded-md border border-border bg-background p-3.5 text-xs transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <p className="truncate font-mono font-semibold text-primary">
                            {ship.awb}
                          </p>
                          <p className="text-[11px] text-muted-foreground">
                            {ship.brand_name}
                          </p>
                        </div>
                        <Badge variant="outline">
                          {ship.payment_mode} ·{" "}
                          {formatCodAmount(ship.cod_amount_inr)}
                        </Badge>
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                        <span>
                          {ship.latest_ndr
                            ? `${humanizeCode(ship.latest_ndr.reason_code)} (Attempt #${ship.latest_ndr.attempt_no})`
                            : "No NDR recorded"}
                        </span>
                        <span className="tabular-nums">
                          {ship.latest_ndr
                            ? formatTimestamp(ship.latest_ndr.attempted_at)
                            : "—"}
                        </span>
                      </div>
                      <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                        <span>
                          {ship.city ?? "—"} {ship.pincode_masked ?? ""}
                        </span>
                        <span>
                          {ship.preferred_language
                            ? formatLanguageLabel(ship.preferred_language)
                            : "Unknown"}
                        </span>
                      </div>
                    </Link>
                  </li>
                ))}
              </ul>

              {pagination ? (
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-xs text-muted-foreground">
                  <span className="tabular-nums">
                    Page{" "}
                    <strong className="text-foreground">
                      {pagination.page}
                    </strong>{" "}
                    of <strong className="text-foreground">{totalPages}</strong>{" "}
                    · {formatCount(pagination.total)} shipments
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={parsed.page <= 1}
                      onClick={() =>
                        navigateWith({ page: Math.max(1, parsed.page - 1) })
                      }
                    >
                      <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                      Previous
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={!pagination.has_next}
                      onClick={() => navigateWith({ page: parsed.page + 1 })}
                    >
                      Next
                      <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                    </Button>
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
