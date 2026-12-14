import { useState } from "react";
import type { HourState, Station, StationHour } from "../api.ts";
import { setView } from "../url.ts";
import { moveOf, moveText, moveTone, whyRun } from "./moves.ts";
import { Passages } from "./Passages.tsx";

/**
 * Past about this many characters, a card folds its reason to three lines and each
 * report's reason to two, behind one "Show more", so an hour fits one laptop screen.
 */
const LONG_REASON = 300;
const LONG_REPORT = 220;

function length(passages: { text: string }[]): number {
  return passages.reduce((total, passage) => total + passage.text.length, 0);
}

/**
 * The mark a station wears on its card and on the map, so the eye links the two:
 * its rank on code's list as a number, or a ring when an anomaly alone brought it
 * here. Its colour is the move's.
 */
export function Marker({ station }: { station: StationHour }) {
  const rank = station.proposal?.rank;
  return (
    <span className="marker" data-tone={moveTone(moveOf(station))} aria-hidden="true">
      {rank ?? ""}
    </span>
  );
}

/**
 * A station with something to do this hour, for the operator: the move, why, and what
 * to do about each report. Whether the agent kept or changed code's move is for the
 * engineer, so it shows only in the trace.
 */
export function StationCard({
  station,
  place,
  clock,
  hourState,
  hot,
  onHot,
}: {
  station: StationHour;
  place: Station;
  clock: string;
  hourState: HourState;
  hot: boolean;
  onHot: (id: number | null) => void;
}) {
  const [more, setMore] = useState(false);
  const decision = station.decision;
  const runId = decision?.agent_run_id ?? null;
  const move = moveOf(station);
  const long =
    length(decision?.reason ?? []) > LONG_REASON ||
    (decision?.reports ?? []).some((report) => length(report.reason) > LONG_REPORT);
  const why = whyRun(station);
  return (
    <article
      className="card"
      aria-label={place.name}
      data-folded={long && !more}
      data-station={station.station_id}
      data-hot={hot}
      onMouseEnter={() => onHot(station.station_id)}
      onMouseLeave={() => onHot(null)}
      onFocus={() => onHot(station.station_id)}
      onBlur={() => onHot(null)}
    >
      <header className="card-head">
        <Marker station={station} />
        <h3>{place.name}</h3>
        {why && <span className="why">{why}</span>}
        {runId && (
          <button
            type="button"
            className="open-trace"
            onClick={() => setView({ run: runId, step: null, cite: null })}
          >
            Trace<span className="visually-hidden"> of {place.name}</span>
          </button>
        )}
      </header>
      {move && (
        <p className="move" data-tone={moveTone(move)}>
          {moveText(move, clock)}
        </p>
      )}
      {!decision && (
        <p className="not-final">
          {hourState === "running"
            ? "Not final: the agent is still working on this hour."
            : "Not final: no answer was saved for this hour."}
        </p>
      )}
      {decision && decision.reason.length > 0 && (
        <p className="reason">
          <Passages passages={decision.reason} runId={runId} />
        </p>
      )}
      {decision && decision.reports.length > 0 && (
        <ul className="reports">
          {decision.reports.map((report, index) => (
            <li
              // biome-ignore lint/suspicious/noArrayIndexKey: reports keep the agent's order
              key={index}
              className="report"
              data-action={String(report.kind.needs_action)}
            >
              <span className="kind">
                {report.kind.title}
                {report.faulty_bikes_count !== null && `, about ${report.faulty_bikes_count} bikes`}
              </span>
              {report.reason.length > 0 && (
                <p className="report-reason">
                  <Passages passages={report.reason} runId={runId} />
                </p>
              )}
              {report.kind.what_to_do && (
                <p className="todo">What to do: {report.kind.what_to_do}</p>
              )}
            </li>
          ))}
        </ul>
      )}
      {long && (
        <button type="button" className="more" onClick={() => setMore(!more)}>
          {more ? "Show less" : "Show more"}
        </button>
      )}
    </article>
  );
}

/** A station with nothing to do this hour: one quiet line that keeps its place. */
export function QuietSlot({ place, hot }: { place: Station; hot: boolean }) {
  return (
    <div className="slot-quiet" data-station={place.station_id} data-hot={hot}>
      <h3 className="name">{place.name}</h3>
      <span>Nothing needed this hour</span>
    </div>
  );
}
