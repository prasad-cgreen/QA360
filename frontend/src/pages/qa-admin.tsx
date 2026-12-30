import * as React from "react";
import {
  Award,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  ClipboardCheck,
  ClipboardList,
  Download,
  FileSpreadsheet,
  Gauge,
  LayoutDashboard,
  Loader2,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  UserRound,
  Users,
} from "lucide-react";
import { Stat } from "@/components/audit-log/login-history";
import { GradeBadge } from "@/components/audit/audit-form";
import { saveBlob } from "@/components/audit/export-excel";
import { EmptyState, ErrorState } from "@/components/common";
import { describeRange } from "@/components/review/date-range";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/misc";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/context/auth";
import { api, friendlyMessage } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useAdminAudits, useAdminSummary, type QAScope } from "@/lib/queries";
import type { AdminAuditRow, AdminAuditorStat, CallRange } from "@/lib/types";
import { cn } from "@/lib/utils";

// Same accent, gradient and tab style as the Super Admin portal (pages/superadmin.tsx).
const ACCENT = "oklch(0.47 0.2 290)";
const TAB =
  "gap-2 rounded-xl border-0 px-4 py-2.5 text-sm font-semibold text-muted-foreground transition-colors hover:text-foreground data-[state=active]:bg-[oklch(0.47_0.2_290)] data-[state=active]:text-white data-[state=active]:shadow-sm data-[state=active]:hover:text-white sm:px-5";
const PAGE_SIZE = 25;
const GRADES = ["A+", "A", "B", "C", "D"] as const;
const GRADE_BAR: Record<string, string> = {
  "A+": "bg-success", A: "bg-success/60", B: "bg-info", C: "bg-warning", D: "bg-destructive",
};
const MAX_EXPORT_DAYS = 366;

/* ------------------------------------------------------------------ period -- */
type Mode = "day" | "month" | "custom";
const MODES: { value: Mode; label: string }[] = [
  { value: "day", label: "Day" },
  { value: "month", label: "Month" },
  { value: "custom", label: "Custom" },
];
const pad = (n: number) => String(n).padStart(2, "0");
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const FIRST_YEAR = 2024;
const YEARS = () => Array.from({ length: new Date().getFullYear() - FIRST_YEAR + 1 }, (_, i) => String(new Date().getFullYear() - i));
const iso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const today = () => iso(new Date());
const thisMonth = () => today().slice(0, 7);

function monthRange(ym: string): CallRange {
  const [y, m] = ym.split("-").map(Number);
  if (!y || !m) return null;
  return { from: `${ym}-01`, to: `${ym}-${pad(new Date(y, m, 0).getDate())}` };
}
const spanDays = (r: NonNullable<CallRange>) => (Date.parse(r.to) - Date.parse(r.from)) / 86_400_000;
const pct = (v: number | null) => (v == null ? "—" : `${v.toFixed(2)}%`);
const gradeOf = (v: number | null) => (v == null ? null : v >= 90 ? "A+" : v >= 80 ? "A" : v >= 70 ? "B" : v >= 60 ? "C" : "D");

interface Period {
  mode: Mode;
  day: string;
  month: string;
  from: string;
  to: string;
}
const initialPeriod = (): Period => ({ mode: "month", day: today(), month: thisMonth(), from: `${thisMonth()}-01`, to: today() });

function toRange(p: Period): CallRange | "invalid" {
  if (p.mode === "day") return p.day ? { from: p.day, to: p.day } : "invalid";
  if (p.mode === "month") return monthRange(p.month) ?? "invalid";
  return p.from && p.to && p.from <= p.to ? { from: p.from, to: p.to } : "invalid";
}

/** Day / Month / Custom period, styled like the Super Admin filter bar. */
function PeriodFilter({ value, onChange }: { value: Period; onChange: (p: Period) => void }) {
  const field = "h-10 border-0 bg-transparent font-medium shadow-none focus-visible:outline-none";
  const set = (patch: Partial<Period>) => onChange({ ...value, ...patch });
  const max = today();
  const changed = value.mode !== "month" || value.month !== thisMonth();
  return (
    <div className="flex w-full flex-wrap items-stretch gap-2 sm:w-auto">
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1 rounded-2xl border bg-card p-1.5 shadow-sm sm:flex-none">
        <div role="radiogroup" aria-label="Period" className="flex rounded-xl bg-muted/70 p-0.5">
          {MODES.map((m) => (
            <button key={m.value} type="button" role="radio" aria-checked={value.mode === m.value}
              onClick={() => set({ mode: m.value })}
              className={cn("cursor-pointer rounded-lg px-3 py-1.5 text-[13px] font-semibold transition-colors",
                value.mode === m.value ? "bg-card text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>
              {m.label}
            </button>
          ))}
        </div>
        <span className="mx-1 hidden h-7 w-px bg-border sm:block" aria-hidden />
        <div className="flex min-w-0 flex-1 items-center">
          <CalendarDays className="ml-2 size-4 shrink-0 text-muted-foreground" aria-hidden />
          {value.mode === "day" && (
            <Input type="date" aria-label="Audit date" value={value.day} max={max} onChange={(e) => set({ day: e.target.value })}
              className={cn(field, "w-full min-w-0 sm:w-[10.5rem]")} />
          )}
          {value.mode === "month" && (
            <div className="flex min-w-0 flex-1 items-center gap-1 pl-1">
              <NativeSelect aria-label="Audit month" value={value.month.slice(5, 7)}
                onChange={(e) => set({ month: `${value.month.slice(0, 4)}-${e.target.value}` })}
                className={cn(field, "min-w-0 flex-1 cursor-pointer px-1 sm:w-[7.5rem] sm:flex-none")}>
                {MONTHS.map((m, i) => <option key={m} value={pad(i + 1)}>{m}</option>)}
              </NativeSelect>
              <NativeSelect aria-label="Audit year" value={value.month.slice(0, 4)}
                onChange={(e) => set({ month: `${e.target.value}-${value.month.slice(5, 7)}` })}
                className={cn(field, "w-[5.25rem] cursor-pointer px-1")}>
                {YEARS().map((y) => <option key={y} value={y}>{y}</option>)}
              </NativeSelect>
            </div>
          )}
          {value.mode === "custom" && (
            <div className="flex min-w-0 flex-1 items-center">
              <Input type="date" aria-label="From" title="From" value={value.from} max={value.to || max}
                onChange={(e) => set({ from: e.target.value })} className={cn(field, "w-full min-w-0 sm:w-[9.75rem]")} />
              <span className="px-1 text-muted-foreground">–</span>
              <Input type="date" aria-label="To" title="To" value={value.to} min={value.from || undefined} max={max}
                onChange={(e) => set({ to: e.target.value })} aria-invalid={!!value.from && !!value.to && value.to < value.from}
                className={cn(field, "w-full min-w-0 sm:w-[9.75rem]")} />
            </div>
          )}
        </div>
      </div>
      <Button type="button" variant="outline" className="h-auto min-h-11 rounded-2xl px-4 font-semibold"
        style={{ borderColor: ACCENT, color: ACCENT }} disabled={!changed} onClick={() => onChange(initialPeriod())}>
        <RotateCcw /> <span className="hidden sm:inline">Reset</span>
      </Button>
    </div>
  );
}

/* -------------------------------------------------------------- small bits -- */
const AVATAR_TONES = [
  "bg-primary/15 text-primary",
  "bg-success-soft text-success",
  "bg-info-soft text-info",
  "bg-warning-soft text-warning",
  "bg-danger-soft text-destructive",
];
function initials(name: string): string {
  return name.split(/\s+/).filter(Boolean).map((p) => p[0]).join("").slice(0, 2).toUpperCase() || "?";
}
function AuditorCell({ name, username, admin }: { name: string; username: string; admin?: boolean }) {
  let h = 0;
  for (const ch of username) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return (
    <div className="flex min-w-0 items-center gap-2.5">
      <span className={cn("flex size-9 shrink-0 items-center justify-center rounded-full text-xs font-bold",
        admin ? "bg-[oklch(0.3_0.1_275)] text-white" : AVATAR_TONES[h % AVATAR_TONES.length])} aria-hidden>
        {admin ? <ShieldCheck className="size-4" /> : initials(name || username)}
      </span>
      <div className="min-w-0 leading-tight">
        <div className="truncate font-medium">{name || username}</div>
        <div className="truncate text-[11px] uppercase text-muted-foreground">{username}{admin && " · QA head"}</div>
      </div>
    </div>
  );
}

function ScoreBar({ value }: { value: number | null }) {
  const g = gradeOf(value);
  return (
    <div className="flex min-w-[8.5rem] items-center gap-2">
      <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted" aria-hidden>
        <div className={cn("h-full rounded-full", g ? GRADE_BAR[g] : "bg-transparent")} style={{ width: `${Math.min(100, value ?? 0)}%` }} />
      </div>
      <span className="w-14 text-right text-[13px] font-semibold tabular-nums">{pct(value)}</span>
    </div>
  );
}

function GradeMix({ grades, total }: { grades: Record<string, number>; total: number }) {
  if (!total) return <span className="text-xs text-muted-foreground">No audits</span>;
  const label = GRADES.map((g) => `${g}: ${grades[g] ?? 0}`).join(" · ");
  return (
    <div className="min-w-[9rem]" title={label}>
      <div className="flex h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label={`Grades — ${label}`}>
        {GRADES.map((g) => (grades[g] ? (
          <div key={g} className={GRADE_BAR[g]} style={{ width: `${((grades[g] ?? 0) / total) * 100}%` }} />
        ) : null))}
      </div>
      <div className="mt-1 flex flex-wrap gap-x-2 text-[11px] tabular-nums text-muted-foreground">
        {GRADES.map((g) => (grades[g] ? (
          <span key={g}><span className="font-semibold text-foreground">{g}</span> {grades[g]}</span>
        ) : null))}
      </div>
    </div>
  );
}

function FatalBadge({ n }: { n: number }) {
  return n > 0 ? <Badge variant="danger">{n} fatal</Badge> : <span className="text-xs text-muted-foreground">—</span>;
}

/* -------------------------------------------------------------------- page -- */
/** QA Admin panel (head of the QA team): every auditor's audits and performance, and the same .xlsx downloads. */
export function QAAdminPage() {
  const { state } = useAuth();
  const me = state.status === "authenticated" ? state.user : null;
  return <QADashboard scope="admin" myName={me?.display_name || me?.username || ""} />;
}

/**
 * The QA dashboard: performance by auditor, every audit, and the .xlsx downloads. Shown in the QA Admin panel
 * (scope "admin", with its banner) and, read-only, in the Super Admin portal's QA audits tab (scope "superadmin").
 */
export function QADashboard({ scope, myName = "" }: { scope: QAScope; myName?: string }) {
  const portal = scope === "superadmin";
  const [tab, setTab] = React.useState("performance");
  const [period, setPeriod] = React.useState<Period>(initialPeriod);
  const computed = toRange(period);
  // An unfinished custom range keeps showing the last valid one.
  const [range, setRange] = React.useState<CallRange>(() => toRange(initialPeriod()) as CallRange);
  const rangeKey = computed === "invalid" ? null : `${computed?.from}..${computed?.to}`;
  React.useEffect(() => {
    if (computed !== "invalid") setRange(computed);
    // rangeKey stands for `computed` (a new object every render)
  }, [rangeKey]);

  const [auditor, setAuditor] = React.useState<number | null>(null);
  const [page, setPage] = React.useState(1);
  React.useEffect(() => setPage(1), [range, auditor]);
  const summary = useAdminSummary(range, scope);
  const list = useAdminAudits({ start: range?.from, end: range?.to, auditor_id: auditor ?? undefined, page, page_size: PAGE_SIZE }, scope);
  const s = summary.data;
  const heads = new Set(s?.auditors.filter((a) => a.is_head).map((a) => a.username));

  // Downloads: the period shown, for one auditor (id) or everyone ("all").
  const [busy, setBusy] = React.useState<number | "all" | null>(null);
  const [msg, setMsg] = React.useState<{ tone: "ok" | "err"; text: string } | null>(null);
  const exportBlock = !range ? "Choose a period to download." : spanDays(range) > MAX_EXPORT_DAYS ? "Download at most one year at a time." : null;

  async function download(who: AdminAuditorStat | "all") {
    if (!range || exportBlock) return;
    const id = who === "all" ? undefined : who.id;
    setBusy(id ?? "all");
    setMsg(null);
    try {
      const { blob, filename, count } = await (portal ? api.saQAExport : api.adminExport)(range.from, range.to, id);
      if (count === 0) {
        const name = who === "all" ? "any auditor" : who.name || who.username;
        setMsg({ tone: "err", text: `No audits by ${name} in this period. Nothing was downloaded.` });
      } else {
        saveBlob(blob, filename);
        setMsg({ tone: "ok", text: `Downloaded ${count ?? ""} audit${count === 1 ? "" : "s"} — ${filename}` });
      }
    } catch (err) {
      setMsg({ tone: "err", text: friendlyMessage(err) });
    } finally {
      setBusy(null);
    }
  }

  function showAuditsOf(id: number) {
    setAuditor(id);
    setTab("audits");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  const aPlus = s?.auditors.reduce((n, a) => n + (a.grades["A+"] ?? 0), 0) ?? 0;
  const auditorName = auditor ? s?.auditors.find((a) => a.id === auditor) : undefined;

  return (
    <div className="mx-auto max-w-7xl space-y-5">
      {/* --------------------------------------------------------------- banner -- */}
      {portal ? (
        <section className="flex flex-wrap items-center gap-3 rounded-2xl border bg-card px-4 py-3.5 shadow-sm sm:px-5">
          <span className="flex size-10 shrink-0 items-center justify-center rounded-xl text-white" style={{ background: ACCENT }}>
            <ClipboardList className="size-5" />
          </span>
          <div className="min-w-0 flex-1 leading-tight">
            <h2 className="text-base font-semibold tracking-tight">QA audits</h2>
            <p className="text-xs text-muted-foreground">Every QA auditor's current audits, read-only · the same data and downloads as the QA Admin panel</p>
          </div>
          <Button type="button" variant="outline" className="rounded-full font-semibold" style={{ borderColor: ACCENT, color: ACCENT }}
            onClick={() => void download("all")} disabled={!!exportBlock || busy !== null || !s?.total}
            title={exportBlock ?? (s?.total ? "All auditors in one file, same layout as My Audits" : "No audits in this period")}>
            {busy === "all" ? <Loader2 className="animate-spin" /> : <FileSpreadsheet />}
            <span className="sm:hidden">All (.xlsx)</span>
            <span className="hidden sm:inline">Download all auditors</span>
          </Button>
        </section>
      ) : (
      <section className="overflow-hidden rounded-2xl bg-gradient-to-r from-[oklch(0.24_0.08_275)] via-[oklch(0.3_0.12_285)] to-[oklch(0.36_0.13_300)] text-white shadow-lg">
        <div className="flex flex-wrap items-center gap-3 px-4 py-4 sm:px-6 sm:py-5">
          <span className="flex size-11 shrink-0 items-center justify-center rounded-xl bg-white/15 ring-1 ring-white/25 backdrop-blur">
            <LayoutDashboard className="size-5" />
          </span>
          <div className="min-w-0 flex-1 leading-tight">
            <h1 className="truncate text-lg font-semibold tracking-tight sm:text-xl">QA Admin</h1>
            <p className="truncate text-xs text-white/75 sm:text-[13px]">QA360 · audits and performance of every QA auditor</p>
          </div>
          <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto sm:gap-3">
            {myName && (
              <div className="flex min-w-0 items-center gap-2 rounded-full bg-white/10 py-1 pl-1 pr-3 ring-1 ring-white/20">
                <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-white text-xs font-bold text-[oklch(0.3_0.12_285)]">
                  {initials(myName)}
                </span>
                <div className="min-w-0 leading-tight">
                  <div className="truncate text-sm font-medium">{myName}</div>
                  <div className="text-[11px] text-white/70">Head of QA</div>
                </div>
              </div>
            )}
            <Button type="button" variant="secondary" className="ml-auto rounded-full sm:ml-0"
              onClick={() => void download("all")} disabled={!!exportBlock || busy !== null || !s?.total}
              title={exportBlock ?? (s?.total ? "All auditors in one file, same layout as My Audits" : "No audits in this period")}>
              {busy === "all" ? <Loader2 className="animate-spin" /> : <FileSpreadsheet />}
              <span className="sm:hidden">All (.xlsx)</span>
              <span className="hidden sm:inline">Download all auditors</span>
            </Button>
          </div>
        </div>
      </section>
      )}

      <Tabs value={tab} onValueChange={setTab}>
        {/* ----------------------------------------------------------- toolbar -- */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <TabsList className="h-auto w-full gap-1 rounded-2xl border bg-card p-1.5 shadow-sm sm:w-auto">
            <TabsTrigger value="performance" className={cn(TAB, "flex-1 justify-center sm:flex-none")}>
              <Gauge /> Performance
            </TabsTrigger>
            <TabsTrigger value="audits" className={cn(TAB, "flex-1 justify-center sm:flex-none")}>
              <ClipboardList /> All audits
            </TabsTrigger>
          </TabsList>
          <PeriodFilter value={period} onChange={setPeriod} />
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground">
          <UserRound className="size-4" />
          <span>
            Showing <span className="font-semibold" style={{ color: ACCENT }}>
              {tab === "audits" && auditorName ? auditorName.name || auditorName.username : "all auditors"}
            </span>
          </span>
          <span className="h-4 w-px bg-border" aria-hidden />
          <CalendarDays className="size-4" />
          <span className="font-semibold" style={{ color: ACCENT }}>{describeRange(range)}</span>
          {(summary.isFetching || list.isFetching) && <Loader2 className="size-4 animate-spin" />}
          {computed === "invalid" && <span className="text-destructive">· The "To" date is before the "From" date.</span>}
        </div>

        {msg && (
          <p role={msg.tone === "err" ? "alert" : "status"}
            className={cn("mt-3 break-words rounded-xl border px-4 py-2.5 text-[13px]",
              msg.tone === "ok" ? "border-success/30 bg-success-soft text-success" : "border-destructive/30 bg-danger-soft text-destructive")}>
            {msg.text}
          </p>
        )}

        {/* --------------------------------------------------------------- stats -- */}
        {summary.isError ? (
          <div className="mt-4"><ErrorState error={summary.error} onRetry={() => void summary.refetch()} /></div>
        ) : (
          <div className={cn("mt-4 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5", summary.isPlaceholderData && "opacity-60")}>
            <Stat label="Audits" value={s ? s.total : "…"} icon={ClipboardCheck} tone="primary" hint="Audits submitted in the period (current versions)" />
            <Stat label="Average score" value={s ? pct(s.average_percentage) : "…"} icon={Gauge} tone="success" hint="Average final score of those audits" />
            <Stat label="A+ audits" value={s ? aPlus : "…"} icon={Award} tone="info" hint="Audits graded A+ (90% or more)" />
            <Stat label="Fatal calls" value={s ? s.fatal : "…"} icon={ShieldAlert} tone="danger" hint="Audits marked Fatal (score 0)" />
            <div className="col-span-2 md:col-span-1">
              <Stat label="Active auditors" value={s ? `${s.auditors_with_audits} / ${s.auditors.length}` : "…"} icon={Users} tone="warning"
                hint="Auditors with at least one audit in the period / all QA auditors" />
            </div>
          </div>
        )}

        {/* --------------------------------------------------------- performance -- */}
        <TabsContent value="performance" className="mt-4">
          <Card className="overflow-hidden rounded-xl shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-muted/40 px-4 py-3">
              <div>
                <h2 className="text-sm font-semibold">Performance by QA auditor</h2>
                <p className="text-xs text-muted-foreground">QA head first, then most audits · download one auditor's audits in the Quality Audit Sheet layout.</p>
              </div>
              {exportBlock && <span className="text-xs text-muted-foreground">{exportBlock}</span>}
            </div>
            {!s ? (
              <div className="space-y-3 p-4" aria-busy="true">
                {Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-10 w-full" />)}
              </div>
            ) : s.auditors.length === 0 ? (
              <EmptyState icon={<Users />} title="No QA auditors yet" description="Auditors appear here after their first sign-in." />
            ) : (
              <div className={cn(summary.isPlaceholderData && "opacity-60")}>
                {/* phones and small tablets: one card per auditor */}
                <ul className="divide-y lg:hidden">
                  {s.auditors.map((a) => (
                    <li key={a.id} className={cn("space-y-3 px-4 py-3.5", !a.audits && "opacity-70")}>
                      <div className="flex items-center justify-between gap-2">
                        <AuditorCell name={a.name} username={a.username} admin={a.is_head} />
                        <span className="text-right">
                          <span className="block text-lg font-bold tabular-nums leading-none">{a.audits}</span>
                          <span className="text-[11px] text-muted-foreground">audits</span>
                        </span>
                      </div>
                      <ScoreBar value={a.average_percentage} />
                      <GradeMix grades={a.grades} total={a.audits} />
                      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                        <span className="flex items-center gap-2">
                          <FatalBadge n={a.fatal} />
                          {a.last_audit_date && <>Last audit {formatDate(a.last_audit_date)}</>}
                        </span>
                        <AuditorActions a={a} busy={busy} exportBlock={exportBlock} onView={showAuditsOf} onDownload={download} />
                      </div>
                    </li>
                  ))}
                </ul>
                {/* laptops and desktops: table */}
                <div className="hidden overflow-x-auto lg:block">
                  <Table>
                    <TableHeader>
                      <TableRow className="hover:bg-transparent">
                        <TableHead>QA auditor</TableHead>
                        <TableHead className="text-right">Audits</TableHead>
                        <TableHead>Average score</TableHead>
                        <TableHead>Grades</TableHead>
                        <TableHead>Fatal</TableHead>
                        <TableHead>Last audit</TableHead>
                        <TableHead className="text-right"><span className="sr-only">Actions</span></TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {s.auditors.map((a) => (
                        <TableRow key={a.id} className={cn(!a.audits && "text-muted-foreground")}>
                          <TableCell><AuditorCell name={a.name} username={a.username} admin={a.is_head} /></TableCell>
                          <TableCell className="text-right text-base font-bold tabular-nums text-foreground">{a.audits}</TableCell>
                          <TableCell><ScoreBar value={a.average_percentage} /></TableCell>
                          <TableCell><GradeMix grades={a.grades} total={a.audits} /></TableCell>
                          <TableCell><FatalBadge n={a.fatal} /></TableCell>
                          <TableCell className="whitespace-nowrap text-xs">{a.last_audit_date ? formatDate(a.last_audit_date) : "—"}</TableCell>
                          <TableCell className="text-right">
                            <AuditorActions a={a} busy={busy} exportBlock={exportBlock} onView={showAuditsOf} onDownload={download} />
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              </div>
            )}
          </Card>
        </TabsContent>

        {/* ---------------------------------------------------------- all audits -- */}
        <TabsContent value="audits" className="mt-4 space-y-4">
          <Card className="overflow-hidden rounded-xl shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b bg-muted/40 px-4 py-3">
              <div>
                <h2 className="text-sm font-semibold">Audits</h2>
                <p className="text-xs text-muted-foreground">
                  {list.data ? `${list.data.total} audit${list.data.total === 1 ? "" : "s"} · average ${pct(list.data.average_percentage)} · newest first` : "Loading…"}
                </p>
              </div>
              <label className="flex w-full items-center gap-2 text-sm sm:w-auto">
                <span className="shrink-0 text-muted-foreground">QA auditor</span>
                <NativeSelect value={auditor ?? ""} onChange={(e) => setAuditor(e.target.value ? Number(e.target.value) : null)}
                  className="h-9 w-full min-w-0 sm:w-56" aria-label="Filter by QA auditor">
                  <option value="">All auditors</option>
                  {s?.auditors.map((a) => <option key={a.id} value={a.id}>{a.name || a.username} ({a.audits})</option>)}
                </NativeSelect>
              </label>
            </div>
            {list.isError ? (
              <ErrorState error={list.error} onRetry={() => void list.refetch()} className="border-0" />
            ) : list.isPending ? (
              <div className="space-y-3 p-4" aria-busy="true">
                {Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-10 w-full" />)}
              </div>
            ) : list.data.rows.length === 0 ? (
              <EmptyState icon={<ClipboardList />} title="No audits in this period" description="Choose another period or auditor." />
            ) : (
              <div className={cn(list.isPlaceholderData && "opacity-60")}>
                <ul className="divide-y lg:hidden">
                  {list.data.rows.map((r) => <AuditCard key={r.id} r={r} />)}
                </ul>
                <div className="hidden overflow-x-auto lg:block">
                  <Table>
                    <TableHeader>
                      <TableRow className="hover:bg-transparent">
                        <TableHead>QA auditor</TableHead>
                        <TableHead>Audit date</TableHead>
                        <TableHead>Call date</TableHead>
                        <TableHead>Account / customer</TableHead>
                        <TableHead>Agent</TableHead>
                        <TableHead>Process</TableHead>
                        <TableHead>TL</TableHead>
                        <TableHead className="text-right">Score</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {list.data.rows.map((r) => (
                        <TableRow key={r.id}>
                          <TableCell><AuditorCell name={r.auditor_name} username={r.auditor_username} admin={heads.has(r.auditor_username)} /></TableCell>
                          <TableCell className="whitespace-nowrap text-xs">{formatDate(r.audit_date)}</TableCell>
                          <TableCell className="whitespace-nowrap text-xs">{r.call_date ? formatDate(r.call_date) : "—"}</TableCell>
                          <TableCell>
                            <div className="font-medium">{r.account_id}</div>
                            <div className="max-w-48 truncate text-xs text-muted-foreground" title={r.customer_name ?? ""}>{r.customer_name ?? "—"}</div>
                          </TableCell>
                          <TableCell>
                            <div className="max-w-40 truncate" title={r.agent_name ?? ""}>{r.agent_name ?? "—"}</div>
                            <div className="text-xs text-muted-foreground">{r.employee_id ?? ""}</div>
                          </TableCell>
                          <TableCell className="max-w-44 truncate text-xs" title={r.process_name ?? ""}>{r.process_name ?? "—"}</TableCell>
                          <TableCell className="whitespace-nowrap text-xs">{r.tl_name}</TableCell>
                          <TableCell className="text-right">
                            <span className="inline-flex items-center gap-1.5">
                              <span className="font-semibold tabular-nums">{r.percentage.toFixed(2)}%</span>
                              <GradeBadge grade={r.grade} />
                              {r.fatal && <Badge variant="danger">Fatal</Badge>}
                            </span>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              </div>
            )}
          </Card>
          {list.data && (page > 1 || list.data.has_more) && (
            <div className="flex items-center justify-end gap-2 text-sm">
              <span className="text-muted-foreground">Page {page}</span>
              <Button size="sm" variant="outline" disabled={page <= 1 || list.isFetching} onClick={() => setPage((p) => p - 1)}>
                <ChevronLeft /> Prev
              </Button>
              <Button size="sm" variant="outline" disabled={!list.data.has_more || list.isFetching} onClick={() => setPage((p) => p + 1)}>
                Next <ChevronRight />
              </Button>
            </div>
          )}
        </TabsContent>
      </Tabs>

      <p className="text-xs text-muted-foreground">
        Source: <code>c360_qa_audits</code> (current version of each audit; earlier versions are kept as history). Dates are audit dates
        (India). Downloads use the same Quality Audit Sheet layout as My Audits, up to one year per file.
      </p>
    </div>
  );
}

function AuditorActions({ a, busy, exportBlock, onView, onDownload }: {
  a: AdminAuditorStat;
  busy: number | "all" | null;
  exportBlock: string | null;
  onView: (id: number) => void;
  onDownload: (a: AdminAuditorStat) => void;
}) {
  return (
    <span className="inline-flex gap-1.5">
      <Button type="button" size="sm" variant="ghost" disabled={!a.audits} onClick={() => onView(a.id)}>
        <ClipboardList /> View
      </Button>
      <Button type="button" size="sm" variant="outline" disabled={!a.audits || !!exportBlock || busy !== null}
        onClick={() => onDownload(a)} aria-label={`Download the audits of ${a.name || a.username}`}
        style={a.audits && !exportBlock ? { borderColor: ACCENT, color: ACCENT } : undefined}>
        {busy === a.id ? <Loader2 className="animate-spin" /> : <Download />} .xlsx
      </Button>
    </span>
  );
}

function AuditCard({ r }: { r: AdminAuditRow }) {
  return (
    <li className="space-y-2 px-4 py-3.5">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="font-semibold">{r.account_id}</div>
          <div className="truncate text-xs text-muted-foreground">{r.customer_name ?? "—"}</div>
        </div>
        <span className="inline-flex shrink-0 items-center gap-1.5">
          <span className="font-semibold tabular-nums">{r.percentage.toFixed(2)}%</span>
          <GradeBadge grade={r.grade} />
        </span>
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
        <dt className="text-muted-foreground">QA auditor</dt><dd className="truncate text-right font-medium">{r.auditor_name}</dd>
        <dt className="text-muted-foreground">Agent</dt><dd className="truncate text-right">{r.agent_name ?? "—"}</dd>
        <dt className="text-muted-foreground">TL</dt><dd className="truncate text-right">{r.tl_name}</dd>
        <dt className="text-muted-foreground">Audit / call date</dt>
        <dd className="text-right">{formatDate(r.audit_date)} · {r.call_date ? formatDate(r.call_date) : "—"}</dd>
      </dl>
      {r.fatal && <Badge variant="danger">Fatal call</Badge>}
    </li>
  );
}
