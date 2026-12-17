import { isValidElement, type ReactNode } from "react";

/** The words of a heading, however its Markdown nested them. */
function words(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(words).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return words(node.props.children);
  return "";
}

/** A heading's anchor, the way GitHub makes one: "Why the agent…" becomes "why-the-agent…". */
export function slug(children: ReactNode): string {
  return words(children)
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s-]/gu, "")
    .trim()
    .replace(/\s+/g, "-");
}
