import { useEffect, useState } from "react";
import type { Passage, ToolStep, Trace } from "../api.ts";
import { moveText } from "../components/moves.ts";
import { ScoreBlock } from "../components/Score.tsx";
import { hasScore } from "../components/scores.ts";
import { setView } from "../url.ts";
import { AnswerParts, NextNote } from "./AnswerParts.tsx";
import { CallDetail } from "./CallDetail.tsx";
import { callsOf } from "./steps.ts";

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
 * The run's decision: the move, the reason and reports with live citations, one folded
 * box per cited tool call, then the note it left for the next run. A citation opens
 * its box and scrolls to it.
 */
export function Decision({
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
  const submitted = call?.answer ?? null;
  const saved = decision?.move ?? null;
  const proposal = trace.proposal?.move ?? null;
  const clock = trace.clock ?? "";
  const kind = decision?.decision ?? submitted?.decision ?? null;
  // A keep's move is code's proposal, and what was saved is that same move: never a
  // "saved instead". A change shows what the agent sent, and the saved move if it differs.
  const sent = kind === "keep" ? null : (submitted?.move ?? null);
  const savedInstead =
    sent !== null && saved !== null && moveText(sent, clock) !== moveText(saved, clock)
      ? saved
      : null;

  return (
    <>
      <h3 className="answer-title">Decision</h3>
      {!call && (
        <div className="error-box">
          {trace.status === "turn_cap"
            ? "The run ran out of turns before an accepted answer."
            : `The run ended without an accepted answer${trace.error ? `: ${trace.error}` : "."}`}{" "}
          {decision?.source === "fallback" && "Code's own move was saved instead."}
        </div>
      )}
      <div className="decision-row" data-scored={hasScore(trace.score)}>
        <div>
          <AnswerParts
            decision={kind}
            move={kind === "keep" ? saved : (sent ?? saved)}
            proposal={proposal}
            clock={clock}
            reason={decision?.reason ?? submitted?.reason ?? []}
            reports={decision?.reports ?? submitted?.reports ?? []}
            runId={runId}
            savedInstead={savedInstead}
            onCite={onCite}
          />
        </div>
        {hasScore(trace.score) && (
          <div className="score-col">
            <ScoreBlock score={trace.score} />
          </div>
        )}
      </div>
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
                  {!opened && (
                    <span className="cited-objective">{source.objective ?? source.tool}</span>
                  )}
                </button>
                {opened && (
                  <div className="cited-body">
                    <CallDetail
                      nested
                      call={source}
                      trace={trace}
                      cite={cite && labels.includes(cite) ? cite : null}
                    />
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
      <NextNote note={trace.note_for_next_run} runId={runId} onCite={onCite} />
    </>
  );
}
