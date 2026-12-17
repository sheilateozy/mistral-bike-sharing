import { type MouseEvent, useLayoutEffect, useRef, useState } from "react";
import { MissedReport, SoundMark, WithMark } from "../../common/Marks.tsx";
import { markOf, moveOf, moveText, moveTone } from "../../common/moves.ts";
import { Passages } from "../../common/Passages.tsx";
import type { HourState, Station, StationHour } from "../../lib/api.ts";
import { setView } from "../../lib/url.ts";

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
 * A station with something for the operator to read this hour, floating beside its dot:
 * the move, two lines of the agent's reason and each report's chip and action. Opened,
 * it shows the whole reason and each report's own reason.
 * Only the agent's own words describe the problem.
 */
export function StationCard({
  station,
  place,
  clock,
  hourState,
  hot,
  onHot,
  open,
  onPress,
}: {
  station: StationHour;
  place: Station;
  clock: string;
  hourState: HourState;
  hot: boolean;
  onHot: (id: number | null) => void;
  open: boolean;
  /** A press on the card or its "Show more" button, saying whether it has more to show. */
  onPress: (canOpen: boolean) => void;
}) {
  const [cut, setCut] = useState(false);
  const card = useRef<HTMLElement>(null);
  const decision = station.decision;
  const runId = decision?.agent_run_id ?? null;
  const move = moveOf(station);
  // A closed card shows two lines of the reason and each report's chip and action; it has
  // more to show when the reason runs longer or a report has its own reason.
  const more = cut || open || Boolean(decision?.reports.some((report) => report.reason.length));

  /**
   * A click anywhere on a card is a press: "Show more" or "Show less", or bringing a
   * covered card to the front. A link or button keeps its own action and a click that
   * ends a text selection selects. Keyboard readers use "Show more".
   */
  const toggle = (event: MouseEvent<HTMLElement>) => {
    const target = event.target;
    if (target instanceof Element && target.closest("a, button, input, select, textarea")) {
      return;
    }
    if (window.getSelection()?.toString()) return;
    onPress(more);
  };

  // Whether the closed reason is cut short: measured after each render of a closed card.
  useLayoutEffect(() => {
    const reason = card.current?.querySelector<HTMLElement>(".reason");
    if (open) return;
    setCut(reason ? reason.scrollHeight > reason.clientHeight + 1 : false);
  });

  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: a shortcut for mice; "Show more" is the keyboard's way
    // biome-ignore lint/a11y/noStaticElementInteractions: the click only repeats the "Show more" button
    <article
      ref={card}
      className="card"
      aria-label={place.name}
      data-station={station.station_id}
      data-hot={hot}
      data-open={open}
      data-more={more}
      onClick={toggle}
      onMouseEnter={() => onHot(station.station_id)}
      onMouseLeave={() => onHot(null)}
      onFocus={() => onHot(station.station_id)}
      onBlur={() => onHot(null)}
    >
      <div className="card-main">
        <header className="card-head">
          <Marker station={station} />
          <h3>{place.name}</h3>
        </header>
        {move && (
          <p className="move" data-tone={moveTone(move)} data-pending={!decision}>
            <span className="move-text">
              {decision?.move_verdict ? (
                <WithMark
                  text={moveText(move, clock)}
                  mark={<SoundMark verdict={decision.move_verdict} what="Move" small />}
                />
              ) : (
                moveText(move, clock)
              )}
            </span>
            {!decision && (
              <span className="pending">
                {hourState === "running" ? "pending" : "no answer saved"}
              </span>
            )}
          </p>
        )}
        {decision?.source === "fallback" && (
          <p className="not-final">The agent's run stopped, so the proposed move stands.</p>
        )}
        {decision && decision.reason.length > 0 && (
          <p className="reason">
            <Passages passages={decision.reason} runId={runId} />
          </p>
        )}
        {decision?.reports_verdict &&
          !decision.reports_verdict.sound &&
          decision.reports.length === 0 && <MissedReport verdict={decision.reports_verdict} />}
        {decision && decision.reports.length > 0 && (
          <ul className="reports">
            {decision.reports.map((report, index) => (
              <li
                // biome-ignore lint/suspicious/noArrayIndexKey: reports keep the agent's order
                key={index}
                className="report"
                data-action={String(report.kind.needs_action)}
              >
                <p className="report-head">
                  {/* The label and the judge's badge just after it stay on one line. */}
                  <span className="report-label">
                    <span className="report-mark">{report.kind.title}</span>
                    {decision.reports_verdict && (
                      <SoundMark verdict={decision.reports_verdict} what="Report decision" small />
                    )}
                  </span>
                  {report.to_do && <span className="report-act">{report.to_do}</span>}
                </p>
                {report.reason.length > 0 && (
                  <p className="report-reason">
                    <Passages passages={report.reason} runId={runId} />
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
      <footer className="card-foot">
        {more && (
          <button type="button" className="more" onClick={() => onPress(true)}>
            {open ? "Show less" : "Show more"}
          </button>
        )}
        {runId && (
          <button
            type="button"
            className="open-trace"
            onClick={() => setView({ run: runId, step: null, cite: null })}
          >
            View trace<span className="visually-hidden"> of {place.name}</span>
          </button>
        )}
      </footer>
    </article>
  );
}
