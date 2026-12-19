import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import { SigningOutOverlay } from "@/components/signing-out-overlay";
import { api, ApiError } from "@/lib/api";
import type { User } from "@/lib/types";

// Sign-in state of the Super Admin portal. Completely separate from the regular app's AuthProvider:
// its own endpoints (/api/superadmin/auth/*) and its own cookie, so signing in or out here never affects
// a regular session in the same browser, and vice versa.
type State =
  | { status: "loading"; user: null }
  | { status: "authenticated"; user: User }
  | { status: "anonymous"; user: null; reason?: "expired" | "logged_out" | "logout_unconfirmed" };

interface Ctx {
  state: State;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  /** Call when a portal request returns 401 (session timed out). */
  expired: () => void;
}

const SuperAdminAuthContext = React.createContext<Ctx | null>(null);

export function SuperAdminAuthProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = React.useState<State>({ status: "loading", user: null });
  const queryClient = useQueryClient();

  React.useEffect(() => {
    let cancelled = false;
    api
      .saMe()
      .then((r) => !cancelled && setState({ status: "authenticated", user: r.user }))
      .catch(() => !cancelled && setState({ status: "anonymous", user: null }));
    return () => {
      cancelled = true;
    };
  }, []);

  const clearPortalData = React.useCallback(() => {
    for (const key of ["audit", "login-history", "superadmin-status", "superadmin-users", "superadmin-me"]) queryClient.removeQueries({ queryKey: [key] });
  }, [queryClient]);

  const login = React.useCallback(
    async (username: string, password: string) => {
      const r = await api.saLogin(username, password);
      clearPortalData();
      setState({ status: "authenticated", user: r.user });
    },
    [clearPortalData],
  );

  // Cover the portal from the click until the server confirms, so it's clear the sign-out is in progress.
  const [signingOut, setSigningOut] = React.useState<false | "busy" | "retrying">(false);
  const signingOutRef = React.useRef(false);

  const logout = React.useCallback(async () => {
    if (signingOutRef.current) return;
    signingOutRef.current = true;
    setSigningOut("busy");
    try {
      let confirmed = false;
      for (let attempt = 0; attempt < 3 && !confirmed; attempt++) {
        try {
          await api.saLogout();
          confirmed = true;
        } catch {
          if (attempt < 2) {
            setSigningOut("retrying");
            await new Promise((r) => setTimeout(r, 1500));
          }
        }
      }
      clearPortalData();
      setState({ status: "anonymous", user: null, reason: confirmed ? "logged_out" : "logout_unconfirmed" });
    } finally {
      signingOutRef.current = false;
      setSigningOut(false);
    }
  }, [clearPortalData]);

  const expired = React.useCallback(() => {
    clearPortalData();
    setState((s) => (s.status === "anonymous" ? s : { status: "anonymous", user: null, reason: "expired" }));
  }, [clearPortalData]);

  const value = React.useMemo(() => ({ state, login, logout, expired }), [state, login, logout, expired]);
  return (
    <SuperAdminAuthContext.Provider value={value}>
      {children}
      {signingOut && <SigningOutOverlay retrying={signingOut === "retrying"} />}
    </SuperAdminAuthContext.Provider>
  );
}

export function useSuperAdminAuth() {
  const ctx = React.useContext(SuperAdminAuthContext);
  if (!ctx) throw new Error("useSuperAdminAuth must be used inside SuperAdminAuthProvider");
  return ctx;
}

/** True for the 401 a portal request gets once the portal session has ended. */
export function isPortalSessionEnded(err: unknown): boolean {
  return err instanceof ApiError && err.status === 401;
}
