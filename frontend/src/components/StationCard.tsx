import type { HourState, Station, StationHour } from "../api.ts";
import { setView } from "../url.ts";
import { moveText, moveTone, whyRun } from "./moves.ts";
import { Passages } from "./Passages.tsx";

/**
 * A station with something to read this hour, for the operator: the move, why, and what
 * to do about each report. Whether the agent kept or changed code's move is for the
 * engineer, so it shows only in the trace.
 */
export function StationCard({
  station,
  place,
  letter,
  hourState,
}: {
  station: StationHour;
  place: Station;
  letter: string;
  hourState: HourState;
}) {
  const decision = station.decision;
  const runId = decision?.agent_run_id ?? null;
  const open = () => {
    if (runId) setView({ run: runId, step: null, cite: null });
  };
  const move = decision?.move ?? station.proposal?.move;
  return (
    <article className="card" aria-label={place.name} data-station={station.station_id}>
      <div>
        <h3>
          <span className="slot-letter">{letter}</span>
          {place.name}
        </h3>
        <div className="why">{whyRun(station)}</div>
      </div>
      {move && (
        <p className="move" data-tone={moveTone(move)}>
          {moveText(move)}
        </p>
      )}
      {!decision && (
        <p className="verdict">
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
              <div className="does">Operator: {report.kind.operator_does}</div>
            </li>
          ))}
        </ul>
      )}
      {runId && (
        <button type="button" className="open-trace" onClick={open}>
          Open trace<span className="visually-hidden"> of {place.name}</span>
        </button>
      )}
    </article>
  );
}

/** A station with no card this hour: a quiet line that keeps its place. */
export function QuietSlot({
  station,
  place,
  letter,
}: {
  station: StationHour | undefined;
  place: Station;
  letter: string;
}) {
  let line = "No run this hour";
  if (station?.display === "checked") line = "Anomaly checked, nothing to act on";
  else if (station?.anomaly?.outcome === "held_back") line = "Anomaly held back as a repeat";
  return (
    <div className="slot-quiet" data-station={place.station_id}>
      <h3 className="name">
        <span className="slot-letter">{letter}</span>
        {place.name}
      </h3>
      <span>{line}</span>
    </div>
  );
}
