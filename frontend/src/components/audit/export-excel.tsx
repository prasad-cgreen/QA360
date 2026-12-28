import * as React from "react";
import { ChevronDown, FileSpreadsheet, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { formatDay } from "@/components/review/date-range";
import { api, friendlyMessage } from "@/lib/api";
import { cn } from "@/lib/utils";

type Mode = "day" | "week" | "month" | "year" | "custom";
const MODES: { value: Mode; label: string }[] = [
  { value: "day", label: "Day" },
  { value: "week", label: "Week" },
  { value: "month", label: "Month" },
  { value: "year", label: "Year" },
  { value: "custom", label: "Custom" },
];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const FIRST_YEAR = 2024;

const pad = (n: number) => String(n).padStart(2, "0");
const iso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const parse = (s: string) => {
  const [y, m, d] = s.split("-").map(Number);
  return new Date(y!, (m ?? 1) - 1, d ?? 1);
};

/** Monday–Sunday week containing `day`. */
function weekOf(day: string): { from: string; to: string } {
  const d = parse(day);
  const monday = new Date(d);
  monday.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  const sunday = new Date(monday);
  sunday.setDate(monday.getDate() + 6);
  return { from: iso(monday), to: iso(sunday) };
}

export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** "Export Excel": downloads the signed-in auditor's audits for a day, week, month, year or custom range (by audit date). */
export function ExportExcelButton({ className, align = "right" }: { className?: string; align?: "left" | "right" }) {
  const today = iso(new Date());
  const thisYear = new Date().getFullYear();
  const [open, setOpen] = React.useState(false);
  const [mode, setMode] = React.useState<Mode>("month");
  const [day, setDay] = React.useState(today);
  const [month, setMonth] = React.useState(pad(new Date().getMonth() + 1));
  const [year, setYear] = React.useState(String(thisYear));
  const [from, setFrom] = React.useState(`${today.slice(0, 8)}01`);
  const [to, setTo] = React.useState(today);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState<{ tone: "ok" | "err"; text: string } | null>(null);
  const rootRef = React.useRef<HTMLDivElement>(null);
  const years = Array.from({ length: thisYear - FIRST_YEAR + 1 }, (_, i) => thisYear - i);

  React.useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => rootRef.current && !rootRef.current.contains(e.target as Node) && setOpen(false);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const range = React.useMemo((): { from: string; to: string } | null => {
    switch (mode) {
      case "day":
        return day ? { from: day, to: day } : null;
      case "week":
        return day ? weekOf(day) : null;
      case "month": {
        const last = new Date(Number(year), Number(month), 0).getDate();
        return { from: `${year}-${month}-01`, to: `${year}-${month}-${pad(last)}` };
      }
      case "year":
        return { from: `${year}-01-01`, to: `${year}-12-31` };
      default:
        return from && to && from <= to ? { from, to } : null;
    }
  }, [mode, day, month, year, from, to]);
  const tooLong = !!range && (parse(range.to).getTime() - parse(range.from).getTime()) / 86_400_000 > 366;

  async function run() {
    if (!range || tooLong) return;
    setBusy(true);
    setMsg(null);
    try {
      const { blob, filename, count } = await api.qaExport(range.from, range.to);
      if (count === 0) {
        setMsg({ tone: "err", text: "You have no audits in this period. Nothing was downloaded." });
      } else {
        saveBlob(blob, filename);
        setMsg({ tone: "ok", text: `Downloaded ${count ?? ""} audit${count === 1 ? "" : "s"} — ${filename}` });
      }
    } catch (err) {
      setMsg({ tone: "err", text: friendlyMessage(err) });
    } finally {
      setBusy(false);
    }
  }

  const input = "h-9 w-full rounded-md border border-input bg-card px-2.5 text-sm focus-visible:outline-2 focus-visible:outline-ring";
  const lbl = "mb-1 block text-xs font-semibold text-muted-foreground";

  return (
    <div ref={rootRef} className={cn("relative", className)}>
      <Button type="button" variant="outline" aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <FileSpreadsheet className="text-success" /> Export Excel
        <ChevronDown className={cn("transition-transform", open && "rotate-180")} />
      </Button>
      {open && (
        <div role="dialog" aria-label="Export audits to Excel"
          className={cn("absolute z-40 mt-2 w-[min(400px,calc(100vw-2rem))] rounded-lg border bg-popover p-4 text-popover-foreground shadow-lg",
            align === "right" ? "right-0" : "left-0")}>
          <p className="text-sm font-semibold">Export my audits</p>
          <p className="mb-3 text-xs text-muted-foreground">By audit date · .xlsx in the Quality Audit Sheet layout · only your own audits</p>
          <div role="radiogroup" aria-label="Period" className="mb-3 grid grid-cols-5 rounded-lg border bg-muted/50 p-0.5">
            {MODES.map((m) => (
              <button key={m.value} type="button" role="radio" aria-checked={mode === m.value} onClick={() => setMode(m.value)}
                className={cn("cursor-pointer rounded-md py-1.5 text-[13px] font-medium",
                  mode === m.value ? "bg-card text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground")}>
                {m.label}
              </button>
            ))}
          </div>

          {(mode === "day" || mode === "week") && (
            <div>
              <label className={lbl} htmlFor="qa-exp-day">{mode === "day" ? "Date" : "Any date in the week (Mon–Sun)"}</label>
              <input id="qa-exp-day" type="date" value={day} max={today} min={`${FIRST_YEAR}-01-01`} onChange={(e) => setDay(e.target.value)} className={input} />
            </div>
          )}
          {(mode === "month" || mode === "year") && (
            <div className="flex gap-2">
              {mode === "month" && (
                <div className="flex-1">
                  <label className={lbl} htmlFor="qa-exp-m">Month</label>
                  <select id="qa-exp-m" value={month} onChange={(e) => setMonth(e.target.value)} className={input}>
                    {MONTHS.map((m, i) => <option key={m} value={pad(i + 1)}>{m}</option>)}
                  </select>
                </div>
              )}
              <div className="flex-1">
                <label className={lbl} htmlFor="qa-exp-y">Year</label>
                <select id="qa-exp-y" value={year} onChange={(e) => setYear(e.target.value)} className={input}>
                  {years.map((y) => <option key={y} value={y}>{y}</option>)}
                </select>
              </div>
            </div>
          )}
          {mode === "custom" && (
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className={lbl} htmlFor="qa-exp-from">From</label>
                <input id="qa-exp-from" type="date" value={from} max={today} min={`${FIRST_YEAR}-01-01`} onChange={(e) => setFrom(e.target.value)} className={input} />
              </div>
              <div>
                <label className={lbl} htmlFor="qa-exp-to">To</label>
                <input id="qa-exp-to" type="date" value={to} max={today} min={`${FIRST_YEAR}-01-01`} onChange={(e) => setTo(e.target.value)} className={input} />
              </div>
            </div>
          )}

          <p className="mt-3 rounded-md bg-muted/60 px-3 py-2 text-[13px]">
            {range ? (
              <>Audits dated <span className="font-semibold">{range.from === range.to ? formatDay(range.from) : `${formatDay(range.from)} – ${formatDay(range.to)}`}</span></>
            ) : (
              <span className="text-destructive">The start date is after the end date.</span>
            )}
            {tooLong && <span className="mt-1 block text-destructive">Export at most one year at a time.</span>}
          </p>
          {msg && (
            <p role={msg.tone === "err" ? "alert" : "status"} className={cn("mt-2 break-words text-[13px]", msg.tone === "ok" ? "text-success" : "text-destructive")}>
              {msg.text}
            </p>
          )}
          <Button type="button" className="mt-3 w-full" disabled={!range || tooLong || busy} onClick={() => void run()}>
            {busy ? <Loader2 className="animate-spin" /> : <FileSpreadsheet />} Download .xlsx
          </Button>
        </div>
      )}
    </div>
  );
}
