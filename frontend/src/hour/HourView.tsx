import { useQueries, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { isBuiltExample } from "../common/runSets.ts";
import { Failure, Loading } from "../common/States.tsx";
import { DevControls, ViewLinks } from "../common/TopBar.tsx";
import { labelsOf, type Steps, type WeekDay } from "../common/week.ts";
import {
  getDaySaves,
  getHour,
  type Hour,
  type RunSet,
  type Source,
  type SourceName,
  type Station,
} from "../lib/api.ts";
import { dateInParis, dayInParis, timeInParis } from "../lib/time.ts";
import { setView } from "../lib/url.ts";
import { HourStepper } from "./HourStepper.tsx";
import { ParisMap } from "./map/ParisMap.tsx";
import { rereadEvery, scoresPending } from "./refreshTiming.ts";

/**
 * Left and right arrow keys step one hour, like the arrows, across into the next day with
 * runs, while no trace is open over the page.
 */
function useHourKeys(steps: Steps | null, traceOpen: boolean) {
  useEffect(() => {
    if (steps === null || traceOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLSelectElement || event.target instanceof HTMLInputElement) {
        return;
      }
      const to =
        event.key === "ArrowLeft" ? steps.back : event.key === "ArrowRight" ? steps.next : null;
      if (to) setView(to.newDay ? { label: null, hour: to.hour } : { hour: to.hour });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [steps, traceOpen]);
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

/**
 * Riders saved from the week's first day to the end of `hour`: the earlier days' totals,
 * then the day's own running total. So it never starts again at midnight, and the week's
 * last hour holds the same total as the Scores view. Null until both have loaded, and for
 * an hour with no score yet.
 */
function useSavedSoFar(source: SourceName, week: WeekDay[], hour: Hour | undefined): number | null {
  const labels = labelsOf(week);
  const days = useQuery({
    queryKey: ["day-saves", source, labels],
    queryFn: () => getDaySaves(source, labels),
    // A day's total comes once its last hour is scored.
    refetchInterval: 5 * 60_000,
  });
  if (!hour || hour.day_saves_so_far === null || !days.data) return null;
  const today = dateInParis(hour.clock);
  return days.data
    .filter((one) => one.paris_day < today)
    .reduce((sum, one) => sum + one.agent, hour.day_saves_so_far);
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
  week,
  steps,
  runSet,
  clock,
  stations,
  traceOpen,
}: {
  sources: Source[];
  current: Source;
  week: WeekDay[];
  steps: Steps | null;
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
    // same run set: another set's hour must never show under this set. Judged by the
    // query's set, not the hour's own run kind: a live-week hour can be a past replay.
    placeholderData: (previous, previousQuery) =>
      previous &&
      previousQuery?.queryKey[1] === source &&
      previousQuery.queryKey[2] === runSet.run_kind &&
      previousQuery.queryKey[3] === runSet.label
        ? previous
        : undefined,
    // While the agent is still working on the hour, or its scores are still on the way,
    // look again; stop once it is complete.
    refetchInterval: (query) => rereadEvery(query.state.data),
  });
  const saved = useSavedSoFar(source, week, hour.data);
  const now = useNow();
  const [hot, setHot] = useState<number | null>(null);
  useHourKeys(steps, traceOpen);
  // The day of the hour on screen, which may still be the last one while the next loads.
  const dayCards = useDayCards(source, runSet, hour.data?.clock ?? clock);

  const controls = (
    <div className="topline">
      <ViewLinks page="hours" />
      <DevControls
        sources={sources}
        current={current}
        runSet={runSet}
        week={week}
        clock={hour.data?.clock ?? clock}
      />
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
        {steps && <HourStepper runSet={runSet} steps={steps} clock={clock} />}
      </section>
      {hour.isError && <Failure error={hour.error} />}
      {hour.isPending && <Loading what="Reading this hour" />}
      {data && (
        <ParisMap
          stations={stations}
          hour={data}
          saved={saved}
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
