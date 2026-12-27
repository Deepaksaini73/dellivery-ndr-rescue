"use client";

import { useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Lock,
  ShieldAlert,
  X,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { resolveUnknownAction } from "@/lib/api/operations-mutations";
import { formatCount, humanizeCode } from "@/lib/dashboard/format";
import {
  getActionExecutionBadge,
  getActionVerificationBadge,
} from "@/lib/operations/format";
import {
  ACTION_REFRESH_FAILED_WARNING,
  classifyResolutionError,
  DEFAULT_RESOLUTION_REASON_CODE,
  EVIDENCE_REF_MAX_LEN,
  EVIDENCE_TYPE_MAX_LEN,
  EVIDENCE_TYPE_SUGGESTIONS,
  executeMutationWithRefresh,
  formatManualResolutionOutcome,
  getResolveUnknownVisibility,
  MANUAL_RESOLUTION_CATEGORIES,
  MANUAL_RESOLUTION_CATEGORY_META,
  MANUAL_RESOLUTION_PRIVACY_WARNING,
  REASON_CODE_MAX_LEN,
  RESOLUTION_REASON_MAX_LEN,
  validateManualResolutionInput,
  type FormattedManualResolutionOutcome,
  type ManualResolutionFieldErrors,
} from "@/lib/operations/mutations";
import { cn } from "@/lib/utils";
import type {
  ManualResolutionCategory,
  ResolveUnknownActionRequest,
} from "@/types/operations-mutations";
import type { ActionRequestSummary } from "@/types/shipments";

export interface ResolutionBannerState {
  outcome: FormattedManualResolutionOutcome;
  refreshFailed: boolean;
}

export interface ManualResolutionOutcomeBannerProps {
  banner: ResolutionBannerState | null;
  onDismiss: () => void;
}

/**
 * Persistent outcome banner rendered by parent detail views so a confirmed
 * resolution stays visible even after refreshing moves the action out of UNKNOWN.
 */
export function ManualResolutionOutcomeBanner({
  banner,
  onDismiss,
}: ManualResolutionOutcomeBannerProps) {
  if (!banner) {
    return null;
  }

  const { outcome, refreshFailed } = banner;

  return (
    <div className="space-y-2">
      <div
        role="status"
        className="flex items-start justify-between gap-3 rounded-lg border border-success/25 bg-success-soft px-4 py-3 text-xs text-success-foreground"
      >
        <div className="flex items-start gap-2.5">
          <CheckCircle2
            className="mt-0.5 h-4 w-4 shrink-0"
            aria-hidden="true"
          />
          <div className="space-y-1.5">
            <p className="font-semibold">{outcome.headline}</p>
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <span>
                Action status:{" "}
                <strong className="font-mono">{outcome.actionStatus}</strong>
              </span>
              <span aria-hidden="true">·</span>
              <span>
                Verification status:{" "}
                <strong className="font-mono">
                  {outcome.verificationStatus}
                </strong>
              </span>
              {outcome.errorCode ? (
                <>
                  <span aria-hidden="true">·</span>
                  <span>
                    Error code:{" "}
                    <strong className="font-mono">{outcome.errorCode}</strong>
                  </span>
                </>
              ) : null}
              {outcome.supersededActionId ? (
                <>
                  <span aria-hidden="true">·</span>
                  <span>
                    Superseded action:{" "}
                    <strong className="font-mono break-all">
                      {outcome.supersededActionId}
                    </strong>
                  </span>
                </>
              ) : null}
            </div>
            <p className="text-[11px] leading-relaxed">{outcome.note}</p>
          </div>
        </div>
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss resolution confirmation"
          className="rounded p-1 opacity-70 transition-opacity hover:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>

      {refreshFailed ? (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-lg border border-warning/35 bg-warning-soft px-4 py-2.5 text-xs text-warning-foreground"
        >
          <AlertTriangle
            className="mt-0.5 h-4 w-4 shrink-0"
            aria-hidden="true"
          />
          <p>{ACTION_REFRESH_FAILED_WARNING}</p>
        </div>
      ) : null}
    </div>
  );
}

export interface ResolveUnknownPanelProps {
  action: ActionRequestSummary | null;
  canResolve: boolean;
  /** Returns `false` or throws if the follow-up GET refresh fails. */
  onMutated: () => Promise<boolean | void>;
  onResolved: (result: ResolutionBannerState) => void;
}

export function ResolveUnknownPanel({
  action,
  canResolve,
  onMutated,
  onResolved,
}: ResolveUnknownPanelProps) {
  const visibility = getResolveUnknownVisibility({ action, canResolve });

  const [category, setCategory] =
    useState<ManualResolutionCategory>("STILL_INCONCLUSIVE");
  const [evidenceType, setEvidenceType] = useState("");
  const [evidenceRef, setEvidenceRef] = useState("");
  const [reasonCode, setReasonCode] = useState(DEFAULT_RESOLUTION_REASON_CODE);
  const [resolutionReason, setResolutionReason] = useState("");
  const [confirmedNotApplied, setConfirmedNotApplied] = useState(false);
  const [rescheduleReconcileAt, setRescheduleReconcileAt] = useState("");

  const [fieldErrors, setFieldErrors] = useState<ManualResolutionFieldErrors>(
    {},
  );
  const [pendingPayload, setPendingPayload] =
    useState<ResolveUnknownActionRequest | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Synchronous lock prevents duplicate clicks before React state commits.
  const submitLock = useRef(false);

  if (visibility === "hidden" || !action) {
    return null;
  }

  const execBadge = getActionExecutionBadge(action.status);
  const verBadge = getActionVerificationBadge(action.verification_status);

  if (visibility === "read_only") {
    return (
      <Card className="border-warning/30 bg-warning-soft/30">
        <CardHeader className="pb-3">
          <div className="flex items-center gap-2">
            <Lock
              className="h-4 w-4 text-warning-foreground"
              aria-hidden="true"
            />
            <CardTitle className="text-sm">Manual Resolution</CardTitle>
          </div>
          <CardDescription className="text-xs">
            This action has execution status{" "}
            <strong className="text-foreground">Outcome Unknown</strong> and
            requires manual review before any state change.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <p className="rounded-md border border-border bg-background px-3.5 py-2.5 text-xs text-muted-foreground">
            Manual resolution requires Manager or Admin permission. You can
            continue viewing the read-only action summary above.
          </p>
        </CardContent>
      </Card>
    );
  }

  const selectedMeta = MANUAL_RESOLUTION_CATEGORY_META[category];
  const evidenceDatalistId = `evidence-type-suggestions-${action.id}`;

  const resetForm = () => {
    setCategory("STILL_INCONCLUSIVE");
    setEvidenceType("");
    setEvidenceRef("");
    setReasonCode(DEFAULT_RESOLUTION_REASON_CODE);
    setResolutionReason("");
    setConfirmedNotApplied(false);
    setRescheduleReconcileAt("");
    setFieldErrors({});
    setPendingPayload(null);
  };

  const handleCategoryChange = (next: ManualResolutionCategory) => {
    setCategory(next);
    if (next !== "CONFIRMED_NOT_APPLIED") {
      setConfirmedNotApplied(false);
    }
    setFieldErrors((prev) => ({
      ...prev,
      category: undefined,
      evidenceRef: undefined,
      confirmedNotApplied: undefined,
      rescheduleReconcileAt: undefined,
    }));
  };

  const handleReviewClick = () => {
    const result = validateManualResolutionInput({
      category,
      evidenceType,
      evidenceRef,
      reasonCode,
      resolutionReason,
      confirmedNotApplied,
      rescheduleReconcileAt,
    });
    if (!result.valid || !result.payload) {
      setFieldErrors(result.errors);
      return;
    }
    setFieldErrors({});
    setPendingPayload(result.payload);
    setDialogError(null);
    setDialogOpen(true);
  };

  const handleCancelDialog = () => {
    if (busy) return;
    setDialogOpen(false);
    setDialogError(null);
    setPendingPayload(null);
  };

  const safeConflictRefresh = async () => {
    try {
      await onMutated();
    } catch {
      // Error message already displayed; avoid crashing dialog flow.
    }
  };

  const handleConfirmSubmit = async () => {
    if (submitLock.current || !pendingPayload) return;

    submitLock.current = true;
    setBusy(true);
    setDialogError(null);

    try {
      const result = await executeMutationWithRefresh({
        mutate: () => resolveUnknownAction(action.id, pendingPayload),
        refresh: () => onMutated(),
      });

      if (result.ok) {
        const outcome = formatManualResolutionOutcome(result.data);
        setDialogOpen(false);
        setDialogError(null);
        resetForm();
        onResolved({
          outcome,
          refreshFailed: result.refreshFailed,
        });
        return;
      }

      const info = classifyResolutionError(result.mutationError);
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
    <Card className="border-warning/35">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-sm">
            Manual UNKNOWN Action Resolution
          </CardTitle>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={execBadge.variant}>{execBadge.label}</Badge>
            <Badge variant={verBadge.variant}>{verBadge.label}</Badge>
          </div>
        </div>
        <CardDescription className="text-xs">
          Resolve this ambiguous action strictly from verified operational
          evidence. This operation updates database state only and never calls
          the TMS.
        </CardDescription>
      </CardHeader>

      <CardContent className="space-y-4 text-xs">
        <dl className="grid gap-2.5 rounded-md border border-border bg-muted/40 p-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="sm:col-span-2">
            <dt className="text-[11px] text-muted-foreground">Action ID</dt>
            <dd className="mt-0.5 font-mono text-[11px] text-foreground break-all">
              {action.id}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-muted-foreground">Action Type</dt>
            <dd className="mt-0.5 font-medium text-foreground">
              {humanizeCode(action.action_type)}
            </dd>
          </div>
          <div>
            <dt className="text-[11px] text-muted-foreground">
              Revision &amp; Attempts
            </dt>
            <dd className="mt-0.5 font-medium text-foreground tabular-nums">
              Rev {formatCount(action.revision_no)} ·{" "}
              {action.reconciliation_attempts === null
                ? "Attempts unavailable"
                : `${formatCount(action.reconciliation_attempts)} reconcil.`}
            </dd>
          </div>
          {action.tms_ref ? (
            <div className="sm:col-span-2">
              <dt className="text-[11px] text-muted-foreground">
                TMS Reference
              </dt>
              <dd className="mt-0.5 font-mono text-[11px] text-foreground break-all">
                {action.tms_ref}
              </dd>
            </div>
          ) : null}
          {action.error_code ? (
            <div className="sm:col-span-2">
              <dt className="text-[11px] text-muted-foreground">Error Code</dt>
              <dd className="mt-0.5 font-mono text-[11px] text-destructive-foreground">
                {action.error_code}
              </dd>
            </div>
          ) : null}
        </dl>

        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-lg border border-warning/35 bg-warning-soft px-3.5 py-2.5 text-xs text-warning-foreground"
        >
          <ShieldAlert
            className="mt-0.5 h-4 w-4 shrink-0"
            aria-hidden="true"
          />
          <p className="leading-relaxed">{MANUAL_RESOLUTION_PRIVACY_WARNING}</p>
        </div>

        <fieldset className="space-y-2" disabled={busy}>
          <legend className="text-xs font-medium text-foreground">
            Resolution Category
          </legend>
          <div className="grid gap-2.5 lg:grid-cols-3">
            {MANUAL_RESOLUTION_CATEGORIES.map((cat) => {
              const meta = MANUAL_RESOLUTION_CATEGORY_META[cat];
              const isSelected = category === cat;
              return (
                <label
                  key={cat}
                  className={cn(
                    "flex cursor-pointer flex-col gap-1.5 rounded-md border p-3 transition-colors",
                    isSelected
                      ? "border-primary bg-primary/5 ring-1 ring-primary"
                      : "border-border bg-background hover:border-border-strong",
                  )}
                >
                  <span className="flex items-center gap-2 font-semibold text-foreground">
                    <input
                      type="radio"
                      name={`resolution-category-${action.id}`}
                      value={cat}
                      checked={isSelected}
                      onChange={() => handleCategoryChange(cat)}
                      className="h-3.5 w-3.5 accent-primary"
                    />
                    {meta.label}
                  </span>
                  <span className="text-[11px] leading-relaxed text-muted-foreground">
                    {meta.shortDescription}
                  </span>
                  <span className="mt-auto pt-1 text-[10px] font-medium text-foreground">
                    Result: {meta.resultingStatus} · Verification:{" "}
                    {meta.resultingVerification}
                  </span>
                </label>
              );
            })}
          </div>
          {fieldErrors.category ? (
            <p className="text-[11px] text-destructive-foreground" role="alert">
              {fieldErrors.category}
            </p>
          ) : null}
          <p className="rounded-md border border-border bg-muted/50 px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
            <strong className="text-foreground">
              {selectedMeta.label} impact:
            </strong>{" "}
            {selectedMeta.consequenceSummary}
          </p>
        </fieldset>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label
              htmlFor={`evidence-type-${action.id}`}
              className="block text-xs font-medium text-foreground"
            >
              Evidence Type <span className="text-destructive-foreground">*</span>
            </label>
            <input
              id={`evidence-type-${action.id}`}
              list={evidenceDatalistId}
              value={evidenceType}
              onChange={(e) => {
                setEvidenceType(e.target.value);
                setFieldErrors((prev) => ({
                  ...prev,
                  evidenceType: undefined,
                }));
              }}
              maxLength={EVIDENCE_TYPE_MAX_LEN}
              disabled={busy}
              aria-invalid={Boolean(fieldErrors.evidenceType)}
              placeholder="e.g. tms_portal_check"
              className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
            />
            <datalist id={evidenceDatalistId}>
              {EVIDENCE_TYPE_SUGGESTIONS.map((s) => (
                <option key={s} value={s} />
              ))}
            </datalist>
            <p className="text-[10px] text-muted-foreground">
              Required (1–{EVIDENCE_TYPE_MAX_LEN} chars). Choose a suggestion or
              enter a neutral operational source type.
            </p>
            {fieldErrors.evidenceType ? (
              <p
                className="text-[11px] text-destructive-foreground"
                role="alert"
              >
                {fieldErrors.evidenceType}
              </p>
            ) : null}
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor={`evidence-ref-${action.id}`}
              className="block text-xs font-medium text-foreground"
            >
              Evidence Reference{" "}
              {selectedMeta.requiresEvidenceRef ? (
                <span className="text-destructive-foreground">*</span>
              ) : (
                <span className="text-muted-foreground">(optional)</span>
              )}
            </label>
            <input
              id={`evidence-ref-${action.id}`}
              value={evidenceRef}
              onChange={(e) => {
                setEvidenceRef(e.target.value);
                setFieldErrors((prev) => ({ ...prev, evidenceRef: undefined }));
              }}
              maxLength={EVIDENCE_REF_MAX_LEN}
              disabled={busy}
              aria-invalid={Boolean(fieldErrors.evidenceRef)}
              placeholder="Safe ticket or log reference ID (no PII)"
              className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
            />
            <p className="text-[10px] text-muted-foreground">
              {selectedMeta.requiresEvidenceRef
                ? `Required non-blank (max ${EVIDENCE_REF_MAX_LEN} chars).`
                : `Optional (max ${EVIDENCE_REF_MAX_LEN} chars).`}{" "}
              Do not enter customer names, phones, addresses, OTPs, or secrets.
            </p>
            {fieldErrors.evidenceRef ? (
              <p
                className="text-[11px] text-destructive-foreground"
                role="alert"
              >
                {fieldErrors.evidenceRef}
              </p>
            ) : null}
          </div>
        </div>

        <div className="space-y-1.5">
          <label
            htmlFor={`resolution-reason-${action.id}`}
            className="block text-xs font-medium text-foreground"
          >
            Resolution Reason{" "}
            <span className="text-destructive-foreground">*</span>
          </label>
          <textarea
            id={`resolution-reason-${action.id}`}
            value={resolutionReason}
            onChange={(e) => {
              setResolutionReason(e.target.value);
              setFieldErrors((prev) => ({
                ...prev,
                resolutionReason: undefined,
              }));
            }}
            maxLength={RESOLUTION_REASON_MAX_LEN}
            rows={3}
            disabled={busy}
            aria-invalid={Boolean(fieldErrors.resolutionReason)}
            placeholder="Summarize the operational evidence supporting this decision (no raw PII or secrets)..."
            className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
          />
          <div className="flex items-center justify-between gap-2 text-[10px] text-muted-foreground">
            <span>Required (1–{RESOLUTION_REASON_MAX_LEN} chars). Audited.</span>
            <span className="tabular-nums">
              {resolutionReason.length} / {RESOLUTION_REASON_MAX_LEN}
            </span>
          </div>
          {fieldErrors.resolutionReason ? (
            <p className="text-[11px] text-destructive-foreground" role="alert">
              {fieldErrors.resolutionReason}
            </p>
          ) : null}
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label
              htmlFor={`reason-code-${action.id}`}
              className="block text-xs font-medium text-foreground"
            >
              Reason Code{" "}
              <span className="text-muted-foreground">(optional)</span>
            </label>
            <input
              id={`reason-code-${action.id}`}
              value={reasonCode}
              onChange={(e) => {
                setReasonCode(e.target.value);
                setFieldErrors((prev) => ({ ...prev, reasonCode: undefined }));
              }}
              maxLength={REASON_CODE_MAX_LEN}
              disabled={busy}
              aria-invalid={Boolean(fieldErrors.reasonCode)}
              placeholder={DEFAULT_RESOLUTION_REASON_CODE}
              className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 font-mono text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
            />
            <p className="text-[10px] text-muted-foreground">
              If left blank, omitted so the backend defaults to{" "}
              <code className="font-mono">human_review</code>.
            </p>
            {fieldErrors.reasonCode ? (
              <p
                className="text-[11px] text-destructive-foreground"
                role="alert"
              >
                {fieldErrors.reasonCode}
              </p>
            ) : null}
          </div>

          {selectedMeta.allowsReschedule ? (
            <div className="space-y-1.5">
              <label
                htmlFor={`reschedule-at-${action.id}`}
                className="block text-xs font-medium text-foreground"
              >
                Next Reconcile Time (UTC ISO-8601){" "}
                <span className="text-muted-foreground">(optional)</span>
              </label>
              <input
                id={`reschedule-at-${action.id}`}
                type="text"
                value={rescheduleReconcileAt}
                onChange={(e) => {
                  setRescheduleReconcileAt(e.target.value);
                  setFieldErrors((prev) => ({
                    ...prev,
                    rescheduleReconcileAt: undefined,
                  }));
                }}
                disabled={busy}
                aria-invalid={Boolean(fieldErrors.rescheduleReconcileAt)}
                placeholder="2026-12-26T14:30:00Z"
                className="w-full rounded-md border border-border-strong bg-surface px-3 py-2 font-mono text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
              />
              <p className="text-[10px] leading-relaxed text-warning-foreground">
                Require explicit timezone (<code className="font-mono">Z</code>{" "}
                or <code className="font-mono">±HH:MM</code>). Leaving this
                blank clears <code className="font-mono">next_reconcile_at</code>{" "}
                and <strong>stops automatic polling</strong>.
              </p>
              {fieldErrors.rescheduleReconcileAt ? (
                <p
                  className="text-[11px] text-destructive-foreground"
                  role="alert"
                >
                  {fieldErrors.rescheduleReconcileAt}
                </p>
              ) : null}
            </div>
          ) : null}
        </div>

        {selectedMeta.requiresNonApplicationAttestation ? (
          <div className="space-y-1.5 rounded-md border border-destructive/25 bg-destructive-soft/50 p-3">
            <label
              htmlFor={`confirm-not-applied-${action.id}`}
              className="flex cursor-pointer items-start gap-2.5 text-xs text-foreground"
            >
              <input
                id={`confirm-not-applied-${action.id}`}
                type="checkbox"
                checked={confirmedNotApplied}
                onChange={(e) => {
                  setConfirmedNotApplied(e.target.checked);
                  setFieldErrors((prev) => ({
                    ...prev,
                    confirmedNotApplied: undefined,
                  }));
                }}
                disabled={busy}
                className="mt-0.5 h-3.5 w-3.5 accent-primary"
              />
              <span className="leading-relaxed">
                <strong>Required attestation:</strong> I confirm that
                authoritative operational evidence proves this TMS instruction
                was <strong>not</strong> applied. I understand that a missing or
                stale TMS read is not sufficient proof.
              </span>
            </label>
            {fieldErrors.confirmedNotApplied ? (
              <p
                className="text-[11px] text-destructive-foreground"
                role="alert"
              >
                {fieldErrors.confirmedNotApplied}
              </p>
            ) : null}
          </div>
        ) : null}

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
          <p className="text-[11px] text-muted-foreground">
            Submitting never retries the TMS write automatically.
          </p>
          <Button
            size="sm"
            variant={
              category === "CONFIRMED_NOT_APPLIED" ? "destructive" : "default"
            }
            onClick={handleReviewClick}
            disabled={busy}
          >
            Review Resolution
          </Button>
        </div>
      </CardContent>

      <ConfirmDialog
        open={dialogOpen}
        title={`Confirm ${selectedMeta.label}?`}
        description={`Target action ${action.id} (${humanizeCode(action.action_type)}, Rev ${action.revision_no}). Resulting status: ${selectedMeta.resultingStatus}. Verification status: ${selectedMeta.resultingVerification}.`}
        confirmLabel={`Confirm ${selectedMeta.label}`}
        confirmVariant={
          category === "CONFIRMED_NOT_APPLIED" ? "destructive" : "default"
        }
        busy={busy}
        error={dialogError}
        onConfirm={() => void handleConfirmSubmit()}
        onCancel={handleCancelDialog}
      >
        <div className="space-y-2.5 text-xs">
          <p className="rounded-md border border-border bg-muted/50 px-3 py-2 text-[11px] leading-relaxed text-muted-foreground">
            {selectedMeta.consequenceSummary}
          </p>
          {category === "CONFIRMED_NOT_APPLIED" ? (
            <p className="rounded-md border border-destructive/25 bg-destructive-soft px-3 py-2 text-[11px] font-medium leading-relaxed text-destructive-foreground">
              This attestation is recorded in the audit log and cannot be undone
              without creating a new action revision.
            </p>
          ) : null}
          {pendingPayload?.reschedule_reconcile_at ? (
            <p className="text-[11px] text-muted-foreground">
              Normalized UTC reconcile time:{" "}
              <strong className="font-mono text-foreground">
                {pendingPayload.reschedule_reconcile_at}
              </strong>
            </p>
          ) : category === "STILL_INCONCLUSIVE" ? (
            <p className="text-[11px] text-warning-foreground">
              No reschedule time provided —{" "}
              <code className="font-mono">next_reconcile_at</code> will be
              cleared and automatic polling will stop.
            </p>
          ) : null}
        </div>
      </ConfirmDialog>
    </Card>
  );
}
