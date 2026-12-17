import { useEffect, useState } from "react";
import type { Entry } from "./headings.ts";

/**
 * The write-up's contents, kept out of the way: a button at the left opens them, and
 * choosing a section, pressing Escape or clicking outside puts them away.
 */
export function Contents({ entries }: { entries: Entry[] }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [open]);
  return (
    <>
      <button
        type="button"
        className="contents-button"
        aria-expanded={open}
        aria-controls="writeup-contents"
        onClick={() => setOpen(!open)}
      >
        Contents
      </button>
      {open && (
        <button
          type="button"
          className="contents-backdrop"
          aria-label="Close the contents"
          tabIndex={-1}
          onClick={() => setOpen(false)}
        />
      )}
      <nav id="writeup-contents" className="contents" aria-label="Contents" hidden={!open}>
        <ol>
          {entries.map((entry) => (
            <li key={entry.id} className={entry.level === 3 ? "step" : undefined}>
              <a href={`#${entry.id}`} onClick={() => setOpen(false)}>
                {entry.title}
              </a>
            </li>
          ))}
        </ol>
      </nav>
    </>
  );
}
