import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  getHour,
  type Hour,
  type RunSet,
  type Source,
  type SourceName,
  type Station,
  type StationHour,
} from "../api.ts";
import { addHours, dayInParis, hoursBetween, timeInParis } from "../time.ts";
import { setView } from "../url.ts";
import { HourStepper } from "./HourStepper.tsx";
import { ParisMap } from "./ParisMap.tsx";
import { isBuiltExample } from "./runSets.ts";
import { Failure, Loading } from "./States.tsx";
import { StationCard } from "./StationCard.tsx";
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
  useHourKeys(runSet, clock, traceOpen);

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
          {dayInParis(shown)}, {timeInParis(shown)} in Paris
        </h1>
        {controls}
      </section>
      <div className="hour-bar">
        <HourStepper runSet={runSet} clock={clock} />
        {data && <HourNotice hour={data} />}
        {isBuiltExample(runSet) && (
          <p className="notice">
            One fault was planted in this hour's data, and the forecast was not recomputed.
          </p>
        )}
      </div>
      {hour.isError && <Failure error={hour.error} />}
      {hour.isPending && <Loading what="Reading this hour" />}
      {data && (
        <div className="stage" aria-busy={hour.isPlaceholderData}>
          {column(left, "west of the centre")}
          <div className="middle">
            <ParisMap stations={stations} hour={byId} hot={hot} onHot={setHot} />
            <CheckedAnomalies hour={data} stations={stations} />
          </div>
          {column(right, "east of the centre")}
        </div>
      )}
    </main>
  );
}

/**
 * Anomalies the agent checked and found nothing to act on, behind a count. Opened, each
 * row gives the kind and the first line of the reason, and opens its run's trace, so
 * no run is out of reach.
 */
function CheckedAnomalies({ hour, stations }: { hour: Hour; stations: Station[] }) {
  const [open, setOpen] = useState(false);
  const checked = hour.stations.filter((s) => s.display === "checked");
  const names = new Map(stations.map((s) => [s.station_id, s.name]));
  const [only] = checked;
  if (!only) return null;
  // One checked anomaly is named, and opens its trace; several fold behind a count.
  if (checked.length === 1) {
    const runId = only.decision?.agent_run_id ?? null;
    return (
      <div className="checked">
        <button
          type="button"
          className="checked-toggle"
          disabled={runId === null}
          onClick={() => runId && setView({ run: runId, step: null, cite: null })}
        >
          Anomaly checked at {names.get(only.station_id) ?? "a station"}, nothing to act on
        </button>
      </div>
    );
  }
  return (
    <div className="checked">
      <button
        type="button"
        className="checked-toggle"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {checked.length} anomalies checked, nothing to act on
      </button>
      {open && (
        <ul className="checked-list">
          {checked.map((station) => (
            <CheckedRow
              key={station.station_id}
              station={station}
              name={names.get(station.station_id) ?? ""}
            />
          ))}
        </ul>
      )}
    </div>
  );
}

function CheckedRow({ station, name }: { station: StationHour; name: string }) {
  const runId = station.decision?.agent_run_id ?? null;
  const report = station.decision?.reports[0];
  const reason = report?.reason.length ? report.reason : (station.decision?.reason ?? []);
  return (
    <li>
      <button
        type="button"
        className="checked-row"
        disabled={runId === null}
        onClick={() => runId && setView({ run: runId, step: null, cite: null })}
      >
        <span className="checked-name">{name}</span>
        <span className="checked-kind">{report?.kind.title ?? "No report"}</span>
        <span className="checked-reason">{reason.map((passage) => passage.text).join("")}</span>
      </button>
    </li>
  );
}

/** A missed, running or empty hour, said plainly; nothing is filled in. */
function HourNotice({ hour }: { hour: Hour }) {
  if (hour.state === "missed") {
    return (
      <p className="notice notice-alert">
        Missed: {hour.why ?? "the job couldn't do this hour."} Nothing was filled in later.
      </p>
    );
  }
  if (hour.state === "running") {
    return <p className="notice notice-running">The agent is still working on this hour</p>;
  }
  if (hour.state === "no_record") {
    return (
      <p className="notice">
        {hour.run_kind === "live"
          ? "The job saved nothing for this hour."
          : "These runs didn't cover this hour."}
      </p>
    );
  }
  return null;
}
