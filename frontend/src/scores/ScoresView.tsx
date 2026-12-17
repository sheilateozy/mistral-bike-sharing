import { useQuery } from "@tanstack/react-query";
import { Failure, Loading } from "../common/States.tsx";
import { DevControls, ViewLinks } from "../common/TopBar.tsx";
import { labelsOf, type WeekDay } from "../common/week.ts";
import { getScores, type RunSet, type Scores, type Source, type Station } from "../lib/api.ts";
import { dayName } from "../lib/time.ts";
import { AccuracyPart, GroundedPart, JudgementPart, RidersPart } from "./ScoreParts.tsx";

function hasAny(scores: Scores): boolean {
  return [scores.saves, scores.sound, scores.grounded, scores.forecast].some(
    (part) => part !== null,
  );
}

/**
 * The week's scores, top to bottom: the riders the agent saves, its judgement and
 * groundedness, then Timestral's accuracy. Every figure is over the whole week, whatever
 * day the hours are on; a part whose rows aren't there yet isn't shown.
 */
export function ScoresView({
  sources,
  current,
  runSet,
  week,
  stations,
}: {
  sources: Source[];
  current: Source;
  runSet: RunSet;
  week: WeekDay[];
  stations: Station[];
}) {
  const labels = labelsOf(week);
  const scores = useQuery({
    queryKey: ["scores", current.name, labels],
    queryFn: () => getScores(current.name, labels),
  });
  const names = new Map(stations.map((s) => [s.station_id, s.name]));
  const data = scores.data;
  // Nothing but the bicycle until the scores are in: no title over an empty page.
  if (scores.isPending) return <Loading what="Reading the scores" />;

  return (
    <main className="scores-main">
      <div className="topline">
        <ViewLinks page="scores" />
        <DevControls sources={sources} current={current} runSet={runSet} week={[]} clock={null} />
        {data?.updated_to && (
          <p className="scores-updated">Scores updated to {dayName(data.updated_to)}</p>
        )}
      </div>
      <div className="scores-page">
        <h1>The agent</h1>
        {scores.isError && <Failure error={scores.error} />}
        {data && !hasAny(data) && (
          <div className="state-box" role="status">
            <p>No scores yet.</p>
          </div>
        )}
        {data && (
          <div className="metrics">
            {data.saves && <RidersPart saves={data.saves} week={week} />}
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
