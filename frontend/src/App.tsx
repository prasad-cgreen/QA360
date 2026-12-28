import type * as React from "react";
import { Navigate, Route, Routes, useLocation, Link } from "react-router-dom";
import { Loader2, ShieldAlert } from "lucide-react";
import { AppShell } from "@/components/layout/app-shell";
import { EmptyState } from "@/components/common";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/context/auth";
import { LoginPage } from "@/pages/login";
import { CallReviewPage } from "@/pages/call-review";
import { MyAuditsPage } from "@/pages/my-audits";
import { QAAdminPage } from "@/pages/qa-admin";
import { SuperAdminPortal } from "@/pages/superadmin";

function FullPageLoader() {
  return (
    <div className="flex min-h-dvh items-center justify-center text-muted-foreground" aria-busy="true">
      <Loader2 className="size-6 animate-spin" />
      <span className="sr-only">Loading…</span>
    </div>
  );
}

function RequireAuth({ children }: { children: React.ReactNode }) {
  const { state } = useAuth();
  const location = useLocation();
  if (state.status === "loading") return <FullPageLoader />;
  if (state.status === "anonymous") return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <>{children}</>;
}

function RequirePermission({ permission, children }: { permission: string; children: React.ReactNode }) {
  const { hasPermission } = useAuth();
  if (!hasPermission(permission))
    return (
      <EmptyState
        icon={<ShieldAlert />}
        title="Access restricted"
        description="Your role doesn't include access to this page. Contact an administrator if you need it."
        action={
          <Button asChild size="sm" variant="outline">
            <Link to="/">Go home</Link>
          </Button>
        }
      />
    );
  return <>{children}</>;
}

function HomeRedirect() {
  const { hasPermission } = useAuth();
  if (hasPermission("search")) return <Navigate to="/review" replace />;
  if (hasPermission("qa_audit")) return <Navigate to="/audits" replace />;
  return (
    <EmptyState
      icon={<ShieldAlert />}
      title="No pages available"
      description="Your role doesn't include access to any page. Contact an administrator if you need it."
    />
  );
}

export default function App() {
  const { state } = useAuth();
  if (state.status === "loading") return <FullPageLoader />;

  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      {/* Separate Super Admin portal: own login, session cookie and API (/api/superadmin/*) */}
      <Route path="/superadmin/*" element={<SuperAdminPortal />} />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route index element={<HomeRedirect />} />
        <Route
          path="/review"
          element={
            <RequirePermission permission="search">
              <CallReviewPage />
            </RequirePermission>
          }
        />
        {/* Earlier pages, now merged into QA360 – Call Review */}
        {["/search", "/customer", "/customer/:ref", "/account"].map((p) => (
          <Route key={p} path={p} element={<Navigate to="/review" replace />} />
        ))}
        <Route
          path="/audits"
          element={
            <RequirePermission permission="qa_audit">
              <MyAuditsPage />
            </RequirePermission>
          }
        />
        {/* QA Admin panel: the head of the QA team only (the API checks it again on every call) */}
        <Route
          path="/admin"
          element={
            <RequirePermission permission="qa_admin">
              <QAAdminPage />
            </RequirePermission>
          }
        />
        {/* Monitoring moved to the Super Admin portal (/superadmin); not part of the regular app */}
        {["/audit", "/status"].map((p) => (
          <Route key={p} path={p} element={<Navigate to="/" replace />} />
        ))}
        <Route
          path="*"
          element={
            <EmptyState
              title="Page not found"
              description="The page you're looking for doesn't exist."
              action={
                <Button asChild size="sm" variant="outline">
                  <Link to="/">Go home</Link>
                </Button>
              }
            />
          }
        />
      </Route>
    </Routes>
  );
}
