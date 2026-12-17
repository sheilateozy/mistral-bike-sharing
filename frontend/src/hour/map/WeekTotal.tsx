import { wholeRiders } from "../../common/wholeRiders.ts";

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

/** The week's running total above the map, "Saves / 38 / riders so far"; the space stays when unscored. */
export function WeekTotal({ saves: exact }: { saves: number | null }) {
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
