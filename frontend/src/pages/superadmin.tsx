import * as React from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Activity, AlertCircle, ClipboardList, Eye, EyeOff, Loader2, LogIn, LogOut, ScrollText, ShieldCheck, Users } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/misc";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { LoginHistoryFilters, LoginHistoryPanel, type Filters } from "@/components/audit-log/login-history";
import { UsersPanel } from "@/components/superadmin/users-panel";
import { ActivityLog } from "@/pages/audit";
import { QADashboard } from "@/pages/qa-admin";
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
              <AlertDescription>Your session ended: sessions last 8 hours from sign-in. Please sign in again.</AlertDescription>
            </div>
          </Alert>
        )}
        {reason === "logout_unconfirmed" && !error && (
          <Alert variant="warning">
            <AlertCircle />
            <div>
              <AlertTitle>Sign-out not confirmed</AlertTitle>
              <AlertDescription>
                The server could not be reached. The session will end automatically 8 hours after sign-in.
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
  const [activeTab, setActiveTab] = React.useState("logins");
  const [loginDraft, setLoginDraft] = React.useState<Filters>({});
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
    "gap-1.5 rounded-xl px-3.5 py-2.5 text-sm font-semibold text-muted-foreground transition-colors hover:text-foreground data-[state=active]:bg-[oklch(0.47_0.2_290)] data-[state=active]:text-white data-[state=active]:shadow-sm data-[state=active]:hover:text-white";

  return (
    <div className="min-h-dvh bg-muted/40">
      {/* ------------------------------------------------------------ top bar -- */}
      <header className="sticky top-0 z-20 bg-gradient-to-r from-[oklch(0.24_0.08_275)] via-[oklch(0.3_0.12_285)] to-[oklch(0.36_0.13_300)] text-white shadow-lg">
        <div className="mx-auto flex max-w-[88rem] items-center gap-3 px-4 py-3 sm:px-6">
          <span className="flex size-10 items-center justify-center rounded-xl bg-white/15 ring-1 ring-white/25 backdrop-blur">
            <ShieldCheck className="size-5" />
          </span>
          <div className="min-w-0 leading-tight">
            <div className="truncate text-base font-semibold tracking-tight">Super Admin</div>
            <div className="truncate text-[11px] text-white/70">QA360 · accounts, audits and activity</div>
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

      <main className="mx-auto max-w-[88rem] space-y-5 px-4 py-6 sm:px-6">
        <Tabs value={activeTab} onValueChange={setActiveTab}>
          {/* ONE line, always: the tabs and (on Login / logout history) All Users, dates and Reset sit side by side and
              never wrap to a second row. Sized to fit from a 1366 px screen up; on a narrower window the line scrolls
              sideways instead of breaking. Keep it this way when adding tabs or filters. */}
          <div className="-my-1 flex flex-nowrap items-center justify-between gap-2 overflow-x-auto py-1 [scrollbar-width:thin]">
            <TabsList className="h-auto w-auto shrink-0 justify-start gap-1 rounded-2xl border bg-card p-1.5 shadow-sm">
              <TabsTrigger value="logins" className={tab}>
                <LogIn /> Login / logout history
              </TabsTrigger>
              <TabsTrigger value="activity" className={tab}>
                <ScrollText /> Activity log
              </TabsTrigger>
              <TabsTrigger value="users" className={tab}>
                <Users /> Users
              </TabsTrigger>
              <TabsTrigger value="qa" className={tab}>
                <ClipboardList /> QA audits
              </TabsTrigger>
              <TabsTrigger value="status" className={tab}>
                <Activity /> System status
              </TabsTrigger>
            </TabsList>
            {activeTab === "logins" ? (
              <LoginHistoryFilters draft={loginDraft} setDraft={setLoginDraft} />
            ) : activeTab === "qa" ? null : (
              <p className="shrink-0 whitespace-nowrap text-xs text-muted-foreground">
                Times in IST · sessions end 8 h after sign-in
              </p>
            )}
          </div>
          <TabsContent value="logins" className="mt-5">
            <LoginHistoryPanel draft={loginDraft} />
          </TabsContent>
          <TabsContent value="activity" className="mt-5">
            <ActivityLog />
          </TabsContent>
          <TabsContent value="users" className="mt-5">
            <UsersPanel />
          </TabsContent>
          <TabsContent value="qa" className="mt-5">
            <QADashboard scope="superadmin" />
          </TabsContent>
          <TabsContent value="status" className="mt-5">
            <StatusPanel q={status} />
          </TabsContent>
        </Tabs>
      </main>
    </div>
  );
}
