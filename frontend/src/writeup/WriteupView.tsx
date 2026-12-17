import type { ComponentProps, MouseEvent } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { ViewLinks } from "../common/TopBar.tsx";
import { setView } from "../lib/url.ts";
import cloud from "./cloud.svg";
import text from "./design.md?raw";
import howItWorks from "./how-it-works.svg";
import oneHour from "./one-hour.svg";
import { slug } from "./slug.ts";

/** The diagrams the write-up names by file, as the addresses Vite gives them. */
const DIAGRAMS: Record<string, string> = {
  "cloud.svg": cloud,
  "how-it-works.svg": howItWorks,
  "one-hour.svg": oneHour,
};

/** Opens another tab of this dashboard in place, as its own top-bar link does. */
function openTab(event: MouseEvent<HTMLAnchorElement>, page: string | null): void {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
  event.preventDefault();
  setView({ page, run: null, step: null, cite: null });
  window.scrollTo(0, 0);
}

/**
 * A link in the write-up. A tab of this dashboard (`?page=...`) opens in place; a heading
 * on this tab (`#...`) scrolls to it; a web page opens in a new tab. A path in the repo
 * isn't served here, so it reads as code, not as a link that goes nowhere.
 */
function Link({ href = "", children }: ComponentProps<"a">) {
  if (href.startsWith("?")) {
    const page = new URLSearchParams(href).get("page");
    const shown = page === "hours" ? null : page;
    return (
      <a href={href} onClick={(event) => openTab(event, shown)}>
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
  blockquote: ({ children }) => <aside className="callout">{children}</aside>,
  img: ({ src = "", alt = "" }) => (
    <img className="diagram" src={DIAGRAMS[src] ?? src} alt={alt} loading="lazy" />
  ),
  table: ({ children }) => (
    <div className="table-scroll">
      <table>{children}</table>
    </div>
  ),
};

/** The Design tab: the system's write-up, the same for every day and run set. */
export function WriteupView() {
  return (
    <main className="scores-main">
      <div className="topline">
        <ViewLinks page="about" />
      </div>
      <article className="writeup">
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
          {text}
        </ReactMarkdown>
      </article>
    </main>
  );
}
