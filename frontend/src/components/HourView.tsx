import { useQueries, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  getHour,
  type Hour,
  type RunSet,
  type Source,
  type SourceName,
  type Station,
} from "../api.ts";
import { addHours, dateInParis, dayInParis, hoursBetween, timeInParis } from "../time.ts";
import { setView } from "../url.ts";
import { HourStepper } from "./HourStepper.tsx";
import { ParisMap } from "./ParisMap.tsx";
import { rereadEvery, scoresPending } from "./pending.ts";
import { isBuiltExample } from "./runSets.ts";
import { Failure, Loading } from "./States.tsx";
import { DevControls, ViewLinks } from "./TopBar.tsx";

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
 * The stations that get a card at any hour of the Paris day around `clock`, each with the
 * most reports any of its cards carries that day, so each can have one home on the map all
 * day, sized for its tallest card. Null until every saved hour of the day has loaded.
 * Hours still running or waiting for scores are read again, like the hour on screen.
 */
function useDayCards(
  source: SourceName,
  runSet: RunSet,
  clock: string | null,
): { day: string; ids: Map<number, number> | null } {
  const day = clock === null ? "" : dateInParis(clock);
  const clocks = runSet.hours
    .filter((mark) => mark.state !== "missed" && dateInParis(mark.clock) === day)
    .map((mark) => mark.clock);
  const hours = useQueries({
    queries: clocks.map((at) => ({
      queryKey: ["hour", source, runSet.run_kind, runSet.label, at],
      queryFn: () => getHour(source, at, runSet.label),
      refetchInterval: (query: { state: { data?: Hour } }) => rereadEvery(query.state.data),
    })),
  });
  const key = `${source}|${runSet.run_kind}|${runSet.label ?? ""}|${day}`;
  if (hours.some((one) => one.isPending)) return { day: key, ids: null };
  const ids = new Map<number, number>();
  for (const one of hours) {
    for (const station of one.data?.stations ?? []) {
      if (station.display !== "card") continue;
      const reports = station.decision?.reports.length ?? 0;
      ids.set(station.station_id, Math.max(reports, ids.get(station.station_id) ?? 0));
    }
  }
  return { day: key, ids };
}

/** The time now, read again every minute, so a day-old hour stops waiting on its own. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

/** One hour of one run set: the headline with its arrows, and the map with its cards. */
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
    // While the agent is still working on the hour, or its scores are still on the way,
    // look again; stop once it is complete.
    refetchInterval: (query) => rereadEvery(query.state.data),
  });
  const now = useNow();
  const [hot, setHot] = useState<number | null>(null);
  useHourKeys(runSet, clock, traceOpen);
  // The day of the hour on screen, which may still be the last one while the next loads.
  const dayCards = useDayCards(source, runSet, hour.data?.clock ?? clock);

  const controls = (
    <div className="topline">
      <ViewLinks page="hours" />
      <DevControls sources={sources} current={current} sets={sets} runSet={runSet} />
    </div>
  );
  if (clock === null) {
    return (
      <main>
        {controls}
        <header className="headline">
          <h1>No live hours yet</h1>
        </header>
        <div className="state-box" role="status">
          <p>
            The hourly job hasn't saved a live hour yet. Each hour shows here once it's saved, and a
            missed hour shows as missed.
          </p>
        </div>
      </main>
    );
  }

  const data = hour.data;
  // The headline names the hour on screen, which is the one asked for once it has loaded.
  const shown = data?.clock ?? clock;

  return (
    <main className="hour-main">
      {controls}
      <section className="headline" aria-label="This hour">
        <div className="headline-title">
          <h1>
            {dayInParis(shown)}, {timeInParis(shown)}
          </h1>
          {data && !hour.isPlaceholderData && scoresPending(data, now) && (
            <p className="scores-pending">Evaluation scores pending</p>
          )}
        </div>
        <HourStepper runSet={runSet} clock={clock} />
      </section>
      {hour.isError && <Failure error={hour.error} />}
      {hour.isPending && <Loading what="Reading this hour" />}
      {data && (
        <ParisMap
          stations={stations}
          hour={data}
          day={dayCards.day}
          dayCards={dayCards.ids}
          busy={hour.isPlaceholderData}
          notice={<HourNotice hour={data} builtExample={isBuiltExample(runSet)} />}
          hot={hot}
          onHot={setHot}
        />
      )}
    </main>
  );
}

/** The hour's notice, a pill at the map's top centre: missed, running, empty or a built example. */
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
