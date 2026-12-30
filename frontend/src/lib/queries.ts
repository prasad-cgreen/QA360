import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api, ApiError } from "./api";
import type { CallRange } from "./types";

const noRetryOnClientErrors = (failureCount: number, error: unknown) => {
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
  return failureCount < 2;
};

export function useSystemStatus() {
  return useQuery({
    queryKey: ["system-status"],
    queryFn: api.status,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    staleTime: 30_000,
    retry: noRetryOnClientErrors,
  });
}

export function useOverview(ref: string) {
  return useQuery({
    queryKey: ["overview", ref],
    queryFn: () => api.overview(ref),
    enabled: !!ref,
    staleTime: 60_000,
    retry: noRetryOnClientErrors,
  });
}

export function useCalls(callsRef: string | null | undefined, range: CallRange) {
  return useQuery({
    queryKey: ["calls", callsRef, range],
    queryFn: ({ signal }) => api.calls(callsRef as string, range, signal),
    enabled: !!callsRef,
    staleTime: 60_000,
    retry: noRetryOnClientErrors,
  });
}

export function useAgentPerformance(callRef: string | null | undefined) {
  return useQuery({
    queryKey: ["apr", callRef],
    queryFn: ({ signal }) => api.agentPerformance(callRef as string, signal),
    enabled: !!callRef,
    staleTime: 300_000,
    retry: noRetryOnClientErrors,
  });
}

/** transcriptions.status values meaning "not finished yet". */
export const TRANSCRIPT_WAITING = new Set(["pending", "in_queue", "inprogress"]);
const TRANSCRIPT_MAX_CHECKS = 15;

export function useTranscript(callRef: string | null | undefined) {
  return useQuery({
    queryKey: ["transcript", callRef],
    queryFn: ({ signal }) => api.transcript(callRef as string, signal),
    enabled: !!callRef,
    staleTime: 60_000,
    // Still being generated: check again every 20 s while the call is on screen (and the tab is visible), so it
    // appears without a reload. Capped at ~5 minutes: every check is audited and counts toward the daily view
    // quota. After that the "Check again" button is the way.
    refetchInterval: (q) =>
      TRANSCRIPT_WAITING.has(q.state.data?.status ?? "") && q.state.dataUpdateCount < TRANSCRIPT_MAX_CHECKS ? 20_000 : false,
    refetchIntervalInBackground: false,
    retry: noRetryOnClientErrors,
  });
}

/* ------------------------------------------------------- call-quality audits -- */
export function useQAForm(enabled = true) {
  return useQuery({
    queryKey: ["qa-form"],
    queryFn: api.qaForm,
    enabled,
    // The TL list is shared and editable by every auditor: pick up others' changes within a minute.
    staleTime: 60_000,
    retry: noRetryOnClientErrors,
  });
}

/** Audit information for a call. Keyed by the recording (call refs are re-signed on every calls fetch). */
export function useQAContext(callRef: string | null | undefined, recordingKey: string | null | undefined) {
  return useQuery({
    queryKey: ["qa-context", recordingKey],
    queryFn: ({ signal }) => api.qaContext(callRef as string, signal),
    enabled: !!callRef && !!recordingKey,
    staleTime: 300_000,
    retry: noRetryOnClientErrors,
  });
}

/** Which API serves the QA dashboard: the QA head's panel (/api/admin) or the Super Admin portal (/api/superadmin/qa). */
export type QAScope = "admin" | "superadmin";

export function useAdminSummary(range: CallRange, scope: QAScope = "admin") {
  const params = range ? { start: range.from, end: range.to } : {};
  return useQuery({
    queryKey: [`${scope}-qa-summary`, params],
    queryFn: () => (scope === "superadmin" ? api.saQASummary(params) : api.adminSummary(params)),
    placeholderData: keepPreviousData,
    retry: noRetryOnClientErrors,
  });
}

export function useAdminAudits(
  params: { start?: string; end?: string; auditor_id?: number; page: number; page_size: number },
  scope: QAScope = "admin",
) {
  return useQuery({
    queryKey: [`${scope}-qa-audits`, params],
    queryFn: () => (scope === "superadmin" ? api.saQAAudits(params) : api.adminAudits(params)),
    placeholderData: keepPreviousData,
    retry: noRetryOnClientErrors,
  });
}

export function useQAAudits(params: { start?: string; end?: string; page: number; page_size: number }) {
  return useQuery({
    queryKey: ["qa-audits", params],
    queryFn: () => api.qaList(params),
    placeholderData: keepPreviousData,
    retry: noRetryOnClientErrors,
  });
}

export function useQAAudit(id: number | null) {
  return useQuery({
    queryKey: ["qa-audit", id],
    queryFn: () => api.qaGet(id as number),
    enabled: id !== null,
    retry: noRetryOnClientErrors,
  });
}

export function useAudit(params: { page: number; page_size: number; username?: string; action?: string }) {
  return useQuery({
    queryKey: ["audit", params],
    queryFn: () => api.audit(params),
    placeholderData: keepPreviousData,
    retry: noRetryOnClientErrors,
  });
}

export function useLoginHistory(params: { page: number; page_size: number; username?: string; start?: string; end?: string }) {
  return useQuery({
    queryKey: ["login-history", params],
    queryFn: () => api.loginHistory(params),
    placeholderData: keepPreviousData,
    retry: noRetryOnClientErrors,
  });
}

/** System status for the Super Admin portal (refreshes every minute, does not count as activity). */
export function useSuperAdminStatus() {
  return useQuery({
    queryKey: ["superadmin-status"],
    queryFn: api.saStatus,
    refetchInterval: 60_000,
    refetchIntervalInBackground: false,
    staleTime: 30_000,
    retry: noRetryOnClientErrors,
  });
}

/** Accounts for the Super Admin user filter. */
export function useSuperAdminUsers() {
  return useQuery({ queryKey: ["superadmin-users"], queryFn: api.saUsers, staleTime: 0, retry: noRetryOnClientErrors });
}
