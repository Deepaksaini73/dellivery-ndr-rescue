"use client";

import { ArrowLeft, MessageSquare, RefreshCw, ShieldAlert } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { SectionError } from "@/components/dashboard/section-error";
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
  fetchEvalConversationDetail,
  type EvalViewerDetailResponse,
} from "@/lib/api/ops";
import {
  formatLanguageLabel,
  formatTimestamp,
  humanizeCode,
} from "@/lib/dashboard/format";
import {
  getConversationStateBadge,
  getOwnerBadge,
  getSenderLabel,
} from "@/lib/operations/format";
import { cn } from "@/lib/utils";
import type { ConversationOwner, ConversationStateCode, MessageSenderType } from "@/types/conversations";

export interface EvalConversationDetailViewProps {
  conversationId: string;
}

export function EvalConversationDetailView({
  conversationId,
}: EvalConversationDetailViewProps) {
  const [detail, setDetail] = useState<EvalViewerDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);

  const loadDetail = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      setNotFound(false);
      try {
        const res = await fetchEvalConversationDetail(conversationId, { signal });
        setDetail(res);
      } catch (err) {
        if (err instanceof ApiError && err.isAborted) return;
        setDetail(null);
        if (err instanceof ApiError && err.status === 404) {
          setNotFound(true);
        } else {
          setError(
            err instanceof ApiError
              ? err.status === 403
                ? "ADMIN permission (manage_operators) is required to inspect sandbox/eval sessions."
                : err.message
              : "Unable to load sandbox conversation details.",
          );
        }
      } finally {
        setLoading(false);
      }
    },
    [conversationId],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadDetail(controller.signal);
    return () => controller.abort();
  }, [loadDetail]);

  if (loading && !detail) {
    return (
      <div className="space-y-5" aria-busy="true">
        <Skeleton className="h-14 w-full" />
        <Skeleton className="h-36 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (notFound) {
    return (
      <EmptyState
        icon={<MessageSquare className="h-5 w-5" />}
        title="Sandbox conversation not found"
        description="This isolated eval session does not exist or is not marked is_eval=true."
        action={
          <Link href="/conversations?tab=eval">
            <Button variant="outline" size="sm">
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              Back to Sandbox / Eval Chats
            </Button>
          </Link>
        }
      />
    );
  }

  if (error) {
    return (
      <div className="space-y-4">
        <Link
          href="/conversations?tab=eval"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Sandbox / Eval Chats
        </Link>
        <SectionError
          title="Could not load sandbox conversation"
          message={error}
          onRetry={() => void loadDetail()}
        />
      </div>
    );
  }

  if (!detail) return null;

  const stateMeta = getConversationStateBadge(detail.state as ConversationStateCode);
  const ownerMeta = getOwnerBadge(detail.owner as ConversationOwner);

  return (
    <div className="space-y-5">
      <header className="flex flex-col gap-3 border-b border-border pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-1.5">
          <nav
            aria-label="Breadcrumb"
            className="flex items-center gap-1.5 text-xs text-muted-foreground"
          >
            <Link href="/conversations?tab=eval" className="hover:text-foreground">
              Sandbox / Eval Chats
            </Link>
            <span>/</span>
            <span className="font-mono text-foreground">{detail.awb}</span>
          </nav>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-mono text-lg font-semibold tracking-tight text-foreground sm:text-xl break-all">
              {detail.awb}
            </h1>
            <Badge variant={stateMeta.variant}>{stateMeta.label}</Badge>
            <Badge variant={ownerMeta.variant}>{ownerMeta.label}</Badge>
            <Badge variant="outline" className="border-amber-300 bg-amber-50 text-amber-900">
              is_eval=true
            </Badge>
          </div>
          <p className="break-words text-xs text-muted-foreground">
            {detail.brand_name ?? "Shipment"} · {humanizeCode(detail.ndr_reason_code)} (Attempt{" "}
            {detail.attempt_no})
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link href="/conversations?tab=eval">
            <Button variant="outline" size="sm">
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              Back to Sandbox List
            </Button>
          </Link>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void loadDetail()}
            disabled={loading}
          >
            <RefreshCw
              className={loading ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"}
              aria-hidden="true"
            />
            Refresh
          </Button>
        </div>
      </header>

      <div className="flex items-start gap-2.5 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
        <p>
          <strong>Read-only isolated sandbox session.</strong> Excluded from all live Operations
          Console KPIs. Only redacted transcript text is shown (never raw customer messages,
          phones, emails, names, addresses, courier remarks, or TMS API keys).
        </p>
      </div>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Conversation State Snapshot</CardTitle>
          <CardDescription className="text-xs">
            Verified backend snapshot for this isolated /chat test session (IST timestamps).
          </CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <dt className="text-[11px] text-muted-foreground">AWB</dt>
              <dd className="mt-0.5 font-mono text-foreground">{detail.awb}</dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Payment Mode</dt>
              <dd className="mt-0.5 font-medium text-foreground">{detail.payment_mode}</dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Language</dt>
              <dd className="mt-0.5 font-medium text-foreground">
                {formatLanguageLabel(detail.detected_language ?? "unknown")}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Location</dt>
              <dd className="mt-0.5 font-medium text-foreground">
                {detail.city ?? "Unavailable"}
                {detail.pincode_masked ? ` · ${detail.pincode_masked}` : ""}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Started At</dt>
              <dd className="mt-0.5 font-medium tabular-nums text-foreground">
                {formatTimestamp(detail.started_at)}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Last Updated</dt>
              <dd className="mt-0.5 font-medium tabular-nums text-foreground">
                {formatTimestamp(detail.updated_at)}
              </dd>
            </div>
            <div className="sm:col-span-2">
              <dt className="text-[11px] text-muted-foreground">NDR Reason</dt>
              <dd className="mt-0.5 break-words font-medium text-foreground">
                {detail.ndr_reason_code} (Attempt {detail.attempt_no})
              </dd>
            </div>
          </dl>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">TMS Action Revisions ({detail.actions.length})</CardTitle>
          <CardDescription className="text-xs">
            Real write actions submitted and verified against the sandbox TMS (payloads &amp; keys omitted).
          </CardDescription>
        </CardHeader>
        <CardContent>
          {detail.actions.length === 0 ? (
            <p className="py-4 text-xs text-muted-foreground">
              No TMS write actions have been submitted for this sandbox conversation yet.
            </p>
          ) : (
            <div className="grid gap-2.5 sm:grid-cols-2">
              {detail.actions.map((act, idx) => (
                <div
                  key={`${act.action_type}-${act.revision_no}-${idx}`}
                  className="rounded-md border border-border bg-muted/30 p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold capitalize text-foreground">
                      {act.action_type.replace(/_/g, " ")} (rev {act.revision_no})
                    </span>
                    <Badge variant="outline">{act.status}</Badge>
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                    <span>Verification: {act.verification_status}</span>
                    <span className="tabular-nums">{formatTimestamp(act.updated_at)}</span>
                  </div>
                  {act.error_code ? (
                    <p className="mt-1 font-mono text-[11px] text-destructive-foreground">
                      {act.error_code}
                    </p>
                  ) : null}
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Transcript ({detail.messages.length} messages)</CardTitle>
          <CardDescription className="text-xs">
            Messages in chronological order (IST) with PII automatically masked.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {detail.messages.length === 0 ? (
            <p className="py-6 text-center text-xs text-muted-foreground">
              No messages recorded yet.
            </p>
          ) : (
            <ol className="space-y-3">
              {detail.messages.map((msg) => {
                const isCustomer = msg.sender_type === "customer";
                const senderLabel = getSenderLabel(msg.sender_type as MessageSenderType);
                return (
                  <li
                    key={msg.id}
                    className={cn(
                      "rounded-lg border px-4 py-3 text-sm",
                      isCustomer
                        ? "border-border bg-surface"
                        : "border-primary/20 bg-primary/5",
                    )}
                  >
                    <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
                      <div className="flex items-center gap-2">
                        <Badge variant={isCustomer ? "outline" : "secondary"} className="text-[10px]">
                          {senderLabel}
                        </Badge>
                        {msg.language ? (
                          <span>{formatLanguageLabel(msg.language)}</span>
                        ) : null}
                      </div>
                      <span className="tabular-nums">{formatTimestamp(msg.created_at)}</span>
                    </div>
                    <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground">
                      {msg.text || "—"}
                    </p>
                  </li>
                );
              })}
            </ol>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
