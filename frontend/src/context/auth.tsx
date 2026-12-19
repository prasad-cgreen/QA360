import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import { SigningOutOverlay } from "@/components/signing-out-overlay";
import { api, setUnauthorizedHandler } from "@/lib/api";
import type { User } from "@/lib/types";

type AuthState =
  | { status: "loading"; user: null }
  | { status: "authenticated"; user: User }
  | { status: "anonymous"; user: null; reason?: "expired" | "logged_out" | "logout_unconfirmed" };

interface AuthContextValue {
  state: AuthState;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  hasPermission: (p: string) => boolean;
}

const AuthContext = React.createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = React.useState<AuthState>({ status: "loading", user: null });
  const queryClient = useQueryClient();

  React.useEffect(() => {
    let cancelled = false;
    api
      .me()
      .then((r) => !cancelled && setState({ status: "authenticated", user: r.user }))
      .catch(() => !cancelled && setState({ status: "anonymous", user: null }));
    return () => {
      cancelled = true;
    };
  }, []);

  React.useEffect(() => {
    setUnauthorizedHandler(() => {
      queryClient.clear();
      setState((s) => (s.status === "anonymous" ? s : { status: "anonymous", user: null, reason: "expired" }));
    });
    return () => setUnauthorizedHandler(null);
  }, [queryClient]);

  const login = React.useCallback(
    async (username: string, password: string) => {
      const r = await api.login(username, password);
      queryClient.clear();
      setState({ status: "authenticated", user: r.user });
    },
    [queryClient],
  );

  // Sign out takes a moment over the VPN: cover the page right away so the click visibly registered.
  const [signingOut, setSigningOut] = React.useState<false | "busy" | "retrying">(false);
  const signingOutRef = React.useRef(false);

  const logout = React.useCallback(async () => {
    if (signingOutRef.current) return; // a second click while the first is still in flight
    signingOutRef.current = true;
    setSigningOut("busy");
    try {
      // The server must record the sign-out (c360_login_history.logout_at). Retry briefly if it can't be reached
      // (e.g. the API is restarting); if it still fails, say so instead of pretending the session ended.
      let confirmed = false;
      for (let attempt = 0; attempt < 3 && !confirmed; attempt++) {
        try {
          await api.logout();
          confirmed = true;
        } catch {
          if (attempt < 2) {
            setSigningOut("retrying");
            await new Promise((r) => setTimeout(r, 1500));
          }
        }
      }
      queryClient.clear();
      setState({ status: "anonymous", user: null, reason: confirmed ? "logged_out" : "logout_unconfirmed" });
    } finally {
      signingOutRef.current = false;
      setSigningOut(false);
    }
  }, [queryClient]);

  const hasPermission = React.useCallback(
    (p: string) => state.status === "authenticated" && state.user.permissions.includes(p),
    [state],
  );

  const value = React.useMemo(() => ({ state, login, logout, hasPermission }), [state, login, logout, hasPermission]);
  return (
    <AuthContext.Provider value={value}>
      {children}
      {signingOut && <SigningOutOverlay retrying={signingOut === "retrying"} />}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = React.useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
