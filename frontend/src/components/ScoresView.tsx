import { useQuery } from "@tanstack/react-query";
import { getScores, type RunSet, type Scores, type Source, type Station } from "../api.ts";
import { dateInParis, dayInParis } from "../time.ts";
import {
  ChangesPart,
  DaysPart,
  ForecastPart,
  GroundedPart,
  MethodPart,
  ReportsPart,
  RidersPart,
  SoundPart,
  StationsPart,
} from "./ScoreParts.tsx";
import { Failure, Loading } from "./States.tsx";
import { DevControls, ViewLinks } from "./TopBar.tsx";

/** "Thursday 10 December", or "4 to 10 December" when the set ran on more than one day. */
function setDays(runSet: RunSet): string {
  const first = runSet.first_clock;
  const last = runSet.last_clock;
  if (first === null || last === null) return "Scores";
  const [a, b] = [dayInParis(first), dayInParis(last)];
  if (a === b) return a;
  // "Friday 4 December" to "Thursday 10 December": the weekday only reads well on one day.
  const short = (day: string) => day.split(" ").slice(1).join(" ");
  const [firstDay, firstMonth] = short(a).split(" ");
  const [lastDay, lastMonth] = short(b).split(" ");
  return firstMonth === lastMonth
    ? `${firstDay} to ${lastDay} ${lastMonth}`
    : `${short(a)} to ${short(b)}`;
}

function hasAny(scores: Scores): boolean {
  return [
    scores.saves,
    scores.changes,
    scores.sound,
    scores.grounded,
    scores.reports,
    scores.forecast,
  ].some((part) => part !== null);
}

/**
 * The run set's scores, top to bottom: riders saved, then each day and station, what the
 * agent changed, how sound and grounded its runs were, its reports, Timestral's forecast
 * accuracy and how riders are counted. A part whose rows aren't there yet isn't shown.
 */
export function ScoresView({
  sources,
  current,
  sets,
  runSet,
  stations,
}: {
  sources: Source[];
  current: Source;
  sets: RunSet[];
  runSet: RunSet;
  stations: Station[];
}) {
  const scores = useQuery({
    queryKey: ["scores", current.name, runSet.run_kind, runSet.label],
    queryFn: () => getScores(current.name, runSet.label),
  });
  const names = new Map(stations.map((s) => [s.station_id, s.name]));
  const data = scores.data;

  return (
    <main className="scores-main">
      <div className="topline">
        <ViewLinks page="scores" />
        <DevControls sources={sources} current={current} sets={sets} runSet={runSet} />
      </div>
      <div className="scores-column">
        <header className="headline">
          <h1>{setDays(runSet)}</h1>
        </header>
        {scores.isPending && <Loading what="Reading the scores" />}
        {scores.isError && <Failure error={scores.error} />}
        {data && !hasAny(data) && (
          <div className="state-box" role="status">
            <p>No scores for these runs yet.</p>
          </div>
        )}
        {data && (
          <div className="scores">
            {data.saves && (
              <>
                <RidersPart saves={data.saves} />
                {data.saves.days.length >= 2 && <DaysPart days={data.saves.days} />}
                {data.saves.stations.length > 0 && (
                  <StationsPart stations={data.saves.stations} names={names} />
                )}
              </>
            )}
            {data.changes && <ChangesPart changes={data.changes} names={names} />}
            {data.sound && <SoundPart judged={data.sound} names={names} />}
            {data.grounded && <GroundedPart grounded={data.grounded} names={names} />}
            {data.reports && <ReportsPart reports={data.reports} />}
            {data.forecast && (
              <ForecastPart
                forecast={data.forecast}
                stations={stations.length}
                setDay={runSet.first_clock ? dateInParis(runSet.first_clock) : null}
              />
            )}
            {data.saves && <MethodPart />}
          </div>
        )}
      </div>
    </main>
  );
}
