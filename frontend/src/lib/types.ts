// Types mirror docs/API.md (v1). Keep in sync with the backend contract.

export type DataSource = "mock" | "mysql";
export type Permission = "search" | "view_customer" | "view_pii" | "view_audit" | "manage_users";
export type Role = "agent" | "supervisor" | "auditor" | "qa_auditor" | "admin" | "super_admin";

export interface User {
  username: string;
  display_name: string;
  role: Role | string;
  permissions: (Permission | string)[];
}

export interface SystemStatus {
  status: "ok" | "degraded" | "down";
  data_source: DataSource;
  mapping_status: "verified" | "unverified" | "mock";
  tunnel: { state: "connected" | "connecting" | "disconnected" | "disabled"; since: string | null; reconnects: number };
  database: { reachable: boolean; latency_ms: number | null; server_version: string | null };
  freshness: { last_updated: string | null; source: "column" | "table_stats" | "mock" | null; checked_at: string };
}

export type SearchType = "auto" | "phone" | "loan";

export interface SearchLoan {
  loan_ref: string;
  loan_account_number: string | null;
  product: string | null;
  lender: string | null;
  loan_status: string | null;
  dpd: number | null;
  outstanding_balance: string | null;
}

export interface SearchResultItem {
  ref: string;
  customer: { customer_id: string | null; name: string | null; mobile: string | null; status: string | null };
  loans: SearchLoan[];
}

export interface SearchResponse {
  query_type: "phone" | "loan";
  normalized: string;
  data_source: DataSource;
  truncated: boolean;
  results: SearchResultItem[];
  /** Loan search with no loan record, but the account number has dialer calls (cdr_outcomes.account_id). */
  account_only?: { account_number: string; calls_ref: string } | null;
}

export type FieldValue = string | number | boolean | null;

export interface SectionMeta {
  key: string;
  title: string;
  kind: string;
  scope: "loan" | "customer";
  available: boolean;
}

export interface OverviewLoan {
  loan_ref: string;
  fields: Record<string, FieldValue>;
  /** field → "table.column" the value was read from */
  sources?: Record<string, string>;
  /** Opaque ref for this loan's Call Details (null when the loan has no account number). */
  calls_ref?: string | null;
}

export interface OverviewResponse {
  ref: string;
  data_source: DataSource;
  /** Opaque ref for the Call Details of all this customer's loans. */
  calls_ref?: string | null;
  customer: { available: boolean; fields: Record<string, FieldValue>; sources?: Record<string, string> };
  loans: OverviewLoan[];
  kpis: {
    total_loans: number | null;
    total_outstanding: string | null;
    total_overdue: string | null;
    max_dpd: number | null;
    total_emi: string | null;
    total_demand?: string | null;
  };
  /** KPI → formula over the source columns, e.g. "SUM(dossier.portfolio_outstanding)" */
  kpi_sources?: Partial<Record<string, string | null>>;
  sections: SectionMeta[];
}

export type ColumnType =
  | "text"
  | "date"
  | "datetime"
  | "money"
  | "number"
  | "status"
  | "phone"
  | "email"
  | "long_text"
  | "boolean";

export interface SectionColumn {
  key: string;
  label: string;
  type: ColumnType | string;
  sortable: boolean;
  filterable: boolean;
  /** "table.column" this column is read from */
  source?: string | null;
}

export interface SectionResponse {
  key: string;
  title: string;
  kind: string;
  scope: "loan" | "customer";
  available: boolean;
  data_source: DataSource;
  columns: SectionColumn[];
  rows: Record<string, FieldValue>[];
  page: number;
  page_size: number;
  has_more: boolean;
}

/** Inclusive created-at range for Call Details (YYYY-MM-DD); null = all dates. A single day has from === to. */
export type CallRange = { from: string; to: string } | null;

export interface CallField {
  key: string;
  label: string;
  type: "text" | "status" | "date" | "duration" | "long_text" | "url" | string;
  /** false when the connected database has no such column */
  available: boolean;
  source: string;
}

/** cdr_outcomes.call_status group: "answered" = Answered; "unanswered" = anything else (Unanswered, Missed, empty). */
export type CallCategory = "answered" | "unanswered";

export interface CallRecording {
  call_ref: string;
  /** Rows in cdr_outcomes for this same recording (duplicates are merged into one entry) */
  copies: number;
  category?: CallCategory;
  /** Stable id for the picker: the recording link, or "norec:…" for a call without a recording */
  key?: string;
  /** false for an unanswered call without a recording (details only: nothing to play, transcribe or audit) */
  has_recording?: boolean;
  fields: Record<string, FieldValue>;
}

export interface CallsResponse {
  data_source: DataSource;
  accounts: string[];
  period: { kind: string; value: string | null; from: string | null; to: string | null; column?: string };
  summary: {
    total_calls: number;
    answered: number;
    /** rows with call_status = "Unanswered" */
    unanswered?: number;
    recordings: number;
    recordings_by_category?: Record<CallCategory, number>;
    /** listed calls per group: recordings plus the unanswered calls without one */
    calls_by_category?: Record<CallCategory, number>;
  };
  /** Unanswered calls without a recording, newest first (details only) */
  unrecorded?: CallRecording[];
  truncated: boolean;
  fields: CallField[];
  /** Calls with a playable recording link (Answered only when answered_only), newest first */
  recordings: CallRecording[];
  /** true when only calls with call_status "Answered" are listed (CALLS_ANSWERED_ONLY) */
  answered_only?: boolean;
}

export interface TranscriptResponse {
  data_source: DataSource;
  /** transcriptions.status, or "none" when no transcription row exists */
  status: "complete" | "pending" | "inprogress" | "in_queue" | "failed" | "cancelled" | "none" | string;
  available: boolean;
  transcription: string | null;
  final_disposition: string | null;
  disposition_name: string | null;
  reason: string | null;
  updated_at: string | null;
  source: string;
}

/** Agent Performance Report (apr_records) of the agent who handled a call, for the call's date. */
export interface AgentPerformanceResponse {
  data_source: DataSource;
  status: "found" | "not_found" | "no_agent";
  agent_id: string | null;
  agent_name: string | null;
  date: string | null;
  matched_by?: "agent_id" | "agent_name" | null;
  /** the rule that matched the APR row, e.g. "apr_records.agent_id = cdr_outcomes.employee_code AND …" */
  match_source?: string;
  upload_file?: string | null;
  /** first/last apr_records.call_date uploaded (only on "not_found") */
  coverage?: { from: string; to: string } | null;
  source: string;
  fields: CallField[];
  report: Record<string, FieldValue> | null;
  /** Extra login sessions the APR export lists as separate rows (usually no calls) */
  other_sessions: Record<string, FieldValue>[];
}

export interface AuditRow {
  id: number;
  ts: string;
  username: string | null;
  role: string | null;
  action: string;
  detail: string | null;
  ip: string | null;
  status: string | null;
}

export interface AuditResponse {
  rows: AuditRow[];
  page: number;
  page_size: number;
  has_more: boolean;
}

/* ------------------------------------------------------- call-quality audits -- */
export type QAAnswer = "Y" | "N" | "NA";

export interface QAQuestion {
  /** "section.question", stable */
  key: string;
  label: string;
  marks: number;
}

export interface QASection {
  key: string;
  title: string;
  max_marks: number;
  questions: QAQuestion[];
}

/** The Quality Evaluation Sheet: sections, questions, marks, TL names, grade bands. */
export interface QAForm {
  version: string;
  total_marks: number;
  answers: { value: QAAnswer; label: string }[];
  full_mark_answers: QAAnswer[];
  sections: QASection[];
  grades: { min_percentage: number; grade: string }[];
  tl_names: string[];
  /** Intent and Capability (Ability) score ranges, e.g. "9.0–10.0" */
  score_bands: string[];
  /** ["Non-Fatal", "Fatal"] */
  fatal_options: string[];
  source: string;
}

/** Audit information for a call: production data (cdr_outcomes, dossier, apr_records). */
export interface QACallInfo {
  account_id: string;
  customer_name: string | null;
  recording_url: string;
  call_date: string | null;
  call_time: string | null;
  employee_id: string | null;
  agent_name: string | null;
  /** where Employee ID / Agent Name came from */
  agent_source: "apr_records" | "cdr_outcomes";
  apr_status: "found" | "not_found" | "no_agent" | "unavailable" | "not_checked" | string;
  process_name: string | null;
  agent_disposition: string | null;
  /** dossier.portfolio_outstanding / dossier.loan_amount of the loan (money strings) */
  pos_amount: string | null;
  tos_amount: string | null;
}

export interface QAContext {
  call: QACallInfo;
  auditor: { username: string; name: string };
  /** India date (YYYY-MM-DD) an audit submitted now gets */
  audit_date: string;
  /** This auditor's earlier audit of the same recording */
  existing: QAAudit | null;
}

export interface QAAuditSummary {
  id: number;
  audit_date: string;
  created_at: string;
  updated_at: string;
  account_id: string;
  customer_name: string | null;
  call_date: string | null;
  employee_id: string | null;
  agent_name: string | null;
  process_name: string | null;
  tl_name: string;
  obtained_marks: number;
  max_marks: number;
  percentage: number;
  grade: string;
  fatal: boolean;
  /** times the auditor has updated it since submitting */
  update_count: number;
  /** false once it has been updated (an audit can be updated only once) */
  can_update: boolean;
  /** "Active" = the current version (the only kind the app lists); "Edited" = superseded, kept as history */
  status: "Active" | "Edited";
  /** on an updated audit: the id of the submitted record it replaced */
  original_id: number | null;
}

export interface QAAudit extends QAAuditSummary {
  summary: string;
  recording_url: string;
  call_time: string | null;
  agent_source: string;
  agent_disposition: string | null;
  pos_amount: string | null;
  tos_amount: string | null;
  actual_disposition: string | null;
  committed_date: string | null;
  /** score range, e.g. "7.0–8.9" */
  intent_score: string | null;
  capability_score: string | null;
  form_version: string;
  auditor_name: string;
  answers: Record<string, QAAnswer>;
  sections: { key: string; title: string; max_marks: number; obtained_marks: number; percentage: number }[];
}

export interface QAAuditFields {
  tl_name: string;
  answers: Record<string, QAAnswer>;
  summary: string;
  submission_id: string;
  actual_disposition?: string | null;
  committed_date?: string | null;
  intent_score?: string | null;
  capability_score?: string | null;
  /** Fatal call: every question scores 0 (0 / 100) */
  fatal?: boolean;
}

export interface QAListResponse {
  rows: QAAuditSummary[];
  page: number;
  page_size: number;
  has_more: boolean;
  total: number;
  average_percentage: number | null;
}

/* ------------------------------------------------------------- QA Admin -- */
/** A QA account (or anyone else with audits), as the QA Admin panel lists them. */
export interface AdminAuditor {
  id: number;
  username: string;
  name: string;
  active: boolean;
}

export interface AdminAuditorStat extends AdminAuditor {
  audits: number;
  average_percentage: number | null;
  fatal: number;
  /** audits per grade, best first: A+, A, B, C, D */
  grades: Record<string, number>;
  first_audit_date: string | null;
  last_audit_date: string | null;
  /** the head of the QA team (listed first) */
  is_head: boolean;
}

export interface AdminSummary {
  start: string | null;
  end: string | null;
  total: number;
  average_percentage: number | null;
  fatal: number;
  auditors_with_audits: number;
  auditors: AdminAuditorStat[];
}

export interface AdminAuditRow extends QAAuditSummary {
  auditor_id: number;
  auditor_username: string;
  auditor_name: string;
}

export interface AdminAuditsResponse extends Omit<QAListResponse, "rows"> {
  rows: AdminAuditRow[];
}

/* ------------------------------------------------------ sign-in history -- */
/** One sign-in attempt from c360_login_history (times are UTC ISO strings). */
export interface LoginHistoryRow {
  id: number;
  username: string;
  role: string | null;
  /** "ok", or why the sign-in was rejected (invalid_credentials, account_locked) */
  result: string;
  login_at: string;
  logout_at: string | null;
  /** signed_out | idle_timeout | session_expired | revoked | user_deleted | not_tracked */
  logout_reason: string | null;
  duration_s: number | null;
  ip: string | null;
  /** still signed in */
  active: boolean;
}

export interface LoginDailyCount {
  /** India date (YYYY-MM-DD) */
  day: string;
  username: string;
  logins: number;
  failed_logins: number;
  /** Sign out clicked */
  logouts: number;
  /** session ended by timeout, revocation or user deletion */
  auto_logouts: number;
  /** sign-ins of that day still signed in */
  active: number;
}

/** An account from c360_users, for the Super Admin user filter. */
export interface PortalUser {
  id: number;
  username: string;
  display_name: string;
  role: string;
  is_active: boolean;
  last_login_at: string | null;
  last_logout_at: string | null;
  /** how the account signs in: employee code + Customer360 password, or a local (Super Admin) password */
  kind: "customer360" | "local";
  locked: boolean;
  locked_until: string | null;
  created_at: string | null;
  open_sessions: number;
  /** current (Active) QA audits by this account */
  audits: number;
  qa_admin: boolean;
  /** where the QA Admin panel comes from: the server settings (QA_ADMIN_EMPLOYEE_CODES) or a Super Admin */
  qa_admin_source: "settings" | "portal" | null;
}

/** Super Admin → Add QA auditor: who an employee code is in Customer360 (read-only lookup). */
export interface AuditorLookup {
  employee_code: string;
  /** ready: can be added · registered: already has a QA360 account · not_found · inactive (deactivated or
   * deleted in Customer360) · not_qa (their Customer360 user type can't sign in to QA360) */
  status: "ready" | "registered" | "not_found" | "inactive" | "not_qa";
  name: string | null;
  user_type: string | null;
  account: PortalUser | null;
  /** listed in QA_ADMIN_EMPLOYEE_CODES: always QA Admin */
  settings_admin?: boolean;
}

export interface LoginHistoryResponse {
  source: string;
  rows: LoginHistoryRow[];
  page: number;
  page_size: number;
  has_more: boolean;
  daily: LoginDailyCount[];
  totals: Omit<LoginDailyCount, "day" | "username">;
  /** first sign-in recorded live; earlier rows were imported from the audit log without logout times */
  tracked_since: string | null;
}
