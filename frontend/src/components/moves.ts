/** Plain-English wording and colour tones for moves and station states. */
import type { Move, StationHour } from "../api.ts";

export type Tone = "add" | "remove" | "alert" | "still" | "none";

/** "Add 4 bikes now", "Remove 9 bikes by 10:00", "No truck". */
export function moveText(move: Move): string {
  if (move.bikes_needed === 0 || move.direction === null) return "No truck";
  const verb = move.direction === "add_bikes" ? "Add" : "Remove";
  const bikes = move.bikes_needed === 1 ? "1 bike" : `${move.bikes_needed} bikes`;
  const when = move.by_when === null || move.by_when === "now" ? "now" : `by ${move.by_when}`;
  return `${verb} ${bikes} ${when}`;
}

/** The colour a move is shown in. */
export function moveTone(move: Move): Tone {
  if (move.bikes_needed === 0 || move.direction === null) return "still";
  return move.direction === "add_bikes" ? "add" : "remove";
}

/** The colour of a station's dot: its move, rose when something needs a person. */
export function stationTone(station: StationHour): Tone {
  const decision = station.decision;
  if (decision) {
    if (decision.source === "fallback" || decision.reports.some((r) => r.kind.needs_action)) {
      return "alert";
    }
    return moveTone(decision.move);
  }
  if (station.proposal) return moveTone(station.proposal.move);
  return "none";
}

/** 1 → "1st", 2 → "2nd", 11 → "11th". */
function ordinal(n: number): string {
  const teen = n % 100 >= 11 && n % 100 <= 13;
  const suffix = teen ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[n % 10] ?? "th");
  return `${n}${suffix}`;
}

/**
 * Why a station is shown, in words an operator knows without the agent's vocabulary:
 * its place among the stations most at risk of running out of bikes or docks (code's
 * need list), and whether trips were far off the forecast (an anomaly).
 */
export function whyRun(station: StationHour): string {
  const rank = station.proposal?.rank;
  const listed =
    rank === undefined
      ? null
      : rank === 1
        ? "Most urgent station this hour"
        : `${ordinal(rank)} most urgent station this hour`;
  const anomaly = station.anomaly;
  const fired = anomaly
    ? `far ${anomaly.kind === "surge" ? "busier" : "quieter"} than forecast`
    : null;
  if (listed && fired) return `${listed}, and ${fired}`;
  if (listed) return listed;
  return fired ? fired.charAt(0).toUpperCase() + fired.slice(1) : "";
}
