import type { Move, Passage, Report } from "../api.ts";
import { moveText } from "../components/moves.ts";
import { Passages } from "../components/Passages.tsx";

/**
 * An answer of the agent laid out to read: the move, the reason and the reports. The
 * decision and every refused attempt use it, so two attempts can be compared by eye.
 *
 * It goes straight into the decision: the move itself. A change alone adds one quiet
 * line with code's proposal, so "Changed" says what it changed from. A keep is sent
 * with no move of its own: it kept code's proposal, which is shown.
 */
export function AnswerParts({
  decision,
  move,
  proposal,
  clock,
  reason,
  reports,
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
  runId: string;
  savedInstead?: Move | null;
  onCite?: (label: string) => void;
}) {
  const shown = decision === "keep" ? (proposal ?? move) : move;
  return (
    <>
      {shown && <p className="decision-move">{moveText(shown, clock)}</p>}
      {decision === "change" && proposal && (
        <p className="quiet code-proposed">Code proposed: {moveText(proposal, clock)}</p>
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
              <span className="kind">{report.heading}</span>
              <p className="prose">
                <Passages passages={report.reason} runId={runId} onCite={onCite} />
              </p>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** What the agent left for its station's next run, as its own section. */
export function NextNote({
  note,
  runId,
  onCite,
}: {
  note: Passage[];
  runId: string;
  onCite?: (label: string) => void;
}) {
  if (note.length === 0) return null;
  return (
    <section className="next-note" aria-label="Note to itself for the next run">
      <hr />
      <h3>Note to itself for the next run</h3>
      <p className="prose">
        <Passages passages={note} runId={runId} onCite={onCite} />
      </p>
    </section>
  );
}
