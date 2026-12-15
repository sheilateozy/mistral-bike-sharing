import { useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  getHour,
  type Hour,
  type RunSet,
  type Source,
  type SourceName,
  type Station,
} from "../api.ts";
import { addHours, dayInParis, hoursBetween, timeInParis } from "../time.ts";
import { setView } from "../url.ts";
import { HourStepper } from "./HourStepper.tsx";
import { ParisMap } from "./ParisMap.tsx";
import { isBuiltExample } from "./runSets.ts";
import { DayTotal } from "./Score.tsx";
import { Failure, Loading } from "./States.tsx";
import { StationCard } from "./StationCard.tsx";
import { hasScore } from "./scores.ts";
import { DevControls } from "./TopBar.tsx";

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

/** Left and right arrow keys step one hour, while no trace is open over the page. */
function useHourKeys(runSet: RunSet, clock: string | null, traceOpen: boolean) {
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
}

/**
 * When the hour changes, each card that stays slides from its old place to its new one
 * and a new card fades in, so the eye can follow a station between hours. Places are
 * measured against the stage, so scrolling between hours doesn't count as movement.
 * Off when the reader asks for reduced motion.
 */
function useGlide(stage: React.RefObject<HTMLDivElement | null>, clock: string | undefined) {
  const places = useRef(new Map<string, number>());
  const lastClock = useRef(clock);
  useLayoutEffect(() => {
    const element = stage.current;
    if (!element) return;
    const top = element.getBoundingClientRect().top;
    const now = new Map<string, number>();
    for (const card of element.querySelectorAll<HTMLElement>(".card")) {
      now.set(card.dataset.station ?? "", card.getBoundingClientRect().top - top);
    }
    const moved = lastClock.current !== clock;
    if (moved && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      for (const card of element.querySelectorAll<HTMLElement>(".card")) {
        const was = places.current.get(card.dataset.station ?? "");
        const is = now.get(card.dataset.station ?? "") ?? 0;
        if (was === undefined) {
          card.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 320, easing: "ease-out" });
        } else if (was !== is) {
          card.animate([{ transform: `translateY(${was - is}px)` }, { transform: "none" }], {
            duration: 280,
            easing: "cubic-bezier(.2,.7,.2,1)",
          });
        }
      }
    }
    places.current = now;
    lastClock.current = clock;
  });
}

/** One hour of one run set: the headline, the map with its station slots, and the arrows. */
export function HourView({
  sources,
  current,
  sets,
  runSet,
  clock,
  stations,
  traceOpen,
}: {
  sources: Source[];
  current: Source;
  sets: RunSet[];
  runSet: RunSet;
  clock: string | null;
  stations: Station[];
  traceOpen: boolean;
}) {
  const source: SourceName = current.name;
  const hour = useQuery({
    queryKey: ["hour", source, runSet.run_kind, runSet.label, clock],
    queryFn: () => getHour(source, clock ?? "", runSet.label),
    enabled: clock !== null,
    // While the next hour loads, keep the last one on screen, dimmed, but only from the
    // same run set: another set's hour must never show under this set.
    placeholderData: (previous) =>
      previous && previous.run_kind === runSet.run_kind && previous.label === runSet.label
        ? previous
        : undefined,
    // While the agent is still working on the hour, look again every 10 seconds; stop
    // once the hour has ended.
    refetchInterval: (query) => (query.state.data?.state === "running" ? 10_000 : false),
  });
  const [hot, setHot] = useState<number | null>(null);
  const stage = useRef<HTMLDivElement>(null);
  useHourKeys(runSet, clock, traceOpen);
  useGlide(stage, hour.data?.clock);

  const controls = <DevControls sources={sources} current={current} sets={sets} runSet={runSet} />;
  if (clock === null) {
    return (
      <main>
        <header className="headline">
          <h1>No live hours yet</h1>
          {controls}
        </header>
        <div className="state-box" role="status">
          <p>
            The hourly job hasn't saved a live hour in this database yet. Each hour shows here once
            it's saved, and a missed hour shows as missed.
          </p>
        </div>
      </main>
    );
  }

  const data = hour.data;
  // The headline names the hour on screen, which is the one asked for once it has loaded.
  const shown = data?.clock ?? clock;
  const byId = new Map((data?.stations ?? []).map((s) => [s.station_id, s]));
  const { left, right } = layout(stations);

  const column = (list: Station[], side: string) => (
    <ul className="slots" aria-label={`Stations ${side}`}>
      {list.map((place) => {
        // A station with nothing to do this hour shows nothing here; its dot stays on the map.
        const station = byId.get(place.station_id);
        if (!station || station.display !== "card" || !data) return null;
        return (
          <li key={place.station_id}>
            <StationCard
              station={station}
              place={place}
              clock={data.clock}
              hourState={data.state}
              hot={hot === place.station_id}
              onHot={setHot}
            />
          </li>
        );
      })}
    </ul>
  );

  return (
    <main>
      <section className="headline" aria-label="This hour">
        <h1>
          {dayInParis(shown)}, {timeInParis(shown)}
        </h1>
        {controls}
      </section>
      <div className="hour-bar">
        <HourStepper runSet={runSet} clock={clock} />
      </div>
      <HourNotice hour={data} builtExample={isBuiltExample(runSet)} />
      {hour.isError && <Failure error={hour.error} />}
      {hour.isPending && <Loading what="Reading this hour" />}
      {data && (
        <div
          className="stage"
          ref={stage}
          aria-busy={hour.isPlaceholderData}
          // An hour with no score on any card yet gives the score column back to the text.
          data-scored={data.stations.some((s) => s.display === "card" && hasScore(s.score))}
        >
          {column(left, "west of the centre")}
          <div className="middle">
            <DayTotal saves={data.day_saves_so_far} />
            <ParisMap stations={stations} hour={byId} hot={hot} onHot={setHot} />
          </div>
          {column(right, "east of the centre")}
        </div>
      )}
    </main>
  );
}

/** The hour's notice on its own line: missed, running, empty or a built example, said plainly. */
function HourNotice({ hour, builtExample }: { hour: Hour | undefined; builtExample: boolean }) {
  let text = "";
  let tone = "";
  if (builtExample) {
    text = "One fault was planted in this hour's data, and the forecast was not recomputed.";
  } else if (hour?.state === "missed") {
    text = `Missed: ${hour.why ?? "the job couldn't do this hour."} Nothing was filled in later.`;
    tone = "alert";
  } else if (hour?.state === "running") {
    text = "The agent is still working on this hour";
  } else if (hour?.state === "no_record") {
    text =
      hour.run_kind === "live"
        ? "The job saved nothing for this hour."
        : "These runs didn't cover this hour.";
  } else if (hour && !hour.stations.some((s) => s.display === "card")) {
    text = "Nothing to do this hour.";
  }
  return (
    <p className="hour-notice" data-tone={tone}>
      {text}
    </p>
  );
}
