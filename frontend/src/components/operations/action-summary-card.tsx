import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { formatCount, formatTimestamp, humanizeCode } from "@/lib/dashboard/format";
import {
  getActionExecutionBadge,
  getActionVerificationBadge,
} from "@/lib/operations/format";
import type { ActionRequestSummary } from "@/types/shipments";

export interface ActionSummaryCardProps {
  action: ActionRequestSummary | null;
  title?: string;
}

export function ActionSummaryCard({
  action,
  title = "Latest Action Record",
}: ActionSummaryCardProps) {
  return (
    <Card>
      <CardHeader className="pb-3">
        <CardTitle className="text-sm">{title}</CardTitle>
        <CardDescription className="text-xs">
          Shows the latest current action record only — not complete revision
          history. Execution status and independent verification are displayed
          separately; TMS instructions do not confirm physical doorstep
          delivery.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {!action ? (
          <p className="rounded-md border border-dashed border-border bg-muted/50 px-4 py-6 text-center text-xs text-muted-foreground">
            No recovery action recorded for this NDR yet.
          </p>
        ) : (
          (() => {
            const exec = getActionExecutionBadge(action.status);
            const ver = getActionVerificationBadge(action.verification_status);
            return (
              <div className="space-y-4 text-xs">
                <div className="grid gap-4 sm:grid-cols-2">
                  <div className="space-y-1.5 rounded-md border border-border bg-background p-3">
                    <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                      Execution Status
                    </p>
                    <Badge variant={exec.variant}>{exec.label}</Badge>
                    <p className="text-[11px] leading-relaxed text-muted-foreground">
                      {exec.stageNote}
                    </p>
                  </div>

                  <div className="space-y-1.5 rounded-md border border-border bg-background p-3">
                    <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
                      Verification Status
                    </p>
                    <Badge variant={ver.variant}>{ver.label}</Badge>
                    <p className="text-[11px] leading-relaxed text-muted-foreground">
                      {ver.explanation}
                    </p>
                  </div>
                </div>

                <dl className="grid gap-3 border-t border-border pt-3 sm:grid-cols-2 lg:grid-cols-4">
                  <div>
                    <dt className="text-[11px] text-muted-foreground">Action Type</dt>
                    <dd className="mt-0.5 font-medium text-foreground">
                      {humanizeCode(action.action_type)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-[11px] text-muted-foreground">Revision</dt>
                    <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                      Rev {formatCount(action.revision_no)}
                      {action.is_current ? " (Current)" : " (Historical)"}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-[11px] text-muted-foreground">
                      Reconciliation Attempts
                    </dt>
                    <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                      {action.reconciliation_attempts === null
                        ? "Unavailable"
                        : formatCount(action.reconciliation_attempts)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-[11px] text-muted-foreground">Updated</dt>
                    <dd className="mt-0.5 font-medium text-foreground tabular-nums">
                      {formatTimestamp(action.updated_at)}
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
                      <dt className="text-[11px] text-muted-foreground">
                        Error Code
                      </dt>
                      <dd className="mt-0.5 font-mono text-[11px] text-destructive-foreground">
                        {action.error_code}
                      </dd>
                    </div>
                  ) : null}
                </dl>

                <p className="rounded-md border border-border bg-muted px-3 py-2 text-[11px] text-muted-foreground">
                  Physical doorstep delivery status: <strong className="text-foreground">Unavailable</strong> (not
                  provided by current TMS persistence).
                </p>
              </div>
            );
          })()
        )}
      </CardContent>
    </Card>
  );
}
