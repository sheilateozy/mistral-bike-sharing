import { slug } from "./slug.ts";

/** One line of the contents: a section (level 2) or a step inside one (level 3). */
export type Entry = { level: 2 | 3; title: string; id: string };

const HEADING = /^(#{2,3}) (.+)$/;

/** A heading's words without its Markdown: `_x_`, `**x**`, `` `x` `` and `[x](y)` read as x. */
function plain(markdown: string): string {
  return markdown
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[`*_]/g, "")
    .trim();
}

/** The write-up's sections and steps, in order; a line inside a code block is never one. */
export function contentsOf(markdown: string): Entry[] {
  const entries: Entry[] = [];
  let inCode = false;
  for (const line of markdown.split("\n")) {
    if (line.startsWith("```")) inCode = !inCode;
    const match = inCode ? null : HEADING.exec(line);
    if (!match?.[1] || !match[2]) continue;
    const title = plain(match[2]);
    entries.push({ level: match[1].length === 2 ? 2 : 3, title, id: slug(title) });
  }
  return entries;
}
