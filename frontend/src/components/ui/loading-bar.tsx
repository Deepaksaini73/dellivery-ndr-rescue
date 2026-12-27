"use client";

import { Loader2 } from "lucide-react";

interface InlineLoadingBarProps {
  loading: boolean;
  label?: string;
}

/** Crisp top progress bar + status pill shown during filters, searches, and refreshes. */
export function InlineLoadingBar({
  loading,
  label = "Updating results…",
}: InlineLoadingBarProps) {
  if (!loading) {
    return null;
  }
  return (
    <div
      role="status"
      aria-live="polite"
      className="mb-3 space-y-2"
    >
      <div className="h-1 w-full overflow-hidden rounded-full bg-muted">
        <div className="h-full w-2/5 animate-pulse rounded-full bg-primary" />
      </div>
      <div className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-[11px] font-medium text-muted-foreground shadow-sm">
        <Loader2 className="h-3 w-3 animate-spin text-primary" aria-hidden="true" />
        <span>{label}</span>
      </div>
    </div>
  );
}
