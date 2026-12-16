import { useEffect, useId, useState } from "react";
import type { RunSet, Source, SourceName } from "../api.ts";
import { setView } from "../url.ts";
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
      <fieldset className="switch" aria-label="Week">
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
 * A small "i" after the switch. Hover or keyboard focus opens a note on the two weeks;
 * Escape, or leaving the "i" and its note, closes it.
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
        aria-label="About the two weeks"
        aria-describedby={note}
        aria-expanded={open}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}
      >
        i
      </button>
      <span id={note} role="tooltip" className="about-note" hidden={!open}>
        <span>
          <strong>Development week</strong>, 5 to 11 December. The days we tuned the agent on. It
          ran on these hours afterwards, not at the time.
        </span>
        <span>
          <strong>Live week</strong>, 12 to 18 December. The take-home week. The agent runs every
          hour as it happens, and nothing was tuned on these days.
        </span>
      </span>
    </span>
  );
}
