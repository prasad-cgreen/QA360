import * as React from "react";
import { BarChart3, Info } from "lucide-react";
import { CollapseHeader, useCollapsed } from "@/components/ui/collapse";
import { Skeleton } from "@/components/ui/misc";
import { ErrorState } from "@/components/common";
import { SourceTag, useSources } from "@/context/sources";
import { formatDate, formatNumber, isEmpty } from "@/lib/format";
import { useAgentPerformance } from "@/lib/queries";
import type { AgentPerformanceResponse, CallField, FieldValue } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Headline figures; every other APR column is listed below them. */
const HEADLINE = ["total_calls", "answered_calls", "abandoned_calls", "connected_percentage", "total_talk_time", "total_login_duration"];
/** The compact (Audit tab) view: the figures an auditor needs at a glance. */
const COMPACT = ["total_calls", "answered_calls", "connected_percentage", "total_talk_time"];

function value(f: CallField, v: FieldValue | undefined): string {
  if (!f.available) return "n/a";
  if (isEmpty(v)) return "—";
  if (f.type === "number") return formatNumber(v);
  if (f.type === "percent") return `${Number(v).toFixed(0)}%`;
  return String(v);
}

/** A: what these numbers are (the agent's whole day, all customers) and how the row was matched. */
function Scope({ d }: { d: AgentPerformanceResponse }) {
  const who = d.agent_name ?? d.agent_id ?? "this agent";
  const day = d.date ? formatDate(d.date) : "the call's date";
  const by = d.matched_by === "agent_name" ? "agent name (no employee-code match)" : "employee code";
  return (
    <p className="flex items-start gap-1.5 rounded-lg bg-info-soft px-3 py-2 text-[12.5px] text-info">
      <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden />
      <span>
        Whole-day figures for <span className="font-semibold">{who}</span> on <span className="font-semibold">{day}</span>{" "}
        across all customers, from the dialer&apos;s daily APR upload. They are not figures for this call.
        {d.status === "found" && <> Matched by {by}.</>}
      </span>
    </p>
  );
}

/** The table.column under a value, when the eye-icon data-source toggle is on. */
function Src({ source }: { source?: string | null }) {
  const { show } = useSources();
  if (!show || !source) return null;
  return (
    <div className="mt-1">
      <SourceTag source={source} wrap />
    </div>
  );
}

/**
 * Agent Performance Report (apr_records) of the agent who handled the selected call, on that call's date.
 * `compact` is the short version shown on the Audit tab.
 */
export function AgentPerformanceCard({
  callRef,
  compact = false,
  collapsible,
}: {
  callRef: string;
  compact?: boolean;
  /** makes the header open/close the card; the id remembers the state in this browser */
  collapsible?: string;
}) {
  const q = useAgentPerformance(callRef);
  const d = q.data;
  const [collapsed, toggle] = useCollapsed(collapsible);
  const bodyId = React.useId();

  let body: React.ReactNode;
  if (q.isPending)
    body = (
      <div className="space-y-3" aria-busy="true">
        <span className="sr-only">Loading agent performance…</span>
        <div className={cn("grid grid-cols-2 gap-3", !compact && "sm:grid-cols-3 xl:grid-cols-6")}>
          {Array.from({ length: compact ? 4 : 6 }).map((_, i) => (
            <Skeleton key={i} className="h-16" />
          ))}
        </div>
        {!compact && <Skeleton className="h-24 w-full" />}
      </div>
    );
  else if (q.isError) body = <ErrorState error={q.error} onRetry={() => void q.refetch()} className="py-8" />;
  else if (d!.status !== "found" || !d!.report)
    body = (
      <div className="space-y-2 rounded-lg border border-dashed px-4 py-5 text-center text-[13px] text-muted-foreground">
        <p>
          {d!.status === "no_agent"
            ? "This call has no agent recorded, so there is no performance report to show."
            : `No APR record for ${d!.agent_name ?? d!.agent_id ?? "this agent"} on ${d!.date ? formatDate(d!.date) : "this date"}.`}
        </p>
        {d!.status === "not_found" && (
          <p>
            {d!.coverage
              ? <>APR data is available for <span className="font-medium text-foreground">{formatDate(d!.coverage.from)} – {formatDate(d!.coverage.to)}</span>.
                  {" "}Days outside this range haven&apos;t been uploaded.</>
              : "No APR files have been uploaded yet."}
          </p>
        )}
        <Src source={d!.coverage ? "MIN / MAX(apr_records.call_date)" : d!.source} />
      </div>
    );
  else {
    const r = d!.report;
    const pick = compact ? COMPACT : HEADLINE;
    const head = pick.map((k) => d!.fields.find((f) => f.key === k)).filter((f): f is CallField => !!f);
    const rest = compact ? [] : d!.fields.filter((f) => !HEADLINE.includes(f.key));
    body = (
      <div className="space-y-3">
        <Scope d={d!} />
        <Src source={d!.match_source ?? d!.source} />
        <div className={cn("grid grid-cols-2 gap-3", !compact && "sm:grid-cols-3 xl:grid-cols-6")}>
          {head.map((f) => (
            <div key={f.key} className="min-w-0 rounded-lg border bg-muted/40 px-3 py-2.5">
              <p className="text-xs text-muted-foreground">{f.label}</p>
              <p className={cn("tabular mt-0.5 font-semibold", compact ? "text-base" : "text-lg")}>{value(f, r[f.key])}</p>
              <Src source={f.source} />
            </div>
          ))}
        </div>
        {compact ? (
          <p className="text-xs text-muted-foreground">
            Shift {String(r.first_login_time ?? "—")} – {String(r.last_logout_time ?? "—")}
            {!isEmpty(r.total_login_duration) && <> · logged in {String(r.total_login_duration)}</>}
            <Src source="apr_records.first_login_time / last_logout_time / total_login_duration" />
          </p>
        ) : (
          <dl className="grid grid-cols-2 gap-x-6 gap-y-2.5 rounded-lg border px-4 py-3 sm:grid-cols-3 lg:grid-cols-5">
            {rest.map((f) => (
              <div key={f.key} className="min-w-0">
                <dt className="text-xs text-muted-foreground">{f.label}</dt>
                <dd className="tabular text-[13px] font-medium">{value(f, r[f.key])}</dd>
                <Src source={f.source} />
              </div>
            ))}
          </dl>
        )}
        {d!.other_sessions.length > 0 && (
          <p className="text-xs text-muted-foreground">
            The APR file also lists {d!.other_sessions.length} separate login session
            {d!.other_sessions.length === 1 ? "" : "s"} for this agent that day, not added to the figures above
            {compact ? "." : <>:{" "}
              {d!.other_sessions
                .map((s) => `${s.first_login_time ?? "?"}–${s.last_logout_time ?? "?"} (${s.total_login_duration ?? "—"}, ${s.total_calls ?? 0} calls)`)
                .join("; ")}
              .</>}
          </p>
        )}
      </div>
    );
  }

  const who = d && (d.agent_name || d.agent_id) && (
    <div className={cn("text-[13px] text-muted-foreground", !compact && "sm:ml-auto sm:text-right")}>
      <span className="font-medium text-foreground">{d.agent_name ?? "—"}</span>
      {d.agent_id && <span className="font-mono"> · {d.agent_id}</span>}
      {d.date && <> · {formatDate(d.date)}</>}
      {d.upload_file && !compact && <> · from {d.upload_file}</>}
      <Src source={d.upload_file ? "apr_records.agent_name / agent_id / call_date · apr_uploads.file_name" : null} />
    </div>
  );
  const title = (
    <>
      Agent Performance <span className="ml-0.5 text-sm font-normal text-muted-foreground">(apr_records)</span>
    </>
  );

  if (collapsible)
    return (
      <section className="rounded-xl border bg-card shadow-xs">
        <h2 className="text-base font-semibold">
          <CollapseHeader collapsed={collapsed} onToggle={toggle} controls={bodyId}
            summary={d && (d.agent_name || d.agent_id) ? [d.agent_name ?? d.agent_id, d.date && formatDate(d.date)].filter(Boolean).join(" · ") : undefined}>
            <BarChart3 className="size-5 shrink-0 text-muted-foreground" />
            <span className="shrink-0">{title}</span>
          </CollapseHeader>
        </h2>
        {/* stays mounted while closed (hidden): reopening doesn't reload the figures */}
        <div id={bodyId} hidden={collapsed} className="space-y-3 px-4 pb-4">
          {who}
          {body}
        </div>
      </section>
    );
  return (
    <section className="rounded-xl border bg-card shadow-xs">
      <header className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 pb-3 pt-4">
        <BarChart3 className="size-5 text-muted-foreground" />
        <h2 className="text-base font-semibold">{title}</h2>
        {who}
      </header>
      <div className="px-4 pb-4">{body}</div>
    </section>
  );
}
