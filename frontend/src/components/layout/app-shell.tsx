import * as React from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import {
  ChevronsLeft,
  ChevronsRight,
  ClipboardCheck,
  FlaskConical,
  House,
  LayoutDashboard,
  LogOut,
  Menu,
  Monitor,
  Moon,
  Sun,
  UserRound,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/misc";
import { useAuth } from "@/context/auth";
import { useSessionData } from "@/context/session-data";
import { useTheme, type ThemeChoice } from "@/context/theme";
import { useSystemStatus } from "@/lib/queries";
import { formatDateTime, formatRelative } from "@/lib/format";
import { getPref, setPref } from "@/lib/prefs";
import { cn } from "@/lib/utils";

interface NavItem {
  to: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  permission?: string;
  match?: (path: string) => boolean;
}

function Logo({ collapsed }: { collapsed: boolean }) {
  return (
    <Link to="/review" className="flex min-w-0 items-center gap-3" aria-label="QA360 home">
      <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-white text-sidebar">
        <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden>
          <path d="M18.5 7.5A8 8 0 1 0 20 12" strokeLinecap="round" />
          <circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none" />
        </svg>
      </span>
      {!collapsed && (
        <span className="min-w-0 leading-tight">
          <span className="block truncate text-base font-semibold text-white">QA360</span>
          <span className="block truncate text-[11px] text-sidebar-muted">Customer &amp; Loan Intelligence</span>
        </span>
      )}
    </Link>
  );
}

function Sidebar({
  collapsed,
  onToggle,
  mobileOpen,
  onCloseMobile,
}: {
  collapsed: boolean;
  onToggle: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}) {
  const { hasPermission } = useAuth();
  const items: NavItem[] = [
    { to: "/review", label: "QA360", icon: House, permission: "search" },
    { to: "/audits", label: "My Audits", icon: ClipboardCheck, permission: "qa_audit" },
    { to: "/admin", label: "QA Admin", icon: LayoutDashboard, permission: "qa_admin" },
  ];
  const visible = items.filter((i) => !i.permission || hasPermission(i.permission));
  const location = useLocation();

  const nav = (isCollapsed: boolean) => (
    <nav aria-label="Main" className="flex flex-col gap-1 px-2">
      {visible.map((item) => {
        const active = item.match
          ? item.match(location.pathname)
          : location.pathname === item.to || location.pathname.startsWith(`${item.to}/`);
        const link = (
          <NavLink
            key={item.label}
            to={item.to}
            onClick={onCloseMobile}
            aria-current={active ? "page" : undefined}
            className={cn(
              "flex h-11 items-center gap-3 rounded-lg px-3 text-[15px] font-medium transition-colors",
              active
                ? "bg-sidebar-active text-white"
                : "text-sidebar-foreground/85 hover:bg-white/8 hover:text-white",
              isCollapsed && "justify-center px-0",
            )}
          >
            <item.icon className="size-[18px] shrink-0" />
            {!isCollapsed && <span className="truncate">{item.label}</span>}
          </NavLink>
        );
        return isCollapsed ? (
          <Tooltip key={item.label}>
            <TooltipTrigger asChild>{link}</TooltipTrigger>
            <TooltipContent side="right">{item.label}</TooltipContent>
          </Tooltip>
        ) : (
          link
        );
      })}
    </nav>
  );

  return (
    <>
      {/* Desktop / tablet */}
      <aside
        className={cn(
          "sticky top-0 hidden h-dvh shrink-0 flex-col bg-sidebar text-sidebar-foreground transition-[width] duration-200 md:flex",
          collapsed ? "w-16" : "w-60",
        )}
      >
        <div className={cn("flex h-20 items-center", collapsed ? "justify-center px-2" : "px-5")}>
          <Logo collapsed={collapsed} />
        </div>
        <div className="flex-1 overflow-y-auto py-3">{nav(collapsed)}</div>
        <div className={cn("border-t border-white/10 p-2", collapsed && "flex justify-center")}>
          <Button
            variant="ghost"
            size={collapsed ? "icon" : "sm"}
            onClick={onToggle}
            className={cn("text-sidebar-muted hover:bg-white/10 hover:text-white", !collapsed && "w-full justify-start")}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? <ChevronsRight /> : <ChevronsLeft />}
            {!collapsed && "Collapse"}
          </Button>
        </div>
      </aside>

      {/* Mobile drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 md:hidden" role="dialog" aria-modal="true" aria-label="Navigation">
          <button className="absolute inset-0 bg-black/40" onClick={onCloseMobile} aria-label="Close navigation" />
          <aside className="absolute inset-y-0 left-0 flex w-72 max-w-[85vw] flex-col bg-sidebar text-sidebar-foreground shadow-xl">
            <div className="flex h-16 items-center justify-between px-4">
              <Logo collapsed={false} />
              <Button variant="ghost" size="icon-sm" onClick={onCloseMobile} aria-label="Close navigation" className="text-white hover:bg-white/10">
                <X />
              </Button>
            </div>
            <div className="flex-1 overflow-y-auto py-3">{nav(false)}</div>
          </aside>
        </div>
      )}
    </>
  );
}

function ConnectivityIndicator() {
  const { data, isError, isLoading } = useSystemStatus();
  const { reportDataSource } = useSessionData();
  React.useEffect(() => reportDataSource(data?.data_source), [data?.data_source, reportDataSource]);

  let tone = "bg-muted-foreground";
  let label = "Checking…";
  if (isError) {
    tone = "bg-destructive";
    label = "Status unavailable";
  } else if (data) {
    if (data.status === "ok") {
      tone = "bg-success";
      label = data.data_source === "mock" ? "Mock data" : "Connected";
    } else if (data.status === "degraded") {
      tone = "bg-warning";
      label = "Degraded";
    } else {
      tone = "bg-destructive";
      label = "Database down";
    }
  }
  const fresh = data?.freshness.last_updated;

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          tabIndex={0}
          className="hidden items-center gap-2 rounded-md border bg-card px-2.5 py-1.5 text-xs font-medium lg:flex"
        >
          <span className="relative flex size-2">
            {data?.status === "ok" && !isLoading && (
              <span className={cn("absolute inline-flex size-full animate-ping rounded-full opacity-50", tone)} />
            )}
            <span className={cn("relative inline-flex size-2 rounded-full", tone)} />
          </span>
          <span>{label}</span>
          {fresh && <span className="text-muted-foreground">· data {formatRelative(fresh)}</span>}
        </span>
      </TooltipTrigger>
      <TooltipContent side="bottom">
        {data ? (
          <div className="space-y-0.5">
            <div>Tunnel: {data.tunnel.state}</div>
            <div>
              Database: {data.database.reachable ? "reachable" : "unreachable"}
              {data.database.latency_ms != null && ` (${Math.round(data.database.latency_ms)} ms)`}
            </div>
            <div>Data last updated: {fresh ? formatDateTime(fresh) : "unknown"}</div>
          </div>
        ) : (
          "System status"
        )}
      </TooltipContent>
    </Tooltip>
  );
}

const THEME_OPTS: { value: ThemeChoice; label: string; icon: React.ComponentType<{ className?: string }> }[] = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
];

function UserMenu() {
  const { state, logout } = useAuth();
  const { choice, setChoice } = useTheme();
  if (state.status !== "authenticated") return null;
  const u = state.user;
  const initials = (u.display_name || u.username)
    .split(/\s+/)
    .map((p) => p[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();

  return (
    <div className="flex items-center gap-1">
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            className="flex items-center gap-2 rounded-full p-0.5 pr-1 hover:bg-muted sm:rounded-md sm:pr-2 cursor-pointer"
            aria-label="Account menu"
          >
            <span className="flex size-9 items-center justify-center rounded-full bg-accent text-sm font-semibold text-accent-foreground">
              {initials || <UserRound className="size-4" />}
            </span>
            <span className="hidden text-left leading-tight sm:block">
              <span className="block max-w-36 truncate text-[15px] font-semibold">{u.display_name || u.username}</span>
              <span className="block text-[11px] capitalize text-muted-foreground">{u.role.replace(/_/g, " ")}</span>
            </span>
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-60">
          <DropdownMenuLabel>
            <div className="font-medium">{u.display_name || u.username}</div>
            <div className="text-xs text-muted-foreground">@{u.username}</div>
            <Badge variant="info" className="mt-1.5 capitalize">
              {u.role.replace(/_/g, " ")}
            </Badge>
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <div className="px-2 pb-1 pt-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Theme</div>
          {THEME_OPTS.map((t) => (
            <DropdownMenuItem key={t.value} onSelect={() => setChoice(t.value)}>
              <t.icon />
              {t.label}
              {choice === t.value && <span className="ml-auto text-xs text-primary">●</span>}
            </DropdownMenuItem>
          ))}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => void logout()} className="text-destructive data-[highlighted]:text-destructive">
            <LogOut />
            Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

export function MockBanner() {
  const { dataSource } = useSessionData();
  if (dataSource !== "mock") return null;
  return (
    <div
      role="status"
      className="flex items-center justify-center gap-2 border-b border-amber-600/40 bg-amber-400 px-4 py-1.5 text-center text-xs font-bold uppercase tracking-wide text-amber-950 sm:text-sm"
    >
      <FlaskConical className="size-4 shrink-0" aria-hidden />
      <span>Mock data — not real customer records</span>
    </div>
  );
}

export function AppShell() {
  const [collapsed, setCollapsed] = React.useState(() => getPref("sidebar") === "collapsed");
  const [mobileOpen, setMobileOpen] = React.useState(false);
  const location = useLocation();

  React.useEffect(() => setMobileOpen(false), [location.pathname]);

  // Publish the sticky top bar's height so in-page sticky elements can sit just below it.
  const topRef = React.useRef<HTMLDivElement>(null);
  React.useLayoutEffect(() => {
    const el = topRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const root = document.documentElement;
    const apply = () => root.style.setProperty("--app-top-h", `${el.offsetHeight}px`);
    apply();
    const ro = new ResizeObserver(apply);
    ro.observe(el);
    return () => {
      ro.disconnect();
      root.style.removeProperty("--app-top-h");
    };
  }, []);

  const toggle = () =>
    setCollapsed((c) => {
      setPref("sidebar", c ? null : "collapsed");
      return !c;
    });

  return (
    <div className="flex min-h-dvh w-full">
      <Sidebar collapsed={collapsed} onToggle={toggle} mobileOpen={mobileOpen} onCloseMobile={() => setMobileOpen(false)} />
      <div className="flex min-w-0 flex-1 flex-col">
        <div ref={topRef} className="sticky top-0 z-20">
        <MockBanner />
        <header className="flex h-16 items-center gap-2 border-b bg-background/90 px-3 backdrop-blur sm:gap-3 sm:px-6">
          <Button variant="ghost" size="icon-sm" className="md:hidden" onClick={() => setMobileOpen(true)} aria-label="Open navigation">
            <Menu />
          </Button>
          <div className="min-w-0 flex-1" />
          <div className="ml-auto flex items-center gap-2">
            <ConnectivityIndicator />
            <UserMenu />
          </div>
        </header>
        </div>
        <main className="mx-auto w-full max-w-[1500px] flex-1 px-4 py-5 sm:px-6 sm:py-6">
          <Outlet />
        </main>
        <footer className="border-t px-4 py-3 text-center text-[11px] text-muted-foreground sm:px-6">
          Internal use only · Access is logged and audited · Do not share customer information outside authorised channels
        </footer>
      </div>
    </div>
  );
}
