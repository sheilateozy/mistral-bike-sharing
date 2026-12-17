import type { Step, Steps } from "../common/week.ts";
import type { HourState, RunSet } from "../lib/api.ts";
import { addHours, dateInParis, timeInParis } from "../lib/time.ts";
import { setView } from "../lib/url.ts";

/** What an hour's stop says on hover. */
const STATE_WORDS: Record<HourState | "none", string> = {
  ok: "the agent ran",
  missed: "missed",
  running: "still running",
  no_record: "nothing saved",
  none: "no run",
};

/**
 * Back and next arrows, one hour a press, with the Paris day drawn as a row of stops:
 * hours with runs filled, missed hours in the alert colour, the rest faint. It sits
 * in the page, under the headline, so it never covers a card.
 */
export function HourStepper({
  runSet,
  steps,
  clock,
}: {
  runSet: RunSet;
  steps: Steps;
  clock: string;
}) {
  // The arrows run on across midnight into the next day with runs, so they stop only at
  // the week's first and last hours with runs. A new day opens its own set.
  const go = (to: Step) =>
    setView({ ...(to.newDay ? { label: null } : {}), hour: to.hour, run: null, step: null });

  // Keyed by instant, not by text, so "…Z" and "…+00:00" name the same hour.
  const states = new Map(runSet.hours.map((mark) => [Date.parse(mark.clock), mark.state]));
  const day = dateInParis(clock);
  // The day's stops: walk back from this clock to the first hour of its Paris day.
  let start = clock;
  while (dateInParis(addHours(start, -1)) === day) start = addHours(start, -1);
  const stops: { clock: string; state: HourState | "none" }[] = [];
  for (let at = start; dateInParis(at) === day; at = addHours(at, 1)) {
    stops.push({ clock: at, state: states.get(Date.parse(at)) ?? "none" });
  }
  const inRange = steps.inWeek;

  return (
    <nav className="stepper" aria-label="Hours">
      <button
        type="button"
        className="arrow"
        aria-label="Previous hour"
        disabled={!steps.back}
        onClick={() => steps.back && go(steps.back)}
      >
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
          <path d="M9 2 4 7l5 5" fill="none" stroke="currentColor" strokeWidth="1.8" />
        </svg>
      </button>
      <span className="route-end" aria-hidden="true">
        {stops[0] ? timeInParis(stops[0].clock) : ""}
      </span>
      <div className="route">
        {stops.map((stop) => {
          const label = `${timeInParis(stop.clock)}, ${STATE_WORDS[stop.state]}`;
          return (
            <button
              key={stop.clock}
              type="button"
              className="stop"
              data-state={stop.state}
              data-label={label}
              disabled={!inRange(stop.clock)}
              aria-label={label}
              aria-current={stop.clock === clock}
              onClick={() => setView({ hour: stop.clock, run: null, step: null })}
            />
          );
        })}
      </div>
      <span className="route-end" aria-hidden="true">
        {stops.at(-1) ? timeInParis(stops.at(-1)?.clock ?? "") : ""}
      </span>
      <button
        type="button"
        className="arrow"
        aria-label="Next hour"
        disabled={!steps.next}
        onClick={() => steps.next && go(steps.next)}
      >
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
          <path d="m5 2 5 5-5 5" fill="none" stroke="currentColor" strokeWidth="1.8" />
        </svg>
      </button>
    </nav>
  );
}
