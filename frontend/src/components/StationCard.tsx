import { type MouseEvent, useLayoutEffect, useRef, useState } from "react";
import type { HourState, Station, StationHour } from "../api.ts";
import { setView } from "../url.ts";
import { markOf, moveOf, moveText, moveTone } from "./moves.ts";
import { Passages } from "./Passages.tsx";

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

/** Undo every cut `fit` made, so the card can be measured whole. */
function unclamp(texts: HTMLElement[]) {
  for (const text of texts) {
    text.style.display = "";
    text.style.webkitLineClamp = "";
    text.style.webkitBoxOrient = "";
    text.style.overflow = "";
  }
}

/**
 * Fit a card's text column under its height cap: the agent's reason first, then each
 * report's reason, one line at a time and never below one line. If that is still too
 * tall, the reason goes whole and the reports stay, because they carry the action.
 * Returns whether anything was cut, so the card offers "Show more".
 */
function fit(main: HTMLElement): boolean {
  const texts = [...main.querySelectorAll<HTMLElement>(".reason, .report-reason")];
  unclamp(texts);
  const room = () => main.scrollHeight <= main.clientHeight + 1;
  if (room()) return false;
  for (const text of texts) {
    const lines = Math.round(
      text.getBoundingClientRect().height / Number.parseFloat(getComputedStyle(text).lineHeight),
    );
    text.style.display = "-webkit-box";
    text.style.webkitBoxOrient = "vertical";
    text.style.overflow = "hidden";
    for (let keep = lines; keep >= 1; keep--) {
      text.style.webkitLineClamp = String(keep);
      if (room()) return true;
    }
  }
  const reason = main.querySelector<HTMLElement>(".reason");
  if (reason && main.querySelector(".reports")) reason.style.display = "none";
  return true;
}

/**
 * A station with something to do this hour, for the operator: the move, the agent's
 * reason, each report in its own block, and, once scored, what the move would save.
 * Only the agent's own words describe the problem.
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
  const [open, setOpen] = useState(false);
  const [cut, setCut] = useState(false);
  const main = useRef<HTMLDivElement>(null);
  const decision = station.decision;
  const runId = decision?.agent_run_id ?? null;
  const move = moveOf(station);
  const more = cut || open;

  /**
   * A click anywhere on a card does what "Show more" or "Show less" does. A link or
   * button keeps its own action, a click that ends a text selection selects, and a
   * card with nothing more to show does nothing. Keyboard readers use "Show more".
   */
  const toggle = (event: MouseEvent<HTMLElement>) => {
    if (!more) return;
    const target = event.target;
    if (target instanceof Element && target.closest("a, button, input, select, textarea")) {
      return;
    }
    if (window.getSelection()?.toString()) return;
    setOpen(!open);
  };

  // Measure after every render and on resize: what fits depends on the window's width.
  // The "Show more" line itself counts against the cap, so it's on screen while measuring.
  useLayoutEffect(() => {
    const element = main.current;
    if (!element) return;
    const measure = () => {
      if (open) {
        unclamp([...element.querySelectorAll<HTMLElement>(".reason, .report-reason")]);
        return;
      }
      setCut(fit(element));
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  });

  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: a shortcut for mice; "Show more" is the keyboard's way
    // biome-ignore lint/a11y/noStaticElementInteractions: the click only repeats the "Show more" button
    <article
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
      <div className="card-main" ref={main}>
        <header className="card-head">
          <Marker station={station} />
          <h3>{place.name}</h3>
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
        {decision?.source === "fallback" && (
          <p className="not-final">
            Code's move: the agent's run stopped, so code's proposal stands.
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
                <p className="report-head">
                  <span className="report-mark">{report.kind.title}</span>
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
        {more && (
          <button type="button" className="more" onClick={() => setOpen(!open)}>
            {open ? "Show less" : "Show more"}
          </button>
        )}
      </div>
      <div className="card-foot">
        {runId && (
          <button
            type="button"
            className="open-trace"
            onClick={() => setView({ run: runId, step: null, cite: null })}
          >
            View trace<span className="visually-hidden"> of {place.name}</span>
          </button>
        )}
      </div>
    </article>
  );
}
