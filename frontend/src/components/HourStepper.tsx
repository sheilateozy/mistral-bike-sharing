import type { HourState, RunSet } from "../api.ts";
import { addHours, dateInParis, hoursBetween, timeInParis } from "../time.ts";
import { setView } from "../url.ts";
import { Wheel } from "./Wheel.tsx";

const STOP_WIDTH = 11;

/**
 * Back and next arrows, one hour a press, with the day drawn as a route: one stop
 * per hour of the Paris day, the current hour a wheel. Stops show each hour's state.
 */
export function HourStepper({ runSet, clock }: { runSet: RunSet; clock: string }) {
  const first = runSet.first_clock;
  const last = runSet.last_clock;
  const canBack = first !== null && hoursBetween(first, clock) > 0;
  const canNext = last !== null && hoursBetween(clock, last) > 0;
  const go = (hours: number) => setView({ hour: addHours(clock, hours), run: null, step: null });

  // Keyed by instant, not by text, so "…Z" and "…+00:00" name the same hour.
  const states = new Map(runSet.hours.map((mark) => [Date.parse(mark.clock), mark.state]));
  const day = dateInParis(clock);
  // The day's 24 stops: walk back from this clock to the first hour of its Paris day.
  let start = clock;
  while (dateInParis(addHours(start, -1)) === day) start = addHours(start, -1);
  const stops: { clock: string; state: HourState | "none" }[] = [];
  for (let at = start; dateInParis(at) === day; at = addHours(at, 1)) {
    stops.push({ clock: at, state: states.get(Date.parse(at)) ?? "none" });
  }
  const here = stops.findIndex((stop) => stop.clock === clock);
  const inRange = (at: string) =>
    first !== null && last !== null && hoursBetween(first, at) >= 0 && hoursBetween(at, last) >= 0;

  return (
    <nav className="stepper" aria-label="Hours">
      <button
        type="button"
        className="arrow"
        aria-label="Previous hour"
        disabled={!canBack}
        onClick={() => go(-1)}
      >
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
          <path d="M9 2 4 7l5 5" fill="none" stroke="currentColor" strokeWidth="1.8" />
        </svg>
      </button>
      <div className="route">
        {stops.map((stop) => (
          <button
            key={stop.clock}
            type="button"
            className="stop"
            data-state={stop.state}
            disabled={!inRange(stop.clock)}
            aria-label={`${timeInParis(stop.clock)}${stop.state === "none" ? "" : `, ${stop.state}`}`}
            aria-current={stop.clock === clock}
            onClick={() => setView({ hour: stop.clock, run: null, step: null })}
          />
        ))}
        <span className="wheel" style={{ left: here * STOP_WIDTH - 6.5 }} aria-hidden="true">
          <Wheel size={24} color="var(--add)" />
        </span>
      </div>
      <span className="stepper-time" aria-live="polite">
        {timeInParis(clock)}
      </span>
      <button
        type="button"
        className="arrow"
        aria-label="Next hour"
        disabled={!canNext}
        onClick={() => go(1)}
      >
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
          <path d="m5 2 5 5-5 5" fill="none" stroke="currentColor" strokeWidth="1.8" />
        </svg>
      </button>
    </nav>
  );
}
