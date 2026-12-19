import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertCircle, CheckCircle2, Loader2, Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api, ApiError, friendlyMessage } from "@/lib/api";
import type { QAForm } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * Add or remove TL names. The list is shared by every auditor (stored on the server), so a change here shows
 * up in everyone's TL dropdown. Removing a name never changes audits that already name that TL.
 */
export function TLManager({
  names,
  selected,
  onPick,
  onRemoved,
  onClose,
}: {
  names: string[];
  selected: string;
  /** a name was added (or was already there): select it in the form */
  onPick: (name: string) => void;
  onRemoved: (name: string) => void;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const inputId = React.useId();
  const [text, setText] = React.useState("");
  const [busy, setBusy] = React.useState<string | null>(null); // "+add" or the name being removed
  const [msg, setMsg] = React.useState<{ ok: boolean; text: string } | null>(null);
  const inputRef = React.useRef<HTMLInputElement>(null);

  React.useEffect(() => inputRef.current?.focus(), []);

  const showList = (tl_names: string[]) =>
    qc.setQueryData<QAForm>(["qa-form"], (old) => (old ? { ...old, tl_names } : old));

  // Not a <form>: this sits inside the audit form, where Enter would otherwise submit the whole audit.
  async function add() {
    if (busy || !text.trim()) return;
    setBusy("+add");
    setMsg(null);
    try {
      const r = await api.qaAddTL(text);
      showList(r.tl_names);
      onPick(r.name);
      setText("");
      setMsg({ ok: true, text: r.added ? `Added “${r.name}” and selected it.` : `“${r.name}” is already on the list. Selected it.` });
    } catch (err) {
      setMsg({ ok: false, text: friendlyMessage(err) });
    } finally {
      setBusy(null);
      inputRef.current?.focus();
    }
  }

  async function remove(name: string) {
    if (busy) return;
    const ok = window.confirm(
      `Remove “${name}” from the TL list?\n\nIt is removed for ALL auditors. Audits that already name this TL keep it, and it can be added back any time.`,
    );
    if (!ok) return;
    setBusy(name);
    setMsg(null);
    try {
      const r = await api.qaRemoveTL(name);
      showList(r.tl_names);
      onRemoved(r.name);
      setMsg({ ok: true, text: `Removed “${r.name}”.` });
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        void qc.invalidateQueries({ queryKey: ["qa-form"] });
        setMsg({ ok: false, text: `“${name}” was already removed by someone else.` });
      } else {
        setMsg({ ok: false, text: friendlyMessage(err) });
      }
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="mt-2 rounded-lg border bg-muted/30 p-3" role="region" aria-label="Edit TL names">
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="text-[13px] font-semibold">TL names</div>
        <span className="text-[11.5px] text-muted-foreground">Shared by all auditors</span>
      </div>

      <div className="flex gap-2">
        <label htmlFor={inputId} className="sr-only">New TL name</label>
        <input
          id={inputId}
          ref={inputRef}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault(); // never submits the audit
              void add();
            } else if (e.key === "Escape") {
              e.preventDefault();
              onClose();
            }
          }}
          maxLength={64}
          placeholder="Add a TL name, e.g. Snehal Tupe"
          autoComplete="off"
          className="h-8 min-w-0 flex-1 rounded-md border border-input bg-card px-2.5 text-[13px] shadow-xs focus-visible:outline-2 focus-visible:outline-ring"
        />
        <Button type="button" size="sm" disabled={!text.trim() || !!busy} onClick={() => void add()}>
          {busy === "+add" ? <Loader2 className="animate-spin" /> : <Plus />}
          Add
        </Button>
      </div>

      {msg && (
        <p
          role={msg.ok ? "status" : "alert"}
          className={cn("mt-2 flex items-start gap-1.5 text-[12px]", msg.ok ? "text-success" : "text-destructive")}
        >
          {msg.ok ? <CheckCircle2 className="mt-px size-3.5 shrink-0" /> : <AlertCircle className="mt-px size-3.5 shrink-0" />}
          {msg.text}
        </p>
      )}

      <ul className="mt-2.5 flex max-h-56 flex-wrap gap-1.5 overflow-y-auto" aria-label="TL names on the list">
        {names.map((n) => (
          <li
            key={n}
            className={cn(
              "flex items-center gap-1 rounded-full border bg-card py-0.5 pl-2.5 pr-0.5 text-[12.5px]",
              n === selected && "border-primary/50 bg-primary/5 font-semibold",
            )}
          >
            <button type="button" className="cursor-pointer hover:underline" onClick={() => onPick(n)} title={`Select ${n}`}>
              {n}
            </button>
            <button
              type="button"
              onClick={() => void remove(n)}
              disabled={!!busy || names.length <= 1}
              aria-label={`Remove ${n} from the TL list`}
              title={names.length <= 1 ? "Keep at least one TL name" : `Remove ${n}`}
              className="flex size-5 cursor-pointer items-center justify-center rounded-full text-muted-foreground hover:bg-danger-soft hover:text-destructive disabled:cursor-not-allowed disabled:opacity-40"
            >
              {busy === n ? <Loader2 className="size-3 animate-spin" /> : <X className="size-3" />}
            </button>
          </li>
        ))}
      </ul>

      <div className="mt-2.5 flex justify-end">
        <Button type="button" size="sm" variant="outline" onClick={onClose}>Done</Button>
      </div>
    </div>
  );
}
