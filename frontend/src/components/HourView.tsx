import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { getHour, type Hour, type RunSet, type SourceName, type Station } from "../api.ts";
import { addHours, dayInParis, hoursBetween, timeInParis } from "../time.ts";
import { setView } from "../url.ts";
import { HourStepper } from "./HourStepper.tsx";
import { ParisMap } from "./ParisMap.tsx";
import { Failure, Loading } from "./States.tsx";
import { QuietSlot, StationCard } from "./StationCard.tsx";

const LETTERS = "ABCDEFGHIJ";

/**
 * Each station's fixed place: west of the middle on the left, east on the right,
 * north to south in each column. It depends only on where the stations are, so a
 * station keeps its spot from hour to hour.
 */
function layout(stations: Station[]): { left: Station[]; right: Station[] } {
  const byWest = [...stations].sort((a, b) => a.longitude - b.longitude);
  const half = Math.ceil(byWest.length / 2);
  const northFirst = (list: Station[]) => list.sort((a, b) => b.latitude - a.latitude);
  return { left: northFirst(byWest.slice(0, half)), right: northFirst(byWest.slice(half)) };
}

/**
 * Thin dotted lines from each card to its station's dot, drawn straight into the SVG
 * the hook hands back. They are redrawn when the hour changes, because the cards move.
 */
function useLeaders(stage: React.RefObject<HTMLDivElement | null>, hour: Hour | undefined) {
  const lines = useRef<SVGSVGElement>(null);
  // biome-ignore lint/correctness/useExhaustiveDependencies: a new hour changes the cards, so the lines must be redrawn
  useLayoutEffect(() => {
    const box = stage.current;
    const svg = lines.current;
    if (!box || !svg) return;
    const draw = () => {
      const origin = box.getBoundingClientRect();
      const paths: string[] = [];
      for (const card of box.querySelectorAll<HTMLElement>(".card[data-station]")) {
        const id = card.dataset.station;
        const dot = box.querySelector(`.dot[data-station="${id}"] .rim`);
        if (!dot) continue;
        const c = card.getBoundingClientRect();
        const d = dot.getBoundingClientRect();
        const dotX = d.left + d.width / 2 - origin.left;
        const dotY = d.top + d.height / 2 - origin.top;
        const fromLeft = c.right < d.left;
        const cardX = (fromLeft ? c.right : c.left) - origin.left;
        const cardY = c.top + Math.min(28, c.height / 2) - origin.top;
        const bend = cardX + (fromLeft ? 18 : -18);
        paths.push(`M${cardX},${cardY} H${bend} L${dotX},${dotY}`);
      }
      svg.innerHTML = paths.map((d) => `<path d="${d}"/>`).join("");
    };
    draw();
    const observer = new ResizeObserver(draw);
    observer.observe(box);
    window.addEventListener("scroll", draw, { passive: true });
    return () => {
      observer.disconnect();
      window.removeEventListener("scroll", draw);
    };
  }, [stage, hour]);
  return lines;
}

/** One hour of one run set: the headline, the map with its station slots, and the arrows. */
export function HourView({
  source,
  sets,
  runSet,
  clock,
  stations,
  traceOpen,
}: {
  source: SourceName;
  sets: RunSet[];
  runSet: RunSet;
  clock: string | null;
  stations: Station[];
  traceOpen: boolean;
}) {
  const hour = useQuery({
    queryKey: ["hour", source, runSet.run_kind, runSet.label, clock],
    queryFn: () => getHour(source, clock ?? "", runSet.label),
    enabled: clock !== null,
    placeholderData: keepPreviousData,
  });
  const stage = useRef<HTMLDivElement>(null);
  const [showChecked, setShowChecked] = useState(false);
  const lines = useLeaders(stage, hour.data);

  useEffect(() => {
    if (clock === null || traceOpen) return;
    const first = runSet.first_clock;
    const last = runSet.last_clock;
    const onKey = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLSelectElement || event.target instanceof HTMLInputElement) {
        return;
      }
      if (event.key === "ArrowLeft" && first && hoursBetween(first, clock) > 0) {
        setView({ hour: addHours(clock, -1) });
      }
      if (event.key === "ArrowRight" && last && hoursBetween(clock, last) > 0) {
        setView({ hour: addHours(clock, 1) });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [clock, runSet, traceOpen]);

  if (clock === null) {
    return (
      <>
        <SetLine sets={sets} runSet={runSet} />
        <div className="state-box" role="status">
          <h2>No live hours yet</h2>
          <p>
            The hourly job hasn't saved a live hour in this database. The live week runs from 12 to
            18 December; each hour shows here once it's saved, and a missed hour shows as missed.
          </p>
        </div>
      </>
    );
  }

  const data = hour.data;
  const byId = new Map((data?.stations ?? []).map((s) => [s.station_id, s]));
  const { left, right } = layout(stations);
  const letters = new Map([...left, ...right].map((s, i) => [s.station_id, LETTERS[i] ?? ""]));
  const checked = (data?.stations ?? []).filter((s) => s.display === "checked");
  const names = new Map(stations.map((s) => [s.station_id, s.name]));

  const column = (list: Station[], side: string) => (
    <ul className="slots" aria-label={`Stations ${side}`}>
      {list.map((place) => {
        const station = byId.get(place.station_id);
        const letter = letters.get(place.station_id) ?? "";
        return (
          <li key={place.station_id}>
            {station && station.display === "card" && data ? (
              <StationCard station={station} place={place} letter={letter} hourState={data.state} />
            ) : (
              <QuietSlot station={station} place={place} letter={letter} />
            )}
          </li>
        );
      })}
    </ul>
  );

  return (
    <main>
      <section className="headline" aria-live="polite">
        <h1>
          {dayInParis(clock)}, {timeInParis(clock)} in Paris
        </h1>
        <SetLine sets={sets} runSet={runSet} />
        {data && <HourNotice hour={data} />}
        {checked.length > 0 && (
          <div>
            <button
              type="button"
              className="checked-toggle"
              aria-expanded={showChecked}
              onClick={() => setShowChecked((open) => !open)}
            >
              {checked.length === 1 ? "1 anomaly" : `${checked.length} anomalies`} checked, nothing
              to act on
            </button>
            {showChecked && (
              <ul className="checked-list">
                {checked.map((station) => (
                  <li key={station.station_id}>
                    <button
                      type="button"
                      onClick={() =>
                        station.decision?.agent_run_id &&
                        setView({ run: station.decision.agent_run_id, step: null, cite: null })
                      }
                    >
                      {names.get(station.station_id)}
                    </button>
                    : {station.anomaly?.kind} anomaly,{" "}
                    {station.decision?.reports[0]?.kind.title.toLowerCase() ?? "no report"}.
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </section>
      {hour.isError && <Failure error={hour.error} />}
      {hour.isPending && <Loading what="Reading this hour" />}
      {data && (
        <div className="stage" ref={stage} aria-busy={hour.isPlaceholderData}>
          <svg className="leaders" ref={lines} aria-hidden="true" />
          {column(left, "west of the centre")}
          <ParisMap stations={stations} hour={byId} letters={letters} />
          {column(right, "east of the centre")}
        </div>
      )}
      <HourStepper runSet={runSet} clock={clock} />
    </main>
  );
}

/** Live or replay, said every time, then the list of run sets, the one run most recently first. */
function SetLine({ sets, runSet }: { sets: RunSet[]; runSet: RunSet }) {
  const value = runSet.run_kind === "live" ? "live" : `replay:${runSet.label}`;
  return (
    <div className="kind-line">
      {runSet.run_kind === "replay" ? (
        <span className="tag tag-replay">Replay</span>
      ) : (
        <span className="tag tag-live">Live</span>
      )}
      <select
        className="picker"
        aria-label="Runs to show"
        value={value}
        onChange={(event) => {
          const chosen = event.target.value;
          const replay = chosen.startsWith("replay:");
          setView({
            set: replay ? "replay" : "live",
            label: replay ? chosen.slice("replay:".length) : null,
            hour: null,
            run: null,
            step: null,
            cite: null,
          });
        }}
      >
        {sets.map((set) => (
          <option
            key={set.label ?? "live"}
            value={set.run_kind === "live" ? "live" : `replay:${set.label}`}
          >
            {set.run_kind === "live"
              ? `Live hourly runs (${hoursWord(set.hours.length)})`
              : `Replay ${set.label} (${hoursWord(set.hours.length)})`}
          </option>
        ))}
      </select>
    </div>
  );
}

function hoursWord(count: number): string {
  return count === 1 ? "1 hour" : `${count} hours`;
}

/** A missed, running or empty hour, said plainly; nothing is filled in. */
function HourNotice({ hour }: { hour: Hour }) {
  if (hour.state === "missed") {
    return (
      <p className="notice">
        <span className="tag tag-alert">Missed</span> {hour.why ?? "The job couldn't do this hour."}{" "}
        Nothing was filled in later.
      </p>
    );
  }
  if (hour.state === "running") {
    return (
      <p className="notice notice-quiet">
        This hour was still running when the page read it. Stations whose runs finished show their
        answers.
      </p>
    );
  }
  if (hour.state === "no_record") {
    return (
      <p className="notice notice-quiet">
        {hour.run_kind === "live"
          ? "The job saved nothing for this hour: no row, not even a missed one."
          : "This replay didn't cover this hour."}
      </p>
    );
  }
  return null;
}
