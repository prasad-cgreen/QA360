import * as React from "react";
import { ChevronDown } from "lucide-react";
import { getPref, setPref } from "@/lib/prefs";
import { cn } from "@/lib/utils";

/**
 * Open/closed state of a collapsible card, remembered in this browser under `id` (a UI preference only).
 * Without an id the card is not collapsible and always open.
 */
export function useCollapsed(id: string | undefined): [boolean, () => void] {
  const [collapsed, setCollapsed] = React.useState(() => !!id && getPref(`collapsed.${id}`) === "1");
  const toggle = React.useCallback(() => {
    const next = !collapsed;
    setCollapsed(next);
    if (id) setPref(`collapsed.${id}`, next ? "1" : null);
  }, [collapsed, id]);
  return [collapsed, toggle];
}

/**
 * A card header that opens and closes its card. The header content (icon, title, extra text) goes inside;
 * a chevron is added at the right. The body should stay mounted and use `hidden={collapsed}`, so e.g. a
 * playing recording keeps playing while its card is closed.
 */
export function CollapseHeader({
  collapsed,
  onToggle,
  controls,
  children,
  summary,
  className,
}: {
  collapsed: boolean;
  onToggle: () => void;
  /** id of the body element */
  controls: string;
  children: React.ReactNode;
  /** short text shown next to the title while the card is closed */
  summary?: React.ReactNode;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={!collapsed}
      aria-controls={controls}
      className={cn(
        "group/collapse flex w-full min-w-0 cursor-pointer items-center gap-2.5 rounded-xl px-4 pt-4 text-left",
        collapsed ? "pb-4" : "pb-3",
        "hover:bg-muted/40 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring",
        className,
      )}
    >
      {children}
      {collapsed && summary && (
        <span className="hidden min-w-0 flex-1 truncate text-[13px] font-normal text-muted-foreground sm:block">{summary}</span>
      )}
      <span
        className={cn(
          "flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground group-hover/collapse:bg-muted group-hover/collapse:text-foreground",
          !(collapsed && summary) && "ml-auto",
        )}
        aria-hidden
      >
        <ChevronDown className={cn("size-4! transition-transform", !collapsed && "rotate-180")} />
      </span>
    </button>
  );
}
