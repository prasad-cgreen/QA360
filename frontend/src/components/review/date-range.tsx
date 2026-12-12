import * as React from "react";
import { CalendarDays, ChevronDown } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { CallRange } from "@/lib/types";
import { cn } from "@/lib/utils";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const FIRST_YEAR = 2024;

const pad = (n: number) => String(n).padStart(2, "0");
const iso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const lastDay = (y: number, m: number) => new Date(y, m, 0).getDate(); // m is 1-based

export function formatDay(v: string): string {
  const [y, m, d] = v.split("-").map(Number);
  return `${pad(d ?? 1)} ${MONTHS[(m ?? 1) - 1]} ${y}`;
}

export function describeRange(r: CallRange, short = false): string {
  if (!r) return "All dates";
  if (r.from === r.to) return formatDay(r.from);
  if (short && r.from.slice(0, 4) === r.to.slice(0, 4)) {
    const [, fm, fd] = r.from.split("-").map(Number);
    return `${pad(fd!)} ${MONTHS[fm! - 1]} – ${formatDay(r.to)}`;
  }
  return `${formatDay(r.from)} – ${formatDay(r.to)}`;
}

function presets(): { label: string; range: CallRange }[] {
  const now = new Date();
  const today = iso(now);
  const y = new Date(now);
  y.setDate(now.getDate() - 1);
  const w = new Date(now);
  w.setDate(now.getDate() - 6);
  const ym = [now.getFullYear(), now.getMonth() + 1] as const;
  const pm = ym[1] === 1 ? ([ym[0] - 1, 12] as const) : ([ym[0], ym[1] - 1] as const);
  const monthRange = ([yy, mm]: readonly [number, number]) => ({
    from: `${yy}-${pad(mm)}-01`,
    to: `${yy}-${pad(mm)}-${pad(lastDay(yy, mm))}`,
  });
  return [
    { label: "All dates", range: null },
    { label: "Today", range: { from: today, to: today } },
    { label: "Yesterday", range: { from: iso(y), to: iso(y) } },
    { label: "Last 7 days", range: { from: iso(w), to: today } },
    { label: "This month", range: monthRange(ym) },
    { label: "Last month", range: monthRange(pm) },
  ];
}

/**
 * "Call Date" picker for cdr_outcomes.call_start_date: presets, a specific date, a month and year,
 * or a custom range. Always produces an inclusive {from, to} (or null for all dates).
 */
export function DateRangePicker({
  value,
  onChange,
  id,
  className,
  note = "Filters recordings by the date the call was made (cdr_outcomes.call_start_date).",
  label = "Choose call dates",
}: {
  value: CallRange;
  onChange: (r: CallRange) => void;
  id?: string;
  className?: string;
  note?: string;
  label?: string;
}) {
  const [open, setOpen] = React.useState(false);
  const rootRef = React.useRef<HTMLDivElement>(null);
  const today = iso(new Date());
  const thisYear = new Date().getFullYear();
  const years = Array.from({ length: thisYear - FIRST_YEAR + 1 }, (_, i) => thisYear - i);

  const [day, setDay] = React.useState(value?.from === value?.to && value ? value.from : today);
  const [month, setMonth] = React.useState(pad(new Date().getMonth() + 1));
  const [year, setYear] = React.useState(String(thisYear));
  const [from, setFrom] = React.useState(value?.from ?? today);
  const [to, setTo] = React.useState(value?.to ?? today);

  // Keep the inputs in step with the applied filter. When it is cleared (Clear button → null), reset every
  // input to its default, so no old date is left behind in the picker.
  const vFrom = value?.from ?? null;
  const vTo = value?.to ?? null;
  React.useEffect(() => {
    const now = new Date();
    const t = iso(now);
    if (vFrom && vTo) {
      setFrom(vFrom);
      setTo(vTo);
      if (vFrom === vTo) setDay(vFrom);
    } else {
      setDay(t);
      setFrom(t);
      setTo(t);
      setMonth(pad(now.getMonth() + 1));
      setYear(String(now.getFullYear()));
      setOpen(false);
    }
  }, [vFrom, vTo]);

  React.useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function apply(r: CallRange) {
    onChange(r);
    setOpen(false);
  }

  const input =
    "h-9 w-full rounded-md border border-input bg-card px-2.5 text-sm focus-visible:outline-2 focus-visible:outline-ring";
  const sectionTitle = "mb-1.5 text-xs font-semibold text-muted-foreground";

  return (
    <div ref={rootRef} className={cn("relative", className)}>
      <button
        id={id}
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className="flex h-11 w-full cursor-pointer items-center gap-2.5 rounded-lg border border-input bg-card px-3.5 text-left text-[15px] shadow-xs hover:border-foreground/25 focus-visible:outline-2 focus-visible:outline-ring"
      >
        <CalendarDays className="size-[18px] shrink-0 text-muted-foreground" />
        <span className={cn("min-w-0 flex-1 truncate", !value && "text-muted-foreground")}>{describeRange(value)}</span>
        <ChevronDown className={cn("size-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-180")} />
      </button>

      {open && (
        <div
          role="dialog"
          aria-label={label}
          className="absolute right-0 z-40 mt-2 w-[min(560px,calc(100vw-2rem))] rounded-lg border bg-popover p-4 text-popover-foreground shadow-lg"
        >
          <div className="grid gap-5 sm:grid-cols-[150px_minmax(0,1fr)]">
            <div>
              <p className={sectionTitle}>Quick picks</p>
              <ul className="space-y-0.5">
                {presets().map((p) => {
                  const active = JSON.stringify(p.range) === JSON.stringify(value);
                  return (
                    <li key={p.label}>
                      <button
                        type="button"
                        onClick={() => apply(p.range)}
                        className={cn(
                          "w-full cursor-pointer rounded-md px-2.5 py-1.5 text-left text-sm hover:bg-muted",
                          active && "bg-accent font-medium text-accent-foreground",
                        )}
                      >
                        {p.label}
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>

            <div className="space-y-4 sm:border-l sm:pl-5">
              <div>
                <p className={sectionTitle}>Specific date</p>
                <div className="flex gap-2">
                  <input type="date" aria-label="Specific date" value={day} max={today} min={`${FIRST_YEAR}-01-01`}
                    onChange={(e) => setDay(e.target.value)} className={input} />
                  <Button type="button" variant="outline" size="sm" className="h-9" disabled={!day}
                    onClick={() => apply({ from: day, to: day })}>
                    Apply
                  </Button>
                </div>
              </div>
              <div>
                <p className={sectionTitle}>Month and year</p>
                <div className="flex gap-2">
                  <select aria-label="Month" value={month} onChange={(e) => setMonth(e.target.value)} className={input}>
                    {MONTHS.map((m, i) => (
                      <option key={m} value={pad(i + 1)}>{m}</option>
                    ))}
                  </select>
                  <select aria-label="Year" value={year} onChange={(e) => setYear(e.target.value)} className={input}>
                    {years.map((y) => (
                      <option key={y} value={y}>{y}</option>
                    ))}
                  </select>
                  <Button type="button" variant="outline" size="sm" className="h-9"
                    onClick={() => apply({ from: `${year}-${month}-01`, to: `${year}-${month}-${pad(lastDay(+year, +month))}` })}>
                    Apply
                  </Button>
                </div>
              </div>
              <div>
                <p className={sectionTitle}>Custom range</p>
                <div className="flex flex-wrap items-center gap-2">
                  <input type="date" aria-label="From" value={from} max={today} min={`${FIRST_YEAR}-01-01`}
                    onChange={(e) => setFrom(e.target.value)} className={cn(input, "w-auto flex-1")} />
                  <span className="text-xs text-muted-foreground">to</span>
                  <input type="date" aria-label="To" value={to} max={today} min={`${FIRST_YEAR}-01-01`}
                    onChange={(e) => setTo(e.target.value)} className={cn(input, "w-auto flex-1")} />
                  <Button type="button" size="sm" className="h-9" disabled={!from || !to || from > to}
                    onClick={() => apply({ from, to })}>
                    Apply
                  </Button>
                </div>
                {from && to && from > to && <p className="mt-1 text-xs text-destructive">Start date is after end date.</p>}
              </div>
              <p className="text-xs text-muted-foreground">{note}</p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
