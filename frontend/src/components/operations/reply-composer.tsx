"use client";

import { useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldAlert,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { sendOperatorReply } from "@/lib/api/operations-mutations";
import {
  applyReplyRefreshResult,
  canStartNewReplyAfterAmbiguity,
  classifyMutationError,
  executeMutationWithRefresh,
  generateReplyIdempotencyKey,
  getDispatchOutcomeExplanation,
  INITIAL_REPLY_AMBIGUITY_STATE,
  markReplyAmbiguous,
  OPERATOR_REPLY_MAX_LEN,
  OPERATOR_REPLY_PRIVACY_WARNING,
  REFRESH_FAILED_WARNING,
  validateOperatorReplyText,
  type ReplyAmbiguityState,
} from "@/lib/operations/mutations";

export interface ReplyComposerProps {
  conversationId: string;
  canSendReply: boolean;
  disabledReason: string | null;
  /** Returns `false` or throws if the follow-up GET refresh fails. */
  onSent: () => Promise<boolean | void>;
}

export function ReplyComposer({
  conversationId,
  canSendReply,
  disabledReason,
  onSent,
}: ReplyComposerProps) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ambiguity, setAmbiguity] = useState<ReplyAmbiguityState>(
    INITIAL_REPLY_AMBIGUITY_STATE,
  );
  const [reconciledNote, setReconciledNote] = useState<string | null>(null);
  const [successNote, setSuccessNote] = useState<string | null>(null);
  const [refreshWarning, setRefreshWarning] = useState<string | null>(null);

  // Synchronous submission lock stops rapid double clicks before re-render.
  const submittingRef = useRef(false);
  // Stable per-logical-reply Idempotency-Key reused across manual retries after timeout.
  const replyKeyRef = useRef<string | null>(null);

  const trimmedLength = text.trim().length;
  const overLimit = trimmedLength > OPERATOR_REPLY_MAX_LEN;
  const isAmbiguous = ambiguity.isAmbiguous;
  const allowStartNewReply = canStartNewReplyAfterAmbiguity(ambiguity);

  const ensureIdempotencyKey = (): string => {
    if (ambiguity.isAmbiguous && ambiguity.idempotencyKey) {
      replyKeyRef.current = ambiguity.idempotencyKey;
      return ambiguity.idempotencyKey;
    }
    if (!replyKeyRef.current) {
      replyKeyRef.current = generateReplyIdempotencyKey();
    }
    return replyKeyRef.current;
  };

  const resetLogicalReply = () => {
    // Hard guard: never discard an unresolved ambiguous request before a successful refresh.
    if (!canStartNewReplyAfterAmbiguity(ambiguity) || busy) {
      return;
    }
    replyKeyRef.current = null;
    setAmbiguity(INITIAL_REPLY_AMBIGUITY_STATE);
    setReconciledNote(null);
    setError(null);
    setRefreshWarning(null);
    setText("");
  };

  const handleManualRefresh = async () => {
    if (refreshing || busy) return;
    setRefreshing(true);
    setRefreshWarning(null);
    setReconciledNote(null);

    let ok = false;
    try {
      const res = await onSent();
      ok = res !== false;
    } catch {
      ok = false;
    } finally {
      setRefreshing(false);
    }

    const next = applyReplyRefreshResult(ambiguity, ok);
    setAmbiguity(next);

    if (!ok) {
      setRefreshWarning(
        "Refreshing the latest transcript failed. Draft and idempotency key are kept locked — refresh successfully before starting a new reply.",
      );
      return;
    }

    if (next.isAmbiguous && next.reconciledByRefresh) {
      setReconciledNote(
        "Transcript refreshed. Review the messages above before deciding whether to retry this exact request (same idempotency key) or click Start New Reply. Nothing was retried automatically.",
      );
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSendReply || submittingRef.current) {
      return;
    }
    const validation = validateOperatorReplyText(text);
    if (!validation.valid) {
      setError(validation.error);
      setAmbiguity(INITIAL_REPLY_AMBIGUITY_STATE);
      return;
    }

    const idempotencyKey = ensureIdempotencyKey();

    submittingRef.current = true;
    setBusy(true);
    setError(null);
    setReconciledNote(null);
    setSuccessNote(null);
    setRefreshWarning(null);

    try {
      const outcome = await executeMutationWithRefresh({
        mutate: () =>
          sendOperatorReply(
            conversationId,
            { text: validation.trimmed },
            { idempotencyKey },
          ),
        refresh: () => {
          // Clear draft, key, and ambiguity strictly after confirmed POST success
          // (including same-key replay) BEFORE awaiting the follow-up GET refresh.
          replyKeyRef.current = null;
          setAmbiguity(INITIAL_REPLY_AMBIGUITY_STATE);
          setReconciledNote(null);
          setText("");
          return onSent();
        },
      });

      if (outcome.ok) {
        const statusCopy =
          getDispatchOutcomeExplanation(outcome.data.dispatch_status) ??
          "Request confirmed queued for dispatch (READY_TO_DISPATCH). Dispatch has not started and customer delivery is not confirmed.";
        replyKeyRef.current = null;
        setAmbiguity(INITIAL_REPLY_AMBIGUITY_STATE);
        setReconciledNote(null);
        setText("");
        setSuccessNote(statusCopy);
        setRefreshWarning(outcome.refreshFailed ? REFRESH_FAILED_WARNING : null);
        return;
      }

      const info = classifyMutationError(outcome.mutationError, { isReply: true });
      // Preserve draft & idempotency key on uncertain outcome so a manual retry replays safely.
      if (!info.preserveDraft) {
        replyKeyRef.current = null;
        setAmbiguity(INITIAL_REPLY_AMBIGUITY_STATE);
        setText("");
      } else if (info.isAmbiguous) {
        replyKeyRef.current = idempotencyKey;
        setAmbiguity(markReplyAmbiguous(idempotencyKey, text));
      } else {
        setAmbiguity(INITIAL_REPLY_AMBIGUITY_STATE);
      }
      setError(info.message);
      if (info.shouldRefresh) {
        try {
          const refreshed = await onSent();
          if (refreshed === false) {
            setRefreshWarning(REFRESH_FAILED_WARNING);
          }
        } catch {
          setRefreshWarning(REFRESH_FAILED_WARNING);
        }
      }
    } finally {
      submittingRef.current = false;
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm">Operator Reply</CardTitle>
        <CardDescription className="text-xs">
          Sends a human reply into the durable dispatch queue with a stable
          client idempotency key. Replies are never auto-retried on timeout.
          Provider acceptance does not confirm customer device delivery.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div
          role="note"
          className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning-soft px-3 py-2 text-[11px] leading-relaxed text-warning-foreground"
        >
          <ShieldAlert
            className="mt-0.5 h-3.5 w-3.5 shrink-0"
            aria-hidden="true"
          />
          <p>{OPERATOR_REPLY_PRIVACY_WARNING}</p>
        </div>

        {!canSendReply && disabledReason ? (
          <p className="rounded-md border border-dashed border-border bg-muted/60 px-3 py-3 text-xs text-muted-foreground">
            {disabledReason}
          </p>
        ) : (
          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-2.5">
            <div className="space-y-1">
              <label htmlFor="operator-reply-text" className="sr-only">
                Reply message
              </label>
              <textarea
                id="operator-reply-text"
                value={text}
                onChange={(e) => {
                  if (isAmbiguous) return;
                  setText(e.target.value);
                  // Fresh edit clears any old key bound to a non-ambiguous failed validation.
                  replyKeyRef.current = null;
                  if (error) setError(null);
                }}
                rows={3}
                disabled={busy || isAmbiguous}
                placeholder="Write a clear, policy-safe reply (avoid promises of refunds/discounts/guaranteed delivery)..."
                className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-xs leading-relaxed text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
              />
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                <span className="text-muted-foreground">
                  {isAmbiguous && !ambiguity.reconciledByRefresh
                    ? "Draft and idempotency key locked. Refresh Transcript must succeed before Start New Reply is enabled."
                    : isAmbiguous && ambiguity.reconciledByRefresh
                      ? "Transcript refreshed. Choose Retry Same Request (same key) or Start New Reply."
                      : `Trimmed length (1–${OPERATOR_REPLY_MAX_LEN} chars)`}
                </span>
                <span
                  className={
                    overLimit
                      ? "font-medium text-destructive-foreground tabular-nums"
                      : "text-muted-foreground tabular-nums"
                  }
                >
                  {trimmedLength} / {OPERATOR_REPLY_MAX_LEN}
                </span>
              </div>
            </div>

            {error ? (
              <div
                role="alert"
                className={
                  isAmbiguous
                    ? "flex items-start gap-2 rounded-md border border-warning/35 bg-warning-soft px-3 py-2 text-xs font-medium text-warning-foreground"
                    : "rounded-md border border-destructive/25 bg-destructive-soft px-3 py-2 text-xs text-destructive-foreground"
                }
              >
                {isAmbiguous ? (
                  <AlertTriangle
                    className="mt-0.5 h-3.5 w-3.5 shrink-0"
                    aria-hidden="true"
                  />
                ) : null}
                <p>{error}</p>
              </div>
            ) : null}

            {reconciledNote ? (
              <div
                role="status"
                className="flex items-start gap-2 rounded-md border border-primary/25 bg-primary/5 px-3 py-2 text-xs text-foreground"
              >
                <CheckCircle2
                  className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary"
                  aria-hidden="true"
                />
                <p>{reconciledNote}</p>
              </div>
            ) : null}

            {successNote ? (
              <div
                role="status"
                className="flex items-start gap-2 rounded-md border border-success/25 bg-success-soft px-3 py-2 text-xs text-success-foreground"
              >
                <CheckCircle2
                  className="mt-0.5 h-3.5 w-3.5 shrink-0"
                  aria-hidden="true"
                />
                <p>{successNote}</p>
              </div>
            ) : null}

            {refreshWarning ? (
              <div
                role="status"
                className="flex items-start gap-2 rounded-md border border-warning/35 bg-warning-soft px-3 py-2 text-xs text-warning-foreground"
              >
                <AlertTriangle
                  className="mt-0.5 h-3.5 w-3.5 shrink-0"
                  aria-hidden="true"
                />
                <p>{refreshWarning}</p>
              </div>
            ) : null}

            <div className="flex flex-wrap items-center justify-end gap-2">
              {isAmbiguous ? (
                <>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => void handleManualRefresh()}
                    disabled={busy || refreshing}
                  >
                    <RefreshCw
                      className={
                        refreshing ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"
                      }
                      aria-hidden="true"
                    />
                    Refresh Transcript
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={resetLogicalReply}
                    disabled={busy || !allowStartNewReply}
                    title={
                      !allowStartNewReply
                        ? "Refresh the transcript successfully before starting a new reply."
                        : undefined
                    }
                  >
                    <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                    Start New Reply
                  </Button>
                </>
              ) : null}
              <Button
                type="submit"
                size="sm"
                disabled={busy || trimmedLength === 0 || overLimit}
              >
                <Send className="h-3.5 w-3.5" aria-hidden="true" />
                {busy
                  ? "Queueing reply..."
                  : isAmbiguous
                    ? "Retry Same Request"
                    : "Queue Reply"}
              </Button>
            </div>
          </form>
        )}
      </CardContent>
    </Card>
  );
}
