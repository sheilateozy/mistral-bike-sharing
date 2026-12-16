import {
  type ReactNode,
  type RefObject,
  useEffect,
  useEffectEvent,
  useId,
  useRef,
  useState,
} from "react";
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

/**
 * While `pop` is open, keep it beside `anchor` as the page or a panel scrolls. `onToggle`
 * hears each opening and closing.
 */
function useFollow(
  anchor: RefObject<HTMLElement | null>,
  pop: RefObject<HTMLElement | null>,
  onToggle: (open: boolean) => void,
) {
  // The latest `onToggle`, without re-running the effect.
  const toggled = useEffectEvent((open: boolean) => onToggle(open));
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
        toggled(true);
      } else {
        window.removeEventListener("scroll", follow, true);
        window.removeEventListener("resize", follow);
        toggled(false);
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
 * A badge that opens a box of the judge's findings: hover or focus opens it, a click
 * pins it open until Escape, the close button or a click elsewhere, and focus then goes
 * back to the badge. The pointer can move onto the open box without closing it. A click
 * on the badge never reaches the card it sits on; the box stops its own clicks.
 */
function usePinned() {
  const id = useId();
  const button = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLSpanElement>(null);
  const pinned = useRef(false);
  // Set while focus goes back to the badge, so that focus doesn't open the box again.
  const returning = useRef(false);
  const timer = useRef<number | undefined>(undefined);
  const [open, setOpen] = useState(false);
  useFollow(button, pop, (now) => {
    setOpen(now);
    if (now) return;
    const wasPinned = pinned.current;
    pinned.current = false;
    // After a pinned box closes on nothing focusable, focus goes back to the badge;
    // a box that only followed the pointer leaves focus where it is.
    const focused = document.activeElement;
    if (
      wasPinned &&
      (focused === null || focused === document.body || pop.current?.contains(focused))
    ) {
      returning.current = true;
      button.current?.focus();
      returning.current = false;
    }
  });
  const isOpen = () => pop.current?.matches(":popover-open") ?? false;
  const show = () => {
    window.clearTimeout(timer.current);
    if (!isOpen()) pop.current?.showPopover();
  };
  const hide = () => {
    window.clearTimeout(timer.current);
    if (isOpen()) pop.current?.hidePopover();
  };
  // A short wait, so the pointer can cross the gap onto the box; a pinned box stays.
  const hideSoon = () => {
    window.clearTimeout(timer.current);
    if (!pinned.current) timer.current = window.setTimeout(hide, 150);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return {
    hide,
    button: {
      ref: button,
      type: "button" as const,
      "aria-haspopup": "dialog" as const,
      "aria-controls": id,
      "aria-expanded": open,
      onMouseEnter: show,
      onMouseLeave: hideSoon,
      onFocus: () => {
        if (!returning.current) show();
      },
      onBlur: (event: React.FocusEvent) => {
        const next = event.relatedTarget;
        if (pinned.current || (next instanceof Node && pop.current?.contains(next))) return;
        hide();
      },
      onClick: (event: React.MouseEvent) => {
        event.stopPropagation();
        if (pinned.current) {
          hide();
        } else {
          pinned.current = true;
          show();
        }
      },
    },
    pop: {
      ref: pop,
      id,
      popover: "auto" as const,
      onMouseEnter: show,
      onMouseLeave: hideSoon,
    },
  };
}

/** A small down chevron that turns up while its box is open (styles.css). */
export function Chevron() {
  return (
    <svg className="chevron" viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
      <path d="M2 3.5 5 6.5 8 3.5" fill="none" stroke="currentColor" strokeWidth="1.6" />
    </svg>
  );
}

/** The box's close button, the same in every judge's box. */
function Close({ onClose }: { onClose: () => void }) {
  return (
    <button type="button" className="mark-pop-close" aria-label="Close" onClick={onClose}>
      ×
    </button>
  );
}

/**
 * The trace judge's verdict on a move or a report: "Sound reasoning" (quiet) or "Weak
 * reasoning" (pink), or the flag's own words, such as "Missed a report", then a chevron.
 * It opens the judge's reasons as `usePinned` says.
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
  const { hide, button, pop } = usePinned();
  const said = label ?? (verdict.sound ? "Sound reasoning" : "Weak reasoning");
  const title = `Why the agent's reasoning is ${verdict.sound ? "sound" : "weak"}`;
  return (
    <span className="sound-mark-wrap">
      <button
        {...button}
        className="sound-mark"
        data-sound={verdict.sound}
        aria-label={`${what}: ${said.toLowerCase()}. Show the judge's reasons`}
      >
        {said}
        <Chevron />
      </button>
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: only stops the click reaching the card */}
      <span
        {...pop}
        role="dialog"
        aria-label={title}
        className="mark-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <span className="mark-pop-head">
          <i className="judge-dot" data-sound={verdict.sound} aria-hidden="true" />
          {title}
        </span>
        <span className="mark-pop-body">{verdict.reasons}</span>
        <Close onClose={hide} />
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

/**
 * A source badge the grounding judge has read: the labels it shows (`children`), and a
 * box of the claims that rest on it, each in the agent's words, then "Backed" or "Not
 * backed", then why. The box opens as `usePinned` says; `links` go at its foot, such as
 * one link into the trace for each source.
 */
export function FactBox({
  facts,
  name,
  links,
  children,
}: {
  facts: Fact[];
  name: string;
  links?: (close: () => void) => ReactNode;
  children: ReactNode;
}) {
  const { hide, button, pop } = usePinned();
  const backed = facts.every((fact) => fact.supported);
  const title = "The LLM judge's evaluation";
  return (
    <span className="sound-mark-wrap">
      <button
        {...button}
        className="cite cite-button"
        data-facts={backed ? "backed" : "unbacked"}
        aria-label={`${name}: ${backed ? "backed" : "not backed"}. Show the judge's evaluation`}
      >
        {children}
      </button>
      {/* biome-ignore lint/a11y/useKeyWithClickEvents: only stops the click reaching the card */}
      <span
        {...pop}
        role="dialog"
        aria-label={title}
        className="mark-pop fact-pop"
        onClick={(event) => event.stopPropagation()}
      >
        <span className="mark-pop-head">{title}</span>
        {listed(facts).map((fact) => (
          <span key={fact.text} className="fact-tip-row" data-supported={fact.supported}>
            <Quote text={quoted(fact.text)} supported={fact.supported} />
            {fact.why && <span className="fact-tip-why">{fact.why}</span>}
          </span>
        ))}
        {links && <span className="fact-pop-links">{links(hide)}</span>}
        <Close onClose={hide} />
      </span>
    </span>
  );
}
