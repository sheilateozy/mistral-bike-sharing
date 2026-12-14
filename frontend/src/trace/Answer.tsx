import { useEffect, useState } from "react";
import type { Move, Passage, ToolStep, Trace } from "../api.ts";
import { moveText } from "../components/moves.ts";
import { Passages } from "../components/Passages.tsx";
import { setView } from "../url.ts";
import { CallBody, RawJson } from "./CallDetail.tsx";
import { callsOf } from "./steps.ts";
import { isRecord } from "./values.ts";

/** The move the agent sent in its answer, read from the call's arguments. */
function sentMove(call: ToolStep | null): Move | null {
  const move = call && isRecord(call.arguments.move) ? call.arguments.move : null;
  if (!move) return null;
  const direction = move.direction;
  return {
    direction: direction === "add_bikes" || direction === "remove_bikes" ? direction : null,
    bikes_needed: typeof move.bikes_needed === "number" ? move.bikes_needed : 0,
    by_when: typeof move.by_when === "string" ? move.by_when : null,
  };
}

/** Each cited call, once, with the labels cited from it, in the order first cited. */
function citedCalls(
  passages: Passage[],
  calls: ToolStep[],
): { call: ToolStep; labels: string[] }[] {
  const bySeq = new Map(calls.map((call) => [call.seq, call]));
  const found = new Map<number, { call: ToolStep; labels: string[] }>();
  for (const citation of passages.flatMap((passage) => passage.citations)) {
    const call = citation.seq === null ? undefined : bySeq.get(citation.seq);
    if (!call) continue;
    const entry = found.get(call.seq) ?? { call, labels: [] };
    if (!entry.labels.includes(citation.label)) entry.labels.push(citation.label);
    found.set(call.seq, entry);
  }
  return [...found.values()];
}

/**
 * The run's answer: the move against code's proposal, the reason and reports with live
 * citations, then one folded box per cited tool call. A citation opens its box and
 * scrolls to it.
 */
export function FinalAnswer({
  trace,
  call,
  cite,
}: {
  trace: Trace;
  call: ToolStep | null;
  cite: string | null;
}) {
  const decision = trace.decision;
  const passages = [
    ...(decision?.reason ?? []),
    ...(decision?.reports ?? []).flatMap((report) => report.reason),
  ];
  const cited = citedCalls(passages, callsOf(trace));
  // The box of the citation in the address is open, unless the reader closed it; any
  // other box is open once the reader opens it.
  const [chosen, setChosen] = useState<Map<number, boolean>>(new Map());
  const citedSeq = cited.find((entry) => cite && entry.labels.includes(cite))?.call.seq;
  const isOpen = (seq: number) => chosen.get(seq) ?? seq === citedSeq;

  // Bring the cited box into view once it has opened: a scroll, not a state change.
  useEffect(() => {
    if (citedSeq === undefined) return;
    requestAnimationFrame(() =>
      document
        .getElementById(`cited-${citedSeq}`)
        ?.scrollIntoView({ block: "start", behavior: "smooth" }),
    );
  }, [citedSeq]);

  const onCite = (label: string) => {
    const seq = cited.find((entry) => entry.labels.includes(label))?.call.seq;
    if (seq !== undefined) {
      setChosen((now) => {
        const next = new Map(now);
        next.delete(seq);
        return next;
      });
      document
        .getElementById(`cited-${seq}`)
        ?.scrollIntoView({ block: "start", behavior: "smooth" });
    }
    setView({ step: "answer", cite: label }, false);
  };
  const toggle = (seq: number) => setChosen((now) => new Map(now).set(seq, !isOpen(seq)));

  const runId = trace.agent_run_id;
  const sent = sentMove(call);
  const saved = decision?.move ?? null;
  const proposal = trace.proposal?.move ?? null;
  const clock = trace.clock ?? "";
  const answer = sent ?? saved;
  const savedDiffers =
    sent !== null && saved !== null && moveText(sent, clock) !== moveText(saved, clock);

  return (
    <>
      <h3 className="answer-title">
        {call ? "Final answer" : "Saved decision"}
        {call && <span className="meta">submit_decision</span>}
        {decision?.decision === "change" && <span className="tag-change">Changed</span>}
      </h3>
      {!call && (
        <div className="error-box">
          {trace.status === "turn_cap"
            ? "The run ran out of turns before an accepted answer."
            : `The run ended without an accepted answer${trace.error ? `: ${trace.error}` : "."}`}{" "}
          {decision?.source === "fallback" && "Code's own move was saved instead."}
        </div>
      )}
      {answer && (
        <div className="moves" data-change={decision?.decision === "change"}>
          {proposal && decision?.decision === "change" && (
            <div>
              <span className="who">Code's proposal</span>
              <span className="move-line">{moveText(proposal, clock)}</span>
            </div>
          )}
          <div>
            <span className="who">
              {decision?.decision === "change"
                ? "Agent's answer"
                : proposal
                  ? "Code's proposal, kept"
                  : "Move"}
            </span>
            <span className="move-line">{moveText(answer, clock)}</span>
          </div>
        </div>
      )}
      {savedDiffers && saved && <p className="quiet">Saved instead: {moveText(saved, clock)}</p>}
      {decision && decision.reason.length > 0 && (
        <p className="prose">
          <Passages passages={decision.reason} runId={runId} onCite={onCite} />
        </p>
      )}
      {decision && decision.reports.length > 0 && (
        <ul className="reports answer-reports">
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
              </span>{" "}
              <span className="meta">{report.kind.kind}</span>
              <p className="prose">
                <Passages passages={report.reason} runId={runId} onCite={onCite} />
              </p>
            </li>
          ))}
        </ul>
      )}
      {trace.note_for_next_run && (
        <div className="next-note">
          <span className="who">The agent's note for its next run</span>
          <p className="prose">{trace.note_for_next_run}</p>
        </div>
      )}
      {call && <RawJson call={call} />}
      {cited.length > 0 && (
        <section className="cited" aria-label="Cited tool calls">
          {cited.map(({ call: source, labels }) => {
            const opened = isOpen(source.seq);
            return (
              <div key={source.seq} id={`cited-${source.seq}`} className="cited-box">
                <button
                  type="button"
                  className="cited-head"
                  aria-expanded={opened}
                  onClick={() => toggle(source.seq)}
                >
                  <span className="cited-tag">{labels.join(", ")}</span>
                  <span className="cited-objective">{source.objective ?? source.tool}</span>
                </button>
                {opened && (
                  <div className="cited-body">
                    <CallBody call={source} cite={cite && labels.includes(cite) ? cite : null} />
                    <button
                      type="button"
                      className="link"
                      onClick={() => setView({ step: `call-${source.seq}`, cite: null }, false)}
                    >
                      Go to this call in the steps
                    </button>
                  </div>
                )}
              </div>
            );
          })}
        </section>
      )}
    </>
  );
}
