import { useQuery } from "@tanstack/react-query";
import { getOverview, getSources, type RunSet, type Source, type SourceName } from "./api.ts";
import { HourView } from "./components/HourView.tsx";
import { Failure, Loading } from "./components/States.tsx";
import { TopBar } from "./components/TopBar.tsx";
import { TracePanel } from "./trace/TracePanel.tsx";
import { useView, type View } from "./url.ts";

/**
 * The run set the view names, or the one to open first: the set run most recently that
 * has hours. The server lists the sets newest first.
 */
function chooseSet(sets: RunSet[], view: View): RunSet | undefined {
  if (view.set === "live") return sets.find((s) => s.run_kind === "live");
  if (view.set === "replay") {
    const named = sets.find((s) => s.run_kind === "replay" && s.label === view.label);
    if (named) return named;
  }
  return sets.find((s) => s.hours.length > 0) ?? sets[0];
}

/** The page: the source switch, then the chosen source's hour, and a run's trace when one is open. */
export function App() {
  const view = useView();
  const sources = useQuery({ queryKey: ["sources"], queryFn: getSources });

  if (sources.isPending) return <Loading what="Looking for the databases" />;
  if (sources.isError) return <Failure error={sources.error} />;

  const offered = sources.data.sources;
  const source =
    offered.find((s) => s.name === view.source) ??
    offered.find((s) => s.state === "ready") ??
    offered[0];

  return (
    <div className="page">
      <TopBar sources={offered} current={source} />
      {source && source.state === "ready" ? (
        <SourceView source={source.name} view={view} />
      ) : (
        <SourceDown source={source} />
      )}
    </div>
  );
}

/** A source the page can't read, said plainly. */
function SourceDown({ source }: { source: Source | undefined }) {
  return (
    <div className="state-box" role="status">
      <h2>{source ? `${source.title}: nothing to show` : "No source is offered here"}</h2>
      <p>{source?.message ?? "This server offers no database to read."}</p>
      {source?.name === "live" && source.state === "no_agent_tables" && (
        <p className="footnote">
          The live week runs from 12 to 18 December. Hours appear here once the hourly job has saved
          them. Missed hours will show as missed.
        </p>
      )}
    </div>
  );
}

/** One source: its run sets, the chosen hour, and an open trace. */
function SourceView({ source, view }: { source: SourceName; view: View }) {
  const overview = useQuery({
    queryKey: ["overview", source],
    queryFn: () => getOverview(source),
  });
  if (overview.isPending) return <Loading what="Reading the run sets" />;
  if (overview.isError) return <Failure error={overview.error} />;

  const sets = overview.data.run_sets;
  const runSet = chooseSet(sets, view);
  if (!runSet) return <Failure error={new Error("This source has no run sets.")} />;
  const clock = view.hour ?? runSet.last_clock;

  return (
    <>
      <HourView
        source={source}
        sets={sets}
        runSet={runSet}
        clock={clock}
        stations={overview.data.stations}
        traceOpen={Boolean(view.run)}
      />
      {view.run && (
        <TracePanel
          source={source}
          runId={view.run}
          step={view.step}
          cite={view.cite}
          stations={overview.data.stations}
        />
      )}
    </>
  );
}
