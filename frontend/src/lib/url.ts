/**
 * The page's state lives in the address bar, so any view can be shared as a link:
 * `?source=development&label=dev-job-check&hour=2026-12-04T08:00:00Z&run=<id>&step=answer&cite=q3`.
 * `page=scores` shows the run set's scores instead of its hours; `page=about`, the write-up of the
 * whole system with the tests behind its design (an old `page=design` link opens it too).
 * Live has one run set; development names its set by `label`. `cite` opens one cited tool call.
 * An old link's `source=scratch` reads as development.
 */
import { useSyncExternalStore } from "react";

export interface View {
  page: string | null;
  source: string | null;
  label: string | null;
  hour: string | null;
  run: string | null;
  step: string | null;
  cite: string | null;
}

const KEYS: (keyof View)[] = ["page", "source", "label", "hour", "run", "step", "cite"];
const CHANGED = "view-changed";

function read(): string {
  return window.location.search;
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener("popstate", onChange);
  window.addEventListener(CHANGED, onChange);
  return () => {
    window.removeEventListener("popstate", onChange);
    window.removeEventListener(CHANGED, onChange);
  };
}

function parse(search: string): View {
  const params = new URLSearchParams(search);
  const view = Object.fromEntries(KEYS.map((key) => [key, params.get(key)])) as unknown as View;
  // The development week's old name, from links shared before the rename.
  return view.source === "scratch" ? { ...view, source: "development" } : view;
}

/** The view in the address bar; re-renders when it changes. */
export function useView(): View {
  const search = useSyncExternalStore(subscribe, read);
  return parse(search);
}

/**
 * Change part of the view. `push` adds a history entry (so Back undoes it);
 * otherwise the current entry is replaced, as for filling in defaults.
 */
export function setView(changes: Partial<View>, push = true): void {
  const url = viewHref(changes);
  if (url === `${window.location.pathname}${read()}`) return;
  if (push) window.history.pushState(null, "", url);
  else window.history.replaceState(null, "", url);
  window.dispatchEvent(new Event(CHANGED));
}

/** The address of a view, for links that also work when opened in a new tab. */
export function viewHref(changes: Partial<View>): string {
  const next = { ...parse(read()), ...changes };
  const params = new URLSearchParams();
  for (const key of KEYS) {
    const value = next[key];
    if (value) params.set(key, value);
  }
  return `${window.location.pathname}?${params.toString()}`;
}
