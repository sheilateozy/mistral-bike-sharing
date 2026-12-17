/** The note a run was given by its station's previous run, placed at the end of its Context. */
import type { GivenNote } from "../lib/api.ts";
import { dayMonthInParis, weekdayInParis } from "../lib/time.ts";

/** The heading new briefs end with, before the note itself. */
export const NOTE_HEADING = "Your note to yourself from your previous run";

/**
 * An old brief as it was sent, less its "Your note from …:" line, and the note to show
 * after it under the new heading. A new brief already ends with that section, so the
 * server finds no old line in it and it shows as it is: then this returns null.
 */
export function noteAtEnd(
  context: string,
  note: GivenNote | null,
  clock: string | null,
): { brief: string; heading: string; text: string } | null {
  if (note === null) return null;
  const start = context.indexOf(`Your note from ${note.written}: `);
  const end = start < 0 ? -1 : context.indexOf(note.text, start);
  // The server read the note from this very text, so both are found; if not, change nothing.
  if (end < 0) return null;
  const brief = context.slice(0, start) + context.slice(end + note.text.length);
  return { brief, heading: `${NOTE_HEADING}, at ${when(note.written, clock)}`, text: note.text };
}

/** "08:00" when the note is from the run's own day in Paris, else "Wed 9 Dec 23:00". */
function when(written: string, clock: string | null): string {
  const at = written.lastIndexOf(" ");
  const [day, time] = [written.slice(0, at), written.slice(at + 1)];
  if (clock === null || at < 0) return written;
  return day === `${weekdayInParis(clock)} ${dayMonthInParis(clock)}` ? time : written;
}
