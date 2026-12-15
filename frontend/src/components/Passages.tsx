import type { Citation, Passage } from "../api.ts";
import { setView, viewHref } from "../url.ts";

/** Punctuation that belongs to the chip before it: it stays on the chip's line. */
const TRAILING = /^[.,;:)]+/;

/** A passage's text cut into what can wrap and its last word, which keeps to its chips. */
function lastWord(text: string): [string, string] {
  const at = text.search(/\S+$/);
  return at < 0 ? [text, ""] : [text.slice(0, at), text.slice(at)];
}

/**
 * A reason, with each citation as a quiet link. A click opens the run's trace at its
 * final answer, with the box of the cited tool call open. A citation that matches no
 * tool call of the run stays visible as plain text, marked "no such call".
 * A chip never starts a line: it stays with the word before it and the full stop or
 * comma after it. `onCite` lets the trace open a box in place instead of changing the
 * address.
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
  // The punctuation that opens each passage, which the chips before it take.
  const lead = passages.map((passage, index) =>
    index > 0 && passages[index - 1]?.citations.length
      ? (passage.text.match(TRAILING)?.[0] ?? "")
      : "",
  );
  return (
    <>
      {passages.map((passage, index) => {
        const own = passage.text.slice(lead[index]?.length ?? 0);
        if (passage.citations.length === 0) {
          // biome-ignore lint/suspicious/noArrayIndexKey: passages are fixed text in a fixed order
          return <span key={index}>{own}</span>;
        }
        const [before, word] = lastWord(own);
        return (
          // biome-ignore lint/suspicious/noArrayIndexKey: passages are fixed text in a fixed order
          <span key={index}>
            {before}
            <span className="nb">
              {word}
              {passage.citations.map((citation) => (
                <span key={citation.label}>
                  {" "}
                  <Chip citation={citation} runId={runId} onCite={onCite} />
                </span>
              ))}
              {lead[index + 1] ?? ""}
            </span>
          </span>
        );
      })}
    </>
  );
}

/** One citation: a link to its tool call, or plain text when the run has no such call. */
function Chip({
  citation,
  runId,
  onCite,
}: {
  citation: Citation;
  runId: string | null;
  onCite?: (label: string) => void;
}) {
  if (citation.seq === null || runId === null) {
    return (
      <span className="cite cite-missing">
        {citation.label}
        <span className="missing"> no such call</span>
      </span>
    );
  }
  const target = { run: runId, step: "answer", cite: citation.label };
  return (
    <a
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
}
