import { StatusBadge } from "@/components/common";
import { EMPTY, formatValue, isEmpty } from "@/lib/format";
import type { FieldValue } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Render a single value according to its column type. PII arrives pre-masked from the server. */
export function FieldValueView({ value, type, className }: { value: FieldValue | undefined; type: string; className?: string }) {
  if (isEmpty(value)) return <span className={cn("text-muted-foreground", className)}>{EMPTY}</span>;
  switch (type) {
    case "status":
      return <StatusBadge value={value} className={className} />;
    case "phone":
    case "email":
      return <span className={cn("font-mono text-[13px] break-all", className)}>{String(value)}</span>;
    case "money":
    case "number":
      return <span className={cn("tabular whitespace-nowrap", className)}>{formatValue(value, type)}</span>;
    case "date":
    case "datetime":
      return <span className={cn("whitespace-nowrap", className)}>{formatValue(value, type)}</span>;
    case "long_text":
      return (
        <span className={cn("line-clamp-3 min-w-48 max-w-md break-words", className)} title={String(value)}>
          {String(value)}
        </span>
      );
    default:
      return <span className={cn("break-words", className)}>{formatValue(value, type)}</span>;
  }
}
