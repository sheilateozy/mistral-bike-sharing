import type { Move, Passage, Report, Verdict } from "../api.ts";
import { MissedReport, SoundMark } from "../components/Marks.tsx";
import { moveText, moveTone } from "../components/moves.ts";
import { Passages } from "../components/Passages.tsx";

/**
 * An answer of the agent laid out to read: the move, the reason and the reports. The
 * decision and every refused attempt use it, so two attempts can be compared by eye.
 *
 * It goes straight into the decision: the move itself, in its colour. A keep is sent
 * with no move of its own: it kept code's proposal, which is shown. Whether the agent
 * changed code's proposal shows only in the Scores view.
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
  moveVerdict = null,
  reportsVerdict = null,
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
  /** The trace judge's verdicts, for the saved decision only. */
  moveVerdict?: Verdict | null;
  reportsVerdict?: Verdict | null;
}) {
  const shown = decision === "keep" ? (proposal ?? move) : move;
  return (
    <>
      {shown && (
        <p className="decision-move" data-tone={moveTone(shown)}>
          <span className="move-text">{moveText(shown, clock)}</span>
          {moveVerdict && <SoundMark verdict={moveVerdict} what="Move" />}
        </p>
      )}
      {savedInstead && <p className="quiet">Saved instead: {moveText(savedInstead, clock)}</p>}
      {reason.length > 0 && (
        <p className="prose">
          <Passages passages={reason} runId={runId} onCite={onCite} />
        </p>
      )}
      {reportsVerdict && !reportsVerdict.sound && reports.length === 0 && (
        <MissedReport verdict={reportsVerdict} />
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
              <p className="report-head">
                <span className="report-mark">{report.kind.title}</span>
                {report.to_do && <span className="report-act">{report.to_do}</span>}
                {reportsVerdict && <SoundMark verdict={reportsVerdict} what="Report decision" />}
              </p>
              <p className="report-reason">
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
    <section className="next-note" aria-label="Agent note for itself in the next run">
      <hr />
      <h3>Agent note for itself in the next run</h3>
      <p className="prose">
        <Passages passages={note} runId={runId} onCite={onCite} />
      </p>
    </section>
  );
}
