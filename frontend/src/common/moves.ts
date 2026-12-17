/** Plain-English wording and colour tones for moves and stations, as the operator reads them. */
import type { Move, StationHour } from "../lib/api.ts";
import { timeInParis } from "../lib/time.ts";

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

/**
 * The agent's move for a station this hour; none while its run hasn't answered, or when
 * the run failed.
 */
export function moveOf(station: StationHour | undefined): Move | undefined {
  return station?.decision?.source === "agent" ? station.decision.move : undefined;
}

/**
 * A station's mark, shared by its card and its map dot: its place on the hour's list of
 * stations likely to fill or empty, or "!" when abnormal trips alone brought it.
 */
export function markOf(station: StationHour | undefined): string {
  const rank = station?.rank;
  if (rank !== null && rank !== undefined) return String(rank);
  return station?.anomaly ? "!" : "";
}
