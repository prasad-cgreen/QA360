import * as React from "react";
import { Navigate, useLocation } from "react-router-dom";
import { AlertCircle, Eye, EyeOff, Loader2, Lock, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/misc";
import { useAuth } from "@/context/auth";
import { ApiError, friendlyMessage } from "@/lib/api";

export function LoginPage() {
  const { state, login } = useAuth();
  const location = useLocation();
  const [username, setUsername] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [show, setShow] = React.useState(false);
  const [submitting, setSubmitting] = React.useState(false);
  const [error, setError] = React.useState<unknown>(null);

  if (state.status === "authenticated") {
    const from = (location.state as { from?: string } | null)?.from;
    return <Navigate to={from && from !== "/login" ? from : "/search"} replace />;
  }

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError(new ApiError(400, "validation_error", "Enter your employee code and password."));
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await login(username.trim(), password);
    } catch (err) {
      setError(err);
      setPassword("");
    } finally {
      setSubmitting(false);
    }
  }

  const locked = error instanceof ApiError && error.code === "account_locked";
  const expired = state.status === "anonymous" && state.reason === "expired";
  const unconfirmed = state.status === "anonymous" && state.reason === "logout_unconfirmed";

  return (
    <div className="grid min-h-dvh lg:grid-cols-[1.1fr_1fr]">
      <div className="relative hidden overflow-hidden bg-[oklch(0.25_0.09_268)] p-12 text-white lg:flex lg:flex-col lg:justify-between">
        <div className="pointer-events-none absolute -left-24 -top-24 size-96 rounded-full bg-indigo-500/40 blur-3xl" aria-hidden />
        <div className="pointer-events-none absolute -bottom-32 right-0 size-[28rem] rounded-full bg-cyan-500/25 blur-3xl" aria-hidden />
        <div className="relative flex items-center gap-3">
          <span className="flex size-10 items-center justify-center rounded-xl bg-white/15 ring-1 ring-white/25">
            <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor" strokeWidth="2.4" aria-hidden>
              <circle cx="12" cy="12" r="7" />
              <circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none" />
            </svg>
          </span>
          <span className="text-lg font-semibold">QA360</span>
        </div>
        <div className="relative max-w-md space-y-4">
          <h2 className="text-3xl font-semibold leading-tight tracking-tight">
            Every customer, every loan, one secure view.
          </h2>
          <p className="text-white/75">
            Search by mobile number or loan account number to see loan status, repayments, collections and
            communication history in one place.
          </p>
        </div>
        <div className="relative flex items-center gap-2 text-sm text-white/70">
          <ShieldCheck className="size-4" />
          Read-only access · Every search is audited
        </div>
      </div>

      <div className="flex items-center justify-center px-4 py-10 sm:px-8">
        <div className="w-full max-w-sm space-y-6">
          <div className="space-y-1.5">
            <div className="mb-6 flex items-center gap-2 lg:hidden">
              <span className="flex size-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
                <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth="2.4" aria-hidden>
                  <circle cx="12" cy="12" r="7" />
                  <circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none" />
                </svg>
              </span>
              <span className="font-semibold">QA360</span>
            </div>
            <h1 className="text-2xl font-semibold tracking-tight">Sign in</h1>
            <p className="text-sm text-muted-foreground">Use your employee credentials to continue.</p>
          </div>

          {expired && !error && (
            <Alert variant="info">
              <AlertCircle />
              <div>
                <AlertTitle>Session ended</AlertTitle>
                <AlertDescription>
                  You were signed out after a period of inactivity, or your session expired. Please sign in again.
                </AlertDescription>
              </div>
            </Alert>
          )}
          {unconfirmed && !error && (
            <Alert variant="warning">
              <AlertCircle />
              <div>
                <AlertTitle>Sign-out not confirmed</AlertTitle>
                <AlertDescription>
                  The server could not be reached, so your sign-out was not recorded. Your session will end
                  automatically after 60 minutes of inactivity.
                </AlertDescription>
              </div>
            </Alert>
          )}

          {error != null && (
            <Alert variant={locked ? "warning" : "destructive"}>
              {locked ? <Lock /> : <AlertCircle />}
              <div>
                <AlertTitle>{locked ? "Account temporarily locked" : "Sign-in failed"}</AlertTitle>
                <AlertDescription>{friendlyMessage(error)}</AlertDescription>
              </div>
            </Alert>
          )}

          <form onSubmit={onSubmit} className="space-y-4" noValidate>
            <div className="space-y-2">
              <Label htmlFor="username">Employee Code</Label>
              <Input
                id="username"
                name="username"
                autoComplete="username"
                autoCapitalize="characters"
                spellCheck={false}
                autoFocus
                placeholder="e.g. MTL0173"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                disabled={submitting}
                maxLength={64}
                className="h-10"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="password">Password</Label>
              <div className="relative">
                <Input
                  id="password"
                  name="password"
                  type={show ? "text" : "password"}
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  disabled={submitting}
                  maxLength={256}
                  className="h-10 pr-10"
                />
                <button
                  type="button"
                  onClick={() => setShow((s) => !s)}
                  className="absolute inset-y-0 right-0 flex w-10 items-center justify-center text-muted-foreground hover:text-foreground cursor-pointer"
                  aria-label={show ? "Hide password" : "Show password"}
                >
                  {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>
            <Button type="submit" className="h-10 w-full" disabled={submitting || locked}>
              {submitting && <Loader2 className="animate-spin" />}
              {submitting ? "Signing in…" : "Sign in"}
            </Button>
          </form>

          <p className="text-center text-xs text-muted-foreground">
            Authorised personnel only. Activity is monitored and recorded.
          </p>
        </div>
      </div>
    </div>
  );
}
