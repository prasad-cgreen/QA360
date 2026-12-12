import type { FieldValue } from "./types";

const inr = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const inrCompact = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  notation: "compact",
  maximumFractionDigits: 2,
});
const num = new Intl.NumberFormat("en-IN");
const dateFmt = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric" });
const dateTimeFmt = new Intl.DateTimeFormat("en-IN", {
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

export const EMPTY = "—";

export function isEmpty(v: FieldValue | undefined): v is null | undefined {
  return v === null || v === undefined || v === "";
}

function toNumber(v: FieldValue | undefined): number | null {
  if (isEmpty(v)) return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
}

export function formatMoney(v: FieldValue | undefined, compact = false): string {
  const n = toNumber(v);
  if (n === null) return isEmpty(v) ? EMPTY : String(v);
  return compact && Math.abs(n) >= 100000 ? inrCompact.format(n) : inr.format(n);
}

export function formatNumber(v: FieldValue | undefined): string {
  const n = toNumber(v);
  if (n === null) return isEmpty(v) ? EMPTY : String(v);
  return num.format(n);
}

function parseDate(v: FieldValue | undefined): Date | null {
  if (isEmpty(v) || typeof v === "boolean") return null;
  // Date-only strings are treated as local dates to avoid off-by-one rendering.
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v)) {
    const [y, m, d] = v.split("-").map(Number);
    return new Date(y!, (m ?? 1) - 1, d);
  }
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatDate(v: FieldValue | undefined): string {
  const d = parseDate(v);
  return d ? dateFmt.format(d) : isEmpty(v) ? EMPTY : String(v);
}

export function formatDateTime(v: FieldValue | undefined): string {
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v)) return formatDate(v);
  const d = parseDate(v);
  return d ? dateTimeFmt.format(d) : isEmpty(v) ? EMPTY : String(v);
}

export function formatRelative(v: string | null | undefined): string {
  if (!v) return "unknown";
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return "unknown";
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
  return `${Math.floor(diff / 86400)} d ago`;
}

export function formatValue(v: FieldValue | undefined, type: string): string {
  if (isEmpty(v)) return EMPTY;
  switch (type) {
    case "money":
      return formatMoney(v);
    case "number":
      return formatNumber(v);
    case "date":
      return formatDate(v);
    case "datetime":
      return formatDateTime(v);
    case "boolean":
      return v === true || v === 1 || v === "1" || v === "true" ? "Yes" : "No";
    default:
      return String(v);
  }
}

export function humanize(key: string): string {
  const s = key.replace(/_/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export type Tone = "success" | "warning" | "danger" | "info" | "neutral";

/** Heuristic colour for free-text status values coming from the data source. */
export function statusTone(value: FieldValue | undefined): Tone {
  if (isEmpty(value)) return "neutral";
  const s = String(value).toLowerCase();
  if (/(fail|bounce|reject|declin|overdue|default|npa|write.?off|closed.?unpaid|broken|undeliver|error|blocked|legal|fraud|deceased|refus)/.test(s))
    return "danger";
  if (/(pending|due|promise|ptp|follow|partial|scheduled|queued|sent|in.?progress|hold|retry|warning|no.?answer|not.?reach|busy)/.test(s))
    return "warning";
  if (/(success|paid|active|current|regular|deliver|complete|settled|closed|resolved|read|answer|connected|ok|verified|clear)/.test(s))
    return "success";
  if (/(new|open|info|assigned|allocated)/.test(s)) return "info";
  return "neutral";
}

export function dpdTone(dpd: FieldValue | undefined): Tone {
  const n = toNumber(dpd);
  if (n === null) return "neutral";
  if (n <= 0) return "success";
  if (n <= 30) return "warning";
  return "danger";
}
