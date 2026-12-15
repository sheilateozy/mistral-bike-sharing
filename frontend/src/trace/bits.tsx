/** Small pieces the trace view reuses: folding long text, and Markdown. */
import { useState } from "react";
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

/** Markdown from the agent's prompts, with tables; raw HTML in it is never rendered. */
export function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}
