"use client";

import { ChevronLeft, ChevronRight, MessageSquare, RefreshCw, Search, ShieldAlert, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { SectionError } from "@/components/dashboard/section-error";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { InlineLoadingBar } from "@/components/ui/loading-bar";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api/errors";
import {
  fetchEvalConversations,
  type EvalViewerListResponse,
} from "@/lib/api/ops";
import {
  formatCount,
  formatLanguageLabel,
  formatTimestamp,
  humanizeCode,
} from "@/lib/dashboard/format";
import {
  getConversationStateBadge,
  getOwnerBadge,
} from "@/lib/operations/format";
import type { ConversationOwner, ConversationStateCode } from "@/types/conversations";

const PER_PAGE = 20;

export function EvalConversationsViewer() {
  const [awbInput, setAwbInput] = useState("");
  const [activeAwb, setActiveAwb] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<EvalViewerListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadList = useCallback(
    async (awbQuery: string, targetPage: number, signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const res = await fetchEvalConversations(
          { awb: awbQuery, page: targetPage, perPage: PER_PAGE },
          { signal },
        );
        setData(res);
      } catch (err) {
        if (err instanceof ApiError && err.isAborted) return;
        setError(
          err instanceof ApiError
            ? err.status === 403
              ? "ADMIN permission (manage_operators) is required to inspect sandbox/eval sessions."
              : err.message
            : "Unable to load sandbox/eval sessions right now.",
        );
      } finally {
        setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadList(activeAwb, page, controller.signal);
    return () => controller.abort();
  }, [activeAwb, page, loadList]);

  const handleSearch = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    setPage(1);
    setActiveAwb(awbInput.trim());
  };

  const handleReset = () => {
    setAwbInput("");
    setActiveAwb("");
    setPage(1);
  };

  const pagination = data?.pagination;
  const totalPages = pagination
    ? Math.max(1, Math.ceil(pagination.total / pagination.per_page))
    : 1;

  return (
    <div className="space-y-5">
      <div className="flex items-start gap-2.5 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
        <p>
          <strong>
            Isolated <code className="font-mono">is_eval=true</code> sandbox sessions — excluded
            from all live KPIs.
          </strong>{" "}
          Read-only view for ADMIN accounts to verify <code className="font-mono">/chat</code> test
          AWBs. Strictly redacted transcripts only; TMS API keys, phones, emails, names, addresses,
          and unredacted remarks are never returned.
        </p>
      </div>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Filters</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSearch} className="grid gap-3 sm:grid-cols-[1fr_auto_auto_auto]">
            <div className="relative">
              <Search
                className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <Input
                type="text"
                value={awbInput}
                onChange={(e) => setAwbInput(e.target.value)}
                placeholder="Search AWB tested in /chat (e.g. DLVS6A55F193)"
                aria-label="Filter sandbox sessions by AWB"
                className="h-9 pl-8 text-sm"
              />
            </div>
            <Button type="submit" size="sm" className="h-9">
              Search
            </Button>
            {activeAwb ? (
              <Button type="button" variant="outline" size="sm" className="h-9" onClick={handleReset}>
                <X className="h-3.5 w-3.5" aria-hidden="true" />
                Clear
              </Button>
            ) : null}
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-9"
              disabled={loading}
              onClick={() => void loadList(activeAwb, page)}
            >
              <RefreshCw
                className={loading ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
                aria-hidden="true"
              />
              Refresh
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-2 pb-3">
          <CardTitle className="text-sm">
            Sandbox / Eval Threads{" "}
            {pagination ? (
              <span className="font-normal text-muted-foreground">
                ({formatCount(pagination.total)} total)
              </span>
            ) : null}
          </CardTitle>
        </CardHeader>
        <CardContent>
          <InlineLoadingBar loading={loading && Boolean(data)} label="Searching sandbox sessions…" />
          {error ? (
            <SectionError
              title="Could not load sandbox conversations"
              message={error}
              onRetry={() => void loadList(activeAwb, page)}
            />
          ) : loading && !data ? (
            <div className="space-y-2.5" aria-busy="true">
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
              <Skeleton className="h-12 w-full" />
            </div>
          ) : !data || data.items.length === 0 ? (
            <EmptyState
              icon={<MessageSquare className="h-5 w-5" />}
              title="No sandbox conversations found"
              description={
                activeAwb
                  ? `No isolated eval sessions match AWB "${activeAwb}".`
                  : "Start a live test conversation in /chat and it will appear here automatically."
              }
              action={
                activeAwb ? (
                  <Button variant="outline" size="sm" onClick={handleReset}>
                    Clear filter
                  </Button>
                ) : (
                  <Link href="/chat">
                    <Button variant="outline" size="sm">
                      Open Customer Chat
                    </Button>
                  </Link>
                )
              }
            />
          ) : (
            <div className="space-y-4">
              <div className={loading ? "overflow-x-auto opacity-65 transition-opacity" : "overflow-x-auto"}>
                <table className="w-full min-w-[780px] text-left text-xs">
                  <thead className="border-b border-border text-[11px] uppercase tracking-wide text-muted-foreground">
                    <tr>
                      <th className="py-2.5 pr-3 font-medium">AWB / Brand</th>
                      <th className="py-2.5 pr-3 font-medium">Reason</th>
                      <th className="py-2.5 pr-3 font-medium">State</th>
                      <th className="py-2.5 pr-3 font-medium">Owner</th>
                      <th className="py-2.5 pr-3 font-medium">Language</th>
                      <th className="py-2.5 pr-3 font-medium">Latest Action</th>
                      <th className="py-2.5 pr-3 font-medium">Msgs</th>
                      <th className="py-2.5 pr-3 font-medium">Updated (IST)</th>
                      <th className="py-2.5 text-right font-medium">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border">
                    {data.items.map((item) => {
                      const stateMeta = getConversationStateBadge(
                        item.state as ConversationStateCode,
                      );
                      const ownerMeta = getOwnerBadge(
                        item.owner as ConversationOwner,
                      );
                      return (
                        <tr key={item.id} className="hover:bg-muted/40">
                          <td className="py-3 pr-3 align-top">
                            <Link
                              href={`/conversations/eval/${encodeURIComponent(item.id)}`}
                              className="font-mono font-semibold text-foreground hover:underline"
                            >
                              {item.awb}
                            </Link>
                            <div className="mt-0.5 text-[11px] text-muted-foreground">
                              {item.brand_name ?? "—"} · {item.payment_mode}
                            </div>
                          </td>
                          <td className="max-w-[260px] py-3 pr-3 align-top">
                            <div className="font-medium text-foreground">
                              {humanizeCode(item.ndr_reason_code)} (Attempt {item.attempt_no})
                            </div>
                          </td>
                          <td className="py-3 pr-3 align-top">
                            <Badge variant={stateMeta.variant}>{stateMeta.label}</Badge>
                          </td>
                          <td className="py-3 pr-3 align-top">
                            <Badge variant={ownerMeta.variant}>{ownerMeta.label}</Badge>
                          </td>
                          <td className="py-3 pr-3 align-top text-muted-foreground">
                            {formatLanguageLabel(item.detected_language ?? "unknown")}
                          </td>
                          <td className="py-3 pr-3 align-top">
                            {item.latest_action ? (
                              <span className="font-medium capitalize text-foreground">
                                {item.latest_action.action_type.replace(/_/g, " ")} ·{" "}
                                {item.latest_action.status}
                              </span>
                            ) : (
                              <span className="text-muted-foreground">None</span>
                            )}
                          </td>
                          <td className="py-3 pr-3 align-top tabular-nums text-foreground">
                            {item.message_count}
                          </td>
                          <td className="py-3 pr-3 align-top tabular-nums text-muted-foreground">
                            {formatTimestamp(item.updated_at)}
                          </td>
                          <td className="py-3 text-right align-top">
                            <Link href={`/conversations/eval/${encodeURIComponent(item.id)}`}>
                              <Button variant="outline" size="sm" className="h-7 px-2.5 text-xs">
                                View
                              </Button>
                            </Link>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {pagination && totalPages > 1 ? (
                <div className="flex items-center justify-between border-t border-border pt-3 text-xs text-muted-foreground">
                  <span>
                    Page {pagination.page} of {totalPages}
                  </span>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={pagination.page <= 1}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                    >
                      <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
                      Prev
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={!pagination.has_next}
                      onClick={() => setPage((p) => p + 1)}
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
