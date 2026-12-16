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
 * The trace judge's mark: a filled dot and "Sound", or a ring and "Not sound". A click
 * opens the judge's reasons in a small pop-up, which Escape, its close button or a
 * click elsewhere closes; focus then goes back to the mark.
 */
export function SoundMark({ verdict, what }: { verdict: Verdict; what: string }) {
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLSpanElement>(null);
  const said = verdict.sound ? "Sound" : "Not sound";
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
        data-sound={verdict.sound}
        popoverTarget={id}
        aria-label={`${what}: ${said.toLowerCase()}. Show the judge's reasons`}
        onClick={(event) => event.stopPropagation()}
      >
        <i className="judge-dot" data-sound={verdict.sound} aria-hidden="true" />
        {said}
      </button>
      {/* A pop-up inside a card: a click in it must not open or close the card. */}
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: only stops the click reaching the card */}
      <span
        ref={pop}
        id={id}
        popover="auto"
        role="dialog"
        aria-label={`Why the ${what.toLowerCase()} is ${said.toLowerCase()}`}
        className="mark-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <span className="mark-pop-head">
          <i className="judge-dot" data-sound={verdict.sound} aria-hidden="true" />
          {what}: {said.toLowerCase()}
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

/** The line a run gets when the judge found a report it should have filed and it filed none. */
export function MissedReport({ verdict }: { verdict: Verdict }) {
  return (
    <p className="missed-report">
      Missed a report <SoundMark verdict={verdict} what="Report decision" />
    </p>
  );
}

/**
 * A badge's hover box: the facts that rest on it, each "Backed" or "Not backed", and why.
 * It opens on hover or focus, stays while the pointer is over it, and Escape closes it.
 * `children` renders the badge, given the props that wire it to the box.
 */
export function FactTip({
  facts,
  children,
}: {
  facts: Fact[];
  children: (wire: {
    ref: RefObject<HTMLElement | null>;
    "aria-describedby": string;
    onMouseEnter: () => void;
    onMouseLeave: () => void;
    onFocus: () => void;
    onBlur: () => void;
    onKeyDown: (event: { key: string }) => void;
  }) => ReactNode;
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
        ref: anchor,
        "aria-describedby": id,
        onMouseEnter: show,
        onMouseLeave: hideSoon,
        onFocus: show,
        onBlur: hide,
        onKeyDown: (event) => {
          if (event.key === "Escape") hide();
        },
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
        {facts.map((fact, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: facts keep the reason's order
          <span key={index} className="fact-tip-row" data-supported={fact.supported}>
            <span className="fact-tip-verdict">{fact.supported ? "Backed" : "Not backed"}</span>
            <span className="fact-tip-text">{fact.text}</span>
            {fact.why && <span className="fact-tip-why">{fact.why}</span>}
          </span>
        ))}
      </span>
    </>
  );
}
