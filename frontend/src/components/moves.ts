/** Plain-English wording and colour tones for moves and stations, as the operator reads them. */
import type { Move, RunSet, StationHour } from "../api.ts";
import { dateInParis, dayMonthInParis, timeInParis } from "../time.ts";

export type Tone = "add" | "remove" | "still";

/** Minutes past midnight of a "HH:MM" time. */
function minutes(time: string): number {
  const [hours, mins] = time.split(":").map(Number);
  return (hours ?? 0) * 60 + (mins ?? 0);
}

/**
 * When the truck must be there, in words. `by_when` is "now" or a Paris clock time.
 * A deadline at or before the hour's own time (the agent often writes the current
 * hour) reads "now", so the same deadline reads the same way on every card.
 */
export function whenText(byWhen: string | null, clock: string): string {
  if (byWhen === null || byWhen === "now") return "now";
  const ahead = (minutes(byWhen) - minutes(timeInParis(clock)) + 1440) % 1440;
  // More than 12 hours "ahead" is a time already past today.
  return ahead === 0 || ahead > 720 ? "now" : `by ${byWhen}`;
}

/** "Add 4 bikes now", "Remove 9 bikes by 10:00", "No move needed". */
export function moveText(move: Move, clock: string): string {
  if (move.bikes_needed === 0 || move.direction === null) return "No move needed";
  const verb = move.direction === "add_bikes" ? "Add" : "Remove";
  const bikes = move.bikes_needed === 1 ? "1 bike" : `${move.bikes_needed} bikes`;
  return `${verb} ${bikes} ${whenText(move.by_when, clock)}`;
}

/** The colour of a move: amber to add, teal to remove, grey for none. */
export function moveTone(move: Move | undefined): Tone {
  if (!move || move.bikes_needed === 0 || move.direction === null) return "still";
  return move.direction === "add_bikes" ? "add" : "remove";
}

/** The move that stands for a station this hour: the agent's answer, else code's proposal. */
export function moveOf(station: StationHour | undefined): Move | undefined {
  return station?.decision?.move ?? station?.proposal?.move;
}

/**
 * Why a station is on screen, in words a dispatcher knows: "Most urgent" for the top
 * of code's list (the rest carry their rank as a number in the marker), and whether
 * trips were far off the forecast.
 */
export function whyRun(station: StationHour): string {
  const top = station.proposal?.rank === 1 ? "Most urgent" : null;
  const anomaly = station.anomaly;
  const off = anomaly
    ? `far ${anomaly.kind === "surge" ? "busier" : "quieter"} than forecast`
    : null;
  if (top && off) return `${top}, and ${off}`;
  if (top) return top;
  return off ? off.charAt(0).toUpperCase() + off.slice(1) : "";
}

/** A run set as the picker names it: its label, then the Paris hours it covers. */
export function setName(set: RunSet): string {
  const name = set.label ?? "Live";
  const first = set.first_clock;
  const last = set.last_clock;
  if (first === null || last === null) return name;
  const from = `${dayMonthInParis(first)}, ${timeInParis(first)}`;
  if (first === last) return `${name}, ${from}`;
  const to =
    dateInParis(first) === dateInParis(last)
      ? timeInParis(last)
      : `${dayMonthInParis(last)}, ${timeInParis(last)}`;
  return `${name}, ${from} to ${to}`;
}
