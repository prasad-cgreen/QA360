import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  Eye,
  EyeOff,
  KeyRound,
  LayoutDashboard,
  Loader2,
  Lock,
  LockOpen,
  Search,
  ShieldCheck,
  ShieldOff,
  UserCheck,
  UserPlus,
  UserRoundX,
  Users,
  X,
} from "lucide-react";
import { Stat } from "@/components/audit-log/login-history";
import { EmptyState, ErrorState } from "@/components/common";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input, Label, NativeSelect } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/misc";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useSuperAdminAuth } from "@/context/superadmin-auth";
import { api, friendlyMessage } from "@/lib/api";
import { useSuperAdminUsers } from "@/lib/queries";
import type { AuditorLookup, PortalUser } from "@/lib/types";
import { cn } from "@/lib/utils";

const ACCENT = "oklch(0.47 0.2 290)";
const istFmt = new Intl.DateTimeFormat("en-IN", {
  timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
});
const ist = (v: string | null) => (v && !Number.isNaN(Date.parse(v)) ? istFmt.format(new Date(v)) : "—");

type Filter = "all" | "qa" | "qa_admin" | "super_admin" | "inactive";
const FILTERS: { value: Filter; label: string }[] = [
  { value: "all", label: "All accounts" },
  { value: "qa", label: "QA auditors" },
  { value: "qa_admin", label: "QA Admins" },
  { value: "super_admin", label: "Super Admins" },
  { value: "inactive", label: "Deactivated" },
];
const isSuper = (u: PortalUser) => u.role === "super_admin";
const isQA = (u: PortalUser) => u.role === "qa_auditor" || u.role === "qa_admin";

type Pending =
  | { kind: "deactivate" | "reactivate" | "grant" | "revoke" | "unlock"; user: PortalUser }
  | { kind: "password"; user: PortalUser };

/* --------------------------------------------------------------- small bits -- */
const AVATAR_TONES = [
  "bg-primary/15 text-primary",
  "bg-success-soft text-success",
  "bg-info-soft text-info",
  "bg-warning-soft text-warning",
  "bg-danger-soft text-destructive",
];
function AccountCell({ u, me }: { u: PortalUser; me: boolean }) {
  let h = 0;
  for (const ch of u.username) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const name = u.display_name || u.username;
  const initials = name.split(/\s+/).filter(Boolean).map((p) => p[0]).join("").slice(0, 2).toUpperCase();
  return (
    <div className={cn("flex min-w-0 items-center gap-2.5", !u.is_active && "opacity-60")}>
      <span className={cn("flex size-9 shrink-0 items-center justify-center rounded-full text-xs font-bold",
        isSuper(u) ? "bg-[oklch(0.3_0.1_275)] text-white" : AVATAR_TONES[h % AVATAR_TONES.length])} aria-hidden>
        {isSuper(u) ? <ShieldCheck className="size-4" /> : initials || "?"}
      </span>
      <div className="min-w-0 leading-tight">
        <div className="truncate font-medium">{name}{me && <span className="ml-1.5 text-[11px] font-normal text-muted-foreground">(you)</span>}</div>
        <div className="truncate text-[11px] uppercase text-muted-foreground">{u.username}</div>
      </div>
    </div>
  );
}

function RoleBadge({ u }: { u: PortalUser }) {
  if (isSuper(u)) return <Badge className="bg-[oklch(0.3_0.1_275)] text-white">Super Admin</Badge>;
  if (u.qa_admin)
    return (
      <span className="inline-flex flex-wrap items-center gap-1">
        <Badge variant="info">QA Admin</Badge>
        <span className="text-[11px] text-muted-foreground">{u.qa_admin_source === "settings" ? "server settings" : "given here"}</span>
      </span>
    );
  if (isQA(u)) return <Badge variant="neutral">QA auditor</Badge>;
  return <Badge variant="outline" className="capitalize">{u.role.replace(/_/g, " ")}</Badge>;
}

function StatusBadge({ u }: { u: PortalUser }) {
  if (!u.is_active) return <Badge variant="danger">Deactivated</Badge>;
  if (u.locked) return <Badge variant="warning" title={`Locked until ${ist(u.locked_until)}`}>Locked</Badge>;
  return (
    <span className="inline-flex items-center gap-1.5">
      <Badge variant="success">Active</Badge>
      {u.open_sessions > 0 && <span className="text-[11px] text-success">● signed in</span>}
    </span>
  );
}

/* ------------------------------------------------------------------- panel -- */
/** Super Admin → Users: every account, with deactivate/reactivate, unlock, QA Admin on/off, Super Admin accounts. */
export function UsersPanel() {
  const q = useSuperAdminUsers();
  const qc = useQueryClient();
  const { state } = useSuperAdminAuth();
  const myUsername = state.status === "authenticated" ? state.user.username : "";

  const [filter, setFilter] = React.useState<Filter>("all");
  const [text, setText] = React.useState("");
  const [pending, setPending] = React.useState<Pending | null>(null);
  const [creating, setCreating] = React.useState<null | "auditor" | "super">(null);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState<{ tone: "ok" | "err"; text: string } | null>(null);

  const users = q.data?.users ?? [];
  const needle = text.trim().toLowerCase();
  const shown = users.filter((u) => {
    if (needle && !`${u.display_name} ${u.username}`.toLowerCase().includes(needle)) return false;
    if (filter === "qa") return isQA(u);
    if (filter === "qa_admin") return u.qa_admin;
    if (filter === "super_admin") return isSuper(u);
    if (filter === "inactive") return !u.is_active;
    return true;
  });
  // Super Admins first, then QA Admins, then everyone else by name; deactivated accounts last.
  const rank = (u: PortalUser) => (!u.is_active ? 3 : isSuper(u) ? 0 : u.qa_admin ? 1 : 2);
  shown.sort((a, b) => rank(a) - rank(b) || (a.display_name || a.username).localeCompare(b.display_name || b.username));

  const counts = {
    total: users.length,
    active: users.filter((u) => u.is_active).length,
    inactive: users.filter((u) => !u.is_active).length,
    qaAdmins: users.filter((u) => u.qa_admin).length,
    online: users.filter((u) => u.open_sessions > 0).length,
  };

  async function run(action: () => Promise<{ user: PortalUser }>, done: (u: PortalUser) => string) {
    setBusy(true);
    setMsg(null);
    try {
      const { user } = await action();
      qc.setQueryData<{ users: PortalUser[] }>(["superadmin-users"], (old) =>
        old ? { users: old.users.some((u) => u.id === user.id) ? old.users.map((u) => (u.id === user.id ? user : u)) : [...old.users, user] } : old);
      void qc.invalidateQueries({ queryKey: ["superadmin-users"] });
      setMsg({ tone: "ok", text: done(user) });
      setPending(null);
      setCreating(null);
    } catch (err) {
      setMsg({ tone: "err", text: friendlyMessage(err) });
    } finally {
      setBusy(false);
    }
  }

  const nameOf = (u: PortalUser) => `${u.display_name || u.username} (${u.username})`;
  const toggleCreate = (what: "auditor" | "super") => {
    setCreating((v) => (v === what ? null : what));
    setPending(null);
    setMsg(null);
  };

  function confirm(p: Pending, password?: string) {
    const u = p.user;
    switch (p.kind) {
      case "deactivate":
        return run(() => api.saUpdateUser(u.id, { is_active: false }), () => `${nameOf(u)} is deactivated and was signed out.`);
      case "reactivate":
        return run(() => api.saUpdateUser(u.id, { is_active: true }), () => `${nameOf(u)} can sign in again.`);
      case "grant":
        return run(() => api.saUpdateUser(u.id, { qa_admin: true }), () => `${nameOf(u)} now has the QA Admin panel.`);
      case "revoke":
        return run(() => api.saUpdateUser(u.id, { qa_admin: false }), () => `${nameOf(u)} no longer has the QA Admin panel.`);
      case "unlock":
        return run(() => api.saUnlockUser(u.id), () => `${nameOf(u)} is unlocked.`);
      case "password":
        return run(() => api.saSetPassword(u.id, password ?? ""), () => `New password set for ${nameOf(u)}. Their open sessions ended.`);
    }
  }

  return (
    <div className="space-y-4">
      {/* ------------------------------------------------------------- stats -- */}
      <div className={cn("grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5", q.isPending && "opacity-60")}>
        <Stat label="Accounts" value={q.data ? counts.total : "…"} icon={Users} tone="primary" hint="Every account in QA360" />
        <Stat label="Active" value={q.data ? counts.active : "…"} icon={UserCheck} tone="success" hint="Accounts that can sign in" />
        <Stat label="Deactivated" value={q.data ? counts.inactive : "…"} icon={UserRoundX} tone="danger" hint="Accounts blocked from signing in" />
        <Stat label="QA Admins" value={q.data ? counts.qaAdmins : "…"} icon={LayoutDashboard} tone="info" hint="Accounts with the QA Admin panel" />
        <div className="col-span-2 md:col-span-1">
          <Stat label="Signed in now" value={q.data ? counts.online : "…"} icon={ShieldCheck} tone="warning" hint="Accounts with an open session" />
        </div>
      </div>

      {/* ----------------------------------------------------------- toolbar -- */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex min-w-0 flex-1 items-center rounded-2xl border bg-card px-3 shadow-sm sm:max-w-sm">
          <Search className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="Search name or employee code" aria-label="Search accounts"
            className="h-10 border-0 bg-transparent shadow-none focus-visible:outline-none" />
        </div>
        <NativeSelect value={filter} onChange={(e) => setFilter(e.target.value as Filter)} aria-label="Show"
          className="h-11 w-full cursor-pointer rounded-2xl bg-card shadow-sm sm:w-48">
          {FILTERS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
        </NativeSelect>
        <div className="ml-auto flex flex-wrap gap-2">
          <Button type="button" variant="outline" className="h-11 rounded-2xl bg-card px-4 font-semibold"
            onClick={() => toggleCreate("super")}>
            {creating === "super" ? <X /> : <ShieldCheck />} New Super Admin
          </Button>
          <Button type="button" className="h-11 rounded-2xl px-4 font-semibold text-white hover:opacity-90" style={{ background: ACCENT }}
            onClick={() => toggleCreate("auditor")}>
            {creating === "auditor" ? <X /> : <UserPlus />} Add QA auditor
          </Button>
        </div>
      </div>

      {msg && (
        <p role={msg.tone === "err" ? "alert" : "status"}
          className={cn("break-words rounded-xl border px-4 py-2.5 text-[13px]",
            msg.tone === "ok" ? "border-success/30 bg-success-soft text-success" : "border-destructive/30 bg-danger-soft text-destructive")}>
          {msg.text}
        </p>
      )}

      {creating === "auditor" && <AddAuditor busy={busy} onCancel={() => setCreating(null)}
        onAdd={(b) => run(() => api.saAddAuditor(b), (u) =>
          `${nameOf(u)} added as ${u.role === "qa_admin" ? "QA Admin" : "QA auditor"}. They sign in to QA360 with their employee code and Customer360 password.`)} />}
      {creating === "super" && <CreateSuperAdmin busy={busy} onCancel={() => setCreating(null)}
        onCreate={(b) => run(() => api.saCreateSuperAdmin(b), (u) => `Super Admin ${nameOf(u)} created. They sign in at the Super Admin portal.`)} />}

      {pending && <ConfirmBar p={pending} me={pending.user.username === myUsername} busy={busy}
        onCancel={() => setPending(null)} onConfirm={(pw) => void confirm(pending, pw)} />}

      {/* ------------------------------------------------------------- table -- */}
      <Card className="overflow-hidden rounded-xl shadow-sm">
        <div className="border-b bg-muted/40 px-4 py-3">
          <h2 className="text-sm font-semibold">Accounts</h2>
          <p className="text-xs text-muted-foreground">
            QA auditors sign in with their employee code and Customer360 password. Add a new joiner with &ldquo;Add QA auditor&rdquo;;
            anyone not added appears here at their first sign-in.
            A deactivated account can't sign in, even with the right password.
          </p>
        </div>
        {q.isError ? (
          <ErrorState error={q.error} onRetry={() => void q.refetch()} className="border-0" />
        ) : q.isPending ? (
          <div className="space-y-3 p-4" aria-busy="true">{Array.from({ length: 5 }).map((_, i) => <Skeleton key={i} className="h-10 w-full" />)}</div>
        ) : shown.length === 0 ? (
          <EmptyState icon={<Users />} title="No accounts match" description="Change the search or the filter." />
        ) : (
          <>
            <ul className="divide-y lg:hidden">
              {shown.map((u) => (
                <li key={u.id} className="space-y-2.5 px-4 py-3.5">
                  <div className="flex items-start justify-between gap-2">
                    <AccountCell u={u} me={u.username === myUsername} />
                    <StatusBadge u={u} />
                  </div>
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                    <RoleBadge u={u} />
                    <span>Last sign-in {ist(u.last_login_at)}</span>
                    {isQA(u) && <span>{u.audits} audit{u.audits === 1 ? "" : "s"}</span>}
                  </div>
                  <Actions u={u} me={u.username === myUsername} busy={busy} onPick={(p) => { setPending(p); setCreating(null); setMsg(null); }} />
                </li>
              ))}
            </ul>
            <div className="hidden overflow-x-auto lg:block">
              <Table>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead>Account</TableHead>
                    <TableHead>Role</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Signs in with</TableHead>
                    <TableHead>Last sign-in (IST)</TableHead>
                    <TableHead className="text-right">Audits</TableHead>
                    <TableHead className="text-right"><span className="sr-only">Actions</span></TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {shown.map((u) => (
                    <TableRow key={u.id}>
                      <TableCell><AccountCell u={u} me={u.username === myUsername} /></TableCell>
                      <TableCell><RoleBadge u={u} /></TableCell>
                      <TableCell><StatusBadge u={u} /></TableCell>
                      <TableCell className="text-xs text-muted-foreground">{u.kind === "customer360" ? "Employee code" : "QA360 password"}</TableCell>
                      <TableCell className="whitespace-nowrap text-xs">{ist(u.last_login_at)}</TableCell>
                      <TableCell className="text-right tabular-nums">{isQA(u) ? u.audits : "—"}</TableCell>
                      <TableCell className="text-right">
                        <Actions u={u} me={u.username === myUsername} busy={busy} onPick={(p) => { setPending(p); setCreating(null); setMsg(null); }} />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </>
        )}
      </Card>
      <p className="text-xs text-muted-foreground">
        Every change here is recorded in the Activity log. The QA Admin set in the server settings (QA_ADMIN_EMPLOYEE_CODES) can only be
        removed there.
      </p>
    </div>
  );
}

/* ------------------------------------------------------------------ actions -- */
function Actions({ u, me, busy, onPick }: { u: PortalUser; me: boolean; busy: boolean; onPick: (p: Pending) => void }) {
  const fromSettings = u.qa_admin_source === "settings";
  return (
    <span className="inline-flex flex-wrap justify-end gap-1.5">
      {u.locked && u.is_active && (
        <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => onPick({ kind: "unlock", user: u })}>
          <LockOpen /> Unlock
        </Button>
      )}
      {isQA(u) && u.is_active && (u.qa_admin ? (
        <Button type="button" size="sm" variant="outline" disabled={busy || fromSettings}
          title={fromSettings ? "Set in the server settings (QA_ADMIN_EMPLOYEE_CODES): remove it there" : "Take away the QA Admin panel"}
          onClick={() => onPick({ kind: "revoke", user: u })}>
          <ShieldOff /> Remove QA Admin
        </Button>
      ) : (
        <Button type="button" size="sm" variant="outline" disabled={busy} style={{ borderColor: ACCENT, color: ACCENT }}
          onClick={() => onPick({ kind: "grant", user: u })}>
          <LayoutDashboard /> Make QA Admin
        </Button>
      ))}
      {u.kind === "local" && isSuper(u) && u.is_active && (
        <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => onPick({ kind: "password", user: u })}>
          <KeyRound /> Reset password
        </Button>
      )}
      {u.is_active ? (
        <Button type="button" size="sm" variant="ghost" disabled={busy || me} title={me ? "You can't deactivate your own account" : undefined}
          className="text-destructive hover:text-destructive" onClick={() => onPick({ kind: "deactivate", user: u })}>
          <Lock /> Deactivate
        </Button>
      ) : (
        <Button type="button" size="sm" variant="outline" disabled={busy} className="border-success/40 text-success hover:text-success"
          onClick={() => onPick({ kind: "reactivate", user: u })}>
          <UserCheck /> Reactivate
        </Button>
      )}
    </span>
  );
}

const CONFIRM_TEXT: Record<Pending["kind"], (name: string, me: boolean) => string> = {
  deactivate: (n) => `Deactivate ${n}? They are signed out at once and can't sign in until reactivated. Their audits are kept.`,
  reactivate: (n) => `Reactivate ${n}? They can sign in again.`,
  grant: (n) => `Give ${n} the QA Admin panel? They'll see every auditor's audits and can download them.`,
  revoke: (n) => `Take the QA Admin panel away from ${n}? They stay a QA auditor.`,
  unlock: (n) => `Unlock ${n}? The failed sign-in count is cleared.`,
  password: (n, me) => `New password for ${n}.${me ? " You'll be signed out and sign in again with it." : " Their open sessions end."}`,
};

function ConfirmBar({ p, me, busy, onCancel, onConfirm }: {
  p: Pending; me: boolean; busy: boolean; onCancel: () => void; onConfirm: (password?: string) => void;
}) {
  const [pw, setPw] = React.useState("");
  const [show, setShow] = React.useState(false);
  const danger = p.kind === "deactivate" || p.kind === "revoke";
  const name = `${p.user.display_name || p.user.username} (${p.user.username})`;
  return (
    <form role="alertdialog" aria-label="Confirm change"
      className={cn("flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3 shadow-sm",
        danger ? "border-destructive/30 bg-danger-soft" : "border-[oklch(0.47_0.2_290/0.3)] bg-card")}
      onSubmit={(e) => { e.preventDefault(); onConfirm(p.kind === "password" ? pw : undefined); }}>
      <p className="min-w-0 flex-1 text-sm">{CONFIRM_TEXT[p.kind](name, me)}</p>
      {p.kind === "password" && (
        <div className="relative w-full sm:w-72">
          <Input type={show ? "text" : "password"} autoComplete="new-password" autoFocus value={pw} onChange={(e) => setPw(e.target.value)}
            placeholder="12+ characters, 3 of a-z A-Z 0-9 symbols" aria-label="New password" maxLength={256} className="h-9 pr-9" />
          <button type="button" onClick={() => setShow((s) => !s)} aria-label={show ? "Hide password" : "Show password"}
            className="absolute inset-y-0 right-0 flex w-9 cursor-pointer items-center justify-center text-muted-foreground hover:text-foreground">
            {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
          </button>
        </div>
      )}
      <span className="inline-flex gap-2">
        <Button type="button" size="sm" variant="ghost" onClick={onCancel} disabled={busy}>Cancel</Button>
        <Button type="submit" size="sm" disabled={busy || (p.kind === "password" && !pw)}
          className={cn("text-white", danger ? "bg-destructive hover:bg-destructive/90" : "hover:opacity-90")}
          style={danger ? undefined : { background: ACCENT }}>
          {busy && <Loader2 className="animate-spin" />} Confirm
        </Button>
      </span>
    </form>
  );
}

/* -------------------------------------------------------------- add auditor -- */
type QARole = "qa_auditor" | "qa_admin";
const ROLE_CHOICES: { value: QARole; label: string; hint: string }[] = [
  { value: "qa_auditor", label: "QA Auditor", hint: "Audits calls and sees their own audits." },
  { value: "qa_admin", label: "QA Admin", hint: "Also gets the QA Admin panel: every auditor's audits and Excel downloads." },
];

/** Add a Customer360 quality analyst to QA360 before their first sign-in: look the employee code up, pick a role. */
function AddAuditor({ busy, onCancel, onAdd }: {
  busy: boolean; onCancel: () => void; onAdd: (b: { employee_code: string; role: QARole }) => void;
}) {
  const [code, setCode] = React.useState("");
  const [role, setRole] = React.useState<QARole>("qa_auditor");
  const [found, setFound] = React.useState<AuditorLookup | null>(null);
  const [looking, setLooking] = React.useState(false);
  const [err, setErr] = React.useState<string | null>(null);
  const clean = code.trim();

  async function lookUp() {
    if (!clean) return;
    setLooking(true);
    setErr(null);
    setFound(null);
    try {
      setFound(await api.saLookupAuditor(clean));
    } catch (e) {
      setErr(friendlyMessage(e));
    } finally {
      setLooking(false);
    }
  }

  const who = found?.name ? `${found.name} (${found.employee_code})` : found?.employee_code ?? "";
  const ready = found?.status === "ready";
  const notes: Record<Exclude<AuditorLookup["status"], "ready">, string> = {
    registered: `${who} already has a QA360 account. Change their role or status in the list below.`,
    not_found: `No Customer360 user has employee code ${found?.employee_code ?? clean}. Check the code, or ask the Customer360 team to create their account first.`,
    inactive: `${who}'s Customer360 account is deactivated or deleted, so they can't sign in.`,
    not_qa: `${who} is set up in Customer360 as "${(found?.user_type || "another type").replace(/_/g, " ")}", not as a quality analyst, so they can't sign in to QA360. Ask the Customer360 team to change their user type first.`,
  };

  return (
    <Card className="rounded-xl p-4 shadow-sm">
      <form className="space-y-3" onSubmit={(e) => {
        e.preventDefault();
        if (ready && found) onAdd({ employee_code: found.employee_code, role: found.settings_admin ? "qa_admin" : role });
        else void lookUp();
      }}>
        <div>
          <h3 className="text-sm font-semibold">Add a QA auditor</h3>
          <p className="text-xs text-muted-foreground">
            For a new joiner who already has a Customer360 account. They sign in to QA360 with their employee code and their
            Customer360 password; QA360 never stores or changes that password, and nothing is changed in Customer360.
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-0 flex-1 space-y-1.5 sm:max-w-xs">
            <Label htmlFor="add-qa-code">Employee code</Label>
            <Input id="add-qa-code" value={code} autoComplete="off" autoCapitalize="characters" spellCheck={false} maxLength={64}
              placeholder="e.g. CNTR0235" required
              onChange={(e) => { setCode(e.target.value); setFound(null); setErr(null); }} />
          </div>
          <Button type="button" variant="outline" className="h-10" disabled={!clean || looking || busy} onClick={() => void lookUp()}>
            {looking ? <Loader2 className="animate-spin" /> : <Search />} Look up
          </Button>
        </div>

        {err && <p role="alert" className="rounded-lg border border-destructive/30 bg-danger-soft px-3 py-2 text-[13px] text-destructive">{err}</p>}
        {found && !ready && (
          <p role="status" className={cn("rounded-lg border px-3 py-2 text-[13px]",
            found.status === "registered" ? "border-info/30 bg-info-soft text-info" : "border-warning/30 bg-warning-soft text-warning")}>
            {notes[found.status as Exclude<AuditorLookup["status"], "ready">]}
          </p>
        )}
        {found && ready && (
          <div className="space-y-3 rounded-lg border border-success/30 bg-success-soft/50 p-3">
            <p className="text-[13px]">
              <span className="font-semibold">{found.name}</span>{" "}
              <span className="uppercase text-muted-foreground">{found.employee_code}</span>
              <span className="text-muted-foreground"> · quality analyst in Customer360</span>
            </p>
            {found.settings_admin ? (
              <p className="text-xs text-muted-foreground">
                This employee code is listed as QA Admin in the server settings, so they&apos;ll be added as QA Admin.
              </p>
            ) : (
              <fieldset className="grid gap-2 sm:grid-cols-2">
                <legend className="mb-1.5 text-xs font-medium">Role in QA360</legend>
                {ROLE_CHOICES.map((r) => (
                  <label key={r.value} className={cn("flex cursor-pointer items-start gap-2.5 rounded-lg border bg-card p-3 text-left",
                    role === r.value && "border-primary ring-1 ring-primary")}>
                    <input type="radio" name="add-qa-role" value={r.value} checked={role === r.value}
                      onChange={() => setRole(r.value)} className="mt-0.5 accent-[oklch(0.47_0.2_290)]" />
                    <span className="leading-tight">
                      <span className="block text-sm font-medium">{r.label}</span>
                      <span className="text-xs text-muted-foreground">{r.hint}</span>
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
          </div>
        )}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button type="submit" disabled={busy || !ready} className="text-white hover:opacity-90" style={{ background: ACCENT }}>
            {busy && <Loader2 className="animate-spin" />} Add to QA360
          </Button>
        </div>
      </form>
    </Card>
  );
}

/* ------------------------------------------------------------------- create -- */
function CreateSuperAdmin({ busy, onCancel, onCreate }: {
  busy: boolean; onCancel: () => void; onCreate: (b: { username: string; display_name: string; password: string }) => void;
}) {
  const [username, setUsername] = React.useState("");
  const [name, setName] = React.useState("");
  const [pw, setPw] = React.useState("");
  const [show, setShow] = React.useState(false);
  return (
    <Card className="rounded-xl p-4 shadow-sm">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); onCreate({ username: username.trim(), display_name: name.trim(), password: pw }); }}>
        <div>
          <h3 className="text-sm font-semibold">New Super Admin account</h3>
          <p className="text-xs text-muted-foreground">
            For the Super Admin portal only. To add a QA auditor, use &ldquo;Add QA auditor&rdquo;.
          </p>
        </div>
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="space-y-1.5">
            <Label htmlFor="new-sa-username">Username</Label>
            <Input id="new-sa-username" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" autoCapitalize="off"
              spellCheck={false} maxLength={64} placeholder="e.g. itadmin2" required />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="new-sa-name">Full name</Label>
            <Input id="new-sa-name" value={name} onChange={(e) => setName(e.target.value)} maxLength={128} required />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="new-sa-password">Password</Label>
            <div className="relative">
              <Input id="new-sa-password" type={show ? "text" : "password"} value={pw} onChange={(e) => setPw(e.target.value)}
                autoComplete="new-password" maxLength={256} className="pr-9" required />
              <button type="button" onClick={() => setShow((s) => !s)} aria-label={show ? "Hide password" : "Show password"}
                className="absolute inset-y-0 right-0 flex w-9 cursor-pointer items-center justify-center text-muted-foreground hover:text-foreground">
                {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
              </button>
            </div>
          </div>
        </div>
        <p className="text-[11px] text-muted-foreground">
          Username: 3–64 lower-case letters, digits, &apos;.&apos;, &apos;_&apos; or &apos;-&apos;. Password: 12+ characters mixing at least 3 of lower-case, upper-case, digits and symbols.
          Share it with the person securely, never by email.
        </p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button type="submit" disabled={busy || !username.trim() || !name.trim() || !pw} className="text-white hover:opacity-90" style={{ background: ACCENT }}>
            {busy && <Loader2 className="animate-spin" />} Create account
          </Button>
        </div>
      </form>
    </Card>
  );
}
