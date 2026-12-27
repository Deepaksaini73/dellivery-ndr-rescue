import { AlertCircle, RefreshCw } from "lucide-react";

import { Button } from "@/components/ui/button";

export interface SectionErrorProps {
  title: string;
  message: string;
  onRetry: () => void;
}

export function SectionError({ title, message, onRetry }: SectionErrorProps) {
  return (
    <div
      role="alert"
      className="flex flex-col gap-3 rounded-lg border border-destructive/25 bg-destructive-soft p-4 sm:flex-row sm:items-center sm:justify-between"
    >
      <div className="flex items-start gap-2.5">
        <AlertCircle
          className="mt-0.5 h-4 w-4 shrink-0 text-destructive-foreground"
          aria-hidden="true"
        />
        <div className="min-w-0">
          <p className="text-sm font-medium text-destructive-foreground">
            {title}
          </p>
          <p className="mt-0.5 text-xs leading-relaxed text-destructive-foreground/90">
            {message}
          </p>
        </div>
      </div>
      <Button
        variant="outline"
        size="sm"
        onClick={onRetry}
        className="w-fit shrink-0 bg-surface"
      >
        <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
        Retry
      </Button>
    </div>
  );
}
