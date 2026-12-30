import * as React from "react";
import {
  CalendarDays,
  ChevronDown,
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
import { Input, NativeSelect } from "@/components/ui/input";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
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

export const STAT_TONES = {
  success: { icon: "bg-success-soft text-success", bar: "bg-success" },
  danger: { icon: "bg-danger-soft text-destructive", bar: "bg-destructive" },
  info: { icon: "bg-info-soft text-info", bar: "bg-info" },
  warning: { icon: "bg-warning-soft text-warning", bar: "bg-warning" },
  primary: { icon: "bg-primary/10 text-primary", bar: "bg-primary" },
} as const;

/** Stat card of the Super Admin portal (also used by the QA Admin panel). */
export function Stat({
  label,
  value,
  hint,
  icon: Icon,
  tone,
}: {
  label: string;
  value: React.ReactNode;
  hint: string;
  icon: React.ComponentType<{ className?: string }>;
  tone: keyof typeof STAT_TONES;
}) {
  const t = STAT_TONES[tone];
  return (
    <div
      className="group rounded-xl border bg-card p-3 shadow-sm transition-all duration-200 hover:-translate-y-0.5 hover:border-foreground/20 hover:shadow-md"
      title={hint}
    >
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-[10px] font-medium uppercase tracking-wider text-muted-foreground">{label}</div>
          <div className="mt-0.5 text-2xl font-bold tabular-nums tracking-tight">{value}</div>
        </div>
        <span
          className={cn(
            "flex size-9 shrink-0 items-center justify-center rounded-lg transition-transform duration-200 group-hover:scale-110",
            t.icon,
          )}
        >
          <Icon className="size-4" />
        </span>
      </div>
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
export type Filters = { username?: string; start?: string; end?: string };

/** "05 Dec 2026", "01 Dec 2026 – 05 Dec 2026", "from 01 Dec 2026", or "all dates". */
function describeDates(f: Filters): string {
  if (f.start && f.end) return f.start === f.end ? day(f.start, shortDayFmt) : `${day(f.start, shortDayFmt)} – ${day(f.end, shortDayFmt)}`;
  if (f.start) return `from ${day(f.start, shortDayFmt)}`;
  if (f.end) return `up to ${day(f.end, shortDayFmt)}`;
  return "All dates";
}

/** User filter: native-looking closed field (icon + value + chevron), but a fully left-aligned
 * dropdown list (a native <select>'s option list can't be un-indented, so this uses a menu). */
function UserSelect({
  users,
  value,
  onChange,
  loading,
}: {
  users: PortalUser[];
  value: string;
  onChange: (v: string) => void;
  loading: boolean;
}) {
  const byId = (a: PortalUser, b: PortalUser) => a.id - b.id; // creation order (Nandita, Supriya, Ruchika, Sakshi, Anchal)
  const regular = users.filter((u) => u.role !== "super_admin").sort(byId);
  const supers = users.filter((u) => u.role === "super_admin").sort(byId);
  const label = (u: PortalUser) =>
    `${u.username}${u.display_name && u.display_name !== u.username ? ` (${u.display_name})` : ""}${u.is_active ? "" : " · disabled"}`;
  const selected = value ? [...supers, ...regular].find((u) => u.username === value) : undefined;
  const display = value ? (selected ? label(selected) : value) : "All Users";
  const group = "px-2 pb-1 pt-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground";

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        disabled={loading}
        aria-label="Filter by user"
        title={value ? display : "Filter by user"}
        className="flex h-11 w-[9rem] items-center gap-2 rounded-md pl-3 pr-2 text-left text-sm font-medium outline-none focus-visible:outline-none disabled:opacity-50"
      >
        <Users className="size-4 shrink-0 text-muted-foreground" />
        <span className="flex-1 truncate">{display}</span>
        <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="max-h-80 w-64 overflow-y-auto">
        <DropdownMenuItem onSelect={() => onChange("")}>All Users</DropdownMenuItem>
        {supers.length > 0 && <div className={group}>Super Admin</div>}
        {supers.map((u) => (
          <DropdownMenuItem key={u.username} onSelect={() => onChange(u.username)}>
            {label(u)}
          </DropdownMenuItem>
        ))}
        {regular.length > 0 && <div className={group}>Users</div>}
        {regular.map((u) => (
          <DropdownMenuItem key={u.username} onSelect={() => onChange(u.username)}>
            {label(u)}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Compact filter toolbar on the right of the Super Admin tabs, on the SAME line as the tabs (never a second row).
 * Its widths are sized so tabs + this toolbar fit one line from a 1366 px screen up; keep them in step with the
 * tab padding in pages/superadmin.tsx if either changes. */
export function LoginHistoryFilters({
  draft,
  setDraft,
}: {
  draft: Filters;
  setDraft: React.Dispatch<React.SetStateAction<Filters>>;
}) {
  const users = useSuperAdminUsers();
  const badRange = Boolean(draft.start && draft.end && draft.end < draft.start);
  const filtered = Boolean(draft.username || draft.start || draft.end);
  const ACCENT = "oklch(0.47 0.2 290)";
  const field = "h-11 border-0 bg-transparent font-medium shadow-none focus-visible:outline-none";
  return (
    <div className="flex shrink-0 flex-nowrap items-center gap-3">
      <div className="flex items-center gap-1 rounded-2xl border bg-card px-2 py-1 shadow-sm">
        {/* user */}
        <UserSelect
          users={users.data?.users ?? []}
          value={draft.username ?? ""}
          onChange={(v) => setDraft((d) => ({ ...d, username: v || undefined }))}
          loading={users.isPending}
        />
        <span className="mx-1 h-7 w-px bg-border" aria-hidden />
        {/* from */}
        <div className="relative">
          <CalendarDays className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="date"
            aria-label="From (IST)"
            title="From (IST)"
            value={draft.start ?? ""}
            max={draft.end || undefined}
            onChange={(e) => setDraft((d) => ({ ...d, start: e.target.value || undefined }))}
            className={cn(field, "w-[9.625rem] pl-8 pr-1.5")}
          />
        </div>
        <span className="px-1 text-muted-foreground">–</span>
        {/* to */}
        <div className="relative">
          <CalendarDays className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="date"
            aria-label="To (IST)"
            title="To (IST)"
            value={draft.end ?? ""}
            min={draft.start || undefined}
            onChange={(e) => setDraft((d) => ({ ...d, end: e.target.value || undefined }))}
            className={cn(field, "w-[9.625rem] pl-8 pr-1.5")}
            aria-invalid={badRange || undefined}
          />
        </div>
      </div>
      <Button
        type="button"
        variant="outline"
        className="h-[3.25rem] rounded-2xl px-3 font-semibold"
        style={{ borderColor: ACCENT, color: ACCENT }}
        onClick={() => setDraft({})}
        disabled={!filtered}
      >
        <RotateCcw /> Reset
      </Button>
    </div>
  );
}

export function LoginHistoryPanel({ draft = {} }: { draft?: Filters }) {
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

  return (
    <div className="space-y-4">
      {badRange && <p className="text-xs text-destructive">The "To" date is before the "From" date.</p>}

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
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <UserRound className="size-4" />
            <span>
              Showing{" "}
              <span className="font-semibold" style={{ color: "oklch(0.47 0.2 290)" }}>
                {applied.username ?? "all users"}
              </span>
            </span>
            <span className="h-4 w-px bg-border" aria-hidden />
            <CalendarDays className="size-4" />
            <span className="font-semibold" style={{ color: "oklch(0.47 0.2 290)" }}>
              {describeDates(applied)}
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
              hint="Ended by the 8-hour session limit (or inactivity, in older records)"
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
