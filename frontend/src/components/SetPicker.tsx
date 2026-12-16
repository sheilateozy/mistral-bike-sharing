import { useEffect, useId, useRef, useState } from "react";
import type { RunSet } from "../api.ts";
import { setView } from "../url.ts";
import { isRunning, shortName, whatItCovers, whenRun } from "./runSets.ts";

/**
 * The run set picker: a button showing the chosen set, opening a list of every set,
 * newest first, each named from its data on two lines. A disclosure, not a native
 * select, because a native option holds one line only. Escape or a click outside closes it.
 */
export function SetPicker({ sets, runSet }: { sets: RunSet[]; runSet: RunSet }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const listId = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      setOpen(false);
      button.current?.focus();
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  const choose = (set: RunSet) => {
    setOpen(false);
    button.current?.focus();
    if (set.label === runSet.label) return;
    setView({ label: set.label, day: null, hour: null, run: null, step: null, cite: null });
  };

  return (
    <div className="set-picker" ref={box}>
      <button
        ref={button}
        type="button"
        className="picker"
        aria-label={`Run set: ${shortName(runSet)}`}
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen(!open)}
      >
        <span>{shortName(runSet)}</span>
        <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
          <path d="m2.5 4.5 3.5 3.5 3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.6" />
        </svg>
      </button>
      {open && (
        <div className="set-list" id={listId}>
          <p className="set-list-note">Newest first, in Paris time</p>
          <ul aria-label="Run sets">
            {sets.map((set) => (
              <li key={set.label ?? "live"}>
                <button
                  type="button"
                  className="set-choice"
                  aria-current={set.label === runSet.label}
                  onClick={() => choose(set)}
                >
                  <span className="set-when">
                    {whenRun(set)}
                    {isRunning(set) && <span className="set-running">running</span>}
                  </span>
                  <span className="set-covers">{whatItCovers(set)}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
