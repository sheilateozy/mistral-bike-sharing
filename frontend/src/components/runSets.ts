/**
 * A run set's name, built from its data, never from its internal label: when its runs
 * were made, then what it covers. All times are Paris time, like the rest of the page.
 */
import type { RunSet } from "../api.ts";
import { dateInParis, dayMonthInParis, timeInParis, weekdayInParis } from "../time.ts";

const DAY_MS = 86_400_000;

/**
 * What every label of built examples starts with ("built-examples", "built-examples-2",
 * ...): real past hours with one fault planted in what the agent saw. The page never
 * lets them pass as real runs.
 */
export const BUILT_EXAMPLES = "built-examples";

/** Whether a set holds built examples, whatever its number. */
export function isBuiltExample(set: RunSet): boolean {
  return set.label?.startsWith(BUILT_EXAMPLES) ?? false;
}

/** Whether the job is still working on an hour of the set. */
export function isRunning(set: RunSet): boolean {
  return set.hours.some((hour) => hour.state === "running");
}

/**
 * The set the page opens on: the newest finished set of real runs. A set still running
 * and the built examples are listed, but never opened by default.
 */
export function defaultSet(sets: RunSet[]): RunSet | undefined {
  const withHours = sets.filter((set) => set.hours.length > 0);
  return (
    withHours.find((set) => !isRunning(set) && !isBuiltExample(set)) ??
    withHours.find((set) => !isBuiltExample(set)) ??
    withHours[0] ??
    sets[0]
  );
}

/** "Fri 4 Dec". */
function day(clock: string): string {
  return `${weekdayInParis(clock)} ${dayMonthInParis(clock)}`;
}

/**
 * "Run today, 18:06", "Run yesterday, 22:10" or "Run Mon 14 Dec, 22:10"; the built
 * examples say so first: "Built example, run today, 18:06".
 */
export function whenRun(set: RunSet, now: number = Date.now()): string {
  const at = set.last_run_at;
  if (isBuiltExample(set)) {
    return at === null ? "Built example" : `Built example, run ${runAt(at, now)}`;
  }
  if (at === null) return "Not run yet";
  return `Run ${runAt(at, now)}`;
}

/** "today, 18:06", "yesterday, 22:10" or "Mon 14 Dec, 22:10". */
function runAt(at: string, now: number): string {
  const date = dateInParis(at);
  const today = dateInParis(new Date(now).toISOString());
  const yesterday = dateInParis(new Date(now - DAY_MS).toISOString());
  const when = date === today ? "today" : date === yesterday ? "yesterday" : day(at);
  return `${when}, ${timeInParis(at)}`;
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

/**
 * The closed picker's text: when it was run, and the days it covers: "Fri 4 Dec", or
 * "Mon 30 Nov to Tue 8 Dec" when it covers more than one day.
 */
export function shortName(set: RunSet, now: number = Date.now()): string {
  const first = set.first_clock;
  const last = set.last_clock;
  if (first === null) return whenRun(set, now);
  const days =
    last === null || dateInParis(first) === dateInParis(last)
      ? day(first)
      : `${day(first)} to ${day(last)}`;
  return `${whenRun(set, now)} · ${days}`;
}
