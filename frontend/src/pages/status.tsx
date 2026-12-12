import type * as React from "react";
import { Cable, Clock, Database, FileCheck2, RefreshCw, ServerCog } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Alert, AlertDescription, AlertTitle, Skeleton } from "@/components/ui/misc";
import { ErrorState, PageHeader } from "@/components/common";
import type { UseQueryResult } from "@tanstack/react-query";
import type { SystemStatus } from "@/lib/types";
import { formatDateTime, formatRelative } from "@/lib/format";

type Tone = "success" | "warning" | "danger" | "neutral" | "info";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-4 py-2 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="text-right font-medium">{children}</dd>
    </div>
  );
}

function StatCard({
  icon: Icon,
  title,
  badge,
  tone,
  children,
}: {
  icon: React.ComponentType<{ className?: string }>;
  title: string;
  badge: string;
  tone: Tone;
  children: React.ReactNode;
}) {
  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between gap-2 pb-2">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Icon className="size-4 text-muted-foreground" /> {title}
        </CardTitle>
        <Badge variant={tone} className="capitalize">
          {badge}
        </Badge>
      </CardHeader>
      <CardContent>
        <dl className="divide-y">{children}</dl>
      </CardContent>
    </Card>
  );
}

/** System status (database, tunnel, data freshness). Shown only in the Super Admin portal. */
export function StatusPanel({ q }: { q: UseQueryResult<SystemStatus, unknown> }) {

  return (
    <div className="space-y-5">
      <PageHeader
        title="System status"
        description="Connectivity to the reporting database and data freshness. Refreshes every 60 seconds."
        actions={
          <Button variant="outline" size="sm" onClick={() => void q.refetch()} disabled={q.isFetching}>
            <RefreshCw className={q.isFetching ? "animate-spin" : undefined} /> Refresh
          </Button>
        }
      />

      {q.isPending ? (
        <div className="grid gap-4 md:grid-cols-2">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-40 rounded-xl" />
          ))}
        </div>
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => void q.refetch()} />
      ) : (
        (() => {
          const s = q.data;
          const overall: Tone = s.status === "ok" ? "success" : s.status === "degraded" ? "warning" : "danger";
          const tunnelTone: Tone =
            s.tunnel.state === "connected" ? "success" : s.tunnel.state === "connecting" ? "warning" : s.tunnel.state === "disabled" ? "neutral" : "danger";
          const mapTone: Tone = s.mapping_status === "verified" ? "success" : s.mapping_status === "mock" ? "info" : "warning";
          return (
            <div className="space-y-4">
              {s.data_source === "mock" && (
                <Alert variant="warning">
                  <ServerCog />
                  <div>
                    <AlertTitle>Running on mock data</AlertTitle>
                    <AlertDescription>
                      The backend is not connected to the live database. All records shown are synthetic and clearly labelled.
                    </AlertDescription>
                  </div>
                </Alert>
              )}
              {s.data_source === "mysql" && s.mapping_status === "unverified" && (
                <Alert variant="warning">
                  <FileCheck2 />
                  <div>
                    <AlertTitle>Schema mapping not yet verified</AlertTitle>
                    <AlertDescription>
                      Some sections may be unavailable until the schema mapping has been reviewed against the live database.
                    </AlertDescription>
                  </div>
                </Alert>
              )}
              <div className="grid gap-4 md:grid-cols-2">
                <StatCard icon={ServerCog} title="Overall" badge={s.status} tone={overall}>
                  <Row label="Data source">
                    <Badge variant={s.data_source === "mock" ? "warning" : "secondary"}>{s.data_source}</Badge>
                  </Row>
                  <Row label="Schema mapping">
                    <Badge variant={mapTone}>{s.mapping_status}</Badge>
                  </Row>
                </StatCard>
                <StatCard icon={Cable} title="SSH tunnel" badge={s.tunnel.state} tone={tunnelTone}>
                  <Row label="State since">{s.tunnel.since ? formatDateTime(s.tunnel.since) : "—"}</Row>
                  <Row label="Reconnects">{s.tunnel.reconnects}</Row>
                </StatCard>
                <StatCard
                  icon={Database}
                  title="Database"
                  badge={s.database.reachable ? "reachable" : "unreachable"}
                  tone={s.database.reachable ? "success" : "danger"}
                >
                  <Row label="Latency">{s.database.latency_ms != null ? `${s.database.latency_ms.toFixed(1)} ms` : "—"}</Row>
                  <Row label="Server version">
                    <span className="font-mono text-xs">{s.database.server_version ?? "—"}</span>
                  </Row>
                </StatCard>
                <StatCard
                  icon={Clock}
                  title="Data freshness"
                  badge={s.freshness.last_updated ? formatRelative(s.freshness.last_updated) : "unknown"}
                  tone={s.freshness.last_updated ? "info" : "neutral"}
                >
                  <Row label="Last updated">{s.freshness.last_updated ? formatDateTime(s.freshness.last_updated) : "—"}</Row>
                  <Row label="Source">{s.freshness.source?.replace("_", " ") ?? "—"}</Row>
                  <Row label="Checked">{formatDateTime(s.freshness.checked_at)}</Row>
                </StatCard>
              </div>
            </div>
          );
        })()
      )}
    </div>
  );
}
