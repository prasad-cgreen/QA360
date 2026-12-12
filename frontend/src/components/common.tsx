import * as React from "react";
import { AlertTriangle, CircleSlash, Database, RefreshCw, SearchX } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { friendlyMessage, ApiError } from "@/lib/api";
import { dpdTone, isEmpty, statusTone, type Tone } from "@/lib/format";
import type { FieldValue } from "@/lib/types";
import { cn } from "@/lib/utils";

export function StatusBadge({ value, className }: { value: FieldValue | undefined; className?: string }) {
  if (isEmpty(value)) return <span className="text-muted-foreground">—</span>;
  return (
    <Badge variant={statusTone(value)} className={className}>
      <span className="size-1.5 rounded-full bg-current" aria-hidden />
      {String(value)}
    </Badge>
  );
}

export function DpdBadge({ dpd }: { dpd: FieldValue | undefined }) {
  if (isEmpty(dpd)) return <span className="text-muted-foreground">—</span>;
  const tone: Tone = dpdTone(dpd);
  return (
    <Badge variant={tone} className="tabular">
      {String(dpd)} DPD
    </Badge>
  );
}

interface StateProps {
  icon?: React.ReactNode;
  title: string;
  description?: React.ReactNode;
  action?: React.ReactNode;
  className?: string;
}

export function EmptyState({ icon, title, description, action, className }: StateProps) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-3 rounded-xl border border-dashed px-6 py-12 text-center",
        className,
      )}
    >
      <div className="flex size-11 items-center justify-center rounded-full bg-muted text-muted-foreground [&_svg]:size-5">
        {icon ?? <SearchX />}
      </div>
      <div className="max-w-md space-y-1">
        <p className="font-semibold">{title}</p>
        {description && <div className="text-sm text-muted-foreground">{description}</div>}
      </div>
      {action}
    </div>
  );
}

export function UnavailableState({ title = "Not available in the current data source", description }: { title?: string; description?: React.ReactNode }) {
  return (
    <EmptyState
      icon={<CircleSlash />}
      title={title}
      description={
        description ??
        "The verified database schema has no source mapped for this information yet. It will appear here once it is mapped."
      }
    />
  );
}

export function ErrorState({ error, onRetry, className }: { error: unknown; onRetry?: () => void; className?: string }) {
  const isDb = error instanceof ApiError && error.code === "data_source_unavailable";
  return (
    <div
      role="alert"
      className={cn(
        "flex flex-col items-center justify-center gap-3 rounded-xl border border-destructive/30 bg-danger-soft/50 px-6 py-10 text-center",
        className,
      )}
    >
      <div className="flex size-11 items-center justify-center rounded-full bg-danger-soft text-destructive [&_svg]:size-5">
        {isDb ? <Database /> : <AlertTriangle />}
      </div>
      <div className="max-w-md space-y-1">
        <p className="font-semibold">{isDb ? "Data source unavailable" : "Couldn't load this"}</p>
        <p className="text-sm text-muted-foreground">{friendlyMessage(error)}</p>
        {error instanceof ApiError && error.requestId && (
          <p className="font-mono text-xs text-muted-foreground">Ref: {error.requestId}</p>
        )}
      </div>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          <RefreshCw /> Retry
        </Button>
      )}
    </div>
  );
}

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      <div className="min-w-0 space-y-1">
        <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{title}</h1>
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}
