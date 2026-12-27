"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowLeft, MessageSquare, PackageX, RefreshCw } from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { SectionError } from "@/components/dashboard/section-error";
import { ActionSummaryCard } from "@/components/operations/action-summary-card";
import {
  ManualResolutionOutcomeBanner,
  ResolveUnknownPanel,
  type ResolutionBannerState,
} from "@/components/operations/resolve-unknown-panel";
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
import { ApiError } from "@/lib/api/errors";
import {
  fetchShipmentDetail,
  fetchShipmentTimeline,
} from "@/lib/api/shipments";
import {
  formatLanguageLabel,
  formatTimestamp,
  humanizeCode,
  isLatestRequest,
} from "@/lib/dashboard/format";
import { formatCodAmount, sanitizeTimelineItem } from "@/lib/operations/format";
import type {
  ShipmentDetailResponse,
  ShipmentTimelineItem,
} from "@/types/shipments";

export interface ShipmentDetailViewProps {
  awb: string;
}

export function ShipmentDetailView({ awb }: ShipmentDetailViewProps) {
  const { can } = useAuth();
  const [detail, setDetail] = useState<ShipmentDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(true);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);

  const [timeline, setTimeline] = useState<ShipmentTimelineItem[] | null>(null);
  const [timelineLoading, setTimelineLoading] = useState(true);
  const [timelineError, setTimelineError] = useState<string | null>(null);

  const [resolutionBanner, setResolutionBanner] = useState<
    (ResolutionBannerState & { scopeKey: string }) | null
  >(null);

  const detailReqId = useRef(0);
  const timelineReqId = useRef(0);

  const loadDetail = useCallback(
    async (
      signal?: AbortSignal,
      options?: { preserveOnError?: boolean },
    ): Promise<boolean> => {
      const id = ++detailReqId.current;
      if (!options?.preserveOnError) {
        setDetailLoading(true);
        setDetailError(null);
        setNotFound(false);
      }
      try {
        const res = await fetchShipmentDetail(awb, { signal });
        if (!isLatestRequest(id, detailReqId.current)) return true;
        setDetail(res);
        setDetailError(null);
        setNotFound(false);
        return true;
      } catch (err) {
        if (err instanceof ApiError && err.kind === "aborted") return true;
        if (!isLatestRequest(id, detailReqId.current)) return true;
        if (!options?.preserveOnError) {
          setDetail(null);
          if (err instanceof ApiError && err.status === 404) {
            setNotFound(true);
          } else {
            setDetailError(
              err instanceof ApiError
                ? err.message
                : "Unable to load shipment details.",
            );
          }
        }
        return false;
      } finally {
        if (!options?.preserveOnError && isLatestRequest(id, detailReqId.current)) {
          setDetailLoading(false);
        }
      }
    },
    [awb],
  );

  const loadTimeline = useCallback(
    async (signal?: AbortSignal) => {
      const id = ++timelineReqId.current;
      setTimelineLoading(true);
      setTimelineError(null);
      try {
        const res = await fetchShipmentTimeline(awb, { signal });
        if (!isLatestRequest(id, timelineReqId.current)) return;
        setTimeline(res.map(sanitizeTimelineItem));
      } catch (err) {
        if (err instanceof ApiError && err.kind === "aborted") return;
        if (!isLatestRequest(id, timelineReqId.current)) return;
        setTimeline(null);
        setTimelineError(
          err instanceof ApiError
            ? err.message
            : "Unable to load shipment timeline.",
        );
      } finally {
        if (isLatestRequest(id, timelineReqId.current)) {
          setTimelineLoading(false);
        }
      }
    },
    [awb],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadDetail(controller.signal);
    void loadTimeline(controller.signal);
    return () => controller.abort();
  }, [loadDetail, loadTimeline]);

  const handleRefresh = () => {
    void loadDetail();
    void loadTimeline();
  };

  if (detailLoading && !detail) {
    return (
      <div className="space-y-5" aria-busy="true">
        <Skeleton className="h-14 w-full" />
        <div className="grid gap-4 lg:grid-cols-2">
          <Skeleton className="h-44 w-full" />
          <Skeleton className="h-44 w-full" />
        </div>
        <Skeleton className="h-48 w-full" />
      </div>
    );
  }

  if (notFound) {
    return (
      <EmptyState
        icon={<PackageX className="h-5 w-5" />}
        title="Shipment not found"
        description="This shipment does not exist in your tenant or is not visible in the live operations workspace."
        action={
          <Link href="/shipments">
            <Button variant="outline" size="sm">
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              Back to Shipments
            </Button>
          </Link>
        }
      />
    );
  }

  if (detailError) {
    return (
      <div className="space-y-4">
        <Link
          href="/shipments"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Shipments
        </Link>
        <SectionError
          title="Could not load shipment details"
          message={detailError}
          onRetry={handleRefresh}
        />
      </div>
    );
  }

  if (!detail) {
    return null;
  }

  return (
    <div className="space-y-5">
      <header className="flex flex-col gap-3 border-b border-border pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-1.5">
          <nav
            aria-label="Breadcrumb"
            className="flex items-center gap-1.5 text-xs text-muted-foreground"
          >
            <Link href="/shipments" className="hover:text-foreground">
              NDR Shipments
            </Link>
            <span>/</span>
            <span className="font-mono text-foreground">{detail.awb}</span>
          </nav>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-mono text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
              {detail.awb}
            </h1>
            <Badge variant="outline">{detail.brand_name}</Badge>
            {detail.latest_action?.status === "UNKNOWN" &&
            can("resolve_unknown") ? (
              <Badge variant="warning">Action review available</Badge>
            ) : (
              <Badge variant="outline">Read-only</Badge>
            )}
          </div>
          <p className="text-xs text-muted-foreground">
            Last updated {formatTimestamp(detail.updated_at)}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {detail.latest_ndr_conversation_id ? (
            <Link
              href={`/conversations/${encodeURIComponent(detail.latest_ndr_conversation_id)}`}
            >
              <Button size="sm">
                <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
                Open Latest NDR Conversation
              </Button>
            </Link>
          ) : (
            <Badge variant="outline">
              No conversation associated with latest NDR
            </Badge>
          )}
          <Button
            variant="outline"
            size="sm"
            onClick={handleRefresh}
            disabled={detailLoading || timelineLoading}
          >
            <RefreshCw
              className={
                detailLoading || timelineLoading
                  ? "h-3.5 w-3.5 animate-spin"
                  : "h-3.5 w-3.5"
              }
              aria-hidden="true"
            />
            Refresh
          </Button>
        </div>
      </header>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm">Shipment Summary</CardTitle>
            <CardDescription className="text-xs">
              Masked customer and location metadata only. Raw PII and street
              addresses are never exposed.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <dl className="grid gap-3 text-xs sm:grid-cols-2">
              <div>
                <dt className="text-[11px] text-muted-foreground">Payment Mode</dt>
                <dd className="mt-0.5 font-medium text-foreground">
                  {detail.payment_mode}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-muted-foreground">COD Amount</dt>
                <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                  {formatCodAmount(detail.cod_amount_inr)}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-muted-foreground">City</dt>
                <dd className="mt-0.5 font-medium text-foreground">
                  {detail.city ?? "Unavailable"}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-muted-foreground">
                  Masked Pincode
                </dt>
                <dd className="mt-0.5 font-mono text-foreground">
                  {detail.pincode_masked ?? "Unavailable"}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-muted-foreground">
                  Customer Phone
                </dt>
                <dd className="mt-0.5 font-mono text-foreground">
                  {detail.customer_phone_masked ?? "Unavailable"}
                </dd>
              </div>
              <div>
                <dt className="text-[11px] text-muted-foreground">
                  Preferred Language
                </dt>
                <dd className="mt-0.5 font-medium text-foreground">
                  {detail.preferred_language
                    ? formatLanguageLabel(detail.preferred_language)
                    : "Unknown"}
                </dd>
              </div>
            </dl>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-sm">Latest NDR Event</CardTitle>
            <CardDescription className="text-xs">
              Displays the most recent live NDR record only (not complete
              multi-attempt NDR history).
            </CardDescription>
          </CardHeader>
          <CardContent>
            {!detail.latest_ndr ? (
              <p className="rounded-md border border-dashed border-border bg-muted/50 px-4 py-6 text-center text-xs text-muted-foreground">
                No live NDR event recorded for this shipment.
              </p>
            ) : (
              <dl className="grid gap-3 text-xs sm:grid-cols-2">
                <div>
                  <dt className="text-[11px] text-muted-foreground">NDR ID</dt>
                  <dd className="mt-0.5 font-mono text-[11px] text-foreground break-all">
                    {detail.latest_ndr.ndr_id}
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] text-muted-foreground">Reason</dt>
                  <dd className="mt-0.5 font-medium text-foreground">
                    {humanizeCode(detail.latest_ndr.reason_code)}
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] text-muted-foreground">
                    Attempt &amp; Source
                  </dt>
                  <dd className="mt-0.5 font-medium text-foreground">
                    Attempt #{detail.latest_ndr.attempt_no} ·{" "}
                    {detail.latest_ndr.source}
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] text-muted-foreground">
                    Attempted At
                  </dt>
                  <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                    {formatTimestamp(detail.latest_ndr.attempted_at)}
                  </dd>
                </div>
                <div className="sm:col-span-2">
                  <dt className="text-[11px] text-muted-foreground">
                    Courier Remark
                  </dt>
                  <dd className="mt-0.5 text-foreground">
                    {detail.latest_ndr.courier_remark ?? "None recorded"}
                  </dd>
                </div>
              </dl>
            )}
          </CardContent>
        </Card>
      </div>

      <ActionSummaryCard action={detail.latest_action} />

      <ManualResolutionOutcomeBanner
        banner={
          resolutionBanner?.scopeKey === awb ? resolutionBanner : null
        }
        onDismiss={() => setResolutionBanner(null)}
      />

      <ResolveUnknownPanel
        key={detail.latest_action?.id ?? "no-action"}
        action={detail.latest_action}
        canResolve={can("resolve_unknown")}
        onMutated={async () => {
          const ok = await loadDetail(undefined, { preserveOnError: true });
          void loadTimeline();
          return ok;
        }}
        onResolved={(result) =>
          setResolutionBanner({ ...result, scopeKey: awb })
        }
      />

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Safe Shipment Timeline</CardTitle>
          <CardDescription className="text-xs">
            Backend-allowlisted static event descriptions only. Raw summaries
            and metadata are excluded at the API boundary.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {timelineLoading && !timeline ? (
            <div className="space-y-2.5" aria-busy="true">
              {Array.from({ length: 4 }).map((_, i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          ) : timelineError ? (
            <SectionError
              title="Could not load shipment timeline"
              message={timelineError}
              onRetry={() => void loadTimeline()}
            />
          ) : !timeline || timeline.length === 0 ? (
            <p className="rounded-md border border-dashed border-border bg-muted/50 px-4 py-6 text-center text-xs text-muted-foreground">
              No safe timeline events recorded yet.
            </p>
          ) : (
            <ol className="relative space-y-4 border-l border-border pl-5">
              {timeline.map((item) => (
                <li key={item.id} className="relative space-y-1 text-xs">
                  <span
                    className="absolute -left-[25px] top-1.5 h-2 w-2 rounded-full bg-primary"
                    aria-hidden="true"
                  />
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-foreground">
                      {item.description}
                    </span>
                    <Badge variant="outline">
                      {humanizeCode(item.event_type)}
                    </Badge>
                    <Badge variant="secondary">
                      {humanizeCode(item.actor)}
                    </Badge>
                  </div>
                  <p className="text-[11px] text-muted-foreground tabular-nums">
                    {formatTimestamp(item.created_at)}
                  </p>
                </li>
              ))}
            </ol>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
