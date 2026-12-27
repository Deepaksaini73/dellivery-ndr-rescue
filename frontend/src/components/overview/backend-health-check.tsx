"use client";

import { Activity, AlertCircle, CheckCircle2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, getBackendV1Health } from "@/lib/api";
import { appConfig } from "@/lib/config/env";
import type { HealthResponse } from "@/types/api";

type CheckState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ok"; data: HealthResponse }
  | { status: "error"; message: string; code: string };

/**
 * Manual connectivity check exercising the centralized API client against the
 * existing public `GET /api/v1/health` endpoint. Never runs automatically on
 * load and never calls authenticated routes or fabricates data.
 */
export function BackendHealthCheck() {
  const [state, setState] = useState<CheckState>({ status: "idle" });
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const runCheck = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setState({ status: "loading" });
    try {
      const data = await getBackendV1Health({ signal: controller.signal });
      if (abortRef.current === controller) {
        setState({ status: "ok", data });
      }
    } catch (error) {
      if (error instanceof ApiError && error.isAborted) {
        return;
      }
      if (abortRef.current !== controller) {
        return;
      }
      if (error instanceof ApiError) {
        setState({
          status: "error",
          code: error.code,
          message: error.message,
        });
      } else {
        setState({
          status: "error",
          code: "unexpected_error",
          message: "Unable to verify backend connectivity.",
        });
      }
    }
  }, []);

  return (
    <Card>
      <CardHeader className="flex flex-row items-start justify-between gap-4 space-y-0">
        <div className="space-y-1">
          <CardTitle className="flex items-center gap-2">
            <Activity
              className="h-4 w-4 text-muted-foreground"
              aria-hidden="true"
            />
            Backend API Connectivity
          </CardTitle>
          <CardDescription>
            Manual probe against the public{" "}
            <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-xs text-foreground">
              GET /api/v1/health
            </code>{" "}
            endpoint via the centralized frontend API client.
          </CardDescription>
        </div>

        {state.status === "ok" ? (
          <Badge variant="success">
            <CheckCircle2 className="h-3 w-3" aria-hidden="true" />
            Reachable
          </Badge>
        ) : state.status === "error" ? (
          <Badge variant="error">
            <AlertCircle className="h-3 w-3" aria-hidden="true" />
            Unavailable
          </Badge>
        ) : state.status === "loading" ? (
          <Badge variant="secondary">Checking</Badge>
        ) : (
          <Badge variant="outline">Not checked</Badge>
        )}
      </CardHeader>

      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md border border-border bg-muted/40 px-3 py-2 text-xs">
          <span className="font-medium text-muted-foreground">
            Configured base URL:
          </span>
          <code className="break-all font-mono text-foreground">
            {appConfig.apiBaseUrl}
          </code>
          {!appConfig.apiBaseUrlValid ? (
            <Badge variant="warning">Invalid NEXT_PUBLIC_API_BASE_URL</Badge>
          ) : appConfig.apiBaseUrlUsesDefault ? (
            <Badge variant="outline">Default local fallback</Badge>
          ) : null}
        </div>

        {state.status === "loading" ? (
          <div className="space-y-2" aria-live="polite" aria-label="Checking backend health">
            <Skeleton className="h-4 w-48" />
            <Skeleton className="h-4 w-64" />
          </div>
        ) : null}

        {state.status === "ok" ? (
          <dl
            className="grid gap-2 text-sm sm:grid-cols-3"
            aria-live="polite"
          >
            <div className="rounded-md border border-border px-3 py-2">
              <dt className="text-xs text-muted-foreground">Service</dt>
              <dd className="mt-0.5 font-medium text-foreground">
                {state.data.service}
              </dd>
            </div>
            <div className="rounded-md border border-border px-3 py-2">
              <dt className="text-xs text-muted-foreground">Environment</dt>
              <dd className="mt-0.5 font-medium text-foreground">
                {state.data.environment}
              </dd>
            </div>
            <div className="rounded-md border border-border px-3 py-2">
              <dt className="text-xs text-muted-foreground">API Version</dt>
              <dd className="mt-0.5 font-medium text-foreground">
                {state.data.api_version ?? "unversioned"}
              </dd>
            </div>
          </dl>
        ) : null}

        {state.status === "error" ? (
          <div
            role="status"
            aria-live="polite"
            className="rounded-md border border-destructive/20 bg-destructive-soft px-3 py-2.5 text-sm text-destructive-foreground"
          >
            <p className="font-medium">{state.message}</p>
            <p className="mt-0.5 text-xs opacity-90">
              Error code:{" "}
              <code className="font-mono">{state.code}</code>. Start the FastAPI
              server or verify{" "}
              <code className="font-mono">NEXT_PUBLIC_API_BASE_URL</code> and
              backend <code className="font-mono">CORS_ORIGINS</code>.
            </p>
          </div>
        ) : null}
      </CardContent>

      <CardFooter className="justify-between">
        <span className="text-xs text-muted-foreground">
          No authentication required for health checks.
        </span>
        <Button
          variant="outline"
          size="sm"
          onClick={runCheck}
          disabled={state.status === "loading"}
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${state.status === "loading" ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          {state.status === "loading" ? "Checking..." : "Check backend health"}
        </Button>
      </CardFooter>
    </Card>
  );
}
