import { type ReactNode, type RefObject, useEffect, useEffectEvent, useId, useRef } from "react";
import type { Fact, Verdict } from "../api.ts";

/** Room kept between a pop-up and its button, and between a pop-up and the window's edge. */
const GAP = 6;
const EDGE = 8;

/**
 * Put `pop` just under `anchor`, or above it when there is no room below, and inside the
 * window. Pop-ups sit in the browser's top layer, so no map or panel edge clips them;
 * this keeps them on screen too.
 */
function placeBeside(anchor: HTMLElement, pop: HTMLElement) {
  const a = anchor.getBoundingClientRect();
  const p = pop.getBoundingClientRect();
  const below = a.bottom + GAP;
  const above = a.top - GAP - p.height;
  const top = below + p.height > window.innerHeight - EDGE && above >= EDGE ? above : below;
  const left = Math.min(Math.max(EDGE, a.left), window.innerWidth - EDGE - p.width);
  pop.style.top = `${Math.max(EDGE, top)}px`;
  pop.style.left = `${Math.max(EDGE, left)}px`;
}

/** While `pop` is open, keep it beside `anchor` as the page or a panel scrolls. */
function useFollow(
  anchor: RefObject<HTMLElement | null>,
  pop: RefObject<HTMLElement | null>,
  onClose?: () => void,
) {
  // The latest `onClose`, read when the pop-up closes, without re-running the effect.
  const closed = useEffectEvent(() => onClose?.());
  useEffect(() => {
    const element = pop.current;
    if (!element) return;
    const follow = () => {
      if (anchor.current && pop.current) placeBeside(anchor.current, pop.current);
    };
    const onToggle = (event: Event) => {
      if ((event as ToggleEvent).newState === "open") {
        follow();
        window.addEventListener("scroll", follow, true);
        window.addEventListener("resize", follow);
      } else {
        window.removeEventListener("scroll", follow, true);
        window.removeEventListener("resize", follow);
        closed();
      }
    };
    element.addEventListener("toggle", onToggle);
    return () => {
      element.removeEventListener("toggle", onToggle);
      window.removeEventListener("scroll", follow, true);
      window.removeEventListener("resize", follow);
    };
  }, [anchor, pop]);
}

/**
 * The trace judge's mark, shown only for a problem: a sound move or report shows
 * nothing. Otherwise a pink ring and "Weak reasoning" (or the flag's own words, such as
 * "Missed a report"); a click opens the judge's reasons in a small pop-up, which Escape,
 * its close button or a click elsewhere closes, and focus then goes back to the mark.
 */
export function SoundMark({
  verdict,
  what,
  label = "Weak reasoning",
}: {
  verdict: Verdict;
  what: string;
  label?: string;
}) {
  return verdict.sound ? null : <WeakMark verdict={verdict} what={what} label={label} />;
}

function WeakMark({ verdict, what, label }: { verdict: Verdict; what: string; label: string }) {
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLSpanElement>(null);
  useFollow(button, pop, () => {
    // Escape returns focus by itself; after a click on nothing focusable, return it here.
    const now = document.activeElement;
    if (now === null || now === document.body || pop.current?.contains(now)) {
      button.current?.focus();
    }
  });
  return (
    <span className="sound-mark-wrap">
      <button
        ref={button}
        type="button"
        className="sound-mark"
        popoverTarget={id}
        aria-label={`${what}: ${label.toLowerCase()}. Show why the reasoning is weak`}
        onClick={(event) => event.stopPropagation()}
      >
        <i className="judge-dot" data-sound="false" aria-hidden="true" />
        {label}
      </button>
      {/* A pop-up inside a card: a click in it must not open or close the card. */}
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: only stops the click reaching the card */}
      <span
        ref={pop}
        id={id}
        popover="auto"
        role="dialog"
        aria-label="Why the reasoning is weak"
        className="mark-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <span className="mark-pop-head">
          <i className="judge-dot" data-sound="false" aria-hidden="true" />
          Why the reasoning is weak
        </span>
        <span className="mark-pop-body">{verdict.reasons}</span>
        <button
          type="button"
          className="mark-pop-close"
          popoverTarget={id}
          popoverTargetAction="hide"
          aria-label="Close"
        >
          ×
        </button>
      </span>
    </span>
  );
}

/** The flag a run gets, on its own line, when the judge found a report it should have filed. */
export function MissedReport({ verdict }: { verdict: Verdict }) {
  return (
    <p className="missed-report">
      <SoundMark verdict={verdict} what="Report decision" label="Missed a report" />
    </p>
  );
}

/** Quotation marks the agent's excerpt may already carry at either end. */
const QUOTES = /^["“”]|["“”]$/g;

/** The agent's words in curly quotation marks, never doubled. */
function quoted(text: string): string {
  return `\u201c${text.trim().replace(QUOTES, "")}\u201d`;
}

/** Each fact once (a failed copy wins), the failed ones first, otherwise in reason order. */
function listed(facts: Fact[]): Fact[] {
  const once = new Map<string, Fact>();
  for (const fact of facts) {
    const seen = once.get(fact.text);
    if (!seen || (seen.supported && !fact.supported)) once.set(fact.text, fact);
  }
  const all = [...once.values()];
  return [...all.filter((fact) => !fact.supported), ...all.filter((fact) => fact.supported)];
}

/**
 * A fact's quoted words with its verdict badge just after the closing quotation mark.
 * The last word and the badge never part, so the badge never starts a line alone.
 */
function Quote({ text, supported }: { text: string; supported: boolean }) {
  const at = text.lastIndexOf(" ") + 1;
  return (
    <span className="fact-tip-text">
      {text.slice(0, at)}
      <span className="fact-tip-end">
        {text.slice(at)}
        <span className="fact-tip-verdict">{supported ? "Backed" : "Not backed"}</span>
      </span>
    </span>
  );
}

/** What wires a badge to its hover box: the props for the whole badge, and the box's id. */
export interface TipWire {
  group: {
    ref: RefObject<HTMLElement | null>;
    onMouseEnter: () => void;
    onMouseLeave: () => void;
    onFocus: () => void;
    onBlur: (event: { relatedTarget: EventTarget | null }) => void;
    onKeyDown: (event: { key: string }) => void;
  };
  describedBy: string;
}

/**
 * A badge's hover box: the facts that rest on it, each in the agent's words, then
 * "Backed" or "Not backed", then why. It opens on hover or focus anywhere on the badge
 * and stays, in one place, while the pointer or focus moves between the badge's labels
 * or onto the box; Escape closes it. `children` renders the badge from `TipWire`.
 */
export function FactTip({
  facts,
  children,
}: {
  facts: Fact[];
  children: (wire: TipWire) => ReactNode;
}) {
  const id = useId();
  const anchor = useRef<HTMLElement | null>(null);
  const pop = useRef<HTMLSpanElement>(null);
  const timer = useRef<number | undefined>(undefined);
  useFollow(anchor, pop);
  const show = () => {
    window.clearTimeout(timer.current);
    if (pop.current && !pop.current.matches(":popover-open")) pop.current.showPopover();
  };
  const hide = () => {
    window.clearTimeout(timer.current);
    if (pop.current?.matches(":popover-open")) pop.current.hidePopover();
  };
  // A short wait, so the pointer can cross the gap onto the box and stay there.
  const hideSoon = () => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(hide, 150);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <>
      {children({
        group: {
          ref: anchor,
          onMouseEnter: show,
          onMouseLeave: hideSoon,
          onFocus: show,
          onBlur: (event) => {
            // Focus moving to the badge's next label keeps the box as it is.
            const next = event.relatedTarget;
            if (next instanceof Node && anchor.current?.contains(next)) return;
            hide();
          },
          onKeyDown: (event) => {
            if (event.key === "Escape") hide();
          },
        },
        describedBy: id,
      })}
      <span
        ref={pop}
        id={id}
        popover="manual"
        role="tooltip"
        className="fact-tip"
        onMouseEnter={show}
        onMouseLeave={hideSoon}
      >
        {listed(facts).map((fact) => (
          <span key={fact.text} className="fact-tip-row" data-supported={fact.supported}>
            <Quote text={quoted(fact.text)} supported={fact.supported} />
            {fact.why && <span className="fact-tip-why">{fact.why}</span>}
          </span>
        ))}
      </span>
    </>
  );
}
