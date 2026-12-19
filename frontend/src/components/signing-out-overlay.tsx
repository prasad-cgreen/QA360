import { Loader2, LogOut } from "lucide-react";

/** Full-screen notice shown from the moment Sign out is clicked until the server has ended the session. */
export function SigningOutOverlay({ retrying = false }: { retrying?: boolean }) {
  return (
    <div
      role="alertdialog"
      aria-modal="true"
      aria-busy="true"
      aria-live="assertive"
      aria-label="Signing out"
      className="fixed inset-0 z-[100] flex items-center justify-center bg-background/70 backdrop-blur-sm"
    >
      <div className="flex w-[min(22rem,calc(100vw-2rem))] flex-col items-center gap-3 rounded-2xl border bg-card px-8 py-7 text-center shadow-xl">
        <span className="relative flex size-12 items-center justify-center rounded-full bg-primary/10 text-primary">
          <Loader2 className="absolute size-12 animate-spin opacity-40" strokeWidth={1.5} />
          <LogOut className="size-5" />
        </span>
        <div className="text-base font-semibold">Signing out, please wait…</div>
        <p className="text-sm text-muted-foreground">
          {retrying ? "The server is slow to respond. Still trying to end your session…" : "Ending your session securely."}
        </p>
        <div className="h-1 w-full overflow-hidden rounded-full bg-muted">
          <div className="h-full w-1/3 animate-[signout-bar_1.1s_ease-in-out_infinite] rounded-full bg-primary" />
        </div>
      </div>
      <style>{"@keyframes signout-bar{0%{transform:translateX(-100%)}100%{transform:translateX(300%)}}"}</style>
    </div>
  );
}
