import type {
  AdminAuditor,
  AdminAuditsResponse,
  AdminSummary,
  AuditResponse,
  LoginHistoryResponse,
  PortalUser,
  AuditorLookup,
  CallRange,
  CallsResponse,
  OverviewResponse,
  SearchResponse,
  SearchType,
  SectionResponse,
  SystemStatus,
  TranscriptResponse,
  AgentPerformanceResponse,
  QAAudit,
  QAAuditFields,
  QAContext,
  QAForm,
  QAListResponse,
  User,
} from "./types";

export class ApiError extends Error {
  status: number;
  code: string;
  field?: string;
  requestId?: string;
  retryAfter?: number;

  constructor(
    status: number,
    code: string,
    message: string,
    extra?: { field?: string; requestId?: string; retryAfter?: number },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.field = extra?.field;
    this.requestId = extra?.requestId;
    this.retryAfter = extra?.retryAfter;
  }
}

const FRIENDLY: Record<string, string> = {
  unauthenticated: "Your session has expired. Please sign in again.",
  invalid_credentials: "Incorrect username or password.",
  forbidden: "You don't have permission to do that.",
  csrf_failed: "The request was blocked for security reasons. Please reload the page.",
  invalid_query: "That search query isn't valid.",
  validation_error: "Some of the request values are invalid.",
  not_found: "The record could not be found, or the link has expired. Please search again.",
  rate_limited: "Too many requests. Please slow down.",
  quota_exceeded: "You have reached your search quota. Contact your supervisor if you need more.",
  account_locked: "This account is temporarily locked after repeated failed sign-ins.",
  account_disabled: "This account has been deactivated in QA360. Please contact your administrator.",
  data_source_unavailable: "The customer database is currently unreachable. Please try again shortly.",
  query_timeout: "The database took too long to respond. Narrow the date range or retry.",
  internal_error: "Something went wrong on our side. Please try again.",
  network_error: "Can't reach the server. Check your connection.",
};

const GENERIC = "Something went wrong on our side. Please try again.";

/** Map any thrown value to a user-safe message. Never surfaces raw server internals. */
export function friendlyMessage(err: unknown): string {
  if (err instanceof ApiError) {
    // Prefer our own wording for well-known codes; fall back to the server's (already sanitized) message.
    const base = FRIENDLY[err.code] ?? (err.message || GENERIC);
    const msg = err.code === "invalid_query" && err.message ? err.message : base;
    if (err.retryAfter && ["rate_limited", "account_locked", "quota_exceeded"].includes(err.code)) {
      return `${msg} Try again in ${formatRetry(err.retryAfter)}.`;
    }
    return msg;
  }
  return GENERIC;
}

function formatRetry(seconds: number): string {
  if (seconds < 60) return `${Math.ceil(seconds)}s`;
  const m = Math.ceil(seconds / 60);
  return m < 60 ? `${m} min` : `${Math.ceil(m / 60)} h`;
}

let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(fn: (() => void) | null) {
  onUnauthorized = fn;
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  params?: Record<string, string | number | undefined | null>;
  signal?: AbortSignal;
  /** Suppress the global 401 handler (used by /auth/me and /auth/login). */
  skipAuthRedirect?: boolean;
  /** An automatic request (not a user action): the server does not count it as activity for the idle timeout. */
  background?: boolean;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const method = opts.method ?? "GET";
  let url = `/api${path}`;
  if (opts.params) {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(opts.params)) {
      if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
    }
    const s = qs.toString();
    if (s) url += `?${s}`;
  }
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") headers["X-Requested-With"] = "c360";
  if (opts.background) headers["X-C360-Background"] = "1";
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";

  let res: Response;
  try {
    res = await fetch(url, {
      method,
      headers,
      credentials: "same-origin",
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
      cache: "no-store",
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError(0, "network_error", FRIENDLY.network_error ?? GENERIC);
  }

  if (res.status === 204) return undefined as T;

  if (!res.ok) throw await toApiError(res, opts.skipAuthRedirect);
  const text = await res.text();
  return (text ? safeJson(text) : null) as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

async function toApiError(res: Response, skipAuthRedirect?: boolean): Promise<ApiError> {
  let payload: unknown = null;
  try {
    payload = safeJson(await res.text());
  } catch {
    payload = null;
  }
  {
    const errObj = (payload as { error?: Record<string, unknown> } | null)?.error;
    const code = typeof errObj?.code === "string" ? errObj.code : statusToCode(res.status);
    const message =
      typeof errObj?.message === "string" ? errObj.message : (FRIENDLY[code] ?? GENERIC);
    const retryHeader = Number(res.headers.get("Retry-After"));
    const retryAfter =
      typeof errObj?.retry_after === "number"
        ? errObj.retry_after
        : Number.isFinite(retryHeader) && retryHeader > 0
          ? retryHeader
          : undefined;
    const err = new ApiError(res.status, code, message, {
      field: typeof errObj?.field === "string" ? errObj.field : undefined,
      requestId: typeof errObj?.request_id === "string" ? errObj.request_id : undefined,
      retryAfter,
    });
    if (res.status === 401 && !skipAuthRedirect) onUnauthorized?.();
    return err;
  }
}

/** Download a file (e.g. the .xlsx audit export) with the session cookie; returns the blob and its file name. */
export async function download(
  path: string,
  params: Record<string, string>,
  skipAuthRedirect?: boolean,
): Promise<{ blob: Blob; filename: string; count: number | null }> {
  const url = `/api${path}?${new URLSearchParams(params).toString()}`;
  let res: Response;
  try {
    res = await fetch(url, { credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new ApiError(0, "network_error", FRIENDLY.network_error ?? GENERIC);
  }
  if (!res.ok) throw await toApiError(res, skipAuthRedirect);
  const cd = res.headers.get("Content-Disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(cd)?.[1] ?? "Quality Audit Sheet.xlsx";
  const count = res.headers.get("X-Audit-Count");
  return { blob: await res.blob(), filename, count: count === null ? null : Number(count) };
}

function statusToCode(status: number): string {
  switch (status) {
    case 400:
      return "invalid_query";
    case 401:
      return "unauthenticated";
    case 403:
      return "forbidden";
    case 404:
      return "not_found";
    case 422:
      return "validation_error";
    case 429:
      return "rate_limited";
    case 503:
      return "data_source_unavailable";
    default:
      return "internal_error";
  }
}

export interface SectionParams {
  loan_ref?: string;
  page: number;
  page_size: number;
  sort?: string;
  dir?: "asc" | "desc";
  filter_field?: string;
  filter_value?: string;
}

export const api = {
  login: (username: string, password: string) =>
    request<{ user: User }>("/auth/login", {
      method: "POST",
      body: { username, password },
      skipAuthRedirect: true,
    }),
  logout: () => request<void>("/auth/logout", { method: "POST", skipAuthRedirect: true }),
  me: () => request<{ user: User }>("/auth/me", { skipAuthRedirect: true }),
  // Polled every minute by the header badge: background, so an open but idle tab still times out.
  status: () => request<SystemStatus>("/system/status", { background: true }),
  search: (query: string, type: SearchType, signal?: AbortSignal) =>
    request<SearchResponse>("/search", { method: "POST", body: { query, type }, signal }),
  overview: (ref: string) =>
    request<OverviewResponse>(`/customers/${encodeURIComponent(ref)}/overview`),
  section: (ref: string, key: string, params: SectionParams) =>
    request<SectionResponse>(
      `/customers/${encodeURIComponent(ref)}/sections/${encodeURIComponent(key)}`,
      { params: { ...params } },
    ),
  // ---- Super Admin portal (/api/superadmin/*): its own session cookie; a 401 here never signs out the regular app
  saLogin: (username: string, password: string) =>
    request<{ user: User }>("/superadmin/auth/login", { method: "POST", body: { username, password }, skipAuthRedirect: true }),
  saLogout: () => request<void>("/superadmin/auth/logout", { method: "POST", skipAuthRedirect: true }),
  // also polled every minute by the portal: background, so it never keeps an idle portal session alive
  saMe: () => request<{ user: User }>("/superadmin/auth/me", { skipAuthRedirect: true, background: true }),
  audit: (params: { page: number; page_size: number; username?: string; action?: string }) =>
    request<AuditResponse>("/superadmin/audit", { params, skipAuthRedirect: true }),
  loginHistory: (params: { page: number; page_size: number; username?: string; start?: string; end?: string }) =>
    request<LoginHistoryResponse>("/superadmin/login-history", { params, skipAuthRedirect: true }),
  saUsers: () => request<{ users: PortalUser[] }>("/superadmin/users", { skipAuthRedirect: true }),
  saStatus: () => request<SystemStatus>("/superadmin/status", { background: true, skipAuthRedirect: true }),
  // account management (one change per request; each is recorded in the activity log)
  saUpdateUser: (id: number, patch: { is_active: boolean } | { qa_admin: boolean }) =>
    request<{ user: PortalUser }>(`/superadmin/users/${id}`, { method: "PATCH", body: patch, skipAuthRedirect: true }),
  saUnlockUser: (id: number) =>
    request<{ user: PortalUser }>(`/superadmin/users/${id}/unlock`, { method: "POST", skipAuthRedirect: true }),
  saSetPassword: (id: number, password: string) =>
    request<{ user: PortalUser }>(`/superadmin/users/${id}/password`, { method: "POST", body: { password }, skipAuthRedirect: true }),
  saCreateSuperAdmin: (body: { username: string; display_name: string; password: string }) =>
    request<{ user: PortalUser }>("/superadmin/users", { method: "POST", body, skipAuthRedirect: true }),
  // QA auditors: looked up in Customer360 by employee code, then added with a role
  saLookupAuditor: (code: string) =>
    request<AuditorLookup>("/superadmin/users/lookup", { params: { code }, skipAuthRedirect: true }),
  saAddAuditor: (body: { employee_code: string; role: "qa_auditor" | "qa_admin" }) =>
    request<{ user: PortalUser }>("/superadmin/users/auditors", { method: "POST", body, skipAuthRedirect: true }),
  // every auditor's audits, read-only (the QA Admin panel's data)
  saQASummary: (params: { start?: string; end?: string }) =>
    request<AdminSummary>("/superadmin/qa/summary", { params, skipAuthRedirect: true }),
  saQAAudits: (params: { start?: string; end?: string; auditor_id?: number; page: number; page_size: number }) =>
    request<AdminAuditsResponse>("/superadmin/qa/audits", { params, skipAuthRedirect: true }),
  saQAExport: (start: string, end: string, auditorId?: number) =>
    download("/superadmin/qa/export", auditorId ? { start, end, auditor_id: String(auditorId) } : { start, end }, true),
  calls: (callsRef: string, range: CallRange, signal?: AbortSignal) =>
    request<CallsResponse>("/calls", {
      params: { ref: callsRef, start: range?.from, end: range?.to },
      signal,
    }),
  agentPerformance: (callRef: string, signal?: AbortSignal) =>
    request<AgentPerformanceResponse>("/calls/agent-performance", { params: { call_ref: callRef }, signal }),
  transcript: (callRef: string, signal?: AbortSignal) =>
    request<TranscriptResponse>("/calls/transcript", { params: { call_ref: callRef }, signal }),

  // call-quality audits (always the signed-in auditor's own)
  qaForm: () => request<QAForm>("/qa/form"),
  // TL names: one list shared by all auditors
  qaAddTL: (name: string) =>
    request<{ name: string; added: boolean; tl_names: string[] }>("/qa/tl-names", { method: "POST", body: { name } }),
  qaRemoveTL: (name: string) =>
    request<{ name: string; tl_names: string[] }>("/qa/tl-names", { method: "DELETE", params: { name } }),
  qaContext: (callRef: string, signal?: AbortSignal) =>
    request<QAContext>("/qa/context", { params: { call_ref: callRef }, signal }),
  qaCreate: (callRef: string, body: QAAuditFields) =>
    request<{ audit: QAAudit; created: boolean }>("/qa/audits", { method: "POST", body: { ...body, call_ref: callRef } }),
  qaUpdate: (id: number, body: QAAuditFields) => request<{ audit: QAAudit }>(`/qa/audits/${id}`, { method: "PUT", body }),
  qaDelete: (id: number) => request<void>(`/qa/audits/${id}`, { method: "DELETE" }),
  qaGet: (id: number) => request<{ audit: QAAudit }>(`/qa/audits/${id}`),
  qaList: (params: { start?: string; end?: string; page: number; page_size: number }) =>
    request<QAListResponse>("/qa/audits", { params }),
  qaExport: (start: string, end: string) => download("/qa/export", { start, end }),

  // QA Admin panel (the head of the QA team only; the server checks it on every call)
  adminAuditors: () => request<{ auditors: AdminAuditor[] }>("/admin/auditors"),
  adminSummary: (params: { start?: string; end?: string }) => request<AdminSummary>("/admin/summary", { params }),
  adminAudits: (params: { start?: string; end?: string; auditor_id?: number; page: number; page_size: number }) =>
    request<AdminAuditsResponse>("/admin/audits", { params }),
  /** One auditor's audits (auditorId) or all auditors' combined, in the same .xlsx layout as the auditors' export. */
  adminExport: (start: string, end: string, auditorId?: number) =>
    download("/admin/export", auditorId ? { start, end, auditor_id: String(auditorId) } : { start, end }),
};
