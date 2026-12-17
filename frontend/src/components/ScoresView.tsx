import { useQuery } from "@tanstack/react-query";
import { getScores, type RunSet, type Scores, type Source, type Station } from "../api.ts";
import { AccuracyPart, GroundedPart, Intro, JudgementPart, RidersPart } from "./ScoreParts.tsx";
import { Failure, Loading } from "./States.tsx";
import { DevControls, ViewLinks } from "./TopBar.tsx";

function hasAny(scores: Scores): boolean {
  return [scores.saves, scores.sound, scores.grounded, scores.forecast].some(
    (part) => part !== null,
  );
}

/**
 * The run set's scores, top to bottom: what the agent does, the riders it saves, its
 * judgement and groundedness, then Timestral's accuracy. Every figure is the set's; a
 * part whose rows aren't there yet isn't shown.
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
      <div className="scores-page">
        <h1>The agent</h1>
        <Intro />
        {scores.isPending && <Loading what="Reading the scores" />}
        {scores.isError && <Failure error={scores.error} />}
        {data && !hasAny(data) && (
          <div className="state-box" role="status">
            <p>No scores for these runs yet.</p>
          </div>
        )}
        {data && (
          <div className="metrics">
            {data.saves && <RidersPart saves={data.saves} />}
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
