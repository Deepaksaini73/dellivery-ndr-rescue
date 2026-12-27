"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowLeft,
  MessageSquare,
  Package,
  RefreshCw,
  ShieldOff,
} from "lucide-react";

import { useAuth } from "@/components/auth/auth-provider";
import { SectionError } from "@/components/dashboard/section-error";
import { ActionSummaryCard } from "@/components/operations/action-summary-card";
import { ConversationControls } from "@/components/operations/conversation-controls";
import { ReplyComposer } from "@/components/operations/reply-composer";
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
import { fetchConversationDetail } from "@/lib/api/conversations";
import { ApiError } from "@/lib/api/errors";
import {
  formatInr,
  formatLanguageLabel,
  formatTimestamp,
  humanizeCode,
  isLatestRequest,
} from "@/lib/dashboard/format";
import {
  formatRedactedMessageText,
  getConversationStateBadge,
  getDispatchStatusBadge,
  getOwnerBadge,
  getPurposeLabel,
  getSenderLabel,
  sanitizeConversationMessage,
} from "@/lib/operations/format";
import {
  getConversationControlVisibility,
  getDispatchOutcomeExplanation,
} from "@/lib/operations/mutations";
import { cn } from "@/lib/utils";
import type { ConversationDetailResponse } from "@/types/conversations";

export interface ConversationDetailViewProps {
  conversationId: string;
}

export function ConversationDetailView({
  conversationId,
}: ConversationDetailViewProps) {
  const { can } = useAuth();
  const [detail, setDetail] = useState<ConversationDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [resolutionBanner, setResolutionBanner] = useState<
    (ResolutionBannerState & { scopeKey: string }) | null
  >(null);
  const reqIdRef = useRef(0);

  const loadDetail = useCallback(
    async (
      signal?: AbortSignal,
      options?: { preserveOnError?: boolean },
    ): Promise<boolean> => {
      const id = ++reqIdRef.current;
      if (!options?.preserveOnError) {
        setLoading(true);
        setError(null);
        setNotFound(false);
      }
      try {
        const res = await fetchConversationDetail(conversationId, { signal });
        if (!isLatestRequest(id, reqIdRef.current)) return true;
        setDetail(res);
        setError(null);
        setNotFound(false);
        return true;
      } catch (err) {
        if (err instanceof ApiError && err.kind === "aborted") return true;
        if (!isLatestRequest(id, reqIdRef.current)) return true;
        if (!options?.preserveOnError) {
          setDetail(null);
          if (err instanceof ApiError && err.status === 404) {
            setNotFound(true);
          } else {
            setError(
              err instanceof ApiError
                ? err.message
                : "Unable to load conversation details.",
            );
          }
        }
        return false;
      } finally {
        if (!options?.preserveOnError && isLatestRequest(id, reqIdRef.current)) {
          setLoading(false);
        }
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
        title="Conversation not found"
        description="This conversation does not exist in your tenant or is not visible in the live operations workspace."
        action={
          <Link href="/conversations">
            <Button variant="outline" size="sm">
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              Back to Conversations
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
          href="/conversations"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
          Back to Conversations
        </Link>
        <SectionError
          title="Could not load conversation"
          message={error}
          onRetry={() => void loadDetail()}
        />
      </div>
    );
  }

  if (!detail) {
    return null;
  }

  const stateMeta = getConversationStateBadge(detail.state_snapshot.state);
  const ownerMeta = getOwnerBadge(detail.state_snapshot.owner);
  const safeMessages = detail.messages.map(sanitizeConversationMessage);
  const isOptedOut = detail.state_snapshot.state === "OPTED_OUT";
  const needsHuman =
    detail.state_snapshot.state === "HUMAN_HANDOFF" ||
    detail.state_snapshot.owner === "HUMAN";
  const controls = getConversationControlVisibility({
    canTakeover: can("takeover"),
    canRelease: can("release_takeover"),
    canReply: can("reply"),
    owner: detail.state_snapshot.owner,
    state: detail.state_snapshot.state,
  });

  return (
    <div className="space-y-5">
      <header className="flex flex-col gap-3 border-b border-border pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-1.5">
          <nav
            aria-label="Breadcrumb"
            className="flex items-center gap-1.5 text-xs text-muted-foreground"
          >
            <Link href="/conversations" className="hover:text-foreground">
              Conversations
            </Link>
            <span>/</span>
            <span className="font-mono text-foreground">
              {detail.id.slice(0, 8)}
            </span>
          </nav>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="font-mono text-lg font-semibold tracking-tight text-foreground sm:text-xl break-all">
              {detail.id}
            </h1>
            <Badge variant={stateMeta.variant}>{stateMeta.label}</Badge>
            <Badge variant={ownerMeta.variant}>{ownerMeta.label}</Badge>
          </div>
          <p className="text-xs text-muted-foreground">
            {detail.brand_name} · NDR{" "}
            <span className="font-mono">{detail.ndr_id}</span> ·{" "}
            {humanizeCode(detail.reason_code)}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {detail.awb ? (
            <Link href={`/shipments/${encodeURIComponent(detail.awb)}`}>
              <Button variant="outline" size="sm">
                <Package className="h-3.5 w-3.5" aria-hidden="true" />
                View Shipment ({detail.awb})
              </Button>
            </Link>
          ) : (
            <Badge variant="outline">No linked shipment</Badge>
          )}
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

      {isOptedOut ? (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-lg border border-destructive/25 bg-destructive-soft px-4 py-3 text-xs text-destructive-foreground"
        >
          <ShieldOff className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <p>
            <strong>Customer opted out (STOP suppression active).</strong> No
            automated recovery outreach is permitted on this conversation.
          </p>
        </div>
      ) : needsHuman ? (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-lg border border-warning/25 bg-warning-soft px-4 py-3 text-xs text-warning-foreground"
        >
          <AlertTriangle
            className="mt-0.5 h-4 w-4 shrink-0"
            aria-hidden="true"
          />
          <p>
            <strong>Human attention / ownership active.</strong> Use the
            takeover/release controls below according to your role permissions.
          </p>
        </div>
      ) : null}

      <ConversationControls
        conversationId={detail.id}
        owner={detail.state_snapshot.owner}
        ownerVersion={detail.state_snapshot.owner_version}
        state={detail.state_snapshot.state}
        showTakeover={controls.showTakeover}
        showRelease={controls.showRelease}
        onMutated={() => loadDetail(undefined, { preserveOnError: true })}
      />

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Conversation State Snapshot</CardTitle>
          <CardDescription className="text-xs">
            Authoritative backend state refreshed after every action.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <dt className="text-[11px] text-muted-foreground">AWB</dt>
              <dd className="mt-0.5 font-mono text-foreground">
                {detail.awb || "Unavailable"}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Language</dt>
              <dd className="mt-0.5 font-medium text-foreground">
                {detail.detected_language
                  ? formatLanguageLabel(detail.detected_language)
                  : "Unknown"}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Owner Version</dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                v{detail.state_snapshot.owner_version}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">
                Reminders Sent
              </dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                {detail.state_snapshot.reminder_count} / 1
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">
                Opt-out Confirmation
              </dt>
              <dd className="mt-0.5 font-medium text-foreground">
                {humanizeCode(detail.state_snapshot.opt_out_confirmation_status)}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Started At</dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                {formatTimestamp(detail.started_at)}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">Resolved At</dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                {detail.resolved_at
                  ? formatTimestamp(detail.resolved_at)
                  : "Still open"}
              </dd>
            </div>
            <div>
              <dt className="text-[11px] text-muted-foreground">
                State Updated
              </dt>
              <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                {formatTimestamp(detail.state_snapshot.updated_at)}
              </dd>
            </div>
          </dl>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm">Message Transcript</CardTitle>
          <CardDescription className="text-xs">
            Inbound customer messages use backend-redacted text. Operator
            replies display masked transcripts while sending the intended
            message to the customer. Raw LLM metadata and internal prompts are
            never returned.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {safeMessages.length === 0 ? (
            <p className="rounded-md border border-dashed border-border bg-muted/50 px-4 py-6 text-center text-xs text-muted-foreground">
              No messages recorded in this conversation yet.
            </p>
          ) : (
            <ol className="space-y-3">
              {safeMessages.map((msg) => {
                const body = formatRedactedMessageText(msg.text);
                const dispatchBadge = getDispatchStatusBadge(
                  msg.dispatch_status,
                );
                const isSystem = msg.sender_type === "system";
                const isOutbound =
                  msg.sender_type === "ai" || msg.sender_type === "human";

                if (isSystem) {
                  return (
                    <li
                      key={msg.id}
                      className="flex flex-col items-center gap-1 text-center text-xs"
                    >
                      <div className="max-w-xl rounded-full border border-border bg-muted px-3.5 py-1.5 text-[11px] text-muted-foreground">
                        <span className="font-medium text-foreground">
                          {getSenderLabel(msg.sender_type)}:
                        </span>{" "}
                        {body.content}
                      </div>
                      <span className="text-[10px] text-muted-foreground tabular-nums">
                        {formatTimestamp(msg.created_at)} ·{" "}
                        {getPurposeLabel(msg.message_purpose)}
                      </span>
                    </li>
                  );
                }

                return (
                  <li
                    key={msg.id}
                    className={cn(
                      "flex flex-col gap-1",
                      isOutbound ? "items-end" : "items-start",
                    )}
                  >
                    <div
                      className={cn(
                        "w-full max-w-xl space-y-1.5 rounded-lg border px-3.5 py-2.5 text-xs",
                        msg.sender_type === "ai" &&
                          "border-primary/20 bg-primary/5",
                        msg.sender_type === "human" &&
                          "border-success/20 bg-success-soft/60",
                        msg.sender_type === "customer" &&
                          "border-border bg-surface",
                      )}
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-semibold text-foreground">
                          {getSenderLabel(msg.sender_type)}
                        </span>
                        <Badge variant="outline">
                          {getPurposeLabel(msg.message_purpose)}
                        </Badge>
                        {dispatchBadge ? (
                          <Badge variant={dispatchBadge.variant}>
                            {dispatchBadge.label}
                          </Badge>
                        ) : null}
                        {msg.language ? (
                          <span className="text-[10px] text-muted-foreground">
                            {formatLanguageLabel(msg.language)}
                          </span>
                        ) : null}
                      </div>
                      <p
                        className={cn(
                          "whitespace-pre-wrap break-words leading-relaxed",
                          body.isWithheld
                            ? "italic text-muted-foreground"
                            : "text-foreground",
                        )}
                      >
                        {body.content}
                      </p>
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-muted-foreground tabular-nums">
                        <span>{formatTimestamp(msg.created_at)}</span>
                        {msg.token_cost_inr !== null ? (
                          <span>AI cost {formatInr(msg.token_cost_inr)}</span>
                        ) : null}
                      </div>
                      {msg.dispatch_status &&
                      getDispatchOutcomeExplanation(msg.dispatch_status) ? (
                        <p className="text-[10px] text-muted-foreground">
                          {getDispatchOutcomeExplanation(msg.dispatch_status)}
                        </p>
                      ) : null}
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
        </CardContent>
      </Card>

      <ReplyComposer
        conversationId={detail.id}
        canSendReply={controls.canSendReply}
        disabledReason={controls.replyDisabledReason}
        onSent={() => loadDetail(undefined, { preserveOnError: true })}
      />

      <ActionSummaryCard
        action={detail.latest_action}
        title="Latest Action for Conversation"
      />

      <ManualResolutionOutcomeBanner
        banner={
          resolutionBanner?.scopeKey === conversationId
            ? resolutionBanner
            : null
        }
        onDismiss={() => setResolutionBanner(null)}
      />

      <ResolveUnknownPanel
        key={detail.latest_action?.id ?? "no-action"}
        action={detail.latest_action}
        canResolve={can("resolve_unknown")}
        onMutated={() => loadDetail(undefined, { preserveOnError: true })}
        onResolved={(result) =>
          setResolutionBanner({ ...result, scopeKey: conversationId })
        }
      />
    </div>
  );
}
