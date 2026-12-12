import * as React from "react";
import {
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  Loader2,
  LogIn,
  LogOut,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Timer,
  UserRound,
  Users,
  Wifi,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, Label, NativeSelect } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/misc";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { EmptyState, ErrorState } from "@/components/common";
import { useLoginHistory, useSuperAdminUsers } from "@/lib/queries";
import type { LoginDailyCount, LoginHistoryRow, PortalUser } from "@/lib/types";
import { cn } from "@/lib/utils";

// Always India time, with seconds, so values match the *_ist columns of c360_login_history.
const istFmt = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata",
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const dayFmt = new Intl.DateTimeFormat("en-IN", { timeZone: "UTC", weekday: "short", day: "2-digit", month: "short", year: "numeric" });
const shortDayFmt = new Intl.DateTimeFormat("en-IN", { timeZone: "UTC", day: "2-digit", month: "short", year: "numeric" });

function ist(v: string | null): string {
  if (!v) return "—";
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? v : istFmt.format(d);
}

function day(v: string, fmt = dayFmt): string {
  const d = new Date(`${v}T00:00:00Z`);
  return Number.isNaN(d.getTime()) ? v : fmt.format(d);
}

function duration(s: number | null): string {
  if (s === null) return "—";
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h) return `${h} h ${m} min`;
  if (m) return `${m} min`;
  return `${s} s`;
}

const REASON: Record<string, { label: string; tone: "success" | "neutral" | "warning" | "danger" | "info" }> = {
  signed_out: { label: "Signed out", tone: "success" },
  idle_timeout: { label: "Auto logout (inactive)", tone: "warning" },
  session_expired: { label: "Auto logout (session limit)", tone: "warning" },
  revoked: { label: "Revoked by admin", tone: "warning" },
  user_deleted: { label: "User deleted", tone: "warning" },
  not_tracked: { label: "Not recorded", tone: "neutral" },
};

function Ended({ r }: { r: LoginHistoryRow }) {
  if (r.result !== "ok") return <span className="text-muted-foreground">—</span>;
  if (r.active) return <Badge variant="info">Still signed in</Badge>;
  const m = r.logout_reason ? REASON[r.logout_reason] : undefined;
  return <Badge variant={m?.tone ?? "neutral"}>{m?.label ?? r.logout_reason ?? "—"}</Badge>;
}

const STAT_TONES = {
  success: { icon: "bg-success-soft text-success", bar: "bg-success" },
  danger: { icon: "bg-danger-soft text-destructive", bar: "bg-destructive" },
  info: { icon: "bg-info-soft text-info", bar: "bg-info" },
  warning: { icon: "bg-warning-soft text-warning", bar: "bg-warning" },
  primary: { icon: "bg-primary/10 text-primary", bar: "bg-primary" },
} as const;

function Stat({
  label,
  value,
  hint,
  icon: Icon,
  tone,
}: {
  label: string;
  value: number;
  hint: string;
  icon: React.ComponentType<{ className?: string }>;
  tone: keyof typeof STAT_TONES;
}) {
  const t = STAT_TONES[tone];
  return (
    <div className="relative overflow-hidden rounded-xl border bg-card p-4 shadow-sm transition-shadow hover:shadow-md" title={hint}>
      <span className={cn("absolute inset-x-0 top-0 h-1", t.bar)} aria-hidden />
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="truncate text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">{label}</div>
          <div className="mt-1 text-3xl font-bold tabular-nums tracking-tight">{value}</div>
        </div>
        <span className={cn("flex size-10 shrink-0 items-center justify-center rounded-xl", t.icon)}>
          <Icon className="size-5" />
        </span>
      </div>
      <p className="mt-2 line-clamp-1 text-xs text-muted-foreground">{hint}</p>
    </div>
  );
}

// A stable colour per username for the avatar circles.
const AVATAR_TONES = [
  "bg-primary/15 text-primary",
  "bg-success-soft text-success",
  "bg-info-soft text-info",
  "bg-warning-soft text-warning",
  "bg-danger-soft text-destructive",
];
function UserCell({ username, role }: { username: string; role?: string | null }) {
  let h = 0;
  for (const ch of username) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const isSuper = role === "super_admin";
  return (
    <div className="flex items-center gap-2.5">
      <span
        className={cn(
          "flex size-8 shrink-0 items-center justify-center rounded-full text-xs font-bold uppercase",
          isSuper ? "bg-[oklch(0.3_0.1_275)] text-white" : AVATAR_TONES[h % AVATAR_TONES.length],
        )}
        aria-hidden
      >
        {isSuper ? <ShieldCheck className="size-4" /> : username.slice(0, 2)}
      </span>
      <div className="min-w-0 leading-tight">
        <div className="truncate font-medium">{username}</div>
        {role && <div className="text-[11px] capitalize text-muted-foreground">{role.replace(/_/g, " ")}</div>}
      </div>
    </div>
  );
}

type View = "signins" | "daily";
type Filters = { username?: string; start?: string; end?: string };

/** "05 Dec 2026", "01 Dec 2026 – 05 Dec 2026", "from 01 Dec 2026", or "all dates". */
function describeDates(f: Filters): string {
  if (f.start && f.end) return f.start === f.end ? day(f.start, shortDayFmt) : `${day(f.start, shortDayFmt)} – ${day(f.end, shortDayFmt)}`;
  if (f.start) return `from ${day(f.start, shortDayFmt)}`;
  if (f.end) return `up to ${day(f.end, shortDayFmt)}`;
  return "all dates";
}

function UserOptions({ users }: { users: PortalUser[] }) {
  const regular = users.filter((u) => u.role !== "super_admin");
  const supers = users.filter((u) => u.role === "super_admin");
  const label = (u: PortalUser) =>
    `${u.username}${u.display_name && u.display_name !== u.username ? ` (${u.display_name})` : ""}${u.is_active ? "" : " · disabled"}`;
  return (
    <>
      <option value="">All users</option>
      {supers.length > 0 && (
        <optgroup label="Super Admin accounts">
          {supers.map((u) => (
            <option key={u.username} value={u.username}>
              {label(u)}
            </option>
          ))}
        </optgroup>
      )}
      {regular.length > 0 && (
        <optgroup label="Users">
          {regular.map((u) => (
            <option key={u.username} value={u.username}>
              {label(u)}
            </option>
          ))}
        </optgroup>
      )}
    </>
  );
}

export function LoginHistoryPanel() {
  const users = useSuperAdminUsers();
  const [draft, setDraft] = React.useState<Filters>({});
  const [view, setView] = React.useState<View>("signins");
  const [page, setPage] = React.useState(1);
  const pageSize = 100;

  const badRange = Boolean(draft.start && draft.end && draft.end < draft.start);
  // Search runs by itself whenever the user or a date changes (an invalid range waits for a valid one).
  // Only "From" chosen = that single day.
  const [applied, setApplied] = React.useState<Filters>({});
  React.useEffect(() => {
    if (badRange) return;
    setPage(1);
    setApplied({ username: draft.username || undefined, start: draft.start || undefined, end: draft.end || draft.start || undefined });
  }, [draft.username, draft.start, draft.end, badRange]);
  const q = useLoginHistory({ page, page_size: pageSize, ...applied });
  const filtered = Boolean(draft.username || draft.start || draft.end);

  function reset() {
    setDraft({});
  }

  return (
    <div className="space-y-5">
      {/* -------------------------------------------------------------- filters -- */}
      <Card className="rounded-xl p-4 shadow-sm">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)_auto] lg:items-end">
          <div className="space-y-1.5">
            <Label htmlFor="lh-user" className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              <Users className="size-3.5" /> User
            </Label>
            <NativeSelect
              id="lh-user"
              value={draft.username ?? ""}
              onChange={(e) => setDraft((d) => ({ ...d, username: e.target.value || undefined }))}
              className="h-10 w-full"
              disabled={users.isPending}
            >
              <UserOptions users={users.data?.users ?? []} />
            </NativeSelect>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="lh-from" className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              <CalendarDays className="size-3.5" /> From (IST)
            </Label>
            <Input
              id="lh-from"
              type="date"
              value={draft.start ?? ""}
              max={draft.end || undefined}
              onChange={(e) => setDraft((d) => ({ ...d, start: e.target.value || undefined }))}
              className="h-10 w-full"
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="lh-to" className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              <CalendarDays className="size-3.5" /> To (IST)
            </Label>
            <Input
              id="lh-to"
              type="date"
              value={draft.end ?? ""}
              min={draft.start || undefined}
              onChange={(e) => setDraft((d) => ({ ...d, end: e.target.value || undefined }))}
              className="h-10 w-full"
              aria-invalid={badRange || undefined}
            />
          </div>
          <div className="flex sm:col-span-2 lg:col-span-1">
            <Button type="button" variant="outline" className="h-10 w-full lg:w-auto" onClick={reset} disabled={!filtered}>
              <RotateCcw /> Reset
            </Button>
          </div>
        </div>
        {badRange && <p className="mt-2 text-xs text-destructive">The "To" date is before the "From" date.</p>}
        {users.isError && <p className="mt-2 text-xs text-muted-foreground">Could not load the user list; showing all users.</p>}
      </Card>

      {/* --------------------------------------------------------------- results -- */}
      {q.isPending ? (
        <Card className="space-y-3 p-4">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} className="h-6 w-full" />
          ))}
        </Card>
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        <div className={cn("space-y-4", q.isPlaceholderData && "opacity-60")}>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
            <UserRound className="size-4" />
            <span>
              Showing <span className="font-medium text-foreground">{applied.username ?? "all users"}</span>
              {" · "}
              <CalendarDays className="mb-0.5 inline size-4" /> {describeDates(applied)}
            </span>
            {q.isFetching && <Loader2 className="size-4 animate-spin" />}
          </div>

          <div className="grid grid-cols-1 gap-3 min-[420px]:grid-cols-2 md:grid-cols-3 xl:grid-cols-5">
            <Stat label="Logins" value={q.data.totals.logins} icon={LogIn} tone="success" hint="Successful sign-ins" />
            <Stat
              label="Failed logins"
              value={q.data.totals.failed_logins}
              icon={ShieldAlert}
              tone="danger"
              hint="Wrong password, unknown user, locked or wrong portal"
            />
            <Stat label="Logouts" value={q.data.totals.logouts} icon={LogOut} tone="primary" hint="Sign out clicked" />
            <Stat
              label="Auto logouts"
              value={q.data.totals.auto_logouts}
              icon={Timer}
              tone="warning"
              hint="Ended by inactivity or session limit"
            />
            <Stat label="Signed in now" value={q.data.totals.active} icon={Wifi} tone="info" hint="Sessions still open" />
          </div>

          <Card className="overflow-hidden rounded-xl shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b bg-muted/40 px-4 py-3">
              <div>
                <h3 className="text-sm font-semibold">{view === "signins" ? "Sign-ins" : "Per day"}</h3>
                <p className="text-xs text-muted-foreground">
                  {view === "signins"
                    ? "Every sign-in attempt with its sign-out time, newest first."
                    : "Logins, failures and logouts per user per day (India time)."}
                </p>
              </div>
              <label className="flex items-center gap-2 text-sm">
                <span className="text-muted-foreground">View</span>
                <NativeSelect
                  value={view}
                  onChange={(e) => setView(e.target.value as View)}
                  className="h-9 w-36"
                  aria-label="Choose section"
                >
                  <option value="signins">Sign-ins</option>
                  <option value="daily">Per day</option>
                </NativeSelect>
              </label>
            </div>
            {view === "signins" ? <SignIns rows={q.data.rows} /> : <PerDay rows={q.data.daily} />}
          </Card>

          {view === "signins" && (q.data.rows.length > 0 || page > 1) && (
            <div className="flex items-center justify-end gap-2 text-sm">
              <span className="text-muted-foreground">Page {q.data.page}</span>
              <Button size="sm" variant="outline" disabled={page <= 1 || q.isFetching} onClick={() => setPage((p) => p - 1)}>
                <ChevronLeft /> Prev
              </Button>
              <Button size="sm" variant="outline" disabled={!q.data.has_more || q.isFetching} onClick={() => setPage((p) => p + 1)}>
                Next <ChevronRight />
              </Button>
            </div>
          )}

          <p className="text-xs text-muted-foreground">
            Source: <code>{q.data.source}</code> (daily totals: view <code>c360_login_daily</code>). Times are India time.
            {q.data.tracked_since && (
              <> Sign-ins before {ist(q.data.tracked_since)} were imported from <code>c360_audit_log</code>, which never recorded when they ended.</>
            )}
          </p>
        </div>
      )}
    </div>
  );
}

function SignIns({ rows }: { rows: LoginHistoryRow[] }) {
  if (rows.length === 0)
    return <EmptyState icon={<LogIn />} title="No sign-ins" description="Nothing recorded for this user and date range." />;
  return (
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead>User</TableHead>
            <TableHead>Result</TableHead>
            <TableHead>Signed in (IST)</TableHead>
            <TableHead>Signed out (IST)</TableHead>
            <TableHead>How it ended</TableHead>
            <TableHead>Duration</TableHead>
            <TableHead>IP</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((r) => (
            <TableRow key={r.id}>
              <TableCell>
                <UserCell username={r.username} role={r.role} />
              </TableCell>
              <TableCell>
                <Badge variant={r.result === "ok" ? "success" : "danger"}>
                  {r.result === "ok" ? "Signed in" : r.result.replace(/_/g, " ")}
                </Badge>
              </TableCell>
              <TableCell className="whitespace-nowrap text-xs">{ist(r.login_at)}</TableCell>
              <TableCell className="whitespace-nowrap text-xs">{ist(r.logout_at)}</TableCell>
              <TableCell className="whitespace-nowrap">
                <Ended r={r} />
              </TableCell>
              <TableCell className="whitespace-nowrap text-xs">{duration(r.duration_s)}</TableCell>
              <TableCell className="font-mono text-xs">{r.ip ?? "—"}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

function PerDay({ rows }: { rows: LoginDailyCount[] }) {
  if (rows.length === 0)
    return <EmptyState icon={<LogIn />} title="No activity" description="Nothing recorded for this user and date range." />;
  return (
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead>Day (IST)</TableHead>
            <TableHead>User</TableHead>
            <TableHead className="text-right">Logins</TableHead>
            <TableHead className="text-right">Failed</TableHead>
            <TableHead className="text-right">Logouts</TableHead>
            <TableHead className="text-right">Auto logouts</TableHead>
            <TableHead className="text-right">Still signed in</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((d) => (
            <TableRow key={`${d.day}-${d.username}`}>
              <TableCell className="whitespace-nowrap">{day(d.day)}</TableCell>
              <TableCell>
                <UserCell username={d.username} />
              </TableCell>
              <TableCell className="text-right tabular-nums">{d.logins}</TableCell>
              <TableCell className={cn("text-right tabular-nums", d.failed_logins > 0 && "text-destructive")}>
                {d.failed_logins}
              </TableCell>
              <TableCell className="text-right tabular-nums">{d.logouts}</TableCell>
              <TableCell className="text-right tabular-nums">{d.auto_logouts}</TableCell>
              <TableCell className="text-right tabular-nums">{d.active}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}
