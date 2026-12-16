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
 * The trace judge's verdict on a move or a report: "Sound reasoning" (quiet: an outline
 * and a filled cream dot) or "Weak reasoning" (pink, with a ring), or the flag's own
 * words, such as "Missed a report". Hover or focus opens the judge's reasons; a click
 * keeps them open until Escape, the close button or a click elsewhere, and focus then
 * goes back to the badge. The pointer can move onto the open box without closing it.
 */
export function SoundMark({
  verdict,
  what,
  label,
}: {
  verdict: Verdict;
  what: string;
  label?: string;
}) {
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLSpanElement>(null);
  const pinned = useRef(false);
  // Set while focus goes back to the badge, so that focus doesn't open the box again.
  const returning = useRef(false);
  const timer = useRef<number | undefined>(undefined);
  const said = label ?? (verdict.sound ? "Sound reasoning" : "Weak reasoning");
  const title = `Why the agent's reasoning is ${verdict.sound ? "sound" : "weak"}`;
  useFollow(button, pop, () => {
    const wasPinned = pinned.current;
    pinned.current = false;
    // After a pinned box closes on nothing focusable, focus goes back to the badge;
    // a box that only followed the pointer leaves focus where it is.
    const now = document.activeElement;
    if (wasPinned && (now === null || now === document.body || pop.current?.contains(now))) {
      returning.current = true;
      button.current?.focus();
      returning.current = false;
    }
  });
  const open = () => pop.current?.matches(":popover-open") ?? false;
  const show = () => {
    window.clearTimeout(timer.current);
    if (!open()) pop.current?.showPopover();
  };
  const hide = () => {
    window.clearTimeout(timer.current);
    if (open()) pop.current?.hidePopover();
  };
  // A short wait, so the pointer can cross the gap onto the box; a pinned box stays.
  const hideSoon = () => {
    window.clearTimeout(timer.current);
    if (!pinned.current) timer.current = window.setTimeout(hide, 150);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <span className="sound-mark-wrap">
      <button
        ref={button}
        type="button"
        className="sound-mark"
        data-sound={verdict.sound}
        aria-haspopup="dialog"
        aria-controls={id}
        aria-label={`${what}: ${said.toLowerCase()}. Show the judge's reasons`}
        onMouseEnter={show}
        onMouseLeave={hideSoon}
        onFocus={() => {
          if (!returning.current) show();
        }}
        onBlur={(event) => {
          const next = event.relatedTarget;
          if (pinned.current || (next instanceof Node && pop.current?.contains(next))) return;
          hide();
        }}
        onClick={(event) => {
          // The badge sits on a card: a click on it must not open or close the card.
          event.stopPropagation();
          if (pinned.current) {
            hide();
          } else {
            pinned.current = true;
            show();
          }
        }}
      >
        <i className="judge-dot" data-sound={verdict.sound} aria-hidden="true" />
        {said}
      </button>
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: only stops the click reaching the card */}
      <span
        ref={pop}
        id={id}
        popover="auto"
        role="dialog"
        aria-label={title}
        className="mark-pop"
        onClick={(event) => event.stopPropagation()}
        onMouseEnter={show}
        onMouseLeave={hideSoon}
      >
        <span className="mark-pop-head">
          <i className="judge-dot" data-sound={verdict.sound} aria-hidden="true" />
          {title}
        </span>
        <span className="mark-pop-body">{verdict.reasons}</span>
        <button type="button" className="mark-pop-close" aria-label="Close" onClick={hide}>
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
