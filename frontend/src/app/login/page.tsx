"use client";

import { Eye, EyeOff, KeyRound, Loader2, MessageSquare, PackageCheck, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { useAuth } from "@/components/auth/auth-provider";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/api";
import { shouldRedirectFromLogin } from "@/lib/auth/session-state";
import {
  validateLoginForm,
  type LoginFieldErrors,
} from "@/lib/auth/validation";

export default function LoginPage() {
  const { status, errorMessage: sessionError, login } = useAuth();
  const router = useRouter();
  const pathname = usePathname();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<LoginFieldErrors>({});
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [hydrated, setHydrated] = useState(false);

  useEffect(() => {
    setHydrated(true);
  }, []);

  useEffect(() => {
    if (shouldRedirectFromLogin(status, pathname)) {
      router.replace("/");
    }
  }, [status, pathname, router]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitError(null);

    const validation = validateLoginForm(email, password);
    setFieldErrors(validation);
    if (validation.email || validation.password) {
      return;
    }

    setSubmitting(true);
    try {
      await login({ email: email.trim().toLowerCase(), password });
      router.replace("/");
    } catch (error) {
      if (error instanceof ApiError) {
        if (error.status === 401) {
          setSubmitError("Invalid email or password.");
        } else if (error.status === 403) {
          setSubmitError(
            "Sign-in was blocked due to origin or security policy. Check CORS_ORIGINS.",
          );
        } else {
          setSubmitError(error.message);
        }
      } else {
        setSubmitError("Unable to sign in right now. Please try again.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  const displayedError = submitError ?? sessionError;

  return (
    <main className="flex min-h-screen flex-col items-center justify-center bg-background px-4 py-10">
      <div className="w-full max-w-sm space-y-6">
        <div className="flex flex-col items-center text-center">
          <span className="mb-3 flex h-11 w-11 items-center justify-center rounded-lg bg-primary text-primary-foreground shadow-sm">
            <PackageCheck className="h-5 w-5" aria-hidden="true" />
          </span>
          <h1 className="text-xl font-semibold tracking-tight text-foreground">
            Dellivery NDR Rescue
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Sign in to the operations console
          </p>
        </div>

        <Card>
          <CardHeader className="pb-4">
            <CardTitle>Operator sign in</CardTitle>
            <CardDescription>
              Access is restricted to provisioned tenant accounts.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form method="post" onSubmit={handleSubmit} noValidate className="space-y-4">
              {displayedError ? (
                <div
                  role="alert"
                  className="rounded-md border border-destructive/20 bg-destructive-soft px-3 py-2.5 text-sm text-destructive-foreground"
                >
                  {displayedError}
                </div>
              ) : null}

              <div className="space-y-1.5">
                <label
                  htmlFor="login-email"
                  className="block text-sm font-medium text-foreground"
                >
                  Email address
                </label>
                <Input
                  id="login-email"
                  name="email"
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    if (fieldErrors.email) {
                      setFieldErrors((prev) => ({ ...prev, email: undefined }));
                    }
                  }}
                  placeholder="operator@company.com"
                  aria-invalid={Boolean(fieldErrors.email)}
                  aria-describedby={
                    fieldErrors.email ? "login-email-error" : undefined
                  }
                  disabled={submitting}
                />
                {fieldErrors.email ? (
                  <p
                    id="login-email-error"
                    className="text-xs text-destructive-foreground"
                  >
                    {fieldErrors.email}
                  </p>
                ) : null}
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="login-password"
                  className="block text-sm font-medium text-foreground"
                >
                  Password
                </label>
                <div className="relative">
                  <Input
                    id="login-password"
                    name="password"
                    type={showPassword ? "text" : "password"}
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => {
                      setPassword(e.target.value);
                      if (fieldErrors.password) {
                        setFieldErrors((prev) => ({
                          ...prev,
                          password: undefined,
                        }));
                      }
                    }}
                    placeholder="Enter your password"
                    aria-invalid={Boolean(fieldErrors.password)}
                    aria-describedby={
                      fieldErrors.password ? "login-password-error" : undefined
                    }
                    className="pr-10"
                    disabled={submitting}
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((prev) => !prev)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    className="absolute inset-y-0 right-0 flex items-center px-3 text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {showPassword ? (
                      <EyeOff className="h-4 w-4" aria-hidden="true" />
                    ) : (
                      <Eye className="h-4 w-4" aria-hidden="true" />
                    )}
                  </button>
                </div>
                {fieldErrors.password ? (
                  <p
                    id="login-password-error"
                    className="text-xs text-destructive-foreground"
                  >
                    {fieldErrors.password}
                  </p>
                ) : null}
              </div>

              <Button type="submit" className="w-full" disabled={submitting || !hydrated}>
                {submitting ? (
                  <>
                    <Loader2
                      className="h-4 w-4 animate-spin"
                      aria-hidden="true"
                    />
                    Signing in...
                  </>
                ) : (
                  "Sign in"
                )}
              </Button>

              <div className="border-t border-border pt-3">
                <Button
                  type="button"
                  variant="outline"
                  className="w-full"
                  disabled={submitting || !hydrated}
                  onClick={() => {
                    setEmail("admin@example.com");
                    setPassword("pilotadmin123");
                    setFieldErrors({});
                    setSubmitError(null);
                  }}
                >
                  <KeyRound className="h-4 w-4 text-primary" aria-hidden="true" />
                  Fill Demo Admin Credentials
                </Button>
                <p className="mt-1.5 text-center text-[11px] text-muted-foreground">
                  Demo sandbox account for evaluator review (auto-fills form).
                </p>
              </div>
            </form>
          </CardContent>
        </Card>

        <div className="rounded-xl border border-primary/25 bg-primary/5 px-4 py-3.5 text-center shadow-sm">
          <p className="text-xs font-semibold text-foreground">
            Try the live AI Recovery Bot (No Login Required)
          </p>
          <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
            WhatsApp-style multilingual chat (EN / हिंदी / Hinglish + Voice) connected to the real
            TMS sandbox in isolated <code className="rounded bg-surface px-1 py-0.5 text-[10px]">is_eval</code>{" "}
            tenants.
          </p>
          <Link
            href="/chat"
            className="mt-2.5 inline-flex w-full items-center justify-center gap-1.5 rounded-md bg-primary px-3 py-2 text-xs font-medium text-primary-foreground shadow-sm transition-opacity hover:opacity-95"
          >
            <MessageSquare className="h-3.5 w-3.5" aria-hidden="true" />
            Open Customer Chat (/chat) →
          </Link>
        </div>

        <p className="flex items-center justify-center gap-1.5 text-center text-xs text-muted-foreground">
          <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
          Protected by HttpOnly server-side sessions and CSRF validation.
        </p>
      </div>
    </main>
  );
}
