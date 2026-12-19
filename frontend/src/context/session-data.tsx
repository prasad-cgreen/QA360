import * as React from "react";
import { api } from "@/lib/api";
import { useAuth } from "@/context/auth";
import type { CallRange, DataSource, SearchResponse, SearchType } from "@/lib/types";

/**
 * In-memory session state. Search queries are PII, so they live only in React state:
 * never in the URL, localStorage or sessionStorage. A page reload intentionally forgets them.
 */

type SearchStatus = "idle" | "loading" | "success" | "error";

interface SearchState {
  status: SearchStatus;
  query: string;
  type: SearchType;
  response: SearchResponse | null;
  error: unknown;
}

interface SessionDataValue {
  search: SearchState;
  runSearch: (query: string, type: SearchType) => Promise<void>;
  clearSearch: () => void;
  /** Close the results but keep what was typed: the account number and the call dates stay filled in. */
  clearResults: () => void;
  /** Created-at range for Call Details (null = all dates). */
  range: CallRange;
  setRange: (r: CallRange) => void;
  /** Most recent data_source seen on any business-data response. */
  dataSource: DataSource | null;
  reportDataSource: (ds: DataSource | null | undefined) => void;
}

const initialSearch: SearchState = { status: "idle", query: "", type: "loan", response: null, error: null };

const SessionDataContext = React.createContext<SessionDataValue | null>(null);

export function SessionDataProvider({ children }: { children: React.ReactNode }) {
  const [search, setSearch] = React.useState<SearchState>(initialSearch);
  const [range, setRange] = React.useState<CallRange>(null);
  const [dataSource, setDataSource] = React.useState<DataSource | null>(null);
  const abortRef = React.useRef<AbortController | null>(null);

  const reportDataSource = React.useCallback((ds: DataSource | null | undefined) => {
    if (ds === "mock" || ds === "mysql") setDataSource((prev) => (prev === ds ? prev : ds));
  }, []);

  const runSearch = React.useCallback(
    async (query: string, type: SearchType) => {
      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      setSearch({ status: "loading", query, type, response: null, error: null });
      try {
        const response = await api.search(query, type, ctrl.signal);
        if (ctrl.signal.aborted) return;
        reportDataSource(response.data_source);
        setSearch({ status: "success", query, type, response, error: null });
      } catch (error) {
        if (ctrl.signal.aborted || (error instanceof DOMException && error.name === "AbortError")) return;
        setSearch({ status: "error", query, type, response: null, error });
      }
    },
    [reportDataSource],
  );

  const clearSearch = React.useCallback(() => {
    abortRef.current?.abort();
    setSearch(initialSearch);
    setRange(null);
  }, []);

  const clearResults = React.useCallback(() => {
    abortRef.current?.abort();
    setSearch((s) => ({ ...initialSearch, query: s.query, type: s.type }));
  }, []);

  // Drop all in-memory customer data as soon as the session ends (logout or expiry).
  const { state: authState } = useAuth();
  React.useEffect(() => {
    if (authState.status === "anonymous") {
      abortRef.current?.abort();
      setSearch(initialSearch);
      setRange(null);
      setDataSource(null);
    }
  }, [authState.status]);

  const value = React.useMemo(
    () => ({ search, runSearch, clearSearch, clearResults, range, setRange, dataSource, reportDataSource }),
    [search, runSearch, clearSearch, clearResults, range, dataSource, reportDataSource],
  );
  return <SessionDataContext.Provider value={value}>{children}</SessionDataContext.Provider>;
}

export function useSessionData() {
  const ctx = React.useContext(SessionDataContext);
  if (!ctx) throw new Error("useSessionData must be used inside SessionDataProvider");
  return ctx;
}

/** Report the data_source of a query result to the global mock banner. */
export function useReportDataSource(ds: DataSource | null | undefined) {
  const { reportDataSource } = useSessionData();
  React.useEffect(() => {
    reportDataSource(ds);
  }, [ds, reportDataSource]);
}
