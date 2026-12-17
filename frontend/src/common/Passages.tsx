import type { Citation, Fact, Passage } from "../lib/api.ts";
import { setView, viewHref } from "../lib/url.ts";
import { FactBox } from "./Marks.tsx";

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
 *
 * Once the grounding judge has read the run, a chip is cream when every fact resting on
 * it was backed and pink when one wasn't, and a click (or hover) opens the judge's
 * evaluation of those facts, with the way into the trace inside it. A failed fact that
 * cites nothing gets a pink "no source" badge after it.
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
          if (passage.facts?.length) {
            const [before, word] = lastWord(own);
            return (
              // biome-ignore lint/suspicious/noArrayIndexKey: passages are fixed text in a fixed order
              <span key={index}>
                {before}
                <span className="nb">
                  {word} <NoSource facts={passage.facts} />
                </span>
              </span>
            );
          }
          // biome-ignore lint/suspicious/noArrayIndexKey: passages are fixed text in a fixed order
          return <span key={index}>{own}</span>;
        }
        const [before, word] = lastWord(own);
        return (
          // biome-ignore lint/suspicious/noArrayIndexKey: passages are fixed text in a fixed order
          <span key={index}>
            {before}
            <span className="nb">
              {word}{" "}
              <Badge
                citations={passage.citations}
                facts={passage.facts}
                runId={runId}
                onCite={onCite}
              />
              {lead[index + 1] ?? ""}
            </span>
          </span>
        );
      })}
    </>
  );
}

/** A failed fact that cites no source: a pink badge that opens why it failed. */
function NoSource({ facts }: { facts: Fact[] }) {
  return (
    <FactBox facts={facts} name="No source">
      <span className="cite-part">no source</span>
    </FactBox>
  );
}

/** Where a label leads in the trace, or null when the run has no such call. */
function targetOf(citation: Citation, runId: string | null) {
  if (citation.label === "context" || citation.seq === null || runId === null) return null;
  return { run: runId, step: "answer", cite: citation.label };
}

/** Open a label's tool call: in place in the trace (`onCite`), or by the address. */
function go(
  event: React.MouseEvent,
  citation: Citation,
  runId: string | null,
  onCite?: (label: string) => void,
) {
  const target = targetOf(citation, runId);
  event.preventDefault();
  event.stopPropagation();
  if (!target) return;
  if (onCite) onCite(citation.label);
  else setView(target);
}

/**
 * One bracket's labels as one joined badge, such as w1 | w5 | w13: the judge checks a
 * fact against all its sources together. With judged facts the badge wears their colour
 * and a click opens the judge's evaluation, which holds one link into the trace for each
 * source. Without, each label is its own link to its tool call.
 */
function Badge({
  citations,
  facts,
  runId,
  onCite,
}: {
  citations: Citation[];
  facts: Fact[] | null;
  runId: string | null;
  onCite?: (label: string) => void;
}) {
  if (!facts?.length) {
    return (
      <span className="cite">
        {citations.map((citation) => (
          <Part key={citation.label} citation={citation} runId={runId} onCite={onCite} />
        ))}
      </span>
    );
  }
  const reachable = citations.filter((citation) => targetOf(citation, runId));
  return (
    <FactBox
      facts={facts}
      name={`Source ${citations.map((citation) => citation.label).join(", ")}`}
      links={
        reachable.length
          ? (close) =>
              reachable.map((citation) => (
                <a
                  key={citation.label}
                  href={viewHref(
                    targetOf(citation, runId) as NonNullable<ReturnType<typeof targetOf>>,
                  )}
                  onClick={(event) => {
                    close();
                    go(event, citation, runId, onCite);
                  }}
                >
                  See {citation.label} in the trace
                </a>
              ))
          : undefined
      }
    >
      {citations.map((citation) => (
        <span
          key={citation.label}
          className={`cite-part${targetOf(citation, runId) || citation.label === "context" ? "" : " cite-missing"}`}
        >
          {citation.label}
          {!targetOf(citation, runId) && citation.label !== "context" && (
            <span className="missing"> no such call</span>
          )}
        </span>
      ))}
    </FactBox>
  );
}

/**
 * One label of an unjudged badge: a link that opens its tool call in the trace, or plain
 * text when the run has no such call.
 */
function Part({
  citation,
  runId,
  onCite,
}: {
  citation: Citation;
  runId: string | null;
  onCite?: (label: string) => void;
}) {
  const target = targetOf(citation, runId);
  if (citation.label === "context") return <span className="cite-part">context</span>;
  if (!target) {
    return (
      <span className="cite-part cite-missing">
        {citation.label}
        <span className="missing"> no such call</span>
      </span>
    );
  }
  return (
    <a
      className="cite-part"
      href={viewHref(target)}
      onClick={(event) => go(event, citation, runId, onCite)}
    >
      {citation.label}
    </a>
  );
}
