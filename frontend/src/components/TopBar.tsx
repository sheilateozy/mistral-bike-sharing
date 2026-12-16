import { useEffect, useId, useState } from "react";
import type { RunSet, Source, SourceName } from "../api.ts";
import { setView, viewHref } from "../url.ts";
import { SetPicker } from "./SetPicker.tsx";

/** The days each week covers, said after its name in a quieter weight. */
const DAYS: Record<SourceName, string> = {
  development: "(5–11 Dec)",
  live: "(12–18 Dec)",
};

/**
 * The controls, top right: on the development week the run set picker, then the switch
 * between the two weeks and a note on what each is. A build that offers one week shows
 * none of them.
 */
export function DevControls({
  sources,
  current,
  sets,
  runSet,
}: {
  sources: Source[];
  current: Source | undefined;
  sets: RunSet[];
  runSet: RunSet | undefined;
}) {
  if (sources.length < 2) return null;
  return (
    <div className="dev-controls">
      {runSet?.run_kind === "replay" && sets.length > 0 && (
        <SetPicker sets={sets} runSet={runSet} />
      )}
      <fieldset className="switch" aria-label="Runs">
        {sources.map((source) => (
          <button
            key={source.name}
            type="button"
            aria-pressed={source.name === current?.name}
            data-state={source.state === "ready" ? "up" : "down"}
            title={source.message ?? undefined}
            onClick={() =>
              setView({
                source: source.name,
                label: null,
                hour: null,
                run: null,
                step: null,
                cite: null,
              })
            }
          >
            {source.title} <span className="days">{DAYS[source.name]}</span>
          </button>
        ))}
      </fieldset>
      <AboutWeeks />
    </div>
  );
}

/**
 * A small info mark after the switch. Hover or keyboard focus opens a note on the two weeks;
 * Escape, or leaving the mark and its note, closes it.
 */
function AboutWeeks() {
  const [open, setOpen] = useState(false);
  const note = useId();
  // Escape closes the note however it was opened, by hover or by focus.
  useEffect(() => {
    if (!open) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [open]);
  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: hover only keeps the note open while the pointer is on it; the button is the control
    <span
      className="about-weeks"
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        className="info"
        aria-label="About development and live runs"
        aria-describedby={note}
        aria-expanded={open}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}
      >
        {/* A solid disc in the switch's track colour, holding a dot and a short stem. */}
        <svg className="info-mark" width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
          <circle className="info-disc" cx="10" cy="10" r="10" />
          <circle className="info-glyph-dot" cx="10" cy="6.1" r="1.25" />
          <path className="info-glyph-stem" d="M10 9.2v5" />
        </svg>
      </button>
      <span id={note} role="tooltip" className="about-note" hidden={!open}>
        <span>
          <strong>Development runs</strong>: Used to improve the agent.
        </span>
        <span>
          <strong>Live runs</strong>: The take-home week, where agent ran live on unseen days.
        </span>
      </span>
    </span>
  );
}

/**
 * The two views of the chosen run set, top left: its hours and its scores. Both keep
 * the week and run set; the current one is marked.
 */
export function ViewLinks({ page }: { page: "hours" | "scores" }) {
  const links = [
    { name: "hours", text: "Agent decisions", changes: { page: null } },
    {
      name: "scores",
      text: "Evaluation scores",
      changes: { page: "scores", run: null, step: null, cite: null },
    },
  ] as const;
  return (
    <nav className="view-links" aria-label="Views">
      {links.map((link) => (
        <a
          key={link.name}
          href={viewHref(link.changes)}
          aria-current={link.name === page ? "page" : undefined}
          onClick={(event) => {
            if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
            event.preventDefault();
            setView(link.changes);
          }}
        >
          {link.text}
        </a>
      ))}
    </nav>
  );
}
