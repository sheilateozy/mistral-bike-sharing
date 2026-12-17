import { useQuery } from "@tanstack/react-query";
import { Failure, Loading } from "../common/States.tsx";
import { DevControls, ViewLinks } from "../common/TopBar.tsx";
import type { WeekDay } from "../common/week.ts";
import { getScores, type RunSet, type Scores, type Source, type Station } from "../lib/api.ts";
import { dateInParis, dayName } from "../lib/time.ts";
import { AccuracyPart, GroundedPart, Intro, JudgementPart, RidersPart } from "./ScoreParts.tsx";

function hasAny(scores: Scores): boolean {
  return [scores.saves, scores.sound, scores.grounded, scores.forecast].some(
    (part) => part !== null,
  );
}

/**
 * The chosen day's scores, top to bottom: what the agent does, the riders it saves, its
 * judgement and groundedness, then Timestral's accuracy. Every figure is that Paris
 * day's runs' alone; a part whose rows aren't there yet isn't shown.
 */
export function ScoresView({
  sources,
  current,
  runSet,
  week,
  clock,
  stations,
}: {
  sources: Source[];
  current: Source;
  runSet: RunSet;
  week: WeekDay[];
  clock: string | null;
  stations: Station[];
}) {
  // The scope is one value: a Paris day now; the whole week may come later.
  const day = clock === null ? null : dateInParis(clock);
  const scores = useQuery({
    queryKey: ["scores", current.name, runSet.run_kind, runSet.label, day],
    queryFn: () => getScores(current.name, runSet.label, day),
  });
  const names = new Map(stations.map((s) => [s.station_id, s.name]));
  const data = scores.data;

  return (
    <main className="scores-main">
      <div className="topline">
        <ViewLinks page="scores" />
        <DevControls
          sources={sources}
          current={current}
          runSet={runSet}
          week={week}
          clock={clock}
        />
        {data?.updated_to && (
          <p className="scores-updated">Scores updated to {dayName(data.updated_to)}</p>
        )}
      </div>
      <div className="scores-page">
        <h1>The agent</h1>
        <Intro />
        {scores.isPending && <Loading what="Reading the scores" />}
        {scores.isError && <Failure error={scores.error} />}
        {data && !hasAny(data) && (
          <div className="state-box" role="status">
            <p>No scores for this day yet.</p>
          </div>
        )}
        {data && (
          <div className="metrics">
            {data.saves && day && <RidersPart saves={data.saves} week={week} day={day} />}
            {data.sound && data.examples && (
              <JudgementPart judged={data.sound} examples={data.examples} names={names} />
            )}
            {data.grounded && <GroundedPart grounded={data.grounded} names={names} />}
          </div>
        )}
        {data?.forecast && (
          <>
            <h1 className="second">The forecast</h1>
            <p className="second-say">
              The agent’s moves start from Timestral’s forecast, so a better forecast means a better
              starting point.
            </p>
            <div className="metrics">
              <AccuracyPart forecast={data.forecast} names={names} />
            </div>
          </>
        )}
      </div>
    </main>
  );
}
