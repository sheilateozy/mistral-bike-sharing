/** Plain-English wording of a decision's score, shared by the card, the fold and the trace. */
import type { CardScore } from "../api.ts";
import { timeInParis } from "../time.ts";

/** What really happened at the station in the window: "Ran empty at 11:15", or nothing. */
export function outcomeText(score: CardScore): string | null {
  if (score.outcome === null || score.outcome_at === null) return null;
  return `Ran ${score.outcome} at ${timeInParis(score.outcome_at)}`;
}

/**
 * Riders as the page shows them: whole, rounded half away from zero, so -2.5 and 2.5
 * show as the same 3. The scores themselves may hold fractions.
 */
export function wholeRiders(saves: number): number {
  return Math.sign(saves) * Math.round(Math.abs(saves)) || 0;
}

/** True when a score has something to say: trouble came, or the move changes things. */
export function hasScore(score: CardScore | null | undefined): score is CardScore {
  return Boolean(score && (wholeRiders(score.saves) !== 0 || score.outcome !== null));
}
