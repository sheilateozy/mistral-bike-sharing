/**
 * A run set's name, built from its data, never from its internal label: when its runs
 * were made, then what it covers. All times are Paris time, like the rest of the page.
 */
import type { RunSet } from "../api.ts";
import { dateInParis, dayMonthInParis, timeInParis, weekdayInParis } from "../time.ts";

const DAY_MS = 86_400_000;

/** "Fri 4 Dec". */
function day(clock: string): string {
  return `${weekdayInParis(clock)} ${dayMonthInParis(clock)}`;
}

/** "Run today, 18:06", "Run yesterday, 22:10" or "Run Mon 14 Dec, 22:10". */
export function whenRun(set: RunSet, now: number = Date.now()): string {
  const at = set.last_run_at;
  if (at === null) return "Not run yet";
  const date = dateInParis(at);
  const today = dateInParis(new Date(now).toISOString());
  const yesterday = dateInParis(new Date(now - DAY_MS).toISOString());
  const when = date === today ? "today" : date === yesterday ? "yesterday" : day(at);
  return `Run ${when}, ${timeInParis(at)}`;
}

/**
 * The agent rules a prompt version names: `station-2026-12-15.3` is "rules of 15 Dec, v3".
 * A version in another shape is shown as it is.
 */
export function rulesName(version: string): string {
  const match = /(\d{4}-\d{2}-\d{2})\.(\d+)$/.exec(version);
  if (!match) return version;
  return `rules of ${dayMonthInParis(`${match[1]}T12:00:00Z`)}, v${match[2]}`;
}

/** The hours a set covers: "Fri 4 Dec, 09:00 to 13:00", or the first day only. */
export function hoursCovered(set: RunSet): string | null {
  const first = set.first_clock;
  const last = set.last_clock;
  if (first === null || last === null) return null;
  const from = `${day(first)}, ${timeInParis(first)}`;
  if (first === last) return from;
  const to =
    dateInParis(first) === dateInParis(last)
      ? timeInParis(last)
      : `${day(last)}, ${timeInParis(last)}`;
  return `${from} to ${to}`;
}

/** What a set covers: "Fri 4 Dec, 09:00 to 13:00 · 26 station runs · rules of 15 Dec, v3". */
export function whatItCovers(set: RunSet): string {
  const runs = `${set.station_runs} station ${set.station_runs === 1 ? "run" : "runs"}`;
  const rules = set.prompt_versions.map(rulesName).join(" and ");
  return [hoursCovered(set), runs, rules || null].filter(Boolean).join(" · ");
}

/** The closed picker's text: when it was run, and the day it covers. */
export function shortName(set: RunSet, now: number = Date.now()): string {
  const first = set.first_clock;
  return first === null ? whenRun(set, now) : `${whenRun(set, now)} · ${day(first)}`;
}
