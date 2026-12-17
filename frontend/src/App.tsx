import { useQuery } from "@tanstack/react-query";
import { defaultSet } from "./common/runSets.ts";
import { Failure, Loading } from "./common/States.tsx";
import { DevControls } from "./common/TopBar.tsx";
import { daysOfSet, runDays, type Steps, stepsFrom, type WeekDay, weekOf } from "./common/week.ts";
import { DesignView } from "./design/DesignView.tsx";
import { HourView } from "./hour/HourView.tsx";
import { getOverview, getSources, type RunSet, type Source } from "./lib/api.ts";
import { dateInParis } from "./lib/time.ts";
import { useView, type View } from "./lib/url.ts";
import { ScoresView } from "./scores/ScoresView.tsx";
import { TracePanel } from "./trace/TracePanel.tsx";
import { WriteupView } from "./writeup/WriteupView.tsx";

/**
 * What the page shows: the run set the view names (a link to an older set or a built
 * example), or the chosen day's set; the hour on screen; and the week's days. With no
 * hour, the newest day with runs opens at its last hour with a run.
 */
function choose(
  source: Source,
  sets: RunSet[],
  view: View,
): { runSet: RunSet | undefined; clock: string | null; week: WeekDay[]; steps: Steps | null } {
  const week = weekOf(source.name, sets);
  const named = view.label === null ? undefined : sets.find((s) => s.label === view.label);
  if (named) {
    const clock = view.hour ?? named.last_clock;
    return {
      runSet: named,
      clock,
      week,
      steps: clock ? stepsFrom(daysOfSet(named), clock, true) : null,
    };
  }
  const day =
    view.hour === null
      ? runDays(week).at(-1)
      : week.find((one) => one.day === dateInParis(view.hour ?? ""));
  const set = day?.set ?? defaultSet(sets);
  const clock = view.hour ?? (day?.set ? day.runs.at(-1) : set?.last_clock) ?? null;
  return { runSet: set, clock, week, steps: clock ? stepsFrom(week, clock) : null };
}

/** The page: the chosen source's hour, and a run's trace when one is open. */
export function App() {
  const view = useView();
  const sources = useQuery({ queryKey: ["sources"], queryFn: getSources });

  if (view.page === "about") {
    return (
      <div className="page">
        <WriteupView />
      </div>
    );
  }
  if (view.page === "design") {
    return (
      <div className="page">
        <DesignView />
      </div>
    );
  }
  if (sources.isPending) return <Loading what="Looking for the runs" />;
  if (sources.isError) return <Failure error={sources.error} />;

  const offered = sources.data.sources;
  const source =
    offered.find((s) => s.name === view.source) ??
    offered.find((s) => s.state === "ready") ??
    offered[0];

  return (
    <div className="page">
      {source && source.state === "ready" ? (
        <SourceView sources={offered} source={source} view={view} />
      ) : (
        <SourceDown sources={offered} source={source} />
      )}
    </div>
  );
}

/** A source the page can't read, said plainly. */
function SourceDown({ sources, source }: { sources: Source[]; source: Source | undefined }) {
  return (
    <main>
      <header className="headline">
        <h1>{source ? `${source.title}: nothing to show` : "No source is offered here"}</h1>
        <DevControls sources={sources} current={source} runSet={undefined} week={[]} clock={null} />
      </header>
      <div className="state-box" role="status">
        <p>{source?.message ?? "This server offers no runs to read."}</p>
        {source?.name === "live" && source.state === "no_agent_tables" && (
          <p className="footnote">
            The live runs are from 12 to 18 December. Hours appear here once the hourly job has
            saved them. Missed hours will show as missed.
          </p>
        )}
      </div>
    </main>
  );
}

/** One source: its run sets, the chosen hour, and an open trace. */
function SourceView({ sources, source, view }: { sources: Source[]; source: Source; view: View }) {
  const overview = useQuery({
    queryKey: ["overview", source.name],
    queryFn: () => getOverview(source.name),
  });
  if (overview.isPending) return <Loading what="Reading the run sets" />;
  if (overview.isError) return <Failure error={overview.error} />;

  const sets = overview.data.run_sets;
  const { runSet, clock, week, steps } = choose(source, sets, view);
  if (!runSet) return <Failure error={new Error("There are no runs here yet.")} />;

  return (
    <>
      {view.page === "scores" ? (
        <ScoresView
          sources={sources}
          current={source}
          runSet={runSet}
          week={week}
          clock={clock}
          stations={overview.data.stations}
        />
      ) : (
        <HourView
          sources={sources}
          current={source}
          runSet={runSet}
          week={week}
          steps={steps}
          clock={clock}
          stations={overview.data.stations}
          traceOpen={Boolean(view.run)}
        />
      )}
      {view.run && (
        <TracePanel
          source={source.name}
          runId={view.run}
          step={view.step}
          cite={view.cite}
          stations={overview.data.stations}
        />
      )}
    </>
  );
}
