import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, ClipboardList, Loader2, Lock, Mic, Trash2, X } from "lucide-react";
import { AuditForm, GradeBadge, Panel } from "@/components/audit/audit-form";
import { ExportExcelButton } from "@/components/audit/export-excel";
import { ErrorState } from "@/components/common";
import { AudioPlayer } from "@/components/review/audio-player";
import { DateRangePicker } from "@/components/review/date-range";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/misc";
import { api, friendlyMessage } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";
import { useQAAudit, useQAAudits, useQAForm } from "@/lib/queries";
import type { CallRange, QAAudit, QAAuditFields } from "@/lib/types";
import { cn } from "@/lib/utils";

const PAGE_SIZE = 25;

function thisMonth(): CallRange {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  const last = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate();
  return { from: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-01`, to: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(last)}` };
}

function AuditDetail({ id, onClose, onDeleted }: { id: number; onClose: () => void; onDeleted: () => void }) {
  const q = useQAAudit(id);
  const form = useQAForm();
  const qc = useQueryClient();
  const [confirm, setConfirm] = React.useState(false);
  const [deleting, setDeleting] = React.useState(false);
  const [delError, setDelError] = React.useState<string | null>(null);
  const ref = React.useRef<HTMLElement>(null);
  React.useEffect(() => ref.current?.scrollIntoView({ behavior: "smooth", block: "start" }), [id]);

  async function save(fields: QAAuditFields, existing: QAAudit | null): Promise<QAAudit> {
    const { audit } = await api.qaUpdate(existing!.id, fields);
    qc.setQueryData(["qa-audit", id], { audit });
    void qc.invalidateQueries({ queryKey: ["qa-audits"] });
    void qc.invalidateQueries({ queryKey: ["qa-context"] });
    return audit;
  }

  async function remove() {
    setDeleting(true);
    setDelError(null);
    try {
      await api.qaDelete(id);
      void qc.invalidateQueries({ queryKey: ["qa-audits"] });
      void qc.invalidateQueries({ queryKey: ["qa-context"] });
      onDeleted();
    } catch (err) {
      setDelError(friendlyMessage(err));
      setDeleting(false);
    }
  }

  const a = q.data?.audit;
  return (
    <section ref={ref} className="scroll-mt-4 rounded-xl border bg-card shadow-xs" aria-label="Audit details">
      <header className="flex flex-wrap items-center gap-3 border-b px-5 py-3.5">
        <h2 className="text-base font-semibold">Audit #{id}</h2>
        {a && (
          <span className="text-[13px] text-muted-foreground">
            {a.account_id} · {a.agent_name ?? "—"} · audited {formatDate(a.audit_date)}
            {a.updated_at !== a.created_at && <> · edited {formatDateTime(a.updated_at)}</>}
          </span>
        )}
        <Button variant="ghost" size="icon-sm" className="ml-auto" onClick={onClose} aria-label="Close audit">
          <X />
        </Button>
      </header>
      <div className="space-y-5 px-5 py-4">
        {q.isError || form.isError ? (
          <ErrorState error={q.error ?? form.error} onRetry={() => void q.refetch()} />
        ) : !a || !form.data ? (
          <div className="space-y-3" aria-busy="true">
            <Skeleton className="h-14 w-full" />
            <Skeleton className="h-64 w-full" />
          </div>
        ) : (
          <>
            <AuditForm
              key={a.id}
              aside={
                <Panel icon={<Mic />} title="Recording">
                  <AudioPlayer url={a.recording_url} />
                </Panel>
              }
              form={form.data}
              existing={a}
              recordingKey={a.recording_url}
              onSubmit={save}
              info={{
                employee_id: a.employee_id,
                agent_name: a.agent_name,
                process_name: a.process_name,
                customer_name: a.customer_name,
                account_id: a.account_id,
                auditor_name: a.auditor_name,
                audit_date: a.audit_date,
                agent_source: a.agent_source,
                agent_disposition: a.agent_disposition,
                pos_amount: a.pos_amount,
                tos_amount: a.tos_amount,
                call_date: a.call_date,
                call_time: a.call_time,
              }}
              footerExtra={
                confirm ? (
                  <span className="flex items-center gap-2">
                    <span className="text-[13px] text-destructive">Delete this audit permanently?</span>
                    <Button type="button" variant="destructive" disabled={deleting} onClick={() => void remove()}>
                      {deleting ? <Loader2 className="animate-spin" /> : <Trash2 />} Delete
                    </Button>
                    <Button type="button" variant="ghost" onClick={() => setConfirm(false)} disabled={deleting}>Keep</Button>
                  </span>
                ) : (
                  <Button type="button" variant="ghost" className="text-destructive hover:bg-danger-soft hover:text-destructive" onClick={() => setConfirm(true)}>
                    <Trash2 /> Delete
                  </Button>
                )
              }
            />
            {delError && <p role="alert" className="text-[13px] text-destructive">{delError}</p>}
          </>
        )}
      </div>
    </section>
  );
}

export function MyAuditsPage() {
  const [range, setRange] = React.useState<CallRange>(thisMonth);
  const [page, setPage] = React.useState(1);
  const [openId, setOpenId] = React.useState<number | null>(null);
  React.useEffect(() => setPage(1), [range]);
  const q = useQAAudits({ start: range?.from, end: range?.to, page, page_size: PAGE_SIZE });
  const rows = q.data?.rows ?? [];

  return (
    <div className="mx-auto max-w-[1440px] space-y-5">
      <header className="flex flex-wrap items-end gap-4">
        <div className="min-w-0 flex-1">
          <h1 className="text-2xl font-bold tracking-tight sm:text-[28px]">My Audits</h1>
          <p className="mt-1 flex items-center gap-1.5 text-[15px] text-muted-foreground">
            <Lock className="size-4" /> Call-quality audits you submitted. Only you can see, change or export them.
          </p>
        </div>
        <ExportExcelButton />
      </header>

      <div className="flex flex-wrap items-center gap-4 rounded-xl border bg-card px-4 py-3 shadow-xs">
        <div className="w-full sm:w-72">
          <DateRangePicker value={range} onChange={setRange} label="Choose audit dates" note="Filters by audit date (the day the audit was submitted)." />
        </div>
        <dl className="flex gap-6 text-sm">
          <div>
            <dt className="text-xs text-muted-foreground">Audits</dt>
            <dd className="font-semibold tabular-nums">{q.data ? q.data.total : "…"}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Average score</dt>
            <dd className="font-semibold tabular-nums">
              {q.data ? (q.data.average_percentage == null ? "—" : `${q.data.average_percentage.toFixed(2)}%`) : "…"}
            </dd>
          </div>
        </dl>
      </div>

      <div className="overflow-hidden rounded-xl border bg-card shadow-xs">
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} className="border-0" />
        ) : q.isPending ? (
          <div className="space-y-2 p-4" aria-busy="true">
            {Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-9 w-full" />)}
          </div>
        ) : rows.length === 0 ? (
          <div className="flex flex-col items-center gap-2 px-6 py-14 text-center">
            <ClipboardList className="size-8 text-muted-foreground" />
            <p className="text-sm font-semibold">No audits in this period</p>
            <p className="text-[13px] text-muted-foreground">Audit a call from QA360 → Audit, or choose other dates.</p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[940px] text-left text-[13px]">
              <thead className="border-b bg-muted/60 text-xs text-muted-foreground">
                <tr>
                  {["Audit Date", "Call Date", "Account ID", "Customer", "Agent", "Process", "TL", "Score", "Grade", ""].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2.5 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className={cn("divide-y", q.isPlaceholderData && "opacity-60")}>
                {rows.map((r) => (
                  <tr key={r.id} className={cn("hover:bg-muted/40", openId === r.id && "bg-accent/50")}>
                    <td className="whitespace-nowrap px-3 py-2.5">{formatDate(r.audit_date)}</td>
                    <td className="whitespace-nowrap px-3 py-2.5">{r.call_date ? formatDate(r.call_date) : "—"}</td>
                    <td className="px-3 py-2.5 font-medium">{r.account_id}</td>
                    <td className="max-w-48 truncate px-3 py-2.5" title={r.customer_name ?? ""}>{r.customer_name ?? "—"}</td>
                    <td className="px-3 py-2.5">
                      <span className="block max-w-48 truncate" title={r.agent_name ?? ""}>{r.agent_name ?? "—"}</span>
                      <span className="text-xs text-muted-foreground">{r.employee_id ?? ""}</span>
                    </td>
                    <td className="max-w-44 truncate px-3 py-2.5" title={r.process_name ?? ""}>{r.process_name ?? "—"}</td>
                    <td className="whitespace-nowrap px-3 py-2.5">{r.tl_name}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 font-semibold tabular-nums">{r.percentage.toFixed(2)}%</td>
                    <td className="px-3 py-2.5">
                      <span className="inline-flex items-center gap-1.5">
                        <GradeBadge grade={r.grade} />
                        {r.fatal && <span className="rounded bg-destructive px-1.5 py-0.5 text-[11px] font-bold text-white">Fatal</span>}
                      </span>
                    </td>
                    {/* <td className="px-3 py-2 text-right">
                      <Button size="sm" variant={openId === r.id ? "default" : "outline"} onClick={() => setOpenId(r.id)}>
                        Open
                      </Button>
                    </td> */}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {q.data && (page > 1 || q.data.has_more) && (
          <div className="flex items-center justify-end gap-2 border-t px-4 py-2.5">
            <span className="mr-2 text-xs text-muted-foreground">Page {page}</span>
            <Button size="sm" variant="outline" disabled={page === 1} onClick={() => setPage((p) => p - 1)}>
              <ChevronLeft /> Previous
            </Button>
            <Button size="sm" variant="outline" disabled={!q.data.has_more} onClick={() => setPage((p) => p + 1)}>
              Next <ChevronRight />
            </Button>
          </div>
        )}
      </div>

      {openId !== null && (
        <AuditDetail key={openId} id={openId} onClose={() => setOpenId(null)} onDeleted={() => setOpenId(null)} />
      )}
    </div>
  );
}
