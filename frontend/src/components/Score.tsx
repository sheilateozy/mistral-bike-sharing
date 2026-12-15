import type { CardScore } from "../api.ts";
import { outcomeText, wholeRiders } from "./scores.ts";

type Sign = "pos" | "neg" | "zero";

function signOf(n: number): Sign {
  if (n > 0) return "pos";
  return n < 0 ? "neg" : "zero";
}

/** "Saves" or, when the move makes things worse, "Costs": never a minus sign. */
function verb(n: number): string {
  return n < 0 ? "Costs" : "Saves";
}

function riders(n: number): string {
  return Math.abs(n) === 1 ? "rider" : "riders";
}

function magnitude(n: number): string {
  return Math.abs(n).toLocaleString("en-GB");
}

/**
 * A decision's score: "Saves / 6 / riders", then what really happened. It says what the
 * move would save, never what it saved, because no truck ran it. A move that makes
 * things worse reads "Costs 2 riders" in the alert colour.
 */
export function ScoreBlock({ score }: { score: CardScore }) {
  const outcome = outcomeText(score);
  const saves = wholeRiders(score.saves);
  return (
    <div className="score" data-sign={signOf(saves)}>
      <span className="pre">{verb(saves)}</span>
      <span className="n">{magnitude(saves)}</span>
      <span className="lbl">{riders(saves)}</span>
      {/* The line under the number is only ever the real trouble. */}
      {outcome && (
        <span className="what">
          {outcome.replace(/ at \d\d:\d\d$/, "")} <span>{outcome.match(/at \d\d:\d\d$/)?.[0]}</span>
        </span>
      )}
    </div>
  );
}

/** The day's running total above the map, "Saves / 38 / riders so far"; the space stays when unscored. */
export function DayTotal({ saves: exact }: { saves: number | null }) {
  const saves = exact === null ? null : wholeRiders(exact);
  return (
    <div className="day-total">
      {saves !== null && (
        <p data-sign={signOf(saves)}>
          <span className="w">{verb(saves)}</span>
          <span className="n">{magnitude(saves)}</span>
          <span className="w">{riders(saves)} so far</span>
        </p>
      )}
    </div>
  );
}
