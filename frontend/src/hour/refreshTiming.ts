import type { Hour } from "../lib/api.ts";

/** How long after an hour ends its judging may still be on the way. */
const JUDGING_WINDOW_MS = 24 * 60 * 60 * 1000;

/**
 * Whether an ended hour is still waiting for its scores: an agent's decision the judges
 * haven't read yet (no move or reports verdict, or a cited passage with no facts), or no
 * riders-saved figure. An hour that ended more than a day ago is not waiting any more:
 * what is missing by then never came.
 */
export function scoresPending(hour: Hour, now: number): boolean {
  if (hour.state !== "ok" || hour.finished_at === null) return false;
  if (now - Date.parse(hour.finished_at) > JUDGING_WINDOW_MS) return false;
  if (hour.day_saves_so_far === null) return true;
  return hour.stations.some(({ decision }) => {
    if (decision?.source !== "agent") return false;
    return (
      decision.move_verdict === null ||
      decision.reports_verdict === null ||
      decision.reason.some((passage) => passage.citations.length > 0 && passage.facts === null)
    );
  });
}

/**
 * How often to read an hour again: every 10 seconds while the agent works on it, every 30
 * while its scores are on the way, and never once it is complete.
 */
export function rereadEvery(hour: Hour | undefined): number | false {
  if (hour?.state === "running") return 10_000;
  if (hour && scoresPending(hour, Date.now())) return 30_000;
  return false;
}
