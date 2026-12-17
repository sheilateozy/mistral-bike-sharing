import { useEffect, useId, useState } from "react";
import type { RunSet, Source } from "../lib/api.ts";
import { dateInParis } from "../lib/time.ts";
import { setView, viewHref } from "../lib/url.ts";
import { isBuiltExample } from "./runSets.ts";
import { openingHour, type WeekDay } from "./week.ts";

const stripDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  weekday: "short",
  day: "numeric",
});
const fullDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  weekday: "long",
  day: "numeric",
  month: "long",
});

/** A Paris calendar day as its parts: "Sat" and "5", and "Saturday 5 December". */
function dayWords(day: string): { weekday: string; date: string; full: string } {
  const at = new Date(`${day}T12:00:00Z`);
  const [weekday = "", date = ""] = stripDay.format(at).replace(",", "").split(" ");
  return { weekday, date, full: fullDay.format(at).replace(",", "") };
}

/**
 * The week's seven days, one click each: the chosen day marked, a day with no runs
 * dimmed. A day opens on the same time of day if it ran then, else on its last run.
 */
function DayStrip({
  week,
  day,
  clock,
}: {
  week: WeekDay[];
  day: string | null;
  clock: string | null;
}) {
  return (
    <nav className="day-strip" aria-label="Days">
      {week.map((one) => {
        const words = dayWords(one.day);
        const hour = openingHour(one, clock);
        return (
          <button
            key={one.day}
            type="button"
            aria-label={hour ? words.full : `${words.full}, no runs`}
            aria-current={one.day === day ? "date" : undefined}
            disabled={!hour}
            onClick={() =>
              hour && setView({ label: null, hour, run: null, step: null, cite: null })
            }
          >
            <span className="weekday">{words.weekday}</span>
            <span className="date">{words.date}</span>
          </button>
        );
      })}
    </nav>
  );
}

/**
 * The controls, top right: the week's days, then the switch between the two weeks and a
 * note on what each is. A built example opened from a link says so before the days. A
 * build that offers one week shows only the days.
 */
export function DevControls({
  sources,
  current,
  runSet,
  week,
  clock,
}: {
  sources: Source[];
  current: Source | undefined;
  runSet: RunSet | undefined;
  week: WeekDay[];
  clock: string | null;
}) {
  const day = clock === null ? null : dateInParis(clock);
  return (
    <div className="dev-controls">
      {runSet && isBuiltExample(runSet) && <span className="built-tag">Built example</span>}
      {week.length > 0 && <DayStrip week={week} day={day} clock={clock} />}
      {sources.length > 1 && (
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
              {source.title}
            </button>
          ))}
        </fieldset>
      )}
      {sources.length > 1 && <AboutWeeks />}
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
 * The page's views, top left: the write-up first, then the chosen run set's hours and its
 * scores, then the tests behind the design. All keep the week and run set; the current one
 * is marked.
 */
export function ViewLinks({ page }: { page: "about" | "hours" | "scores" | "design" }) {
  const links = [
    {
      name: "about",
      text: "Design",
      changes: { page: "about", run: null, step: null, cite: null },
    },
    { name: "hours", text: "Agent runs", changes: { page: null } },
    {
      name: "scores",
      text: "Evaluation scores",
      changes: { page: "scores", run: null, step: null, cite: null },
    },
    {
      name: "design",
      text: "Why this design",
      changes: { page: "design", run: null, step: null, cite: null },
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
