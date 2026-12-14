import type { Move, Passage, Report } from "../api.ts";
import { moveText } from "../components/moves.ts";
import { Passages } from "../components/Passages.tsx";

/**
 * An answer of the agent laid out to read: the move against code's proposal, the
 * reason, the reports and the note it left itself. The final answer and every refused
 * attempt use it, so two attempts can be compared by eye.
 *
 * A keep is sent with no move of its own: it kept code's proposal, which is shown.
 */
export function AnswerParts({
  decision,
  move,
  proposal,
  clock,
  reason,
  reports,
  note,
  runId,
  savedInstead = null,
  onCite,
}: {
  decision: "keep" | "change" | null;
  move: Move | null;
  proposal: Move | null;
  clock: string;
  reason: Passage[];
  reports: Report[];
  note: Passage[];
  runId: string;
  savedInstead?: Move | null;
  onCite?: (label: string) => void;
}) {
  const kept = decision === "keep";
  const shown = kept ? (proposal ?? move) : move;
  return (
    <>
      {shown && (
        <div className="moves" data-change={decision === "change"}>
          {proposal && decision === "change" && (
            <div>
              <span className="who">Code's proposal</span>
              <span className="move-line">{moveText(proposal, clock)}</span>
            </div>
          )}
          <div>
            <span className="who">
              {decision === "change"
                ? "Agent's answer"
                : kept && proposal
                  ? "Code's proposal, kept"
                  : "Move"}
            </span>
            <span className="move-line">{moveText(shown, clock)}</span>
          </div>
        </div>
      )}
      {savedInstead && <p className="quiet">Saved instead: {moveText(savedInstead, clock)}</p>}
      {reason.length > 0 && (
        <p className="prose">
          <Passages passages={reason} runId={runId} onCite={onCite} />
        </p>
      )}
      {reports.length > 0 && (
        <ul className="reports answer-reports">
          {reports.map((report, index) => (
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
      {note.length > 0 && (
        <div className="next-note">
          <span className="who">Note to itself for the next run</span>
          <p className="prose">
            <Passages passages={note} runId={runId} onCite={onCite} />
          </p>
        </div>
      )}
    </>
  );
}
