import type { Passage } from "../api.ts";
import { setView, viewHref } from "../url.ts";

/**
 * A reason, with each citation as a link to the tool call it points at.
 * Opening a citation opens that run's trace on that step; a search result is marked too.
 */
export function Passages({ passages, runId }: { passages: Passage[]; runId: string | null }) {
  return (
    <>
      {passages.map((passage, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: passages are fixed text in a fixed order
        <span key={index}>
          {passage.text}
          {passage.citations.map((citation) => {
            if (citation.seq === null || runId === null) {
              return (
                <span key={citation.label} className="cite" title="No such result in this run">
                  {citation.label}
                </span>
              );
            }
            const target = {
              run: runId,
              step: `call-${citation.seq}`,
              cite: citation.label,
            };
            return (
              <a
                key={citation.label}
                className="cite"
                href={viewHref(target)}
                onClick={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  setView(target);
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
