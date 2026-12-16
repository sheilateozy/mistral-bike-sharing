import { useQuery } from "@tanstack/react-query";
import { getOverview, getSources, type RunSet, type Source } from "./api.ts";
import { HourView } from "./components/HourView.tsx";
import { defaultSet } from "./components/runSets.ts";
import { ScoresView } from "./components/ScoresView.tsx";
import { Failure, Loading } from "./components/States.tsx";
import { DevControls } from "./components/TopBar.tsx";
import { TracePanel } from "./trace/TracePanel.tsx";
import { useView, type View } from "./url.ts";

/**
 * The run set the view names, or the one to open first: the newest finished set of
 * real runs. The server lists the sets newest first.
 */
function chooseSet(sets: RunSet[], view: View): RunSet | undefined {
  const named = view.label === null ? undefined : sets.find((s) => s.label === view.label);
  return named ?? defaultSet(sets);
}

/** The page: the chosen source's hour, and a run's trace when one is open. */
export function App() {
  const view = useView();
  const sources = useQuery({ queryKey: ["sources"], queryFn: getSources });

  if (sources.isPending) return <Loading what="Looking for the weeks" />;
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
        <DevControls sources={sources} current={source} sets={[]} runSet={undefined} />
      </header>
      <div className="state-box" role="status">
        <p>{source?.message ?? "This server offers no week to read."}</p>
        {source?.name === "live" && source.state === "no_agent_tables" && (
          <p className="footnote">
            The live week runs from 12 to 18 December. Hours appear here once the hourly job has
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
  const runSet = chooseSet(sets, view);
  if (!runSet) return <Failure error={new Error("This week has no runs yet.")} />;
  const clock = view.hour ?? runSet.last_clock;

  return (
    <>
      {view.page === "scores" ? (
        <ScoresView
          sources={sources}
          current={source}
          sets={sets}
          runSet={runSet}
          stations={overview.data.stations}
        />
      ) : (
        <HourView
          sources={sources}
          current={source}
          sets={sets}
          runSet={runSet}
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
