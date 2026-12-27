"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  ChevronLeft,
  ChevronRight,
  MessageSquare,
  RefreshCw,
  X,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { SectionError } from "@/components/dashboard/section-error";
import { EvalConversationsViewer } from "@/components/operations/eval-conversations-viewer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { InlineLoadingBar } from "@/components/ui/loading-bar";
import { Skeleton } from "@/components/ui/skeleton";
import { fetchConversations } from "@/lib/api/conversations";
import { ApiError } from "@/lib/api/errors";
import { hasPermission } from "@/lib/auth/permissions";
import {
  formatCount,
  formatLanguageLabel,
  formatTimestamp,
  humanizeCode,
  isLatestRequest,
} from "@/lib/dashboard/format";
import {
  buildConversationListSearchParams,
  CONVERSATION_OWNER_OPTIONS,
  CONVERSATION_STATE_OPTIONS,
  getConversationStateBadge,
  getOwnerBadge,
  parseConversationListParams,
} from "@/lib/operations/format";
import type {
  ConversationListResponse,
  ConversationOwner,
  ConversationStateCode,
} from "@/types/conversations";

const PER_PAGE = 20;

export function ConversationsListView() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { user } = useAuth();
  const canViewEval = hasPermission(user, "manage_operators");
  const activeTab = canViewEval && searchParams.get("tab") === "eval" ? "eval" : "live";

  const parsed = useMemo(
    () =>
      parseConversationListParams(
        new URLSearchParams(searchParams.toString()),
      ),
    [searchParams],
  );

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [data, setData] = useState<ConversationListResponse | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const reqIdRef = useRef(0);

  const navigateWith = useCallback(
    (next: {
      page?: number;
      state?: ConversationStateCode | undefined;
      owner?: ConversationOwner | undefined;
      clearState?: boolean;
      clearOwner?: boolean;
    }) => {
      const qs = buildConversationListSearchParams({
        page: next.page ?? parsed.page,
        state: next.clearState ? undefined : (next.state ?? parsed.state),
        owner: next.clearOwner ? undefined : (next.owner ?? parsed.owner),
      });
      router.replace(`/conversations${qs}`, { scroll: false });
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
        const res = await fetchConversations(
          {
            page: parsed.page,
            perPage: PER_PAGE,
            state: parsed.state,
            owner: parsed.owner,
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
              ? "You do not have permission to view conversations for this tenant."
              : err.message
            : "Unable to load conversations right now.",
        );
      } finally {
        if (isLatestRequest(id, reqIdRef.current)) {
          setLoading(false);
        }
      }
    },
    [parsed.page, parsed.state, parsed.owner],
  );

  useEffect(() => {
    if (activeTab !== "live") return;
    const controller = new AbortController();
    void loadData(controller.signal);
    return () => controller.abort();
  }, [activeTab, loadData, refreshTick]);

  const handleReset = () => {
    router.replace("/conversations", { scroll: false });
  };

  const hasFilters = Boolean(parsed.state || parsed.owner);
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
            <Badge variant="outline">
              {activeTab === "eval" ? "Isolated is_eval=true" : "Live traffic only"}
            </Badge>
          </div>
          <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
            Conversations
          </h1>
          <p className="max-w-2xl text-sm text-muted-foreground">
            {activeTab === "eval"
              ? "ADMIN-only viewer for isolated /chat evaluation sessions. Excluded from all live tenant KPIs."
              : "Live customer recovery conversations ordered by start time (newest first). Open a conversation to inspect its transcript and use takeover, reply, or release controls based on your role permissions."}
          </p>
        </div>

        {activeTab === "live" ? (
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
        ) : null}
      </header>

      {canViewEval ? (
        <div
          role="tablist"
          aria-label="Conversation source"
          className="inline-flex rounded-md border border-border bg-muted p-0.5"
        >
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "live"}
            onClick={() => router.replace("/conversations", { scroll: false })}
            className={`rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              activeTab === "live"
                ? "bg-surface text-foreground shadow-sm"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            Live Conversations
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "eval"}
            onClick={() => router.replace("/conversations?tab=eval", { scroll: false })}
            className={`rounded px-3 py-1.5 text-xs font-medium transition-colors ${
              activeTab === "eval"
                ? "bg-surface text-foreground shadow-sm"
                : "text-muted-foreground hover:text-foreground"
            }`}
          >
            Sandbox / Eval Chats
          </button>
        </div>
      ) : null}

      {activeTab === "eval" ? (
        <EvalConversationsViewer />
      ) : (
        <>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Filters</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2 md:grid-cols-[1fr_1fr_auto]">
            <div className="space-y-1">
              <label
                htmlFor="conv-state"
                className="text-xs font-medium text-muted-foreground"
              >
                Conversation state
              </label>
              <select
                id="conv-state"
                value={parsed.state ?? ""}
                onChange={(e) =>
                  navigateWith({
                    page: 1,
                    state: e.target.value
                      ? (e.target.value as ConversationStateCode)
                      : undefined,
                    clearState: !e.target.value,
                  })
                }
                className="flex h-9 w-full rounded-md border border-border-strong bg-surface px-3 py-1 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <option value="">All states</option>
                {CONVERSATION_STATE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1">
              <label
                htmlFor="conv-owner"
                className="text-xs font-medium text-muted-foreground"
              >
                Owner
              </label>
              <select
                id="conv-owner"
                value={parsed.owner ?? ""}
                onChange={(e) =>
                  navigateWith({
                    page: 1,
                    owner: e.target.value
                      ? (e.target.value as ConversationOwner)
                      : undefined,
                    clearOwner: !e.target.value,
                  })
                }
                className="flex h-9 w-full rounded-md border border-border-strong bg-surface px-3 py-1 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <option value="">All owners</option>
                {CONVERSATION_OWNER_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            {hasFilters ? (
              <div className="flex items-end">
                <Button variant="outline" size="md" onClick={handleReset}>
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                  Clear
                </Button>
              </div>
            ) : null}
          </div>

          {hasFilters ? (
            <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
              <span>Active filters:</span>
              {parsed.state ? (
                <Badge variant="secondary">
                  State: {getConversationStateBadge(parsed.state).label}
                </Badge>
              ) : null}
              {parsed.owner ? (
                <Badge variant="secondary">
                  Owner: {getOwnerBadge(parsed.owner).label}
                </Badge>
              ) : null}
            </div>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardContent className="pt-5">
          <InlineLoadingBar loading={loading && Boolean(data)} label="Filtering conversations…" />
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
                  : "Could not load conversations"
              }
              message={error}
              onRetry={() => setRefreshTick((n) => n + 1)}
            />
          ) : !data || data.items.length === 0 ? (
            <EmptyState
              icon={<MessageSquare className="h-5 w-5" />}
              title={
                hasFilters
                  ? "No live conversations match your filters"
                  : "No live conversations in this tenant yet"
              }
              description={
                hasFilters
                  ? "No live conversations in your tenant matched your state or owner filters. Try resetting filters."
                  : "Live recovery conversations for your tenant will appear here. Customer /chat sessions run in an isolated eval tenant so test runs never pollute live pilot metrics."
              }
              action={
                hasFilters ? (
                  <Button variant="outline" size="sm" onClick={handleReset}>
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
                      <th className="py-2 pr-4 font-medium">Conversation / AWB</th>
                      <th className="py-2 pr-4 font-medium">Reason</th>
                      <th className="py-2 pr-4 font-medium">Language</th>
                      <th className="py-2 pr-4 font-medium">State</th>
                      <th className="py-2 pr-4 font-medium">Owner</th>
                      <th className="py-2 font-medium">Started / Resolved</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {data.items.map((conv) => {
                      const stateMeta = getConversationStateBadge(conv.state);
                      const ownerMeta = getOwnerBadge(conv.owner);
                      return (
                        <tr key={conv.id} className="hover:bg-muted/40">
                          <td className="py-3 pr-4">
                            <Link
                              href={`/conversations/${encodeURIComponent(conv.id)}`}
                              className="font-mono text-xs font-semibold text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
                            >
                              {conv.awb}
                            </Link>
                            <p className="text-[11px] text-muted-foreground">
                              {conv.brand_name} ·{" "}
                              <span className="font-mono">
                                {conv.id.slice(0, 8)}
                              </span>
                            </p>
                          </td>
                          <td className="py-3 pr-4 text-foreground">
                            {humanizeCode(conv.reason_code)}
                          </td>
                          <td className="py-3 pr-4 text-foreground">
                            {conv.detected_language
                              ? formatLanguageLabel(conv.detected_language)
                              : "Unknown"}
                          </td>
                          <td className="py-3 pr-4">
                            <Badge variant={stateMeta.variant}>
                              {stateMeta.label}
                            </Badge>
                          </td>
                          <td className="py-3 pr-4">
                            <Badge variant={ownerMeta.variant}>
                              {ownerMeta.label}
                            </Badge>
                          </td>
                          <td className="whitespace-nowrap py-3 text-muted-foreground tabular-nums">
                            <p>{formatTimestamp(conv.started_at)}</p>
                            <p className="text-[11px]">
                              {conv.resolved_at
                                ? `Resolved ${formatTimestamp(conv.resolved_at)}`
                                : "Open"}
                            </p>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {/* Mobile cards */}
              <ul className="space-y-2.5 md:hidden">
                {data.items.map((conv) => {
                  const stateMeta = getConversationStateBadge(conv.state);
                  const ownerMeta = getOwnerBadge(conv.owner);
                  return (
                    <li key={conv.id}>
                      <Link
                        href={`/conversations/${encodeURIComponent(conv.id)}`}
                        className="block space-y-2 rounded-md border border-border bg-background p-3.5 text-xs transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <p className="truncate font-mono font-semibold text-primary">
                              {conv.awb}
                            </p>
                            <p className="text-[11px] text-muted-foreground">
                              {conv.brand_name} ·{" "}
                              <span className="font-mono">
                                {conv.id.slice(0, 8)}
                              </span>
                            </p>
                          </div>
                          <Badge variant={ownerMeta.variant}>
                            {ownerMeta.label}
                          </Badge>
                        </div>
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <Badge variant={stateMeta.variant}>
                            {stateMeta.label}
                          </Badge>
                          <span className="text-[11px] text-muted-foreground">
                            {conv.detected_language
                              ? formatLanguageLabel(conv.detected_language)
                              : "Unknown"}
                          </span>
                        </div>
                        <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                          <span className="truncate">
                            {humanizeCode(conv.reason_code)}
                          </span>
                          <span className="shrink-0 tabular-nums">
                            {formatTimestamp(conv.started_at)}
                          </span>
                        </div>
                      </Link>
                    </li>
                  );
                })}
              </ul>

              {pagination ? (
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-xs text-muted-foreground">
                  <span className="tabular-nums">
                    Page{" "}
                    <strong className="text-foreground">
                      {pagination.page}
                    </strong>{" "}
                    of <strong className="text-foreground">{totalPages}</strong>{" "}
                    · {formatCount(pagination.total)} conversations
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
        </>
      )}
    </div>
  );
}
