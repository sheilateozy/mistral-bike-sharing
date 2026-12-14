import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { getTrace, type SourceName, type Station, type Trace } from "../api.ts";
import { moveText } from "../components/moves.ts";
import { Passages } from "../components/Passages.tsx";
import { Failure, Loading } from "../components/States.tsx";
import { dayInParis, duration, timeInParis } from "../time.ts";
import { setView } from "../url.ts";
import { FoldText, Json, Markdown } from "./bits.tsx";
import { CallDetail } from "./CallDetail.tsx";
import { callMeta, type StepItem, stepsOf } from "./steps.ts";

const number = new Intl.NumberFormat("en-GB");

function close() {
  setView({ run: null, step: null, cite: null });
}

/** The run's settings and numbers, one quiet row. */
function Facts({ trace }: { trace: Trace }) {
  const took =
    trace.finished_at === null
      ? "not finished"
      : duration(Date.parse(trace.finished_at) - Date.parse(trace.started_at));
  const saved = trace.settings.saved_with_run ? "" : "*";
  const rows: [string, string][] = [
    ["Model", trace.model],
    ["Reasoning effort", `${trace.settings.reasoning_effort}${saved}`],
    ["Turns", `${trace.turns} of ${trace.settings.max_turns}${saved}`],
    ["Run time", took],
    ["Tokens in", trace.input_tokens === null ? "unknown" : number.format(trace.input_tokens)],
    ["Tokens out", trace.output_tokens === null ? "unknown" : number.format(trace.output_tokens)],
    ["Cost", trace.cost_usd === null ? "unknown" : `$${trace.cost_usd.toFixed(4)}`],
    ["Prompt", trace.prompt_version],
    ["Ended", { ok: "with an answer", failed: "failed", turn_cap: "out of turns" }[trace.status]],
  ];
  return (
    <dl className="facts">
      {rows.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{value}</dd>
        </div>
      ))}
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
          <p className="footnote">The system prompt, word for word.</p>
          <Markdown text={trace.system_prompt} />
        </>
      );
    case "context":
      return (
        <>
          <h3>Context</h3>
          <p className="footnote">
            The facts code handed the agent at the start, cited as [context]. The page doesn't show
            [context] citations on cards.
          </p>
          <Markdown text={trace.context} />
        </>
      );
    case "tools":
      return <Settings trace={trace} />;
    case "turn":
      return (
        <>
          <h3>{item.title}</h3>
          <h4>Thinking</h4>
          {item.turn.thinking ? (
            <div className="thinking">
              <FoldText text={item.turn.thinking} lines={60} />
            </div>
          ) : (
            <p className="footnote">No thinking in this reply.</p>
          )}
          {item.turn.text && (
            <>
              <h4>Text</h4>
              <p style={{ whiteSpace: "pre-wrap" }}>{item.turn.text}</p>
            </>
          )}
          <h4>Tool calls</h4>
          {item.turn.tools.length === 0 ? (
            <p className="footnote">None: the reply called no tool, so code nudged it.</p>
          ) : (
            <ul className="checked-list">
              {item.turn.tools.map((call) => (
                <li key={call.seq}>
                  <button
                    type="button"
                    onClick={() => setView({ step: `call-${call.seq}`, cite: null }, false)}
                  >
                    {call.objective ?? call.tool}
                  </button>{" "}
                  <span className="footnote">{callMeta(call)}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      );
    case "call":
      return <CallDetail key={`${item.call.seq}-${cite ?? ""}`} call={item.call} cite={cite} />;
    case "note":
      return (
        <>
          <h3>Note from code</h3>
          <p className="footnote">Code sent this when a reply called no tool.</p>
          <p className="objective">{item.note.text}</p>
        </>
      );
    case "decision":
      return <SavedDecision trace={trace} />;
  }
}

/** The run's settings and the tool definitions the model was given. */
function Settings({ trace }: { trace: Trace }) {
  return (
    <>
      <h3>Settings and tools</h3>
      <dl className="fields">
        <dt>Task</dt>
        <dd>{trace.task}</dd>
        <dt>Model</dt>
        <dd>{trace.model}</dd>
        <dt>Reasoning effort</dt>
        <dd>{trace.settings.reasoning_effort}</dd>
        <dt>Turn limit</dt>
        <dd>{trace.settings.max_turns}</dd>
        <dt>Prompt version</dt>
        <dd>{trace.prompt_version}</dd>
        <dt>Run id</dt>
        <dd>{trace.agent_run_id}</dd>
      </dl>
      {!trace.settings.saved_with_run && (
        <p className="footnote">
          * The run row doesn't store the reasoning effort, the turn limit or the tool definitions.
          These are read from the code as it is today, which may differ from what this run used.
        </p>
      )}
      {trace.settings.lookup_tools.map((tool) => (
        <div key={tool.name}>
          <h4>{tool.name}</h4>
          <p>{tool.description}</p>
          <Json value={tool.parameters} />
        </div>
      ))}
      <h4>submit_decision</h4>
      <p>
        The tool that ends a run. Code builds its schema for each run (the clock times, and the
        anomaly kinds only when an anomaly fired), and the schema isn't saved. Every field the agent
        sent shows in its answer steps.
      </p>
    </>
  );
}

/** What was saved for the station from this run. */
function SavedDecision({ trace }: { trace: Trace }) {
  const decision = trace.decision;
  if (!decision) {
    return (
      <>
        <h3>Saved decision</h3>
        <p>No decision row points at this run.</p>
      </>
    );
  }
  return (
    <>
      <h3>Saved decision</h3>
      {decision.source === "fallback" && (
        <p className="error-box">
          The run {trace.status === "turn_cap" ? "ran out of turns" : "failed"}
          {trace.error ? `: ${trace.error}` : "."} Code's own move was saved instead, with no
          reports.
        </p>
      )}
      <dl className="fields">
        <dt>Move</dt>
        <dd>{moveText(decision.move, trace.clock ?? "")}</dd>
        {decision.decision === "change" && (
          <>
            <dt>Agent's call</dt>
            <dd>
              <span className="tag tag-change">Changed code's move</span>
            </dd>
          </>
        )}
        <dt>Why it ran</dt>
        <dd>
          {[
            decision.on_need_list && "on the need list",
            decision.anomaly_fired && "an anomaly fired",
          ]
            .filter(Boolean)
            .join(" and ")}
        </dd>
        {decision.reason.length > 0 && (
          <>
            <dt>Reason</dt>
            <dd>
              <Passages passages={decision.reason} runId={trace.agent_run_id} />
            </dd>
          </>
        )}
      </dl>
      <h4>Reports</h4>
      {decision.reports.length === 0 ? (
        <p className="footnote">No reports.</p>
      ) : (
        <ul className="reports">
          {decision.reports.map((report, index) => (
            <li
              // biome-ignore lint/suspicious/noArrayIndexKey: reports keep the agent's order
              key={index}
              className="report"
              data-action={String(report.kind.needs_action)}
            >
              <span className="kind">
                {report.kind.title}
                {report.faulty_bikes_count !== null && `, about ${report.faulty_bikes_count} bikes`}
              </span>
              <div>{report.kind.meaning}</div>
              <div className="does">Operator: {report.kind.operator_does}</div>
              <p>
                <Passages passages={report.reason} runId={trace.agent_run_id} />
              </p>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** One run's trace in a wide panel from the right: settings on top, steps left, detail right. */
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
  const items = trace.data ? stepsOf(trace.data) : [];
  const current = items.find((item) => item.id === step) ?? items[0];

  useEffect(() => {
    closeButton.current?.focus();
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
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
  }, [items, current]);

  useEffect(() => {
    document.querySelector(`[data-step="${current?.id}"]`)?.scrollIntoView({ block: "nearest" });
  }, [current]);

  const data = trace.data;
  const name =
    data?.station_name ?? stations.find((s) => s.station_id === data?.station_id)?.name ?? "";
  return (
    <>
      <div className="scrim" onClick={close} aria-hidden="true" />
      <div
        className="panel"
        role="dialog"
        aria-modal="true"
        aria-label={`Trace of ${name || "a run"}`}
      >
        <div className="panel-head">
          <div className="panel-title">
            <div>
              <h2>{name || "Agent run"}</h2>
              {data && (
                <div className="kind-line">
                  <span>
                    {data.clock
                      ? `${dayInParis(data.clock)}, ${timeInParis(data.clock)} in Paris`
                      : "No clock saved"}
                  </span>
                  {data.run_kind === "replay" ? (
                    <span className="tag tag-replay">Replay {data.label}</span>
                  ) : (
                    <span className="tag tag-live">Live</span>
                  )}
                  {data.decision?.decision === "change" && (
                    <span className="tag tag-change">Changed code's move</span>
                  )}
                  {data.status !== "ok" && (
                    <span className="tag tag-alert">
                      {data.status === "failed" ? "Run failed" : "Out of turns"}
                    </span>
                  )}
                </div>
              )}
            </div>
            <button
              ref={closeButton}
              type="button"
              className="close"
              aria-label="Close trace"
              onClick={close}
            >
              ✕
            </button>
          </div>
          {data && <Facts trace={data} />}
          {data?.error && <p className="error-box">{data.error}</p>}
        </div>
        <section className="evals-slot" aria-label="Evals">
          Evals: grounding of each claim and the trace judge will show here once they're built.
        </section>
        {trace.isPending && <Loading what="Reading the run" />}
        {trace.isError && <Failure error={trace.error} />}
        {data && current && (
          <div className="panel-body">
            <nav className="steps" aria-label="Steps of the run">
              <ol>
                {items.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      className="step"
                      data-step={item.id}
                      data-kind={item.kind}
                      data-bad={item.kind === "call" ? item.bad : false}
                      aria-current={item.id === current.id}
                      onClick={() => setView({ step: item.id, cite: null }, false)}
                    >
                      <span className="step-name">
                        <span>{item.title}</span>
                        {item.kind === "call" && (
                          <span className="step-meta">{callMeta(item.call)}</span>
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
