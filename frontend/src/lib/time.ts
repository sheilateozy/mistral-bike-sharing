/** Clock arithmetic and Paris-time wording. Clocks travel as UTC ISO strings. */

const HOUR_MS = 3_600_000;

const parisDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Paris",
  weekday: "long",
  day: "numeric",
  month: "long",
});
const parisTime = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Paris",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const parisDayMonth = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Paris",
  day: "numeric",
  month: "short",
});
const parisWeekday = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Paris",
  weekday: "short",
});
const parisDate = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Europe/Paris",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/** A clock as the API writes it: `2026-12-04T08:00:00Z`. */
export function clockString(ms: number): string {
  return `${new Date(ms).toISOString().slice(0, 19)}Z`;
}

/** The clock one hour before or after `clock`. */
export function addHours(clock: string, hours: number): string {
  return clockString(Date.parse(clock) + hours * HOUR_MS);
}

/** Whole hours from `a` to `b`. */
export function hoursBetween(a: string, b: string): number {
  return Math.round((Date.parse(b) - Date.parse(a)) / HOUR_MS);
}

/** "Friday 4 December". */
export function dayInParis(clock: string): string {
  return parisDay.format(new Date(clock)).replace(",", "");
}

/** "4 Dec". */
export function dayMonthInParis(clock: string): string {
  return parisDayMonth.format(new Date(clock));
}

/** "Fri". */
export function weekdayInParis(clock: string): string {
  return parisWeekday.format(new Date(clock));
}

/** "09:00". */
export function timeInParis(clock: string): string {
  return parisTime.format(new Date(clock));
}

const calendarDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  weekday: "short",
  day: "numeric",
  month: "short",
});

/** "Tue 8 Dec", from a calendar day as the API writes it: "2026-12-08". */
export function dayName(day: string): string {
  return calendarDay.format(new Date(`${day}T12:00:00Z`)).replace(",", "");
}

/** "2026-12-04", the Paris calendar day of a clock. */
export function dateInParis(clock: string): string {
  return parisDate.format(new Date(clock));
}

/** A duration in plain words: "850 ms", "4.2 s", "1 min 05 s". */
export function duration(ms: number): string {
  // Always rounded up, so nothing reads shorter than it took: tenths of a second
  // under a minute (a quick call reads "0.1s", never "0.0s"), whole seconds past it.
  const tenths = Math.max(1, Math.ceil(ms / 100));
  if (tenths < 600) return `${(tenths / 10).toFixed(1)}s`;
  const total = Math.ceil(ms / 1000);
  return `${Math.floor(total / 60)} min ${String(total % 60).padStart(2, "0")}s`;
}
