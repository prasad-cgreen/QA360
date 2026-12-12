// UI preferences only. Never store PII or search queries here.
const PREFIX = "c360.";

export type PrefKey = "theme" | "sidebar" | "sources" | `collapsed.${string}`;

export function getPref(key: PrefKey): string | null {
  try {
    return window.localStorage.getItem(PREFIX + key);
  } catch {
    return null;
  }
}

export function setPref(key: PrefKey, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(PREFIX + key);
    else window.localStorage.setItem(PREFIX + key, value);
  } catch {
    /* storage unavailable (private mode, blocked) — preference just won't persist */
  }
}
