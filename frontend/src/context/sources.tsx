import * as React from "react";
import { Database, Eye, EyeOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { getPref, setPref } from "@/lib/prefs";
import { cn } from "@/lib/utils";

/** Data lineage: shows which database table.column each value on screen was read from. */
interface SourcesCtx {
  show: boolean;
  toggle: () => void;
}

const Ctx = React.createContext<SourcesCtx>({ show: false, toggle: () => {} });

export function SourcesProvider({ children }: { children: React.ReactNode }) {
  // Off by default (keeps the screens readable); the choice is remembered per browser.
  const [show, setShow] = React.useState(() => getPref("sources") === "on");
  const toggle = React.useCallback(() => {
    setShow((s) => {
      setPref("sources", s ? null : "on");
      return !s;
    });
  }, []);
  return <Ctx.Provider value={{ show, toggle }}>{children}</Ctx.Provider>;
}

export function useSources(): SourcesCtx {
  return React.useContext(Ctx);
}

/** Colour by table so the main tables are recognisable at a glance. */
function tone(source: string): string {
  const s = source.replace(/^[A-Z ]+\(/, ""); // strip "SUM(" / "MAX(" etc.
  if (s.startsWith("mock.")) return "bg-muted text-muted-foreground";
  if (s.startsWith("dossier.")) return "bg-info-soft text-info";
  if (s.startsWith("cdr_outcomes.")) return "bg-warning-soft text-warning";
  return "bg-success-soft text-success";
}

/** Small "table.column" tag. Renders nothing when lineage display is off or the source is unknown. */
export function SourceTag({ source, className, wrap = false }: { source?: string | null; className?: string; wrap?: boolean }) {
  const { show } = useSources();
  if (!show || !source) return null;
  return (
    <span
      title={`Read from ${source}`}
      className={cn(
        "inline-flex max-w-full items-start gap-1 rounded px-1.5 py-px font-mono text-[10px] font-normal normal-case leading-4 tracking-normal",
        tone(source),
        className,
      )}
    >
      <Database className="mt-[3px] size-2.5 shrink-0" aria-hidden />
      <span className={wrap ? "break-all" : "truncate"}>{source}</span>
    </span>
  );
}

/** Eye-icon toggle (with a colour legend while on): shows/hides the table.column under every value. */
export function SourcesToggle({ className }: { className?: string }) {
  const { show, toggle } = useSources();
  const label = show ? "Hide data source (table and column)" : "Show data source (table and column)";
  return (
    <div className={cn("flex flex-wrap items-center justify-end gap-2", className)}>
      {show && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
          <span>Source tables:</span>
          <span className="rounded bg-info-soft px-1.5 font-mono text-info">dossier</span>
          <span className="rounded bg-warning-soft px-1.5 font-mono text-warning">cdr_outcomes</span>
          <span className="rounded bg-success-soft px-1.5 font-mono text-success">other tables</span>
        </div>
      )}
      <Button variant={show ? "default" : "outline"} size="icon" onClick={toggle} aria-pressed={show}
        aria-label={label} title={label} className="size-9 shrink-0">
        {show ? <EyeOff /> : <Eye />}
      </Button>
    </div>
  );
}
