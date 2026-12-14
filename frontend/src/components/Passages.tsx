import type { Passage } from "../api.ts";
import { setView, viewHref } from "../url.ts";

/**
 * A reason, with each citation as a quiet link. A click opens the run's trace at its
 * final answer, with the box of the cited tool call open. A citation that matches no
 * tool call of the run stays visible as plain text, marked "no such call".
 * `onCite` lets the trace open a box in place instead of changing the address.
 */
export function Passages({
  passages,
  runId,
  onCite,
}: {
  passages: Passage[];
  runId: string | null;
  onCite?: (label: string) => void;
}) {
  return (
    <>
      {passages.map((passage, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: passages are fixed text in a fixed order
        <span key={index}>
          {passage.text}
          {passage.citations.map((citation) => {
            if (citation.seq === null || runId === null) {
              return (
                <span key={citation.label} className="cite cite-missing">
                  {citation.label}
                  <span className="missing"> no such call</span>
                </span>
              );
            }
            const target = { run: runId, step: "answer", cite: citation.label };
            return (
              <a
                key={citation.label}
                className="cite"
                href={viewHref(target)}
                onClick={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  if (onCite) onCite(citation.label);
                  else setView(target);
                }}
              >
                {citation.label}
              </a>
            );
          })}
        </span>
      ))}
    </>
  );
}
