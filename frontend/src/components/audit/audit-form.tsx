import * as React from "react";
import { createPortal } from "react-dom";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronsDownUp,
  ClipboardCheck,
  IdCard,
  ListPlus,
  Lock,
  Loader2,
  RotateCcw,
  Send,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { CollapseHeader, useCollapsed } from "@/components/ui/collapse";
import { TLManager } from "@/components/audit/tl-manager";
import { friendlyMessage } from "@/lib/api";
import { formatDate, formatMoney } from "@/lib/format";
import type { QAAnswer, QAAudit, QAAuditFields, QAForm } from "@/lib/types";
import { cn } from "@/lib/utils";

/* -------------------------------------------------------------------- scoring -- */
export interface LiveScore {
  obtained: number;
  total: number;
  percentage: number;
  grade: string;
  answered: number;
  questions: number;
  sections: Record<string, { obtained: number; max: number; answered: number; questions: number }>;
}

/**
 * Same rule as the sheet: Y and N/A earn the question's marks, N earns 0. Unanswered earns nothing yet.
 * A Fatal call scores 0 on every question (0 / 100), exactly like the server and the exported sheet.
 */
export function liveScore(form: QAForm, answers: Record<string, QAAnswer | undefined>, fatal = false): LiveScore {
  const full = new Set<string>(form.full_mark_answers);
  let obtained = 0;
  let answered = 0;
  let questions = 0;
  const sections: LiveScore["sections"] = {};
  for (const s of form.sections) {
    const sec = { obtained: 0, max: s.max_marks, answered: 0, questions: s.questions.length };
    for (const q of s.questions) {
      const a = answers[q.key];
      if (a) {
        sec.answered += 1;
        if (full.has(a) && !fatal) sec.obtained += q.marks;
      }
    }
    sections[s.key] = sec;
    obtained += sec.obtained;
    answered += sec.answered;
    questions += sec.questions;
  }
  const percentage = form.total_marks ? Math.round((obtained * 10000) / form.total_marks) / 100 : 0;
  const grade = form.grades.find((g) => percentage >= g.min_percentage)?.grade ?? "D";
  return { obtained, total: form.total_marks, percentage, grade, answered, questions, sections };
}

export function gradeTone(grade: string | null | undefined): string {
  switch (grade) {
    case "A+":
    case "A":
      return "bg-success-soft text-success";
    case "B":
      return "bg-info-soft text-info";
    case "C":
      return "bg-warning-soft text-warning";
    default:
      return "bg-danger-soft text-destructive";
  }
}

export function GradeBadge({ grade, className }: { grade: string; className?: string }) {
  return (
    <span className={cn("inline-flex min-w-9 items-center justify-center rounded-md px-2 py-0.5 text-xs font-bold", gradeTone(grade), className)}>
      {grade}
    </span>
  );
}

/* --------------------------------------------------------------------- panel -- */
/** Same look as the Call Review cards. */
export function Panel({
  icon,
  title,
  note,
  actions,
  children,
  className,
  collapse,
  summary,
}: {
  icon: React.ReactNode;
  title: string;
  note?: string;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
  /** makes the header open/close the panel (see useCollapsed) */
  collapse?: { collapsed: boolean; onToggle: () => void };
  /** shown in the header while the panel is closed */
  summary?: React.ReactNode;
}) {
  const bodyId = React.useId();
  if (collapse)
    return (
      <section className={cn("flex min-w-0 flex-col rounded-xl border bg-card shadow-xs", className)}>
        <h2 className="text-base font-semibold [&_svg]:size-5 [&_svg]:text-muted-foreground">
          <CollapseHeader collapsed={collapse.collapsed} onToggle={collapse.onToggle} controls={bodyId} summary={summary}>
            {icon}
            <span className="shrink-0">
              {title}
              {note && <span className="ml-1.5 text-sm font-normal text-muted-foreground">({note})</span>}
            </span>
          </CollapseHeader>
        </h2>
        {/* stays mounted while closed (hidden): its fields keep their values */}
        <div id={bodyId} hidden={collapse.collapsed} className="min-h-0 flex-1 px-4 pb-4">{children}</div>
      </section>
    );
  return (
    <section className={cn("flex min-w-0 flex-col rounded-xl border bg-card shadow-xs", className)}>
      <header className="flex flex-wrap items-center gap-2.5 px-4 pb-3 pt-4 [&>svg]:size-5 [&>svg]:text-muted-foreground">
        {icon}
        <h2 className="text-base font-semibold">
          {title}
          {note && <span className="ml-1.5 text-sm font-normal text-muted-foreground">({note})</span>}
        </h2>
        {actions && <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div>}
      </header>
      <div className="min-h-0 flex-1 px-4 pb-4">{children}</div>
    </section>
  );
}

/* ----------------------------------------------------------- audit information -- */
export interface AuditInfo {
  employee_id: string | null;
  agent_name: string | null;
  process_name: string | null;
  customer_name: string | null;
  account_id: string;
  auditor_name: string;
  audit_date: string;
  /** apr_records when Employee ID / Agent Name came from the APR; cdr_outcomes when it fell back */
  agent_source: string;
  agent_disposition: string | null;
  /** dossier.portfolio_outstanding / dossier.loan_amount, as stored with the audit */
  pos_amount: string | null;
  tos_amount: string | null;
  call_date: string | null;
  call_time: string | null;
}

/** One label / value row; `source` is where the value was auto-filled from (shown on hover). */
function InfoRow({ label, value, source, warn, children }: {
  label: React.ReactNode;
  value?: React.ReactNode;
  source?: string;
  warn?: boolean;
  children?: React.ReactNode;
}) {
  return (
    <div className="grid grid-cols-[40%_minmax(0,1fr)] border-b last:border-0">
      <dt className="bg-muted/70 px-3 py-[7px] text-[12.5px] font-medium">{label}</dt>
      <dd className="flex min-w-0 items-center gap-1.5 px-3 py-[7px] text-[13px] font-semibold" title={source ? `Source: ${source}` : undefined}>
        {children ?? (
          <>
            <span className="min-w-0 break-words">{value || <span className="font-normal text-muted-foreground">—</span>}</span>
            {warn && <TriangleAlert className="size-3.5 shrink-0 text-warning" aria-label="Fallback source" />}
          </>
        )}
      </dd>
    </div>
  );
}

/* ------------------------------------------------------------- answer options -- */
const ANSWER_ACTIVE: Record<QAAnswer, string> = {
  Y: "border-success bg-success text-white",
  N: "border-destructive bg-destructive text-white",
  NA: "border-foreground/60 bg-foreground/70 text-background",
};
const ANSWER_PILL: Record<QAAnswer, string> = {
  Y: "bg-success-soft text-success",
  N: "bg-danger-soft text-destructive",
  NA: "bg-muted text-foreground/80",
};

/** The three answers as a radio group of buttons. `viaKeyboard` lets the form move focus along with it. */
function AnswerOptions({
  value,
  options,
  fullMarkAnswers,
  marks,
  labelledBy,
  onChange,
  fatal = false,
}: {
  value: QAAnswer | undefined;
  options: QAForm["answers"];
  fullMarkAnswers: Set<string>;
  marks: number;
  labelledBy: string;
  onChange: (v: QAAnswer, viaKeyboard: boolean) => void;
  fatal?: boolean;
}) {
  return (
    <div role="radiogroup" aria-labelledby={labelledBy} className="flex flex-wrap gap-1.5 sm:gap-2 [&>button]:sm:min-w-[92px]">
      {options.map((o) => {
        const on = value === o.value;
        const earns = fullMarkAnswers.has(o.value) && !fatal ? marks : 0;
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={on}
            data-answer={o.value}
            onClick={(e) => onChange(o.value, e.detail === 0)}
            className={cn(
              "flex h-9 min-w-[72px] cursor-pointer items-center justify-center gap-1.5 rounded-lg border bg-card px-3 text-[13px] font-semibold transition-colors",
              "focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ring",
              on ? ANSWER_ACTIVE[o.value] : "text-foreground/80 hover:border-foreground/40 hover:bg-muted/60",
            )}
          >
            {on && <Check className="size-3.5" />}
            {o.label}
            <span className={cn("text-[11px] font-medium", on ? "opacity-80" : "text-muted-foreground")}>
              {earns ? `+${earns}` : "0"}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function StatusPill({ value, missing }: { value: QAAnswer | undefined; missing: boolean }) {
  if (value)
    return (
      <span className={cn("inline-flex h-6 w-11 shrink-0 items-center justify-center rounded-md text-[11.5px] font-bold", ANSWER_PILL[value])}>
        {value === "NA" ? "N/A" : value}
      </span>
    );
  return (
    <span
      className={cn(
        "inline-flex h-6 w-11 shrink-0 items-center justify-center rounded-md border border-dashed text-[10.5px] font-medium",
        missing ? "border-destructive/60 text-destructive" : "text-muted-foreground",
      )}
    >
      {missing ? "Req." : "—"}
    </span>
  );
}

/* ----------------------------------------------------------------- the form -- */
interface Draft {
  tl_name: string;
  answers: Record<string, QAAnswer>;
  summary: string;
  actual_disposition: string;
  committed_date: string;
  intent_score: string; // a score range, e.g. "7.0–8.9"
  capability_score: string;
  fatal: boolean;
}

const EMPTY_DRAFT: Draft = {
  tl_name: "",
  answers: {},
  summary: "",
  actual_disposition: "",
  committed_date: "",
  intent_score: "",
  capability_score: "",
  fatal: false,
};

function fromAudit(a: QAAudit): Draft {
  return {
    tl_name: a.tl_name,
    answers: { ...a.answers },
    summary: a.summary,
    actual_disposition: a.actual_disposition ?? "",
    committed_date: a.committed_date ?? "",
    intent_score: a.intent_score ?? "",
    capability_score: a.capability_score ?? "",
    fatal: !!a.fatal,
  };
}

function hashKey(s: string): string {
  let h = 5381;
  for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0;
  return (h >>> 0).toString(36);
}

const draftStore = {
  load(key: string): Draft | null {
    try {
      const raw = localStorage.getItem(key);
      return raw ? { ...EMPTY_DRAFT, ...(JSON.parse(raw) as Partial<Draft>) } : null;
    } catch {
      return null;
    }
  },
  save(key: string, d: Draft) {
    try {
      localStorage.setItem(key, JSON.stringify(d));
    } catch {
      /* storage unavailable: drafts are a convenience only */
    }
  },
  clear(key: string) {
    try {
      localStorage.removeItem(key);
    } catch {
      /* ignore */
    }
  },
};

function newSubmissionId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/** Where the accordion opens: the first unanswered question (and its section), or nothing when all are done. */
function firstOpen(form: QAForm, answers: Record<string, QAAnswer>): { section: string | null; question: string | null } {
  for (const s of form.sections)
    for (const q of s.questions) if (!answers[q.key]) return { section: s.key, question: q.key };
  return { section: null, question: null };
}

export function AuditForm({
  form,
  info,
  existing,
  recordingKey,
  onSubmit,
  footerExtra,
  aside,
  headerActions,
  infoSlot,
}: {
  form: QAForm;
  info: AuditInfo;
  /** this auditor's earlier audit of the call: the form edits it */
  existing: QAAudit | null;
  /** stable per recording; keeps an unsent draft in this browser */
  recordingKey: string;
  onSubmit: (fields: QAAuditFields, existing: QAAudit | null) => Promise<QAAudit>;
  footerExtra?: React.ReactNode;
  /** shown above Audit Information in the left column (e.g. the call / recording card) */
  aside?: React.ReactNode;
  /** buttons in the questionnaire panel's header */
  headerActions?: React.ReactNode;
  /**
   * Set when the page lays out the two columns itself (Call Review): the form renders only the
   * questionnaire, and Audit Information is placed in this element (null until it is mounted).
   * The call card is then not remounted when the form loads, so playback isn't interrupted.
   */
  infoSlot?: HTMLElement | null;
}) {
  const storageKey = `c360.qa.draft.${hashKey(recordingKey)}`;
  const [draft, setDraft] = React.useState<Draft>(() => {
    const d = existing ? fromAudit(existing) : (draftStore.load(storageKey) ?? EMPTY_DRAFT);
    // A draft kept from before the score ranges may hold a 1-10 number: start that score over.
    const band = (v: string) => (form.score_bands.includes(v) ? v : "");
    return { ...d, intent_score: band(d.intent_score), capability_score: band(d.capability_score), fatal: !!d.fatal };
  });
  // Accordion: any number of sections may be open, one question at a time is expanded.
  const [openSections, setOpenSections] = React.useState<Set<string>>(() => {
    const s = existing ? null : firstOpen(form, draft.answers).section;
    return new Set(s ? [s] : []);
  });
  const [openQ, setOpenQ] = React.useState<string | null>(() => (existing ? null : firstOpen(form, draft.answers).question));
  const [submissionId, setSubmissionId] = React.useState(newSubmissionId);
  const [showErrors, setShowErrors] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  const [serverError, setServerError] = React.useState<string | null>(null);
  const [saved, setSaved] = React.useState<{ audit: QAAudit; action: "submitted" | "updated" } | null>(null);
  // An audit can be updated once: after that the server refuses further changes.
  const locked = !!existing && existing.can_update === false;
  const tlId = React.useId();
  const [tlEditing, setTlEditing] = React.useState(false);
  const [infoCollapsed, toggleInfo] = useCollapsed("audit.info");
  const sumId = React.useId();
  const baseId = React.useId();
  // After the accordion moves on its own: bring the new question into view, and keep keyboard focus with it.
  const follow = React.useRef<{ scroll: boolean; focus: boolean } | null>(null);
  const fullMark = React.useMemo(() => new Set<string>(form.full_mark_answers), [form.full_mark_answers]);
  const sectionOf = React.useMemo(
    () => new Map(form.sections.flatMap((s) => s.questions.map((q) => [q.key, s.key] as const))),
    [form.sections],
  );

  // Unsent work survives a reload / switching calls (new audits only; an existing audit is the server copy).
  React.useEffect(() => {
    if (!existing) draftStore.save(storageKey, draft);
  }, [draft, existing, storageKey]);

  React.useEffect(() => {
    const f = follow.current;
    follow.current = null;
    if (!f || !openQ) return;
    const el = document.getElementById(`${baseId}-q-${openQ}`);
    if (f.scroll) el?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    if (f.focus) el?.querySelector<HTMLElement>('[role="radio"]')?.focus({ preventScroll: true });
  }, [openQ, baseId]);

  const score = liveScore(form, draft.answers, draft.fatal);
  const missingQuestions = form.sections.flatMap((s) => s.questions.filter((q) => !draft.answers[q.key]).map((q) => q.key));
  const errors = {
    tl_name: !draft.tl_name ? "Select the TL name." : null,
    answers: missingQuestions.length ? `Answer all questions (${missingQuestions.length} left).` : null,
    summary: !draft.summary.trim() ? "Write the audit summary, observations and feedback." : null,
  };
  const errorList = Object.values(errors).filter(Boolean) as string[];
  const complete = Math.round((score.answered / Math.max(score.questions, 1)) * 100);

  // Functional updates throughout: several quick clicks must never overwrite each other's answers.
  const update = (fn: (d: Draft) => Draft) => {
    setDraft(fn);
    setSaved(null);
    setServerError(null);
  };
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => update((d) => ({ ...d, [k]: v }));

  const toggleSection = (key: string) => {
    const closing = openSections.has(key);
    setOpenSections((prev) => {
      const next = new Set(prev);
      if (closing) next.delete(key);
      else next.add(key);
      return next;
    });
    if (closing && openQ && sectionOf.get(openQ) === key) setOpenQ(null);
  };
  const toggleQuestion = (key: string) => setOpenQ((cur) => (cur === key ? null : key));

  /** Open `key` (and its section), optionally closing the section the auditor just finished. */
  function moveTo(key: string | null, closeSection: string | null, focus: boolean) {
    setOpenSections((prev) => {
      const next = new Set(prev);
      if (closeSection) next.delete(closeSection);
      const s = key ? sectionOf.get(key) : undefined;
      if (s) next.add(s);
      return next;
    });
    follow.current = { scroll: true, focus };
    setOpenQ(key);
  }

  function answer(key: string, v: QAAnswer, viaKeyboard: boolean) {
    const wasAnswered = !!draft.answers[key];
    const answers = { ...draft.answers, [key]: v };
    update((d) => ({ ...d, answers: { ...d.answers, [key]: v } }));
    if (wasAnswered) {
      // Changing an earlier answer: just fold it back up.
      setOpenQ(null);
      return;
    }
    // Next unanswered question, in this section first, then the following sections (wrapping round).
    const sKey = sectionOf.get(key)!;
    const order = form.sections.flatMap((s) => s.questions.map((q) => q.key));
    const at = order.indexOf(key);
    const rest = [...order.slice(at + 1), ...order.slice(0, at)].filter((k) => !answers[k]);
    const sameSection = rest.find((k) => sectionOf.get(k) === sKey);
    if (sameSection) return moveTo(sameSection, null, viaKeyboard);
    moveTo(rest[0] ?? null, sKey, viaKeyboard);
  }

  const allInSection = (sectionKey: string, v: QAAnswer) => {
    const s = form.sections.find((x) => x.key === sectionKey)!;
    update((d) => ({ ...d, answers: { ...d.answers, ...Object.fromEntries(s.questions.map((q) => [q.key, v])) } }));
    if (openQ && sectionOf.get(openQ) === sectionKey) setOpenQ(null);
  };

  const collapseAll = () => {
    setOpenSections(new Set());
    setOpenQ(null);
  };

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (locked || saving) return; // Enter in a field submits the form too
    if (errorList.length) {
      setShowErrors(true);
      if (errors.tl_name) {
        if (infoCollapsed) toggleInfo(); // TL Name is in Audit Information: open it first
        requestAnimationFrame(() => {
          const el = document.getElementById(tlId);
          el?.scrollIntoView({ behavior: "smooth", block: "center" });
          (el as HTMLSelectElement | null)?.focus({ preventScroll: true });
        });
      } else if (errors.answers) {
        // Open the first missing question; its section opens with it.
        const k = missingQuestions[0]!;
        if (openQ === k && openSections.has(sectionOf.get(k)!))
          document.getElementById(`${baseId}-q-${k}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
        else moveTo(k, null, false);
      } else {
        const el = document.getElementById(sumId);
        el?.scrollIntoView({ behavior: "smooth", block: "center" });
        (el as HTMLTextAreaElement | null)?.focus({ preventScroll: true });
      }
      return;
    }
    setSaving(true);
    setServerError(null);
    try {
      const audit = await onSubmit(
        {
          tl_name: draft.tl_name,
          answers: draft.answers,
          summary: draft.summary.trim(),
          submission_id: submissionId,
          actual_disposition: draft.actual_disposition.trim() || null,
          committed_date: draft.committed_date || null,
          intent_score: draft.intent_score || null,
          capability_score: draft.capability_score || null,
          fatal: draft.fatal,
        },
        existing,
      );
      draftStore.clear(storageKey);
      setSaved({ audit, action: existing ? "updated" : "submitted" });
      setShowErrors(false);
      setSubmissionId(newSubmissionId());
      collapseAll();
    } catch (err) {
      setServerError(friendlyMessage(err));
    } finally {
      setSaving(false);
    }
  }

  function reset() {
    const d = existing ? fromAudit(existing) : EMPTY_DRAFT;
    setDraft(d);
    setShowErrors(false);
    setServerError(null);
    setSaved(null);
    if (!existing) draftStore.clear(storageKey);
    const o = existing ? { section: null, question: null } : firstOpen(form, d.answers);
    setOpenSections(new Set(o.section ? [o.section] : []));
    setOpenQ(o.question);
  }

  const input =
    "h-9 w-full rounded-lg border border-input bg-card px-2.5 text-[13px] shadow-xs focus-visible:outline-2 focus-visible:outline-ring aria-[invalid=true]:border-destructive";
  const label = "mb-1.5 block text-[13.5px] font-semibold";
  const fromApr = info.agent_source === "apr_records";
  const tlInvalid = showErrors && !!errors.tl_name;

  /* ================================================= audit information (left) */
  const infoPanel = (
    <Panel icon={<IdCard />} title="Audit Information" collapse={{ collapsed: infoCollapsed, onToggle: toggleInfo }}
      summary={[info.agent_name, draft.tl_name && `TL ${draft.tl_name}`].filter(Boolean).join(" · ") || undefined}>
      <dl className="overflow-hidden rounded-lg border">
        <InfoRow label="Employee ID" value={info.employee_id} warn={!fromApr}
          source={fromApr ? "apr_records.agent_id" : "cdr_outcomes (no APR row for the call date)"} />
        <InfoRow label="Agent Name" value={info.agent_name} warn={!fromApr}
          source={fromApr ? "apr_records.agent_name" : "cdr_outcomes.connected_to_agent (no APR row for the call date)"} />
        <InfoRow label="Process Name" value={info.process_name} source="cdr_outcomes.campaign_name" />
        <InfoRow label="Customer Name" value={info.customer_name ?? "Not in dossier"} source="dossier" />
        <InfoRow label="Account ID / Loan No." value={info.account_id} />
        <InfoRow label="POS Amount" value={info.pos_amount == null ? null : formatMoney(info.pos_amount)}
          source="dossier.portfolio_outstanding" />
        <InfoRow label="TOS Amount" value={info.tos_amount == null ? null : formatMoney(info.tos_amount)}
          source="dossier.loan_amount" />
        <InfoRow label="Agent Disposition" value={info.agent_disposition} source="cdr_outcomes.disposition_name" />
        <InfoRow label="Auditor Name" value={info.auditor_name} source="Signed-in user" />
        <InfoRow label="Audit Date" value={formatDate(existing?.audit_date ?? info.audit_date)}
          source={existing ? "Date first submitted" : "Captured on submit"} />
        <InfoRow label={<label htmlFor={tlId}>TL Name <span className="text-destructive">*</span></label>}>
          <select
            id={tlId}
            value={draft.tl_name}
            onChange={(e) => set("tl_name", e.target.value)}
            required
            aria-invalid={tlInvalid}
            className={cn(
              "-my-1 h-8 w-full min-w-0 cursor-pointer rounded-md border bg-card px-2 text-[13px] font-semibold focus-visible:outline-2 focus-visible:outline-ring",
              tlInvalid ? "border-destructive bg-danger-soft/50" : "border-input",
              !draft.tl_name && "font-normal text-muted-foreground",
            )}
          >
            <option value="">Select TL…</option>
            {form.tl_names.map((n) => (
              <option key={n} value={n} className="text-foreground">{n}</option>
            ))}
            {/* a TL since taken off the list, still named on this audit (or draft) */}
            {draft.tl_name && !form.tl_names.includes(draft.tl_name) && (
              <option value={draft.tl_name} className="text-foreground">{draft.tl_name} (removed from list)</option>
            )}
          </select>
          <button
            type="button"
            onClick={() => setTlEditing((v) => !v)}
            aria-expanded={tlEditing}
            aria-label="Add or remove TL names"
            title="Add or remove TL names"
            className={cn(
              "-my-1 flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-md border text-muted-foreground hover:bg-muted hover:text-foreground",
              tlEditing ? "border-primary/50 bg-primary/5 text-primary" : "border-input bg-card",
            )}
          >
            <ListPlus className="size-4" />
          </button>
        </InfoRow>
      </dl>
      {tlEditing && (
        <TLManager
          names={form.tl_names}
          selected={draft.tl_name}
          onPick={(n) => set("tl_name", n)}
          onRemoved={(n) => {
            // A new audit can't be submitted with a removed TL: clear it. An existing audit may keep its TL.
            if (!existing && draft.tl_name === n) set("tl_name", "");
          }}
          onClose={() => setTlEditing(false)}
        />
      )}
      {!fromApr && (
        <p className="mt-2 flex gap-1.5 text-[12px] text-warning">
          <TriangleAlert className="mt-px size-3.5 shrink-0" />
          No APR row for this call date — Employee ID and Agent Name are taken from the call record.
        </p>
      )}

    </Panel>
  );

  /* ================================================= questionnaire (right) */
  const questionnaire = (
    <>
      {/* live score */}
      <div className="sticky top-[calc(var(--app-top-h,4rem)+0.5rem)] z-10 -mx-1 mb-3 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border bg-card/95 px-3.5 py-2.5 shadow-xs backdrop-blur supports-[backdrop-filter]:bg-card/85">
        <div className="flex items-baseline gap-2">
          <span className="text-2xl font-bold leading-none tabular-nums" aria-live="polite">{score.percentage.toFixed(2)}%</span>
          <GradeBadge grade={score.grade} />
          {draft.fatal && (
            <span className="inline-flex items-center gap-1 rounded-md bg-destructive px-2 py-0.5 text-xs font-bold text-white">
              <TriangleAlert className="size-3" /> Fatal
            </span>
          )}
        </div>
        <span className="text-[13px] text-muted-foreground">
          <span className="font-semibold text-foreground tabular-nums">{score.obtained}</span> / {score.total} marks
        </span>
        <div className="flex min-w-40 flex-1 items-center gap-2.5">
          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted" role="progressbar" aria-label="Questions answered"
            aria-valuemin={0} aria-valuemax={100} aria-valuenow={complete}>
            <div className={cn("h-full rounded-full transition-all", complete === 100 ? "bg-success" : "bg-primary")} style={{ width: `${complete}%` }} />
          </div>
          <span className="whitespace-nowrap text-xs text-muted-foreground tabular-nums">{score.answered}/{score.questions} answered</span>
        </div>
        <button type="button" onClick={collapseAll} disabled={!openSections.size}
          className="flex cursor-pointer items-center gap-1 rounded-md px-1.5 py-1 text-xs font-medium text-muted-foreground hover:bg-muted hover:text-foreground disabled:pointer-events-none disabled:opacity-40">
          <ChevronsDownUp className="size-3.5" /> Collapse all
        </button>
      </div>

      {/* questionnaire accordion */}
      <div className="divide-y overflow-hidden rounded-lg border">
        {form.sections.map((s, si) => {
          const sc = score.sections[s.key]!;
          const open = openSections.has(s.key);
          const done = sc.answered === sc.questions;
          const sectionMissing = showErrors ? sc.questions - sc.answered : 0;
          const panelId = `${baseId}-sec-${s.key}`;
          return (
            <section key={s.key} aria-label={s.title}>
              <div className={cn("flex items-center", open ? "bg-muted/60" : "hover:bg-muted/40")}>
                <button type="button" aria-expanded={open} aria-controls={panelId} onClick={() => toggleSection(s.key)}
                  className="flex min-w-0 flex-1 cursor-pointer items-center gap-3 px-3.5 py-2.5 text-left focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring">
                  {done ? (
                    <CheckCircle2 className="size-5 shrink-0 text-success" aria-label="Complete" />
                  ) : (
                    <span className={cn("flex size-5 shrink-0 items-center justify-center rounded-full text-[11px] font-bold",
                      sectionMissing ? "bg-destructive text-white" : "bg-primary text-primary-foreground")}>{si + 1}</span>
                  )}
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13.5px] font-semibold">{s.title}</span>
                    <span className="block text-[11.5px] text-muted-foreground">
                      {sc.answered}/{sc.questions} answered
                      {sectionMissing > 0 && <span className="text-destructive"> · {sectionMissing} required</span>}
                    </span>
                  </span>
                  <span className={cn("text-[13px] font-semibold tabular-nums", done && sc.obtained < sc.max && "text-destructive")}>
                    {sc.obtained}<span className="font-normal text-muted-foreground">/{sc.max}</span>
                  </span>
                  <ChevronDown className={cn("size-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-180")} />
                </button>
                {open && (
                  <button type="button" onClick={() => allInSection(s.key, "Y")}
                    className="mr-2 cursor-pointer rounded-md px-2 py-1 text-xs font-medium text-primary hover:bg-primary/10">
                    All Y
                  </button>
                )}
              </div>
              {open && (
                <ul id={panelId} className="divide-y border-t bg-card">
                  {s.questions.map((q, qi) => {
                    const v = draft.answers[q.key];
                    const missing = showErrors && !v;
                    const qOpen = openQ === q.key;
                    const qid = `${baseId}-q-${q.key}`;
                    return (
                      <li key={q.key} id={qid} className={cn("scroll-mt-40", qOpen && "bg-muted/30")}>
                        <button type="button" aria-expanded={qOpen} aria-controls={`${qid}-a`} onClick={() => toggleQuestion(q.key)}
                          className={cn("flex w-full cursor-pointer items-center gap-3 py-2 pl-4 pr-3.5 text-left hover:bg-muted/40",
                            "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring",
                            missing && "[&>span:first-child]:text-destructive")}>
                          <span className="w-7 shrink-0 text-[12px] text-muted-foreground tabular-nums">{si + 1}.{qi + 1}</span>
                          <span id={`${qid}-l`} className="min-w-0 flex-1 text-[13px] leading-snug">{q.label}</span>
                          <span className="hidden shrink-0 text-[11px] text-muted-foreground tabular-nums sm:inline">
                            {q.marks} {q.marks === 1 ? "mark" : "marks"}
                          </span>
                          <StatusPill value={v} missing={missing} />
                          <ChevronDown className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform", qOpen && "rotate-180")} />
                        </button>
                        {qOpen && (
                          <div id={`${qid}-a`} className="pb-3 pl-4 pr-3.5 pt-0.5 sm:pl-14">
                            <AnswerOptions value={v} options={form.answers} fullMarkAnswers={fullMark} marks={q.marks}
                              labelledBy={`${qid}-l`} onChange={(x, kb) => answer(q.key, x, kb)} fatal={draft.fatal} />
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          );
        })}
      </div>

      {/* summary */}
      <div className="mt-4">
        <label htmlFor={sumId} className="mb-1.5 block text-[13.5px] font-semibold">
          Audit Summary, Observations &amp; Feedback <span className="text-destructive">*</span>
        </label>
        <textarea
          id={sumId}
          value={draft.summary}
          onChange={(e) => set("summary", e.target.value)}
          rows={4}
          maxLength={5000}
          required
          aria-invalid={showErrors && !!errors.summary}
          placeholder="What the agent did well, what was missed, and the feedback to share."
          className="w-full rounded-lg border border-input bg-card px-3 py-2.5 text-sm leading-relaxed shadow-xs focus-visible:outline-2 focus-visible:outline-ring aria-[invalid=true]:border-destructive"
        />
        <p className="mt-0.5 text-right text-xs text-muted-foreground tabular-nums">{draft.summary.length} / 5000</p>
      </div>

      {/* call outcome: exported as Actual Disposition, Fatal, Committed date, Intent / Capability score */}
      <div className="mb-4 grid grid-cols-1 gap-x-3 gap-y-3 sm:grid-cols-6">
        <div className="sm:col-span-4">
          <label htmlFor={`${baseId}-ad`} className={label}>Actual Disposition</label>
          <input
            id={`${baseId}-ad`}
            value={draft.actual_disposition}
            maxLength={255}
            onChange={(e) => set("actual_disposition", e.target.value)}
            placeholder={info.agent_disposition ? `Agent disposition: ${info.agent_disposition}` : "The disposition the call should have had"}
            className={input}
          />
        </div>
        <div className="sm:col-span-2">
          <label htmlFor={`${baseId}-fatal`} className={label}>Fatal</label>
          <select
            id={`${baseId}-fatal`}
            value={draft.fatal ? "Fatal" : "Non-Fatal"}
            onChange={(e) => set("fatal", e.target.value === "Fatal")}
            aria-describedby={draft.fatal ? `${baseId}-fatal-note` : undefined}
            className={cn(input, "cursor-pointer", draft.fatal && "border-destructive bg-danger-soft/40 font-semibold text-destructive")}
          >
            {form.fatal_options.map((o) => (
              <option key={o} value={o} className="font-normal text-foreground">{o}</option>
            ))}
          </select>
        </div>
        {draft.fatal && (
          <p id={`${baseId}-fatal-note`} className="-mt-1 flex gap-1.5 text-[12px] text-destructive sm:col-span-6">
            <TriangleAlert className="mt-px size-3.5 shrink-0" />
            Fatal call: every parameter scores 0, so the final score is 0 / 100. The answers are still saved.
          </p>
        )}
        <div className="sm:col-span-2">
          <label htmlFor={`${baseId}-cd`} className={label}>Committed Date</label>
          <input id={`${baseId}-cd`} type="date" value={draft.committed_date}
            onChange={(e) => set("committed_date", e.target.value)} className={cn(input, "cursor-pointer")} />
        </div>
        {([["intent_score", "Intent Score"], ["capability_score", "Capability Score (Ability Score)"]] as const).map(([k, title]) => (
          <div key={k} className="sm:col-span-2">
            <label htmlFor={`${baseId}-${k}`} className={label}>{title}</label>
            <select id={`${baseId}-${k}`} value={draft[k]} onChange={(e) => set(k, e.target.value)}
              className={cn(input, "cursor-pointer tabular-nums", !draft[k] && "text-muted-foreground")}>
              <option value="">Select range…</option>
              {form.score_bands.map((b) => (
                <option key={b} value={b} className="text-foreground">{b.replace("–", " – ")}</option>
              ))}
            </select>
          </div>
        ))}
      </div>

      {/* messages + actions */}
      <div className="space-y-3">
        {showErrors && errorList.length > 0 && (
          <div role="alert" className="flex gap-2.5 rounded-lg border border-destructive/30 bg-danger-soft px-4 py-3 text-[13px] text-destructive">
            <AlertCircle className="mt-0.5 size-4 shrink-0" />
            <ul className="space-y-0.5">{errorList.map((e) => <li key={e}>{e}</li>)}</ul>
          </div>
        )}
        {serverError && (
          <div role="alert" className="flex gap-2.5 rounded-lg border border-destructive/30 bg-danger-soft px-4 py-3 text-[13px] text-destructive">
            <AlertCircle className="mt-0.5 size-4 shrink-0" /> {serverError}
          </div>
        )}
        {saved && (
          <div role="status" className="flex flex-wrap items-center gap-2.5 rounded-lg border border-success/30 bg-success-soft px-4 py-3 text-[13px] text-success">
            <CheckCircle2 className="size-4 shrink-0" />
            Audit {saved.action} — {saved.audit.percentage.toFixed(2)}% <GradeBadge grade={saved.audit.grade} />
            <span className="text-success/80">Saved as audit #{saved.audit.id} on {formatDate(saved.audit.audit_date)}.</span>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-3 border-t pt-3.5">
          {existing && locked ? (
            <p className="flex items-center gap-1.5 text-[13px] text-muted-foreground">
              <Lock className="size-4" /> Audited on {formatDate(existing.audit_date)}. It has already been updated once,
              so it can't be changed again.
            </p>
          ) : existing && !saved ? (
            <p className="flex items-center gap-1.5 text-[13px] text-muted-foreground">
              <ClipboardCheck className="size-4" /> Audited on {formatDate(existing.audit_date)}. You can update it
              once; after that it's locked.
            </p>
          ) : null}
          <div className="ml-auto flex flex-wrap gap-2">
            {footerExtra}
            <Button type="button" variant="outline" onClick={reset} disabled={saving}>
              <RotateCcw /> {existing ? "Discard changes" : "Reset"}
            </Button>
            <Button type="submit" disabled={saving || locked} className="min-w-36"
              title={locked ? "This audit has already been updated once" : undefined}>
              {saving ? <Loader2 className="animate-spin" /> : locked ? <Lock /> : <Send />}
              {existing ? (locked ? "Update used" : "Update Audit") : "Submit Audit"}
            </Button>
          </div>
        </div>
      </div>
    </>
  );

  // Call Review: the page owns both columns; Audit Information goes into its left-hand slot.
  if (infoSlot !== undefined)
    return (
      <>
        <form onSubmit={submit} noValidate aria-label="Call quality audit">{questionnaire}</form>
        {infoSlot && createPortal(infoPanel, infoSlot)}
      </>
    );
  return (
    <form onSubmit={submit} noValidate aria-label="Call quality audit"
      className="grid items-start gap-5 xl:grid-cols-[minmax(300px,0.78fr)_minmax(0,1.6fr)]">
      <div className="min-w-0 space-y-5">
        {aside}
        {infoPanel}
      </div>
      <Panel icon={<ShieldCheck />} title="Questionnaire" note="Quality Evaluation Sheet" actions={headerActions}>
        {questionnaire}
      </Panel>
    </form>
  );
}
