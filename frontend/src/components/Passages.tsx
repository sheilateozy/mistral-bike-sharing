import type { Citation, Fact, Passage } from "../api.ts";
import { setView, viewHref } from "../url.ts";
import { FactTip } from "./Marks.tsx";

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
 * it was backed and pink when one wasn't; hovering or focusing it lists those facts. A
 * failed fact that cites nothing gets a pink "no source" badge after it.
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
              {word}
              {passage.citations.map((citation) => (
                <span key={citation.label}>
                  {" "}
                  <Chip citation={citation} facts={passage.facts} runId={runId} onCite={onCite} />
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

/** Whether every fact resting on a badge was backed by its source. */
function backed(facts: Fact[]): boolean {
  return facts.every((fact) => fact.supported);
}

/** A failed fact that cites no source: a pink badge whose hover box says why it failed. */
function NoSource({ facts }: { facts: Fact[] }) {
  return (
    <FactTip facts={facts}>
      {({ ref, ...wire }) => (
        <span
          ref={ref as React.RefObject<HTMLSpanElement | null>}
          // biome-ignore lint/a11y/noNoninteractiveTabindex: the keyboard must reach its hover box
          tabIndex={0}
          className="cite"
          data-facts="unbacked"
          {...wire}
        >
          no source
        </span>
      )}
    </FactTip>
  );
}

/**
 * One citation: a link to its tool call, or plain text when the run has no such call.
 * With judged facts it wears their colour and lists them on hover or focus.
 */
function Chip({
  citation,
  facts,
  runId,
  onCite,
}: {
  citation: Citation;
  facts: Fact[] | null;
  runId: string | null;
  onCite?: (label: string) => void;
}) {
  if (!facts?.length) return <PlainChip citation={citation} runId={runId} onCite={onCite} />;
  const tone = backed(facts) ? "backed" : "unbacked";
  return (
    <FactTip facts={facts}>
      {({ ref, ...wire }) =>
        citation.label === "context" || citation.seq === null || runId === null ? (
          <span
            ref={ref as React.RefObject<HTMLSpanElement | null>}
            // biome-ignore lint/a11y/noNoninteractiveTabindex: the keyboard must reach its hover box
            tabIndex={0}
            className={citation.label === "context" ? "cite" : "cite cite-missing"}
            data-facts={tone}
            {...wire}
          >
            {citation.label}
            {citation.label !== "context" && <span className="missing"> no such call</span>}
          </span>
        ) : (
          <CallLink
            citation={citation}
            runId={runId}
            onCite={onCite}
            tone={tone}
            wire={{ ...wire, ref: ref as React.RefObject<HTMLAnchorElement | null> }}
          />
        )
      }
    </FactTip>
  );
}

/** A citation link that opens its tool call in the trace. */
function CallLink({
  citation,
  runId,
  onCite,
  tone,
  wire,
}: {
  citation: Citation;
  runId: string;
  onCite?: (label: string) => void;
  tone?: "backed" | "unbacked";
  wire?: React.ComponentProps<"a">;
}) {
  const target = { run: runId, step: "answer", cite: citation.label };
  return (
    <a
      {...wire}
      className="cite"
      data-facts={tone}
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

/** A citation no judge has read: a quiet link, or plain text when the run has no such call. */
function PlainChip({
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
  return <CallLink citation={citation} runId={runId} onCite={onCite} />;
}
