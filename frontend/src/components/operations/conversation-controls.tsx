"use client";

import { useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Hand, RotateCcw } from "lucide-react";

import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  releaseConversation,
  takeoverConversation,
} from "@/lib/api/operations-mutations";
import {
  classifyMutationError,
  executeMutationWithRefresh,
  formatReleaseOutcome,
  formatTakeoverOutcome,
  REFRESH_FAILED_WARNING,
  TAKEOVER_REASON_MAX_LEN,
  validateTakeoverReason,
} from "@/lib/operations/mutations";
import type {
  ConversationOwner,
  ConversationStateCode,
} from "@/types/conversations";

export interface ConversationControlsProps {
  conversationId: string;
  owner: ConversationOwner;
  ownerVersion: number;
  state: ConversationStateCode;
  showTakeover: boolean;
  showRelease: boolean;
  /** Returns `false` or throws if the follow-up GET refresh fails. */
  onMutated: () => Promise<boolean | void>;
}

export function ConversationControls({
  conversationId,
  owner,
  ownerVersion,
  state,
  showTakeover,
  showRelease,
  onMutated,
}: ConversationControlsProps) {
  const [dialog, setDialog] = useState<"takeover" | "release" | null>(null);
  const [reasonDraft, setReasonDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [dialogError, setDialogError] = useState<string | null>(null);

  const [banner, setBanner] = useState<{
    text: string;
    inFlightWarning?: string | null;
    refreshWarning?: string | null;
  } | null>(null);

  // Synchronous lock prevents duplicate clicks before React state commits.
  const submitLock = useRef(false);

  const closeDialog = () => {
    if (busy) return;
    setDialog(null);
    setDialogError(null);
    setReasonDraft("");
  };

  const safeConflictRefresh = async () => {
    try {
      await onMutated();
    } catch {
      // Conflict message already displayed; keep error dialog clear without crashing.
    }
  };

  const handleConfirmTakeover = async () => {
    if (submitLock.current) return;
    const validation = validateTakeoverReason(reasonDraft);
    if (!validation.valid) {
      setDialogError(validation.error);
      return;
    }

    submitLock.current = true;
    setBusy(true);
    setDialogError(null);
    setBanner(null);

    try {
      const result = await executeMutationWithRefresh({
        mutate: () =>
          takeoverConversation(conversationId, { reason: validation.trimmed }),
        refresh: () => onMutated(),
      });

      if (result.ok) {
        const outcome = formatTakeoverOutcome(result.data);
        setDialog(null);
        setReasonDraft("");
        setBanner({
          text: outcome.summary,
          inFlightWarning: outcome.inFlightWarning,
          refreshWarning: result.refreshFailed ? REFRESH_FAILED_WARNING : null,
        });
        return;
      }

      const info = classifyMutationError(result.mutationError);
      setDialogError(info.message);
      if (info.shouldRefresh) {
        await safeConflictRefresh();
      }
    } finally {
      submitLock.current = false;
      setBusy(false);
    }
  };

  const handleConfirmRelease = async () => {
    if (submitLock.current) return;
    const validation = validateTakeoverReason(reasonDraft);
    if (!validation.valid) {
      setDialogError(validation.error);
      return;
    }

    submitLock.current = true;
    setBusy(true);
    setDialogError(null);
    setBanner(null);

    try {
      const result = await executeMutationWithRefresh({
        mutate: () =>
          releaseConversation(conversationId, { reason: validation.trimmed }),
        refresh: () => onMutated(),
      });

      if (result.ok) {
        setDialog(null);
        setReasonDraft("");
        setBanner({
          text: formatReleaseOutcome(result.data),
          refreshWarning: result.refreshFailed ? REFRESH_FAILED_WARNING : null,
        });
        return;
      }

      const info = classifyMutationError(result.mutationError);
      setDialogError(info.message);
      if (info.shouldRefresh) {
        await safeConflictRefresh();
      }
    } finally {
      submitLock.current = false;
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      {showTakeover || showRelease ? (
        <div className="flex flex-wrap items-center gap-2">
          {showTakeover ? (
            <Button
              size="sm"
              onClick={() => {
                setDialogError(null);
                setReasonDraft("");
                setDialog("takeover");
              }}
              disabled={busy}
            >
              <Hand className="h-3.5 w-3.5" aria-hidden="true" />
              Take Over Conversation
            </Button>
          ) : null}
          {showRelease ? (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                setDialogError(null);
                setReasonDraft("");
                setDialog("release");
              }}
              disabled={busy}
            >
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
              Release to AI
            </Button>
          ) : null}
        </div>
      ) : null}

      {banner ? (
        <div className="space-y-2">
          <div
            role="status"
            className="flex items-start gap-2 rounded-lg border border-success/25 bg-success-soft px-3.5 py-2.5 text-xs text-success-foreground"
          >
            <CheckCircle2
              className="mt-0.5 h-4 w-4 shrink-0"
              aria-hidden="true"
            />
            <p>{banner.text}</p>
          </div>
          {banner.inFlightWarning ? (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-lg border border-warning/35 bg-warning-soft px-3.5 py-3 text-xs font-medium text-warning-foreground"
            >
              <AlertTriangle
                className="mt-0.5 h-4 w-4 shrink-0"
                aria-hidden="true"
              />
              <p>{banner.inFlightWarning}</p>
            </div>
          ) : null}
          {banner.refreshWarning ? (
            <div
              role="status"
              className="flex items-start gap-2 rounded-lg border border-warning/35 bg-warning-soft px-3.5 py-2.5 text-xs text-warning-foreground"
            >
              <AlertTriangle
                className="mt-0.5 h-4 w-4 shrink-0"
                aria-hidden="true"
              />
              <p>{banner.refreshWarning}</p>
            </div>
          ) : null}
        </div>
      ) : null}

      <ConfirmDialog
        open={dialog === "takeover"}
        title="Take over conversation?"
        description={`Current owner: ${owner} (v${ownerVersion}), state: ${state}. Taking over transfers control to HUMAN and cancels pending AI jobs and unsent queued messages. It cannot cancel an AI message already in flight to the messaging provider.`}
        confirmLabel="Confirm Takeover"
        busy={busy}
        error={dialogError}
        onConfirm={() => void handleConfirmTakeover()}
        onCancel={closeDialog}
      >
        <div className="space-y-1.5">
          <label
            htmlFor="takeover-reason"
            className="text-xs font-medium text-foreground"
          >
            Reason (optional)
          </label>
          <textarea
            id="takeover-reason"
            value={reasonDraft}
            onChange={(e) => setReasonDraft(e.target.value)}
            maxLength={TAKEOVER_REASON_MAX_LEN}
            rows={3}
            disabled={busy}
            placeholder="Brief operational reason (avoid PII)..."
            className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
          />
          <p className="text-right text-[11px] text-muted-foreground tabular-nums">
            {reasonDraft.length} / {TAKEOVER_REASON_MAX_LEN}
          </p>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={dialog === "release"}
        title="Release conversation back to AI?"
        description={`Current owner: ${owner} (v${ownerVersion}), state: ${state}. Releasing changes ownership back to AI and increments owner_version. It does NOT change the conversation state from ${state}, does NOT revive cancelled jobs or messages, and does NOT guarantee an immediate AI reply.`}
        confirmLabel="Confirm Release to AI"
        busy={busy}
        error={dialogError}
        onConfirm={() => void handleConfirmRelease()}
        onCancel={closeDialog}
      >
        <div className="space-y-1.5">
          <label
            htmlFor="release-reason"
            className="text-xs font-medium text-foreground"
          >
            Reason (optional)
          </label>
          <textarea
            id="release-reason"
            value={reasonDraft}
            onChange={(e) => setReasonDraft(e.target.value)}
            maxLength={TAKEOVER_REASON_MAX_LEN}
            rows={3}
            disabled={busy}
            placeholder="Brief operational reason (e.g. resolved, shift handover)..."
            className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
          />
          <p className="text-[10px] text-muted-foreground">
            Avoid PII — only safe category/hash metadata is stored in audit logs.
          </p>
          <p className="text-right text-[11px] text-muted-foreground tabular-nums">
            {reasonDraft.length} / {TAKEOVER_REASON_MAX_LEN}
          </p>
        </div>
      </ConfirmDialog>
    </div>
  );
}
