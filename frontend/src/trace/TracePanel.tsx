import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { getTrace, type SourceName, type Station, type Trace } from "../api.ts";
import { Failure, Loading } from "../components/States.tsx";
import { dayInParis, duration, timeInParis } from "../time.ts";
import { setView } from "../url.ts";
import { FinalAnswer } from "./Answer.tsx";
import { FoldText, Markdown } from "./bits.tsx";
import { CallDetail } from "./CallDetail.tsx";
import { callMeta, type StepItem, stepsOf } from "./steps.ts";

function close() {
  setView({ run: null, step: null, cite: null });
}

/** Open another run of the same station, on the same step. */
function goRun(runId: string | null) {
  if (runId) setView({ run: runId, cite: null }, false);
}

/** The run's numbers, one quiet row; prompt version, tokens and tools are in the raw JSON. */
function Facts({ trace, source }: { trace: Trace; source: SourceName }) {
  const took =
    trace.finished_at === null
      ? "not finished"
      : duration(Date.parse(trace.finished_at) - Date.parse(trace.started_at));
  const effort = trace.settings.reasoning_effort;
  const rows: [string, string, string | undefined][] = [
    ["Model", trace.model, undefined],
    [
      "Reasoning effort",
      effort,
      trace.settings.saved_with_run ? undefined : "Not saved with this run: today's setting",
    ],
    ["Turns", String(trace.turns), undefined],
    ["Run time", took, undefined],
    ["Cost", trace.cost_usd === null ? "not saved" : `$${trace.cost_usd.toFixed(3)}`, undefined],
  ];
  return (
    <dl className="facts">
      {rows.map(([name, value, hint]) => (
        <div key={name} title={hint}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
      <div>
        <dt>&nbsp;</dt>
        <dd>
          <a
            className="link"
            href={`/api/sources/${source}/runs/${trace.agent_run_id}`}
            target="_blank"
            rel="noopener noreferrer"
          >
            Raw JSON
          </a>
        </dd>
      </div>
    </dl>
  );
}

/** The detail of one step, on the right. */
function StepDetail({ item, trace, cite }: { item: StepItem; trace: Trace; cite: string | null }) {
  switch (item.kind) {
    case "instructions":
      return (
        <>
          <h3>Instructions</h3>
          <Markdown text={trace.system_prompt} />
        </>
      );
    case "context":
      return (
        <>
          <h3>Context</h3>
          {trace.given_note && (
            <div className="next-note given-note">
              <span className="who">Note to itself from its run at {trace.given_note.written}</span>
              <p className="prose">{trace.given_note.text}</p>
            </div>
          )}
          <Markdown text={trace.context} />
        </>
      );
    case "turn":
      return (
        <>
          <h3>Thinking</h3>
          {item.turn.thinking && (
            <div className="prose thinking">
              <FoldText text={item.turn.thinking} lines={80} />
            </div>
          )}
          {item.turn.text && <div className="prose thinking">{item.turn.text}</div>}
        </>
      );
    case "call":
      return <CallDetail key={item.call.seq} call={item.call} trace={trace} cite={cite} />;
    case "note":
      return (
        <>
          <h3>Note from code</h3>
          <p className="prose">{item.note.text}</p>
        </>
      );
    case "answer":
      return <FinalAnswer key={trace.agent_run_id} trace={trace} call={item.call} cite={cite} />;
  }
}

/** Up and down walk the steps, left and right step to the station's other runs, Escape closes. */
function useTraceKeys(items: StepItem[], current: StepItem | undefined, trace: Trace | undefined) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
      if (event.key === "ArrowLeft") goRun(trace?.previous_run ?? null);
      if (event.key === "ArrowRight") goRun(trace?.next_run ?? null);
      const down = event.key === "ArrowDown" || event.key === "j";
      const up = event.key === "ArrowUp" || event.key === "k";
      if ((down || up) && items.length > 0) {
        event.preventDefault();
        const at = items.findIndex((item) => item.id === current?.id);
        const next = items[Math.min(items.length - 1, Math.max(0, at + (down ? 1 : -1)))];
        if (next) setView({ step: next.id, cite: null }, false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [items, current, trace]);
}

/** One run's trace in a wide panel from the right: the run on top, steps left, detail right. */
export function TracePanel({
  source,
  runId,
  step,
  cite,
  stations,
}: {
  source: SourceName;
  runId: string;
  step: string | null;
  cite: string | null;
  stations: Station[];
}) {
  const trace = useQuery({
    queryKey: ["trace", source, runId],
    queryFn: () => getTrace(source, runId),
  });
  const closeButton = useRef<HTMLButtonElement>(null);
  const data = trace.data;
  const items = data ? stepsOf(data) : [];
  const current = items.find((item) => item.id === step) ?? items[0];
  useTraceKeys(items, current, data);

  useEffect(() => {
    closeButton.current?.focus();
  }, []);

  useEffect(() => {
    document.querySelector(`[data-step="${current?.id}"]`)?.scrollIntoView({ block: "nearest" });
  }, [current]);

  const name =
    data?.station_name ?? stations.find((s) => s.station_id === data?.station_id)?.name ?? "";
  const changed = data?.decision?.decision === "change";
  return (
    <>
      <div className="scrim" onClick={close} aria-hidden="true" />
      <div
        className="panel"
        role="dialog"
        aria-modal="true"
        aria-label={`Trace of ${name || "a run"}`}
      >
        <header className="panel-head">
          <div className="panel-title">
            <h2>{name || "Agent run"}</h2>
            {data?.clock && (
              <span className="panel-hour">
                {dayInParis(data.clock)}, {timeInParis(data.clock)} in Paris
              </span>
            )}
            {data && data.status !== "ok" && (
              <span className="tag-alert">
                {data.status === "failed" ? "Run failed" : "Out of turns"}
              </span>
            )}
            <span className="run-arrows">
              <span className="run-arrows-label">Same station</span>
              <button
                type="button"
                className="arrow"
                aria-label="Same station, previous hour"
                title="Same station, previous hour (←)"
                disabled={!data?.previous_run}
                onClick={() => goRun(data?.previous_run ?? null)}
              >
                <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
                  <path d="M9 2 4 7l5 5" fill="none" stroke="currentColor" strokeWidth="1.8" />
                </svg>
              </button>
              <button
                type="button"
                className="arrow"
                aria-label="Same station, next hour"
                title="Same station, next hour (→)"
                disabled={!data?.next_run}
                onClick={() => goRun(data?.next_run ?? null)}
              >
                <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
                  <path d="m5 2 5 5-5 5" fill="none" stroke="currentColor" strokeWidth="1.8" />
                </svg>
              </button>
            </span>
            <button
              ref={closeButton}
              type="button"
              className="close"
              aria-label="Close trace"
              onClick={close}
            >
              <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
                <path d="m2 2 10 10M12 2 2 12" stroke="currentColor" strokeWidth="1.8" />
              </svg>
            </button>
          </div>
          {data && <Facts trace={data} source={source} />}
        </header>
        {trace.isPending && <Loading what="Reading the run" />}
        {trace.isError && <Failure error={trace.error} />}
        {data && current && (
          <div className="panel-body">
            <nav className="steps" aria-label="Steps of the run">
              <ol>
                {items.map((item) => (
                  <li key={item.id} data-kind={item.kind}>
                    <button
                      type="button"
                      className="step"
                      data-step={item.id}
                      data-kind={item.kind}
                      data-bad={item.kind === "call" && !item.call.ok}
                      aria-current={item.id === current.id}
                      onClick={() => setView({ step: item.id, cite: null }, false)}
                    >
                      <span className="step-name">
                        <span>{item.title}</span>
                        {item.kind === "call" && (
                          <span className="step-meta">{callMeta(item.call)}</span>
                        )}
                        {item.kind === "answer" && changed && (
                          <span className="tag-change">Changed</span>
                        )}
                      </span>
                      {item.preview && <span className="step-preview">{item.preview}</span>}
                    </button>
                  </li>
                ))}
              </ol>
            </nav>
            <section className="detail" aria-label="Step detail">
              <StepDetail item={current} trace={data} cite={cite} />
            </section>
          </div>
        )}
      </div>
    </>
  );
}
