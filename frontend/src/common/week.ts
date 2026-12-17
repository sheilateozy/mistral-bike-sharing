/**
 * The week a source covers, one Paris day at a time: which run set each day shows, which
 * of its hours have runs, and how the hour arrows walk from one day into the next.
 */
import type { HourMark, RunSet, SourceName } from "../lib/api.ts";
import { addHours, dateInParis, hoursBetween } from "../lib/time.ts";
import { isBuiltExample } from "./runSets.ts";

/** The seven Paris days of each week, Saturday to Friday. */
export const WEEKS: Record<SourceName, string[]> = {
  development: daysFrom("2026-12-05"),
  live: daysFrom("2026-12-12"),
};

function daysFrom(first: string): string[] {
  const start = Date.parse(`${first}T12:00:00Z`);
  return Array.from({ length: 7 }, (_, i) =>
    new Date(start + i * 86_400_000).toISOString().slice(0, 10),
  );
}

/** Whether the agent ran in an hour, or is running in it now. */
export function ran(mark: HourMark): boolean {
  return mark.state === "ok" || mark.state === "running";
}

/** A set's hours on one Paris day, in clock order. */
export function hoursOn(set: RunSet, day: string): HourMark[] {
  return set.hours
    .filter((mark) => dateInParis(mark.clock) === day)
    .sort((a, b) => Date.parse(a.clock) - Date.parse(b.clock));
}

const newestFirst = (a: RunSet, b: RunSet) =>
  Date.parse(b.last_run_at ?? "1970-01-01") - Date.parse(a.last_run_at ?? "1970-01-01");

/**
 * The run set a day shows. Development: the newest set that covers all 24 hours of the
 * day, else the newest with any run that day; never a built example. Live: its one set.
 * Undefined when nothing ran that day.
 */
export function setForDay(sets: RunSet[], day: string): RunSet | undefined {
  const any = sets
    .filter((set) => !isBuiltExample(set) && hoursOn(set, day).some(ran))
    .sort(newestFirst);
  return any.find((set) => hoursOn(set, day).length >= 24) ?? any[0];
}

/** One day of the week: its set, and its hours with runs. */
export interface WeekDay {
  day: string;
  set: RunSet | undefined;
  runs: string[];
}

/**
 * The development week's own run set, run over the whole week. When it exists, every
 * development day shows it alone: a day it hasn't reached is not run yet, and the older
 * day-by-day sets stay saved but never show beside it.
 */
export const DEV_WEEK = "dev-week-2026-12-05";

/** The week's seven days, each with the set it shows and the hours it ran. */
export function weekOf(source: SourceName, sets: RunSet[]): WeekDay[] {
  const whole = source === "development" ? sets.find((set) => set.label === DEV_WEEK) : undefined;
  return WEEKS[source].map((day) => {
    const set = whole ?? setForDay(sets, day);
    const runs = set
      ? hoursOn(set, day)
          .filter(ran)
          .map((mark) => mark.clock)
      : [];
    return { day, set, runs };
  });
}

/**
 * One run set's own days, for a set opened by its link: the arrows then walk that set's
 * hours alone, whatever week they fall in.
 */
export function daysOfSet(set: RunSet): WeekDay[] {
  const days = [...new Set(set.hours.map((mark) => dateInParis(mark.clock)))].sort();
  return days.map((day) => ({
    day,
    set,
    runs: hoursOn(set, day)
      .filter(ran)
      .map((m) => m.clock),
  }));
}

/** The days with runs, oldest first. */
export function runDays(week: WeekDay[]): WeekDay[] {
  return week.filter((one) => one.runs.length > 0);
}

/** The first clock of a Paris day (its 00:00). */
export function dayStart(day: string): string {
  let at = `${day}T00:00:00Z`;
  while (dateInParis(at) === day) at = addHours(at, -1);
  while (dateInParis(at) !== day) at = addHours(at, 1);
  return at;
}

/** The last clock of a Paris day (its 23:00). */
export function dayEnd(day: string): string {
  let at = dayStart(day);
  while (dateInParis(addHours(at, 1)) === day) at = addHours(at, 1);
  return at;
}

/**
 * The hour a day opens on: the same time of day as `clock` if that day ran then, else
 * the day's last hour with a run.
 */
export function openingHour(target: WeekDay, clock: string | null): string | undefined {
  if (clock) {
    const same = addHours(dayStart(target.day), hoursBetween(dayStart(dateInParis(clock)), clock));
    if (target.runs.some((run) => Date.parse(run) === Date.parse(same))) return same;
  }
  return target.runs.at(-1);
}

/** Where an arrow goes: an hour, and whether that hour's day opens its own set. */
export interface Step {
  hour: string;
  newDay: boolean;
}

/** Where the hour arrows go from `clock`: one hour back or on, across to the next day with runs. */
export interface Steps {
  back: Step | null;
  next: Step | null;
  /** Whether an hour lies between the week's first and last hours with runs. */
  inWeek: (clock: string) => boolean;
}

/** The arrows' steps over `week`; with `sameSet`, every step stays in the set on screen. */
export function stepsFrom(week: WeekDay[], clock: string, sameSet = false): Steps {
  const days = runDays(week);
  const first = days[0]?.runs[0];
  const last = days.at(-1)?.runs.at(-1);
  const inWeek = (at: string) =>
    first !== undefined &&
    last !== undefined &&
    hoursBetween(first, at) >= 0 &&
    hoursBetween(at, last) >= 0;
  const day = dateInParis(clock);
  const step = (hours: number) => {
    const near = addHours(clock, hours);
    if (dateInParis(near) === day) return inWeek(near) ? { hour: near, newDay: false } : null;
    // Across midnight: the nearest day with runs that way, at its 00:00 or its 23:00.
    const other = hours > 0 ? days.find((d) => d.day > day) : days.findLast((d) => d.day < day);
    if (!other) return null;
    const hour = hours > 0 ? dayStart(other.day) : dayEnd(other.day);
    return inWeek(hour) ? { hour, newDay: !sameSet } : null;
  };
  return { back: step(-1), next: step(1), inWeek };
}
