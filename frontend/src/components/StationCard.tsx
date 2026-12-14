import { useState } from "react";
import type { HourState, Station, StationHour } from "../api.ts";
import { setView } from "../url.ts";
import { markOf, moveOf, moveText, moveTone, whyRun } from "./moves.ts";
import { Passages } from "./Passages.tsx";

/**
 * The agent's limits: a move's reason is at most 60 words, a report's at most 80. Text
 * within them is shown whole; only longer text (from runs before the limits) folds
 * behind "Show more".
 */
const MOVE_WORDS = 60;
const REPORT_WORDS = 80;

function words(passages: { text: string }[]): number {
  return passages
    .map((passage) => passage.text)
    .join("")
    .split(/\s+/)
    .filter(Boolean).length;
}

/**
 * The mark a station wears on its card and on the map, so the eye links the two:
 * its rank on code's list as a number, or "!" when an anomaly alone brought it
 * here. Its colour is the move's.
 */
export function Marker({ station }: { station: StationHour }) {
  const mark = markOf(station);
  return (
    <span
      className="marker"
      data-tone={moveTone(moveOf(station))}
      data-anomaly={mark === "!"}
      aria-hidden="true"
    >
      {mark}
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
  const longReason = words(decision?.reason ?? []) > MOVE_WORDS;
  const longReport = (decision?.reports ?? []).map((report) => words(report.reason) > REPORT_WORDS);
  const long = longReason || longReport.some(Boolean);
  const why = whyRun(station);
  // A card holding a report is marked by its name, so it can be found without opening it.
  const firstReport = decision?.reports[0];
  const reportCount = decision?.reports.length ?? 0;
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
        {firstReport && (
          <span className="report-mark" data-action={String(firstReport.kind.needs_action)}>
            {firstReport.kind.title}
            {reportCount > 1 && ` +${reportCount - 1}`}
          </span>
        )}
        {why && <span className="why">{why}</span>}
        {runId && (
          <button
            type="button"
            className="open-trace"
            onClick={() => setView({ run: runId, step: null, cite: null })}
          >
            View<span className="visually-hidden"> the trace of {place.name}</span>
          </button>
        )}
      </header>
      {move && (
        <p className="move" data-tone={moveTone(move)} data-pending={!decision}>
          {moveText(move, clock)}
          {!decision && (
            <span className="pending">
              {hourState === "running" ? "pending" : "no answer saved"}
            </span>
          )}
        </p>
      )}
      {decision && decision.reason.length > 0 && (
        <p className="reason" data-long={longReason}>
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
                <p className="report-reason" data-long={longReport[index]}>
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
