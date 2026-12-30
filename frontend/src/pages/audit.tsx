import * as React from "react";
import { ChevronLeft, ChevronRight, Loader2, ScrollText, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, NativeSelect } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/misc";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { EmptyState, ErrorState } from "@/components/common";
import { useAudit } from "@/lib/queries";
import { formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

const ACTIONS = [
  "login",
  "login_failed",
  "logout",
  "session_timeout",
  "session_ended",
  "search",
  "view_overview",
  "view_section",
  "view_calls",
  "view_transcript",
  "view_apr",
  "qa_context",
  "qa_submit",
  "qa_update",
  "qa_delete",
  "qa_export",
  "qa_tl_add",
  "qa_tl_remove",
  "admin_view",
  "admin_export",
  "user_status",
  "user_role",
  "user_unlock",
  "user_password",
  "user_create",
  "rate_limited",
  "quota_exceeded",
  "access_denied",
];

function actionTone(a: string): "danger" | "warning" | "info" | "neutral" | "success" {
  if (["login_failed", "access_denied"].includes(a)) return "danger";
  if (["rate_limited", "quota_exceeded", "session_timeout", "session_ended"].includes(a)) return "warning";
  if (a === "search") return "info";
  if (a.startsWith("view")) return "neutral";
  return "success";
}

/** Every action recorded in c360_audit_log (Super Admin portal, Activity log tab). */
export function ActivityLog() {
  const [page, setPage] = React.useState(1);
  const [username, setUsername] = React.useState("");
  const [action, setAction] = React.useState("");
  const [applied, setApplied] = React.useState<{ username?: string; action?: string }>({});
  const pageSize = 50;

  const q = useAudit({ page, page_size: pageSize, ...applied });

  function apply(e: React.FormEvent) {
    e.preventDefault();
    setPage(1);
    setApplied({ username: username.trim() || undefined, action: action || undefined });
  }

  function reset() {
    setUsername("");
    setAction("");
    setApplied({});
    setPage(1);
  }

  return (
    <div className="space-y-5">
      <form onSubmit={apply} className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <Input
          aria-label="Filter by username"
          placeholder="Username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          className="sm:w-56"
          maxLength={64}
        />
        <NativeSelect aria-label="Filter by action" value={action} onChange={(e) => setAction(e.target.value)} className="sm:w-48">
          <option value="">All actions</option>
          {ACTIONS.map((a) => (
            <option key={a} value={a}>
              {a.replace(/_/g, " ")}
            </option>
          ))}
        </NativeSelect>
        <div className="flex gap-2">
          <Button type="submit">Apply</Button>
          {(applied.username || applied.action) && (
            <Button type="button" variant="ghost" onClick={reset}>
              <X /> Reset
            </Button>
          )}
        </div>
        {q.isFetching && !q.isPending && <Loader2 className="size-4 animate-spin text-muted-foreground" />}
      </form>

      {q.isPending ? (
        <Card className="space-y-3 p-4">
          {Array.from({ length: 8 }).map((_, i) => (
            <Skeleton key={i} className="h-6 w-full" />
          ))}
        </Card>
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : q.data.rows.length === 0 ? (
        <EmptyState icon={<ScrollText />} title="No audit entries" description="No events match the current filters." />
      ) : (
        <Card className={cn("overflow-hidden", q.isPlaceholderData && "opacity-60")}>
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead>Time</TableHead>
                <TableHead>User</TableHead>
                <TableHead>Action</TableHead>
                <TableHead>Detail</TableHead>
                <TableHead>IP</TableHead>
                <TableHead>Status</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {q.data.rows.map((r) => (
                <TableRow key={r.id}>
                  <TableCell className="whitespace-nowrap text-xs text-muted-foreground">{formatDateTime(r.ts)}</TableCell>
                  <TableCell>
                    <div className="font-medium">{r.username ?? "—"}</div>
                    {r.role && <div className="text-[11px] capitalize text-muted-foreground">{r.role}</div>}
                  </TableCell>
                  <TableCell>
                    <Badge variant={actionTone(r.action)}>{r.action.replace(/_/g, " ")}</Badge>
                  </TableCell>
                  <TableCell className="min-w-56 max-w-md text-sm">
                    <span className="line-clamp-2 break-words" title={r.detail ?? undefined}>
                      {r.detail ?? "—"}
                    </span>
                  </TableCell>
                  <TableCell className="font-mono text-xs">{r.ip ?? "—"}</TableCell>
                  <TableCell>
                    <Badge variant={r.status === "ok" ? "success" : r.status ? "danger" : "neutral"}>{r.status ?? "—"}</Badge>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Card>
      )}

      {q.data && (q.data.rows.length > 0 || page > 1) && (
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
    </div>
  );
}
