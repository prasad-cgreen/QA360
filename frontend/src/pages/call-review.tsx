import * as React from "react";
import {
  CalendarDays,
  CheckCircle2,
  ChevronDown,
  Database,
  FileText,
  Headphones,
  LayoutGrid,
  Link2,
  ListChecks,
  Loader2,
  Mic,
  MicOff,
  Phone,
  PhoneIncoming,
  PhoneMissed,
  RotateCcw,
  Search,
  SearchX,
  ShieldCheck,
  UserRound,
  X,
} from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { CollapseHeader, useCollapsed } from "@/components/ui/collapse";
import { Skeleton } from "@/components/ui/misc";
import { ErrorState, StatusBadge } from "@/components/common";
import { FieldValueView } from "@/components/customer/field-value";
import { CUSTOMER_FIELD_ORDER, FIELD_META, LOAN_FIELD_ORDER, orderedKeys } from "@/components/customer/fields";
import { AuditForm, GradeBadge } from "@/components/audit/audit-form";
import { ExportExcelButton } from "@/components/audit/export-excel";
import { AgentPerformanceCard } from "@/components/review/agent-performance";
import { AudioPlayer } from "@/components/review/audio-player";
import { DateRangePicker, describeRange } from "@/components/review/date-range";
import { useAuth } from "@/context/auth";
import { SourceTag, SourcesProvider, SourcesToggle, useSources } from "@/context/sources";
import { useReportDataSource, useSessionData } from "@/context/session-data";
import { dpdTone, formatDate, formatDateTime, formatMoney, humanize, isEmpty } from "@/lib/format";
import { api, ApiError } from "@/lib/api";
import { TRANSCRIPT_WAITING, useCalls, useOverview, useQAContext, useQAForm, useTranscript } from "@/lib/queries";
import { validateQuery } from "@/lib/validation";
import type {
  CallCategory,
  CallField,
  CallRange,
  CallRecording,
  CallsResponse,
  FieldValue,
  OverviewLoan,
  OverviewResponse,
  QAAudit,
  QAAuditFields,
  QAContext,
  TranscriptResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";

/* ------------------------------------------------------------------ helpers -- */
function time12(v: FieldValue | undefined): string | null {
  if (isEmpty(v)) return null;
  const m = /^(\d{1,2}):(\d{2})/.exec(String(v));
  if (!m) return String(v);
  const h = Number(m[1]);
  return `${String(((h + 11) % 12) + 1).padStart(2, "0")}:${m[2]} ${h < 12 ? "AM" : "PM"}`;
}

/** Stable id of a listed call (call_refs are re-signed on every fetch, so they can't identify a selection). */
const recKey = (r: CallRecording) => r.key ?? String(r.fields.recording_url);
type SavedAction = "submitted" | "updated";
/** An unanswered call listed without a recording: details only. */
const noRecording = (r: CallRecording | undefined) => r?.has_recording === false;

/** Answered / Unanswered group of a recording, by cdr_outcomes.call_status (server-classified; fallback for safety). */
const catOf = (r: CallRecording): CallCategory =>
  r.category ?? (String(r.fields.call_status ?? "").trim().toLowerCase() === "answered" ? "answered" : "unanswered");

const CATEGORY_META: Record<CallCategory, { label: string; empty: string }> = {
  answered: { label: "Answered", empty: "No answered call recordings for the selected date." },
  unanswered: { label: "Unanswered", empty: "No unanswered calls for the selected date." },
};

function countByCategory(recs: CallRecording[] | undefined): Record<CallCategory, number> {
  const out: Record<CallCategory, number> = { answered: 0, unanswered: 0 };
  for (const r of recs ?? []) out[catOf(r)] += 1;
  return out;
}

/** The Answered / Unanswered switch above the recording picker (Recording & Transcript and Call Under Audit). */
function CategoryTabs({
  value,
  onChange,
  counts,
}: {
  value: CallCategory;
  onChange: (c: CallCategory) => void;
  counts: Record<CallCategory, number>;
}) {
  return (
    <div>
      <div role="radiogroup" aria-label="Call status" className="inline-flex w-full rounded-lg border bg-muted/50 p-0.5">
        {(["answered", "unanswered"] as const).map((c) => {
          const active = c === value;
          return (
            <button key={c} type="button" role="radio" aria-checked={active} onClick={() => onChange(c)}
              title={c === "answered" ? "cdr_outcomes.call_status = Answered" : "cdr_outcomes.call_status ≠ Answered (Unanswered)"}
              className={cn(
                "flex flex-1 cursor-pointer items-center justify-center gap-2 rounded-md px-3 py-1.5 text-[13px] font-medium transition-colors",
                active ? "bg-card text-foreground shadow-xs" : "text-muted-foreground hover:text-foreground",
              )}>
              {c === "answered" ? <PhoneIncoming className="size-3.5" /> : <PhoneMissed className="size-3.5" />}
              {CATEGORY_META[c].label}
              <span className={cn("tabular rounded-full px-1.5 text-[11px]",
                active ? (c === "answered" ? "bg-success-soft text-success" : "bg-warning-soft text-warning") : "bg-muted")}>
                {counts[c]}
              </span>
            </button>
          );
        })}
      </div>
      <Src source="cdr_outcomes.call_status" />
    </div>
  );
}

/** Empty state inside a category (the switch stays visible so the other group can be opened). */
function CategoryEmpty({ category, calls }: { category: CallCategory; calls: CallsResponse | undefined }) {
  const total = calls?.summary.recordings ?? 0;
  const nothing = total === 0 && (calls?.unrecorded?.length ?? 0) === 0;
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-4 py-8 text-center">
      <MicOff className="size-7 text-muted-foreground" />
      <p className="text-sm font-semibold">{category === "answered" ? "No Recordings" : "No Unanswered Calls"}</p>
      <p className="text-[13px] text-muted-foreground">
        {nothing ? "No recordings available for the selected date." : CATEGORY_META[category].empty}
      </p>
      {category === "answered" && total === 0 && (calls?.summary.total_calls ?? 0) > 0 && (
        <p className="text-xs text-muted-foreground">
          {calls!.summary.total_calls} call{calls!.summary.total_calls === 1 ? " was" : "s were"} made on these dates,
          but none has a playable recording.
        </p>
      )}
    </div>
  );
}

/** Shown instead of the player (and transcript) for an unanswered call that has no recording. */
function NoRecordingNote({ call }: { call: CallRecording }) {
  return (
    <div className="flex items-start gap-3 rounded-lg border border-dashed bg-muted/30 px-4 py-4">
      <PhoneMissed className="mt-0.5 size-5 shrink-0 text-warning" />
      <div className="text-[13px]">
        <p className="font-semibold">No recording for this call</p>
        <p className="mt-0.5 text-muted-foreground">
          The call was {String(call.fields.call_status ?? "not answered").toLowerCase()}, so the dialer saved no audio
          and there is no transcript. Its details are under Call Details.
          {call.copies > 1 && <> It is stored {call.copies}× in cdr_outcomes (re-uploaded).</>}
        </p>
        <Src source="cdr_outcomes.recording_url (empty or placeholder)" />
      </div>
    </div>
  );
}

/**
 * Leads with the call date (cdr_outcomes.call_start_date), the column the date filter applies to. When the
 * call was uploaded on a later day (created_at, IST wall clock), that day is noted for context.
 */
function recordingLabel(r: CallRecording, i: number): string {
  const f = r.fields;
  const called = [formatDate(f.call_start_date), time12(f.call_start_time)].filter(Boolean).join(", ");
  const status = isEmpty(f.call_status) ? "" : ` (${String(f.call_status)})`;
  const upDay = typeof f.created_at === "string" ? f.created_at.slice(0, 10) : "";
  const upload = upDay && upDay !== String(f.call_start_date ?? "") ? ` · uploaded ${formatDate(upDay)}` : "";
  return `Call ${i + 1} – ${called}${status}${noRecording(r) ? " · no recording" : upload}`;
}

function Card({
  icon,
  title,
  note,
  children,
  className,
  bodyClassName,
  actions,
  collapsible,
  summary,
}: {
  icon: React.ReactNode;
  title: string;
  note?: string;
  children: React.ReactNode;
  className?: string;
  bodyClassName?: string;
  actions?: React.ReactNode;
  /** makes the header open/close the card; the id remembers the state in this browser */
  collapsible?: string;
  /** shown in the header while the card is closed */
  summary?: React.ReactNode;
}) {
  const [collapsed, toggle] = useCollapsed(collapsible);
  const bodyId = React.useId();
  const heading = (
    <>
      {icon}
      <span className="shrink-0">
        {title}
        {note && <span className="ml-1.5 text-sm font-normal text-muted-foreground">({note})</span>}
      </span>
    </>
  );
  return (
    <section className={cn("flex min-w-0 flex-col rounded-xl border bg-card shadow-xs", className)}>
      {collapsible ? (
        <h2 className="text-base font-semibold [&_svg]:size-5 [&_svg]:text-muted-foreground">
          <CollapseHeader collapsed={collapsed} onToggle={toggle} controls={bodyId} summary={summary}>
            {heading}
          </CollapseHeader>
        </h2>
      ) : (
        <header className="flex items-center gap-2.5 px-4 pb-3 pt-4 [&_svg]:size-5 [&_svg]:text-muted-foreground">
          {icon}
          <h2 className="text-base font-semibold">
            {title}
            {note && <span className="ml-1.5 text-sm font-normal text-muted-foreground">({note})</span>}
          </h2>
          {actions && <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      {/* stays mounted while closed (hidden), so a playing recording keeps playing */}
      <div id={bodyId} hidden={collapsible ? collapsed : undefined} className={cn("min-h-0 flex-1 px-4 pb-4", bodyClassName)}>
        {children}
      </div>
    </section>
  );
}

function StateCard({ icon, title, text }: { icon: React.ReactNode; title: string; text: string }) {
  return (
    <div className="flex items-center gap-4 rounded-xl border bg-card px-5 py-4 shadow-xs">
      <span className="flex size-10 shrink-0 items-center justify-center text-muted-foreground [&_svg]:size-7">{icon}</span>
      <div>
        <p className="text-sm font-semibold">{title}</p>
        <p className="text-[13px] text-muted-foreground">{text}</p>
      </div>
    </div>
  );
}

/* Data lineage for the eye-icon toggle: the table.column (or counting rule) each value was read from. */
const SRC = {
  account: "cdr_outcomes.account_id",
  totalCalls: "COUNT(cdr_outcomes rows) WHERE account_id = this account AND call_start_date in the selected dates",
  answered: "COUNT(cdr_outcomes rows WHERE call_status = 'Answered')",
  unanswered: "COUNT(cdr_outcomes rows WHERE call_status = 'Unanswered')",
  recordings: "COUNT(DISTINCT cdr_outcomes.recording_url) of calls with a playable link (re-uploads merged; Answered only when CALLS_ANSWERED_ONLY is on)",
  dateRange: "cdr_outcomes.call_start_date",
  recordingLabel: "cdr_outcomes.call_start_date + call_start_time + call_status (+ created_at = uploaded)",
  recordingUrl: "cdr_outcomes.recording_url",
  aiDisposition: "transcriptions.final_disposition / transcriptions.disposition_name",
  transcriptStatus: "transcriptions.status",
} as const;

/** A source tag on its own line under a value; nothing when the eye toggle is off or the source is unknown. */
function Src({ source, className }: { source?: string | null; className?: string }) {
  const { show } = useSources();
  if (!show || !source) return null;
  return (
    <div className={cn("mt-1", className)}>
      <SourceTag source={source} wrap />
    </div>
  );
}

/** Two-column label / value table used by Loan Details and Call Details. */
function KvTable({
  rows,
  dense = false,
}: {
  rows: { label: string; value: React.ReactNode; source?: string | null }[];
  dense?: boolean;
}) {
  return (
    <div className="overflow-hidden rounded-lg border">
      <table className="w-full table-fixed text-left">
        <tbody>
          {rows.map((r) => (
            <tr key={r.label} className="border-b last:border-0">
              <th
                scope="row"
                className={cn(
                  "w-[42%] bg-muted/70 align-top font-medium",
                  dense ? "px-3 py-[5px] text-[12.5px]" : "px-3 py-2.5 text-[13px]",
                )}
              >
                {r.label}
              </th>
              <td className={cn("break-words align-top", dense ? "px-3 py-[5px] text-[12.5px]" : "px-3 py-2.5 text-[13px]")}>
                {r.value}
                <Src source={r.source} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const dash = <span className="text-muted-foreground">—</span>;
const text = (v: FieldValue | undefined) => (isEmpty(v) ? dash : String(v));

function Pill({ tone, children }: { tone: "danger" | "warning" | "success" | "neutral" | "info"; children: React.ReactNode }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium",
        tone === "danger" && "bg-danger-soft text-destructive",
        tone === "warning" && "bg-warning-soft text-warning",
        tone === "success" && "bg-success-soft text-success",
        tone === "info" && "bg-info-soft text-info",
        tone === "neutral" && "bg-muted text-muted-foreground",
      )}
    >
      {children}
    </span>
  );
}

/* ------------------------------------------------------------- search card -- */
function SearchCard({ onClear }: { onClear: () => void }) {
  const { search, runSearch, range, setRange } = useSessionData();
  const [query, setQuery] = React.useState(search.query);
  const [error, setError] = React.useState<string | null>(null);
  const qId = React.useId();
  const dId = React.useId();
  const inputRef = React.useRef<HTMLInputElement>(null);
  const loading = search.status === "loading";

  React.useEffect(() => {
    if (search.status !== "idle") return;
    setQuery(search.query); // "" after Clear; the same account after an audit update
    // Ready for the next search: Enter searches the same account again, typing replaces it.
    inputRef.current?.focus({ preventScroll: true });
    inputRef.current?.select();
  }, [search.status, search.query]);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const v = validateQuery(query, "loan");
    if (!v.ok) {
      setError(v.error ?? "Enter a valid loan account number.");
      return;
    }
    setError(null);
    void runSearch(query.trim(), "loan");
  }

  /** Applying a date (Apply or a quick pick) searches straight away when an account number is entered. */
  function applyRange(r: CallRange) {
    setRange(r);
    const q = query.trim();
    if (!q) return; // no account yet: the dates are kept for the next search
    const v = validateQuery(q, "loan");
    if (!v.ok) {
      setError(v.error ?? "Enter a valid loan account number.");
      return;
    }
    setError(null);
    // Same account already shown (or loading): its call list reloads for the new dates by itself.
    if ((search.status === "success" || search.status === "loading") && search.query === q) return;
    void runSearch(q, "loan");
  }

  return (
    <form onSubmit={submit} role="search" aria-label="Find a loan account" autoComplete="off"
      className="rounded-xl border bg-card px-4 py-4 shadow-xs sm:px-5">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto_auto] lg:items-end">
        <div className="min-w-0">
          <label htmlFor={qId} className="mb-2 block text-sm font-medium">
            Account ID / Loan Account Number <span className="text-destructive">*</span>
          </label>
          <div className="relative">
            <Search className="pointer-events-none absolute left-3.5 top-1/2 size-[18px] -translate-y-1/2 text-muted-foreground" />
            <input
              id={qId}
              ref={inputRef}
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                if (error) setError(null);
              }}
              autoFocus
              required
              maxLength={40}
              spellCheck={false}
              autoCapitalize="off"
              placeholder="e.g. 3200013278"
              aria-invalid={!!error}
              aria-describedby={error ? `${qId}-err` : undefined}
              className="h-11 w-full rounded-lg border border-input bg-card pl-10 pr-3 text-[15px] shadow-xs placeholder:text-muted-foreground focus-visible:outline-2 focus-visible:outline-ring aria-[invalid=true]:border-destructive"
            />
          </div>
        </div>
        <div className="min-w-0">
          <label htmlFor={dId} className="mb-2 block text-sm font-medium">
            Call Date
          </label>
          <DateRangePicker id={dId} value={range} onChange={applyRange} />
        </div>
        <Button type="submit" disabled={loading} className="h-11 rounded-lg px-7 text-[15px]">
          {loading ? <Loader2 className="animate-spin" /> : <Search />}
          Search
        </Button>
        <Button type="button" variant="outline" onClick={() => { setQuery(""); setError(null); onClear(); }}
          className="h-11 rounded-lg px-6 text-[15px]">
          <RotateCcw /> Clear
        </Button>
      </div>
      {error && (
        <p id={`${qId}-err`} role="alert" className="mt-2 text-[13px] text-destructive">
          {error}
        </p>
      )}
    </form>
  );
}

/* ------------------------------------------------------------ summary strip -- */
function SummaryStrip({
  account,
  customerName,
  calls,
  callsLoading,
  dossierFound,
  accountSource,
  customerSource,
}: {
  account: string;
  customerName: string;
  calls: CallsResponse | undefined;
  callsLoading: boolean;
  dossierFound: boolean;
  accountSource?: string | null;
  customerSource?: string | null;
}) {
  const { range } = useSessionData();
  const num = (n: number | undefined) => (callsLoading ? "…" : n === undefined ? "—" : String(n));
  const items: { icon: React.ReactNode; label: string; value: string; source?: string | null }[] = [
    { icon: <UserRound />, label: "Customer", value: customerName, source: customerSource },
    { icon: <Database />, label: "Total Calls", value: num(calls?.summary.total_calls), source: SRC.totalCalls },
    { icon: <Headphones />, label: "Answered Calls", value: num(calls?.summary.answered), source: SRC.answered },
    { icon: <PhoneMissed />, label: "Unanswered Calls", value: num(calls?.summary.unanswered), source: SRC.unanswered },
    { icon: <Mic />, label: "Recordings", value: num(calls?.summary.recordings), source: SRC.recordings },
    { icon: <CalendarDays />, label: "Date Range", value: describeRange(range, true),
      source: calls?.period.column ?? SRC.dateRange },
  ];
  return (
    <div className="grid overflow-hidden rounded-xl border bg-card shadow-xs sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-[1.3fr_1.3fr_1fr_1fr_1fr_1fr_1.3fr]">
      <div className="flex items-center gap-3 border-b px-4 py-3.5 xl:border-b-0 xl:border-r">
        <CheckCircle2 className="size-9 shrink-0 fill-success-soft text-success" />
        <div className="min-w-0">
          <p className="text-[15px] font-semibold text-success">{dossierFound ? "Account Found" : "Calls Found"}</p>
          <p className="truncate text-[13px] text-muted-foreground">Account ID: {account}</p>
          <Src source={accountSource ?? SRC.account} />
        </div>
      </div>
      {items.map((it, i) => (
        <div
          key={it.label}
          className={cn(
            "flex items-center gap-3 border-b px-4 py-3.5 xl:border-b-0",
            i < items.length - 1 && "xl:border-r",
          )}
        >
          <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-muted text-muted-foreground [&_svg]:size-[18px]">
            {it.icon}
          </span>
          <div className="min-w-0">
            <p className="text-xs text-muted-foreground">{it.label}</p>
            <p className="truncate text-sm font-semibold" title={it.value}>{it.value}</p>
            <Src source={it.source} />
          </div>
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------ loan details -- */
function LoanDetailsCard({ data, loan }: { data: OverviewResponse | undefined; loan: OverviewLoan | undefined }) {
  const [all, setAll] = React.useState(false);
  if (!data || !loan)
    return (
      <Card icon={<Database />} title="Loan Details" note="Dossier">
        <p className="rounded-lg border border-dashed px-3 py-6 text-center text-[13px] text-muted-foreground">
          No dossier record has this loan account number. Call records are shown from cdr_outcomes.
        </p>
      </Card>
    );
  const c = data.customer.fields;
  const l = loan.fields;
  const ls = loan.sources ?? {};
  const cs = data.customer.sources ?? {};
  const dpd = typeof l.dpd === "number" ? l.dpd : null;
  const dTone = dpdTone(dpd);
  const rows = [
    { label: "Account ID", value: <span className="font-medium">{text(l.loan_account_number)}</span>, source: ls.loan_account_number },
    { label: "Customer Name", value: text(c.name), source: cs.name },
    { label: "Mobile Number", value: text(c.mobile), source: cs.mobile },
    { label: "Product", value: text(l.product ?? l.loan_type), source: isEmpty(l.product) ? ls.loan_type : ls.product },
    { label: "Lender", value: text(l.lender), source: ls.lender },
    // POS = dossier.portfolio_outstanding, TOS = dossier.loan_amount (same mapping as the audit and its export)
    { label: "POS Amount", value: isEmpty(l.outstanding_balance) ? dash : formatMoney(l.outstanding_balance), source: ls.outstanding_balance },
    { label: "TOS Amount", value: isEmpty(l.sanctioned_amount) ? dash : formatMoney(l.sanctioned_amount), source: ls.sanctioned_amount },
    {
      label: "DPD",
      value: dpd == null ? dash : <Pill tone={dTone === "neutral" || dTone === "info" ? "neutral" : dTone}>{dpd}</Pill>,
      source: ls.dpd,
    },
    { label: "Status", value: <StatusBadge value={l.loan_status} />, source: ls.loan_status },
  ];
  const shown = new Set(["loan_account_number", "product", "loan_type", "lender", "sanctioned_amount", "outstanding_balance", "dpd", "loan_status"]);
  const extraLoan = orderedKeys(l, LOAN_FIELD_ORDER).filter((k) => !shown.has(k) && !isEmpty(l[k]));
  const extraCust = orderedKeys(c, CUSTOMER_FIELD_ORDER).filter((k) => !["name", "mobile"].includes(k) && !isEmpty(c[k]));
  const extraRows = [
    ...extraLoan.map((k) => [k, l[k], ls[k]] as const),
    ...extraCust.map((k) => [k, c[k], cs[k]] as const),
  ].map(([k, v, src]) => ({
    label: FIELD_META[k]?.label ?? humanize(k),
    value: <FieldValueView value={v} type={FIELD_META[k]?.type ?? "text"} />,
    source: src,
  }));
  return (
    <Card icon={<Database />} title="Loan Details" note="Dossier">
      <KvTable rows={all ? [...rows, ...extraRows] : rows} />
      {extraRows.length > 0 && (
        <button type="button" onClick={() => setAll((a) => !a)}
          className="mt-3 inline-flex cursor-pointer items-center gap-1 text-[13px] font-medium text-primary hover:underline">
          {all ? "Show fewer fields" : `Show all dossier fields (${extraRows.length} more)`}
          <ChevronDown className={cn("size-3.5 transition-transform", all && "rotate-180")} />
        </button>
      )}
    </Card>
  );
}

/* ------------------------------------------------------ recording & transcript -- */
const TRANSCRIPT_STATE: Record<string, [string, string]> = {
  pending: ["Transcription pending", "This call is queued for transcription. This page checks again for a few minutes."],
  in_queue: ["Transcription pending", "This call is queued for transcription. This page checks again for a few minutes."],
  inprogress: ["Transcription in progress", "The transcript is being generated. This page checks again for a few minutes."],
  failed: ["Transcription failed", "The transcription service couldn't process this recording."],
  cancelled: ["Transcription cancelled", "Transcription was cancelled for this call."],
  none: ["No transcript available", "This call hasn't been sent for transcription yet. Listen to the recording instead."],
  complete: ["No speech transcribed", "Transcription finished but produced no text."],
};

const SPEAKER = /^\s*(agent|customer|caller|speaker\s*\d+)\s*[:\-–]\s*(.*)$/i;

function TranscriptText({ data }: { data: TranscriptResponse }) {
  if (!data.available || !data.transcription) {
    const [t, d] = TRANSCRIPT_STATE[data.status] ?? TRANSCRIPT_STATE.none!;
    return (
      <div className="flex flex-col items-center justify-center px-4 py-8 text-center">
        <p className="text-sm font-medium">{t}</p>
        <p className="mt-1 text-[13px] text-muted-foreground">{d}</p>
      </div>
    );
  }
  const lines = data.transcription.split(/\n+/).map((x) => x.trim()).filter(Boolean);
  const turns = lines.map((x) => SPEAKER.exec(x));
  // Speaker-labelled transcripts ("Agent: …") render as turns; plain text (most of the data) as a paragraph.
  if (turns.length > 1 && turns.every(Boolean)) {
    return (
      <ul className="divide-y">
        {turns.map((m, i) => {
          const who = m![1]!.toLowerCase().startsWith("agent") ? "Agent" : m![1]!.replace(/\b\w/g, (ch) => ch.toUpperCase());
          return (
            <li key={i} className="grid grid-cols-[84px_minmax(0,1fr)] gap-3 py-2.5">
              <span>
                <Pill tone={who === "Agent" ? "info" : "danger"}>{who}</Pill>
              </span>
              <p className="text-[13px] leading-relaxed">{m![2]}</p>
            </li>
          );
        })}
      </ul>
    );
  }
  return <p className="whitespace-pre-wrap break-words py-1 text-[13px] leading-6">{data.transcription}</p>;
}

/** Transcript of the selected call (transcriptions.transcription, cdr_case_id = cdr_outcomes.id). */
function Transcript({ callRef }: { callRef: string }) {
  const q = useTranscript(callRef);
  const disp = q.data ? [q.data.final_disposition, q.data.disposition_name].filter((x) => !isEmpty(x)) : [];
  const waiting = TRANSCRIPT_WAITING.has(q.data?.status ?? "");
  const canRecheck = q.data && !q.data.available && q.data.status !== "failed" && q.data.status !== "cancelled";
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <FileText className="size-[18px] text-muted-foreground" />
        <h3 className="text-sm font-semibold">Transcription</h3>
        {disp.map((d) => (
          <Pill key={d} tone="info">AI: {d}</Pill>
        ))}
        {disp.length > 0 && <SourceTag source={SRC.aiDisposition} wrap />}
        {canRecheck && (
          <Button type="button" variant="ghost" size="sm" className="ml-auto h-7 px-2 text-xs"
            onClick={() => void q.refetch()} disabled={q.isFetching}
            title={waiting ? "Also checked automatically every 20 seconds for a few minutes" : "Check whether a transcript is available now"}>
            {q.isFetching ? <Loader2 className="animate-spin" /> : <RotateCcw />} Check again
          </Button>
        )}
      </div>
      <div className="max-h-[300px] min-h-[160px] flex-1 overflow-y-auto rounded-lg border px-3" tabIndex={0} aria-label="Transcript">
        {q.isPending ? (
          <div className="space-y-2.5 py-3" aria-busy="true">
            <span className="sr-only">Loading transcript…</span>
            {Array.from({ length: 6 }).map((_, i) => (
              <Skeleton key={i} className={cn("h-3.5", i % 3 === 2 ? "w-2/3" : "w-full")} />
            ))}
          </div>
        ) : q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} className="my-3 border-0 py-6" />
        ) : (
          <TranscriptText data={q.data} />
        )}
      </div>
      {/* transcriptions.transcription, matched on cdr_case_id = cdr_outcomes.id (+ dossier_code, entity = 'CDR') */}
      <Src source={q.data ? (q.data.available ? q.data.source : `${SRC.transcriptStatus} = ${q.data.status}`) : null} />
    </div>
  );
}

function RecordingCard({
  callsRef,
  q,
  recs,
  counts,
  category,
  onCategory,
  selected,
  onSelect,
}: {
  callsRef: string | null | undefined;
  q: ReturnType<typeof useCalls>;
  /** the calls of the chosen category (Answered / Unanswered), with or without a recording */
  recs: CallRecording[];
  counts: Record<CallCategory, number>;
  category: CallCategory;
  onCategory: (c: CallCategory) => void;
  selected: CallRecording | undefined;
  onSelect: (ref: string) => void;
}) {
  const selId = React.useId();
  let body: React.ReactNode;
  const withRec = recs.filter((r) => !noRecording(r)).length;
  const tabs = <CategoryTabs value={category} onChange={onCategory} counts={counts} />;
  if (!callsRef) body = <p className="text-[13px] text-muted-foreground">This loan has no account number to look calls up by.</p>;
  else if (q.isPending)
    body = (
      <div className="space-y-3" aria-busy="true">
        <span className="sr-only">Loading recordings…</span>
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-14 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  else if (q.isError) body = <ErrorState error={q.error} onRetry={() => void q.refetch()} className="py-8" />;
  else if (recs.length === 0)
    body = (
      <div className="flex flex-col gap-4">
        {!q.data!.answered_only && tabs}
        <CategoryEmpty category={category} calls={q.data} />
      </div>
    );
  else
    body = (
      <div className="flex min-h-0 flex-1 flex-col gap-4">
        {!q.data!.answered_only && tabs}
        <div>
          <label htmlFor={selId} className="mb-1.5 block text-sm font-semibold">
            {category === "unanswered" ? "Call" : "Recording"}{" "}
            <span className="font-normal text-muted-foreground">
              ({category === "unanswered" ? `${recs.length} call${recs.length === 1 ? "" : "s"}, ${withRec} with a recording`
                : `${recs.length} available`})
            </span>
          </label>
          {recs.length > 1 ? (
            <div className="relative">
              <select
                id={selId}
                value={selected ? recKey(selected) : ""}
                onChange={(e) => onSelect(e.target.value)}
                className="h-10 w-full cursor-pointer appearance-none rounded-lg border border-input bg-card pl-3.5 pr-9 text-sm focus-visible:outline-2 focus-visible:outline-ring"
              >
                {recs.map((r, i) => (
                  <option key={recKey(r)} value={recKey(r)}>
                    {recordingLabel(r, i)}
                  </option>
                ))}
              </select>
              <ChevronDown className="pointer-events-none absolute right-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            </div>
          ) : (
            <p id={selId} className="flex h-10 items-center rounded-lg border bg-muted/50 px-3.5 text-sm">
              {recordingLabel(recs[0]!, 0)}
            </p>
          )}
          <Src source={SRC.recordingLabel} />
        </div>
        {selected && noRecording(selected) && <NoRecordingNote call={selected} />}
        {selected && !noRecording(selected) && (
          <div>
            <AudioPlayer url={String(selected.fields.recording_url)} />
            <Src source={SRC.recordingUrl} />
          </div>
        )}
        {selected && !noRecording(selected) && <Transcript callRef={selected.call_ref} />}
      </div>
    );
  return (
    <Card icon={<Mic />} title="Recording & Transcript" bodyClassName="flex flex-col">
      {body}
    </Card>
  );
}

/* ------------------------------------------------------------- call details -- */
function callValue(f: CallField, v: FieldValue | undefined): React.ReactNode {
  if (!f.available) return <span className="italic text-muted-foreground">Not in this database</span>;
  if (isEmpty(v)) return dash;
  switch (f.type) {
    case "status":
      return <StatusBadge value={v} />;
    case "date":
      return formatDate(v);
    case "datetime":
      return formatDateTime(v);
    case "duration":
      return <span className="tabular">{String(v)}</span>;
    case "url":
      return (
        <a href={String(v)} target="_blank" rel="noopener noreferrer" title={String(v)}
          className="inline-flex items-center gap-1.5 font-medium text-primary hover:underline">
          <Link2 className="size-3.5" /> View Recording
        </a>
      );
    default:
      return String(v);
  }
}

function CallDetailsCard({ fields, selected }: { fields: CallField[] | undefined; selected: CallRecording | undefined }) {
  return (
    <Card icon={<Phone />} title="Call Details" note="cdr_outcomes">
      {fields && selected ? (
        <>
          <KvTable dense rows={fields.map((f) => ({ label: f.label, value: callValue(f, selected.fields[f.key]), source: f.source }))} />
          {selected.copies > 1 && (
            <p className="mt-2 text-xs text-muted-foreground">
              This call is stored {selected.copies}× in cdr_outcomes (re-uploaded); the newest row is shown.
            </p>
          )}
        </>
      ) : (
        <p className="rounded-lg border border-dashed px-3 py-6 text-center text-[13px] text-muted-foreground">
          Call details appear here for the selected recording.
        </p>
      )}
    </Card>
  );
}

/* ---------------------------------------------------------------------- page -- */
/* ------------------------------------------------------------- view switch -- */
type View = "review" | "audit";

const VIEWS: { value: View; label: string; hint: string; icon: React.ReactNode }[] = [
  { value: "review", label: "Call Review", hint: "Loan, recording & call details", icon: <LayoutGrid /> },
  { value: "audit", label: "Audit", hint: "Score the selected call", icon: <ShieldCheck /> },
];

/** Top-level switch between the combined review and the audit workspace (no scrolling between them). */
function ViewSwitch({ value, onChange }: { value: View; onChange: (v: View) => void }) {
  const refs = React.useRef<(HTMLButtonElement | null)[]>([]);
  return (
    <div role="tablist" aria-label="QA360 view" className="inline-flex w-full rounded-xl border bg-card p-1 shadow-xs sm:w-auto">
      {VIEWS.map((v, i) => {
        const active = v.value === value;
        return (
          <button
            key={v.value}
            ref={(el) => {
              refs.current[i] = el;
            }}
            type="button"
            role="tab"
            id={`view-tab-${v.value}`}
            aria-selected={active}
            aria-controls={`view-panel-${v.value}`}
            tabIndex={active ? 0 : -1}
            onClick={() => onChange(v.value)}
            onKeyDown={(e) => {
              if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
              const next = VIEWS[(i + (e.key === "ArrowRight" ? 1 : VIEWS.length - 1)) % VIEWS.length]!;
              onChange(next.value);
              refs.current[VIEWS.indexOf(next)]?.focus();
            }}
            className={cn(
              "flex flex-1 cursor-pointer items-center gap-2.5 rounded-lg px-4 py-2 text-left transition-colors sm:min-w-56 sm:flex-none [&_svg]:size-[18px] [&_svg]:shrink-0",
              active ? "bg-primary text-primary-foreground shadow-sm" : "text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            {v.icon}
            <span className="min-w-0 leading-tight">
              <span className="block text-[15px] font-semibold">{v.label}</span>
              <span className={cn("hidden truncate text-xs sm:block", active ? "text-primary-foreground/75" : "text-muted-foreground")}>
                {v.hint}
              </span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

/* ----------------------------------------------------------- audit workspace -- */
/** Back to the top of the page after an audit is saved: smooth, unless the user prefers reduced motion. */
function scrollToTop() {
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  window.scrollTo({ top: 0, behavior: reduce ? "auto" : "smooth" });
}

function CallAuditPanel({ selected, infoSlot, onSaved }: {
  selected: CallRecording;
  infoSlot: HTMLElement | null;
  /** an audit was submitted or updated: the page confirms it at the top (and resets after an update) */
  onSaved?: (audit: QAAudit, action: SavedAction, callKey: string) => void;
}) {
  const { hasPermission } = useAuth();
  const can = hasPermission("qa_audit");
  const key = recKey(selected);
  const form = useQAForm(can);
  const ctx = useQAContext(can ? selected.call_ref : null, key);
  const qc = useQueryClient();

  if (!can)
    return (
      <p className="rounded-lg border border-dashed px-3 py-6 text-center text-[13px] text-muted-foreground">
        Your role can&apos;t perform call-quality audits. Ask an administrator for a QA auditor account.
      </p>
    );
  if (form.isError) return <ErrorState error={form.error} onRetry={() => void form.refetch()} />;
  if (ctx.isError) return <ErrorState error={ctx.error} onRetry={() => void ctx.refetch()} />;
  if (!form.data || !ctx.data)
    return (
      <div className="space-y-2" aria-busy="true">
        <span className="sr-only">Loading the audit form…</span>
        <Skeleton className="h-11 w-full" />
        {Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-12 w-full" />)}
        <Skeleton className="h-24 w-full" />
      </div>
    );

  const info = ctx.data;
  const c = info.call;
  async function submit(fields: QAAuditFields, existing: QAAudit | null): Promise<QAAudit> {
    let audit: QAAudit;
    try {
      audit = existing
        ? (await api.qaUpdate(existing.id, fields)).audit
        : (await api.qaCreate(selected.call_ref, fields)).audit;
    } catch (err) {
      // Already updated (e.g. from another tab): reload it so the form shows it locked.
      if (err instanceof ApiError && err.code === "update_limit")
        void qc.invalidateQueries({ queryKey: ["qa-context", key] });
      throw err;
    }
    qc.setQueryData<QAContext>(["qa-context", key], (old) => (old ? { ...old, existing: audit } : old));
    void qc.invalidateQueries({ queryKey: ["qa-audits"] });
    // After the form has finished its own success handling (UI only: nothing is deleted): an update hands over
    // to the page, which resets for the next audit; either way the page goes back to the top.
    window.setTimeout(() => {
      onSaved?.(audit, existing ? "updated" : "submitted", key);
      scrollToTop();
    }, 0);
    return audit;
  }
  return (
    <AuditForm
      key={key}
      form={form.data}
      recordingKey={key}
      existing={info.existing}
      onSubmit={submit}
      infoSlot={infoSlot}
      info={{
        employee_id: c.employee_id,
        agent_name: c.agent_name,
        process_name: c.process_name,
        customer_name: c.customer_name,
        account_id: c.account_id,
        auditor_name: info.auditor.name,
        audit_date: info.audit_date,
        agent_source: c.agent_source,
        agent_disposition: c.agent_disposition,
        pos_amount: c.pos_amount,
        tos_amount: c.tos_amount,
        call_date: c.call_date,
        call_time: c.call_time,
      }}
    />
  );
}

/** Left: the call, then Audit Information (filled in by the form). Right: the questionnaire. */
function AuditWorkspace({
  calls,
  recs,
  counts,
  category,
  onCategory,
  selected,
  onSelect,
  loading,
  onSaved,
}: {
  calls: CallsResponse | undefined;
  /** the calls of the chosen category (Answered / Unanswered), with or without a recording */
  recs: CallRecording[] | undefined;
  counts: Record<CallCategory, number>;
  category: CallCategory;
  onCategory: (c: CallCategory) => void;
  selected: CallRecording | undefined;
  onSelect: (key: string) => void;
  loading: boolean;
  onSaved?: (audit: QAAudit, action: SavedAction, callKey: string) => void;
}) {
  const selId = React.useId();
  const { hasPermission } = useAuth();
  const [infoSlot, setInfoSlot] = React.useState<HTMLElement | null>(null);
  const f = selected?.fields;
  const unrecorded = noRecording(selected);
  const tabs = calls && !calls.answered_only
    ? <CategoryTabs value={category} onChange={onCategory} counts={counts} />
    : null;
  return (
    <div className="grid items-start gap-5 xl:grid-cols-[minmax(320px,0.78fr)_minmax(0,1.6fr)]">
      <div className="min-w-0 space-y-5">
        <Card icon={<Mic />} title="Call Under Audit" collapsible="audit.call"
          summary={selected && recs ? recordingLabel(selected, Math.max(0, recs.indexOf(selected))) : undefined}>
          {loading ? (
            <div className="space-y-3" aria-busy="true">
              <Skeleton className="h-10 w-full" />
              <Skeleton className="h-14 w-full" />
            </div>
          ) : !recs?.length || !selected ? (
            <div className="space-y-3">
              {tabs}
              {calls && (calls.recordings.length > 0 || (calls.unrecorded?.length ?? 0) > 0 || tabs) ? (
                <CategoryEmpty category={category} calls={calls} />
              ) : (
                <p className="rounded-lg border border-dashed px-3 py-6 text-center text-[13px] text-muted-foreground">
                  No call with a recording in the selected dates. Change the call dates to pick a call to audit.
                </p>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              {tabs}
              <div>
                <label htmlFor={selId} className="mb-1.5 block text-[13px] font-semibold">
                  {category === "unanswered" ? "Call" : "Recording"}{" "}
                  <span className="font-normal text-muted-foreground">
                    ({category === "unanswered"
                      ? `${recs.length} call${recs.length === 1 ? "" : "s"}, ${recs.filter((r) => !noRecording(r)).length} with a recording`
                      : `${recs.length} available`})
                  </span>
                </label>
                {recs.length > 1 ? (
                  <div className="relative">
                    <select id={selId} value={recKey(selected)} onChange={(e) => onSelect(e.target.value)}
                      className="h-10 w-full cursor-pointer appearance-none rounded-lg border border-input bg-card pl-3.5 pr-9 text-sm focus-visible:outline-2 focus-visible:outline-ring">
                      {recs.map((r, i) => (
                        <option key={recKey(r)} value={recKey(r)}>{recordingLabel(r, i)}</option>
                      ))}
                    </select>
                    <ChevronDown className="pointer-events-none absolute right-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
                  </div>
                ) : (
                  <p id={selId} className="flex h-10 items-center rounded-lg border bg-muted/50 px-3.5 text-sm">
                    {recordingLabel(recs[0]!, 0)}
                  </p>
                )}
                <Src source={SRC.recordingLabel} />
              </div>
              {unrecorded ? (
                <NoRecordingNote call={selected} />
              ) : (
                <>
                  <div>
                    <AudioPlayer url={String(f!.recording_url)} />
                    <Src source={SRC.recordingUrl} />
                  </div>
                  <Transcript callRef={selected.call_ref} />
                </>
              )}
              <details className="group rounded-lg border" open={unrecorded || undefined}>
                <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-[13px] font-semibold [&::-webkit-details-marker]:hidden">
                  Call details
                  <span className="truncate font-normal text-muted-foreground">
                    · {text(f!.answer_duration)} · {text(f!.disposition_name)}
                  </span>
                  <ChevronDown className="ml-auto size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-180" />
                </summary>
                <div className="border-t p-2">
                  <KvTable dense rows={[
                    { label: "Agent", value: text(f!.connected_to_agent), source: "cdr_outcomes.connected_to_agent" },
                    { label: "Employee Code", value: text(f!.employee_code), source: "cdr_outcomes.employee_code" },
                    { label: "Call Date", value: isEmpty(f!.call_start_date) ? dash : formatDate(f!.call_start_date),
                      source: "cdr_outcomes.call_start_date" },
                    { label: "Start Time", value: text(f!.call_start_time), source: "cdr_outcomes.call_start_time" },
                    { label: "Answer Duration", value: text(f!.answer_duration), source: "cdr_outcomes.answer_duration" },
                    { label: "Call Status", value: <StatusBadge value={f!.call_status} />, source: "cdr_outcomes.call_status" },
                    { label: "Hangup Cause", value: text(f!.hangup_cause), source: "cdr_outcomes.hangup_cause" },
                    { label: "Disposition", value: text(f!.disposition_name), source: "cdr_outcomes.disposition_name" },
                    { label: "Disposition Note", value: text(f!.disposition_note), source: "cdr_outcomes.disposition_note" },
                    { label: "Campaign", value: text(f!.campaign_name), source: "cdr_outcomes.campaign_name" },
                  ]} />
                </div>
              </details>
            </div>
          )}
        </Card>
        {/* Audit Information is rendered here by the form */}
        <div ref={setInfoSlot} className="empty:hidden" />
        {/* The agent's whole-day APR figures, for context while scoring (same request as the Call Review tab) */}
        {selected && !unrecorded && <AgentPerformanceCard callRef={selected.call_ref} compact collapsible="audit.apr" />}
      </div>
      <Card
        icon={<ShieldCheck />}
        title="Audit"
        note="Quality Evaluation Sheet"
        actions={hasPermission("qa_audit") && (
          <>
            <Button asChild variant="ghost" size="sm">
              <Link to="/audits"><ListChecks /> My audits</Link>
            </Button>
            <ExportExcelButton />
          </>
        )}
      >
        {selected && unrecorded ? (
          <div className="flex min-h-64 flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-6 py-10 text-center">
            <PhoneMissed className="size-8 text-warning" />
            <p className="text-sm font-semibold">Nothing to audit for this call</p>
            <p className="max-w-sm text-[13px] text-muted-foreground">
              This {String(f!.call_status ?? "unanswered").toLowerCase()} call has no recording, so it can&apos;t be
              scored. Pick an Answered call, or an Unanswered call that has a recording.
            </p>
          </div>
        ) : selected ? (
          <CallAuditPanel selected={selected} infoSlot={infoSlot} onSaved={onSaved} />
        ) : (
          <div className="flex min-h-64 flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-6 py-10 text-center">
            <ShieldCheck className="size-8 text-muted-foreground" />
            <p className="text-sm font-semibold">Select a recording to audit</p>
            <p className="max-w-sm text-[13px] text-muted-foreground">
              Audits are done on calls with a recording. Pick one on the left.
            </p>
          </div>
        )}
      </Card>
    </div>
  );
}

export function CallReviewPage() {
  const { search, clearSearch, clearResults, range } = useSessionData();
  const resp = search.response;
  const customers = resp?.results ?? [];
  const [custIdx, setCustIdx] = React.useState(0);
  React.useEffect(() => setCustIdx(0), [resp]);
  const customer = customers[custIdx];

  const ov = useOverview(customer?.ref ?? "");
  useReportDataSource(ov.data?.data_source);
  const account = resp?.normalized ?? "";
  const loan = React.useMemo(() => {
    const loans = ov.data?.loans ?? [];
    return loans.find((l) => String(l.fields.loan_account_number ?? "").toUpperCase() === account.toUpperCase()) ?? loans[0];
  }, [ov.data, account]);
  const callsRef = resp?.account_only?.calls_ref ?? loan?.calls_ref;
  const calls = useCalls(callsRef, range);

  // Recorded calls plus the unanswered calls without a recording, newest call first within each group.
  const allRecs = React.useMemo(() => {
    if (!calls.data) return undefined;
    const when = (r: CallRecording) => `${r.fields.call_start_date ?? ""} ${String(r.fields.call_start_time ?? "").padStart(8, "0")}`;
    const merged = [...calls.data.recordings, ...(calls.data.unrecorded ?? [])];
    return merged.sort((a, b) => (when(a) < when(b) ? 1 : when(a) > when(b) ? -1 : 0));
  }, [calls.data]);
  const counts = React.useMemo(() => countByCategory(allRecs), [allRecs]);
  // Answered / Unanswered (cdr_outcomes.call_status): one choice shared by Call Review and the Audit tab.
  // When fresh results have nothing in the chosen group but the other group has recordings, switch to it.
  const [category, setCategory] = React.useState<CallCategory>("answered");
  React.useEffect(() => {
    if (!allRecs) return;
    const n = countByCategory(allRecs);
    setCategory((c) => {
      const other: CallCategory = c === "answered" ? "unanswered" : "answered";
      return n[c] === 0 && n[other] > 0 ? other : c;
    });
  }, [allRecs]);
  const recs = React.useMemo(
    () => (calls.data?.answered_only ? allRecs : allRecs?.filter((r) => catOf(r) === category)),
    [allRecs, category, calls.data?.answered_only],
  );
  const [selKey, setSelKey] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!recs?.length) setSelKey(null);
    else if (!recs.some((r) => recKey(r) === selKey)) setSelKey(recKey(recs[0]!));
  }, [recs, selKey]);
  const selected = recs?.find((r) => recKey(r) === selKey);
  const [view, setView] = React.useState<View>("review");

  // Every saved audit is confirmed at the top of the page (the page scrolls there after saving). After an UPDATE
  // the results and the form also close so the next record can be audited straight away; the account number and
  // the call dates stay filled in, and the Audit tab stays chosen. Only the screen resets: the audit, My Audits
  // and the sign-in stay as they are.
  const [saved, setSaved] = React.useState<{ audit: QAAudit; action: SavedAction; callKey: string } | null>(null);
  const onSaved = React.useCallback((audit: QAAudit, action: SavedAction, callKey: string) => {
    setSaved({ audit, action, callKey });
    if (action === "updated") {
      setSelKey(null);
      clearResults();
    }
  }, [clearResults]);
  React.useEffect(() => {
    if (search.status === "loading") setSaved(null); // the next search has started
  }, [search.status]);
  React.useEffect(() => {
    // another call picked after a submit: that confirmation no longer belongs to what's on screen
    setSaved((s) => (s?.action === "submitted" && selKey !== null && s.callKey !== selKey ? null : s));
  }, [selKey]);

  const found = search.status === "success" && resp && (customers.length > 0 || resp.account_only);
  const name = ov.data
    ? isEmpty(ov.data.customer.fields.name) ? "Name unavailable" : String(ov.data.customer.fields.name)
    : customer?.customer.name ?? (resp?.account_only ? "No dossier record" : "…");

  return (
    <SourcesProvider>
    <div className="mx-auto max-w-[1440px] space-y-5">
      <header>
        <h1 className="text-2xl font-bold tracking-tight sm:text-[28px]">QA360 – Call Review</h1>
        <p className="mt-1 text-[15px] text-muted-foreground">
          Search a loan account to view loan details, call records, recordings and transcripts in one place.
        </p>
      </header>

      <SearchCard onClear={clearSearch} />

      {saved && (
        <div role="status" className="flex flex-wrap items-center gap-2.5 rounded-lg border border-success/30 bg-success-soft px-4 py-3 text-[13px] text-success">
          <CheckCircle2 className="size-4 shrink-0" />
          <span>
            Audit of account <strong>{saved.audit.account_id}</strong> {saved.action} —{" "}
            {saved.audit.percentage.toFixed(2)}%
          </span>
          <GradeBadge grade={saved.audit.grade} />
          <span className="text-success/80">
            {saved.action === "updated"
              ? "Saved in My Audits. Press Search to audit another call, or enter the next account."
              : `Saved in My Audits as audit #${saved.audit.id}. You can update it once from the form below.`}
          </span>
          <button type="button" onClick={() => setSaved(null)} aria-label="Dismiss"
            className="ml-auto cursor-pointer rounded p-1 hover:bg-success/10">
            <X className="size-4" />
          </button>
        </div>
      )}

      {search.status === "idle" && (
        <StateCard icon={<Search />} title="Start with a loan account"
          text="Enter an account ID or loan account number and, optionally, the dates the calls were created. Results appear here." />
      )}

      {(search.status === "loading" || (customer && ov.isPending)) && (
        <StateCard icon={<Loader2 className="animate-spin" />} title="Loading" text="Fetching customer details…" />
      )}

      {search.status === "error" && <ErrorState error={search.error} />}
      {customer && ov.isError && <ErrorState error={ov.error} onRetry={() => void ov.refetch()} />}

      {search.status === "success" && resp && !found && (
        <StateCard icon={<SearchX />} title="No Results"
          text={`No customer or call records found for account ID ${resp.normalized}. Check the number and try again.`} />
      )}

      {found && !(customer && (ov.isPending || ov.isError)) && (
        <>
          {customers.length > 1 && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-warning-soft px-4 py-2.5 text-[13px] text-warning">
              {customers.length} customer records have this loan account number. Showing:
              <select value={custIdx} onChange={(e) => setCustIdx(Number(e.target.value))}
                className="h-8 cursor-pointer rounded-md border border-input bg-card px-2 text-[13px] text-foreground">
                {customers.map((cu, i) => (
                  <option key={cu.ref} value={i}>{cu.customer.name ?? `Customer ${i + 1}`}</option>
                ))}
              </select>
            </div>
          )}
          <SummaryStrip
            account={String(loan?.fields.loan_account_number ?? resp!.account_only?.account_number ?? account)}
            customerName={name}
            calls={calls.data}
            callsLoading={!!callsRef && calls.isPending}
            dossierFound={!!loan}
            accountSource={loan ? loan.sources?.loan_account_number : SRC.account}
            customerSource={ov.data?.customer.sources?.name}
          />
          <div className="flex flex-wrap items-center justify-between gap-3">
            <ViewSwitch value={view} onChange={setView} />
            <SourcesToggle />
          </div>
          {view === "review" ? (
            <div id="view-panel-review" role="tabpanel" aria-labelledby="view-tab-review" className="space-y-5">
              <div className="grid gap-5 lg:grid-cols-2 2xl:grid-cols-[minmax(0,0.85fr)_minmax(0,1.1fr)_minmax(0,1fr)]">
                <LoanDetailsCard data={ov.data} loan={loan} />
                <RecordingCard callsRef={callsRef} q={calls} recs={recs ?? []} counts={counts} category={category}
                  onCategory={setCategory}
                  selected={selected} onSelect={setSelKey} />
                <CallDetailsCard fields={calls.data?.fields} selected={selected} />
              </div>
              {selected && <AgentPerformanceCard callRef={selected.call_ref} />}
            </div>
          ) : (
            <div id="view-panel-audit" role="tabpanel" aria-labelledby="view-tab-audit">
              <AuditWorkspace calls={calls.data} recs={recs} counts={counts} category={category} onCategory={setCategory}
                selected={selected} onSelect={setSelKey} loading={!!callsRef && calls.isPending}
                onSaved={onSaved} />
            </div>
          )}
          {calls.data?.truncated && (
            <p className="text-[13px] text-warning">
              This account has more than 500 calls in the selected dates; only the newest 500 are counted. Narrow the dates.
            </p>
          )}
        </>
      )}

    </div>
    </SourcesProvider>
  );
}
