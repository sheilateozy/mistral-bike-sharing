/** Small pieces the trace view reuses: folding long text, Markdown, JSON. */
import { type ReactNode, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Long content shown in part, with a button to show the rest. Nothing is hidden for
 * good: the button always shows how much more there is.
 */
export function FoldText({ text, lines = 14 }: { text: string; lines?: number }) {
  const [open, setOpen] = useState(false);
  const all = text.split("\n");
  const long = all.length > lines || text.length > lines * 120;
  if (!long) return <>{text}</>;
  const shown = open
    ? text
    : all
        .slice(0, lines)
        .join("\n")
        .slice(0, lines * 120);
  return (
    <>
      {shown}
      {!open && "…"}
      <br />
      <button type="button" className="fold-toggle" onClick={() => setOpen(!open)}>
        {open ? "Show less" : `Show all (${all.length} lines)`}
      </button>
    </>
  );
}

/** Children shown only after a click, for long tables and raw payloads. */
export function FoldBlock({ label, children }: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div>
      <button
        type="button"
        className="fold-toggle"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {open ? `Hide ${label}` : `Show ${label}`}
      </button>
      {open && children}
    </div>
  );
}

/** Markdown from the agent's prompts, with tables; raw HTML in it is never rendered. */
export function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}

/** A value as indented JSON. */
export function Json({ value }: { value: unknown }) {
  return <pre className="code">{JSON.stringify(value, null, 2)}</pre>;
}

/** The exact text the model got back, pretty-printed when it is JSON. */
export function Seen({ text }: { text: string }) {
  let shown = text;
  try {
    shown = JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    // Not JSON: show it as it was sent.
  }
  return (
    <pre className="code">
      <FoldText text={shown} lines={40} />
    </pre>
  );
}
