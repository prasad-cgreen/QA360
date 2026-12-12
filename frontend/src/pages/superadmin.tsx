import * as React from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Activity, AlertCircle, Eye, EyeOff, Loader2, LogIn, LogOut, ScrollText, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/misc";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { LoginHistoryPanel } from "@/components/audit-log/login-history";
import { ActivityLog } from "@/pages/audit";
import { StatusPanel } from "@/pages/status";
import { SuperAdminAuthProvider, isPortalSessionEnded, useSuperAdminAuth } from "@/context/superadmin-auth";
import { api, ApiError, friendlyMessage } from "@/lib/api";
import { useSuperAdminStatus } from "@/lib/queries";
import { cn } from "@/lib/utils";

/** The Super Admin portal: /superadmin/login and /superadmin. Separate sign-in, session and API from the app. */
export function SuperAdminPortal() {
  return (
    <SuperAdminAuthProvider>
      <Routes>
        <Route path="login" element={<SuperAdminLogin />} />
        <Route index element={<RequireSuperAdmin><SuperAdminHome /></RequireSuperAdmin>} />
        <Route path="*" element={<Navigate to="/superadmin" replace />} />
      </Routes>
    </SuperAdminAuthProvider>
  );
}

function Loader() {
  return (
    <div className="flex min-h-dvh items-center justify-center text-muted-foreground" aria-busy="true">
      <Loader2 className="size-6 animate-spin" />
      <span className="sr-only">Loading…</span>
    </div>
  );
}

function RequireSuperAdmin({ children }: { children: React.ReactNode }) {
  const { state } = useSuperAdminAuth();
  if (state.status === "loading") return <Loader />;
  if (state.status === "anonymous") return <Navigate to="/superadmin/login" replace />;
  return <>{children}</>;
}

/* ------------------------------------------------------------------ login -- */
function SuperAdminLogin() {
  const { state, login } = useSuperAdminAuth();
  const [username, setUsername] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [show, setShow] = React.useState(false);
  const [submitting, setSubmitting] = React.useState(false);
  const [error, setError] = React.useState<unknown>(null);

  if (state.status === "loading") return <Loader />;
  if (state.status === "authenticated") return <Navigate to="/superadmin" replace />;

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError(new ApiError(400, "validation_error", "Enter your username and password."));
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
  const reason = state.status === "anonymous" ? state.reason : undefined;

  return (
    <div className="flex min-h-dvh items-center justify-center bg-[oklch(0.22_0.06_268)] px-4 py-10">
      <div className="w-full max-w-sm space-y-6 rounded-2xl border border-white/10 bg-card p-6 shadow-2xl sm:p-8">
        <div className="space-y-2 text-center">
          <span className="mx-auto flex size-12 items-center justify-center rounded-xl bg-primary/10 text-primary">
            <ShieldCheck className="size-6" />
          </span>
          <h1 className="text-xl font-semibold tracking-tight">Super Admin portal</h1>
          <p className="text-sm text-muted-foreground">QA360 · restricted access</p>
        </div>

        {reason === "expired" && !error && (
          <Alert variant="info">
            <AlertCircle />
            <div>
              <AlertTitle>Session ended</AlertTitle>
              <AlertDescription>You were signed out after a period of inactivity. Please sign in again.</AlertDescription>
            </div>
          </Alert>
        )}
        {reason === "logout_unconfirmed" && !error && (
          <Alert variant="warning">
            <AlertCircle />
            <div>
              <AlertTitle>Sign-out not confirmed</AlertTitle>
              <AlertDescription>
                The server could not be reached. The session will end automatically after 60 minutes of inactivity.
              </AlertDescription>
            </div>
          </Alert>
        )}
        {error != null && (
          <Alert variant="destructive" role="alert">
            <AlertCircle />
            <div>
              <AlertTitle>{locked ? "Account locked" : "Sign-in failed"}</AlertTitle>
              <AlertDescription>{friendlyMessage(error)}</AlertDescription>
            </div>
          </Alert>
        )}

        <form onSubmit={onSubmit} className="space-y-4" noValidate>
          <div className="space-y-2">
            <Label htmlFor="sa-username">Username</Label>
            <Input
              id="sa-username"
              autoComplete="username"
              autoCapitalize="off"
              spellCheck={false}
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              disabled={submitting}
              maxLength={64}
              className="h-10"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="sa-password">Password</Label>
            <div className="relative">
              <Input
                id="sa-password"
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
          Super Admin accounts only. Every sign-in attempt is recorded.
        </p>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ home -- */
function SuperAdminHome() {
  const { state, logout, expired } = useSuperAdminAuth();
  // Checks the portal session once a minute (not counted as activity): signs out here as soon as it times out.
  const me = useQuery({ queryKey: ["superadmin-me"], queryFn: api.saMe, refetchInterval: 60_000, retry: false });
  const status = useSuperAdminStatus();
  React.useEffect(() => {
    if (isPortalSessionEnded(me.error) || isPortalSessionEnded(status.error)) expired();
  }, [me.error, status.error, expired]);
  const [signingOut, setSigningOut] = React.useState(false);
  if (state.status !== "authenticated") return null;
  const u = state.user;

  const name = u.display_name || u.username;
  const initials = name
    .split(/\s+/)
    .map((p) => p[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
  const s = status.data;
  const live = s?.status === "ok";
  const tab =
    "rounded-full border-0 px-4 py-2 data-[state=active]:bg-card data-[state=active]:text-foreground data-[state=active]:shadow-sm";

  return (
    <div className="min-h-dvh bg-muted/40">
      {/* ------------------------------------------------------------ top bar -- */}
      <header className="sticky top-0 z-20 bg-gradient-to-r from-[oklch(0.24_0.08_275)] via-[oklch(0.3_0.12_285)] to-[oklch(0.36_0.13_300)] text-white shadow-lg">
        <div className="mx-auto flex max-w-7xl items-center gap-3 px-4 py-3 sm:px-6">
          <span className="flex size-10 items-center justify-center rounded-xl bg-white/15 ring-1 ring-white/25 backdrop-blur">
            <ShieldCheck className="size-5" />
          </span>
          <div className="min-w-0 leading-tight">
            <div className="truncate text-base font-semibold tracking-tight">Super Admin</div>
            <div className="truncate text-[11px] text-white/70">QA360 · user activity monitoring</div>
          </div>
          <div className="ml-auto flex items-center gap-2 sm:gap-3">
            <span
              className="hidden items-center gap-2 rounded-full bg-white/10 px-3 py-1 text-xs ring-1 ring-white/20 md:flex"
              title={s ? `Database ${s.database.reachable ? "reachable" : "unreachable"}` : "Checking…"}
            >
              <span className={cn("size-2 rounded-full", live ? "bg-emerald-400" : s ? "bg-amber-400" : "bg-white/50")} />
              {live ? "Live" : s ? "Degraded" : "Checking…"}
            </span>
            <div className="flex items-center gap-2 rounded-full bg-white/10 py-1 pl-1 pr-3 ring-1 ring-white/20">
              <span className="flex size-8 items-center justify-center rounded-full bg-white text-xs font-bold text-[oklch(0.3_0.12_285)]">
                {initials}
              </span>
              <div className="hidden leading-tight sm:block">
                <div className="text-sm font-medium">{name}</div>
                <div className="text-[11px] text-white/70">@{u.username}</div>
              </div>
            </div>
            <Button
              size="sm"
              variant="secondary"
              className="rounded-full"
              disabled={signingOut}
              onClick={() => {
                setSigningOut(true);
                void logout().finally(() => setSigningOut(false));
              }}
            >
              {signingOut ? <Loader2 className="animate-spin" /> : <LogOut />}
              <span className="hidden sm:inline">Sign out</span>
            </Button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6">
        {/* --------------------------------------------------------------- hero -- */}
        <section className="relative overflow-hidden rounded-2xl border bg-card p-5 shadow-sm sm:p-6">
          <div
            className="pointer-events-none absolute -right-16 -top-16 size-56 rounded-full bg-[oklch(0.6_0.18_290/0.15)] blur-3xl"
            aria-hidden
          />
          <div
            className="pointer-events-none absolute -bottom-20 left-1/3 size-56 rounded-full bg-[oklch(0.7_0.14_220/0.12)] blur-3xl"
            aria-hidden
          />
          <div className="relative flex flex-wrap items-end justify-between gap-4">
            <div className="space-y-1">
              <p className="text-xs font-semibold uppercase tracking-wider text-primary">Welcome back, {name}</p>
              <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">User activity</h1>
              <p className="max-w-2xl text-sm text-muted-foreground">
                Every user's sign-ins, sign-outs, automatic logouts and actions, straight from the database. Read-only.
              </p>
            </div>
            <p className="text-xs text-muted-foreground">Times shown in India time (IST) · sessions end after 60 min of inactivity</p>
          </div>
        </section>

        <Tabs defaultValue="logins">
          <TabsList className="w-auto max-w-full gap-1 rounded-full border bg-muted p-1">
            <TabsTrigger value="logins" className={tab}>
              <LogIn /> Login / logout history
            </TabsTrigger>
            <TabsTrigger value="activity" className={tab}>
              <ScrollText /> Activity log
            </TabsTrigger>
            <TabsTrigger value="status" className={tab}>
              <Activity /> System status
            </TabsTrigger>
          </TabsList>
          <TabsContent value="logins" className="mt-5">
            <LoginHistoryPanel />
          </TabsContent>
          <TabsContent value="activity" className="mt-5">
            <ActivityLog />
          </TabsContent>
          <TabsContent value="status" className="mt-5">
            <StatusPanel q={status} />
          </TabsContent>
        </Tabs>
      </main>
    </div>
  );
}
