import { type ComponentProps, type MouseEvent, useEffect } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { ViewLinks } from "../common/TopBar.tsx";
import { CovariatesTest } from "../design/CovariatesTest.tsx";
import { ProposalTest } from "../design/ProposalTest.tsx";
import { setView, type View, viewHref } from "../lib/url.ts";
import { Contents } from "./Contents.tsx";
import cloud from "./cloud.svg";
import text from "./design.md?raw";
import { contentsOf } from "./headings.ts";
import howItWorks from "./how-it-works.svg";
import oneHour from "./one-hour.svg";
import { slug } from "./slug.ts";

/**
 * The diagrams the write-up names by file: the address Vite gives each, and its viewBox
 * size, so the page keeps its space before it loads and nothing below it moves.
 */
const DIAGRAMS: Record<string, { src: string; width: number; height: number }> = {
  "cloud.svg": { src: cloud, width: 880, height: 608 },
  "how-it-works.svg": { src: howItWorks, width: 900, height: 580 },
  "one-hour.svg": { src: oneHour, width: 880, height: 420 },
};

/** The design tests a line `[[test:<name>]]` in the write-up puts in its place. */
const TESTS: Record<string, () => React.JSX.Element> = {
  covariates: CovariatesTest,
  proposal: ProposalTest,
};

const TEST_LINE = /^\[\[test:([a-z]+)\]\]$/m;

/** A side note: the lines between `[[aside]]` and `[[/aside]]` go in a box of their own. */
const ASIDE_LINES = /^\[\[aside\]\]$([\s\S]*?)^\[\[\/aside\]\]$/m;

/**
 * The write-up cut at each side note: the main text, then a side note's text, then the main
 * text, and so on. Each piece is cut again at its test lines when it's drawn.
 */
const PIECES = text.split(ASIDE_LINES);

/** The sections and steps the contents list. */
const ENTRIES = contentsOf(text);

/** The change of view a `?page=...` link in the write-up asks for. */
function tabChanges(href: string): Partial<View> {
  const page = new URLSearchParams(href).get("page");
  return { page: page === "hours" ? null : page, run: null, step: null, cite: null };
}

/**
 * A link in the write-up. A tab of this dashboard (`?page=...`) opens in place and keeps
 * the week and run set, as the top bar's links do; a heading on this tab (`#...`) scrolls
 * to it; a web page opens in a new tab. A path in the repo isn't served here, so only its
 * words are shown, not a link that goes nowhere.
 */
function Link({ href = "", children }: ComponentProps<"a">) {
  if (href.startsWith("?")) {
    const changes = tabChanges(href);
    const open = (event: MouseEvent<HTMLAnchorElement>) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
      event.preventDefault();
      setView(changes);
      window.scrollTo(0, 0);
    };
    return (
      <a href={viewHref(changes)} onClick={open}>
        {children}
      </a>
    );
  }
  if (href.startsWith("#")) return <a href={href}>{children}</a>;
  if (/^https?:/.test(href)) {
    return (
      <a href={href} target="_blank" rel="noreferrer">
        {children}
      </a>
    );
  }
  return <>{children}</>;
}

const COMPONENTS: Components = {
  a: Link,
  h2: ({ children }) => <h2 id={slug(children)}>{children}</h2>,
  h3: ({ children }) => <h3 id={slug(children)}>{children}</h3>,
  h4: ({ children }) => <h4 id={slug(children)}>{children}</h4>,
  blockquote: ({ children }) => (
    <aside className="callout" aria-label="Key metric">
      {children}
    </aside>
  ),
  img: ({ src = "", alt = "" }) => (
    <img
      className="diagram"
      src={DIAGRAMS[src]?.src ?? src}
      width={DIAGRAMS[src]?.width}
      height={DIAGRAMS[src]?.height}
      alt={alt}
      loading="lazy"
    />
  ),
  table: ({ children }) => (
    <div className="table-scroll">
      <table>{children}</table>
    </div>
  ),
};

/** The heading id a link's #section names; a broken %-escape is read as typed, never thrown. */
function sectionId(hash: string): string {
  const raw = hash.slice(1);
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/** Markdown, with each `[[test:<name>]]` line drawn as that design test's figure. */
function Piece({ text: piece }: { text: string }) {
  return piece.split(TEST_LINE).map((part, i) => {
    if (i % 2 === 0) {
      return (
        // biome-ignore lint/suspicious/noArrayIndexKey: the parts are fixed at build time and never reorder
        <ReactMarkdown key={i} remarkPlugins={[remarkGfm]} components={COMPONENTS}>
          {part}
        </ReactMarkdown>
      );
    }
    const Test = TESTS[part];
    if (!Test) throw new Error(`The write-up names a test this page doesn't have: ${part}`);
    return <Test key={part} />;
  });
}

/** The Design tab: the system's write-up, with its design tests, the same for every day. */
export function WriteupView() {
  // The browser looks for a link's #section before the text is drawn, so it finds nothing;
  // once the text is in, go there.
  useEffect(() => {
    const id = sectionId(window.location.hash);
    if (id) document.getElementById(id)?.scrollIntoView();
  }, []);
  return (
    <main className="scores-main">
      <div className="topline">
        <ViewLinks page="about" />
      </div>
      <Contents entries={ENTRIES} />
      <article className="writeup">
        {PIECES.map((piece, i) =>
          i % 2 === 0 ? (
            // biome-ignore lint/suspicious/noArrayIndexKey: the pieces are fixed at build time and never reorder
            <Piece key={i} text={piece} />
          ) : (
            // biome-ignore lint/suspicious/noArrayIndexKey: the pieces are fixed at build time and never reorder
            <aside key={i} className="side-box" aria-label="Side note">
              <Piece text={piece} />
            </aside>
          ),
        )}
      </article>
    </main>
  );
}
