import { type ReactNode, useLayoutEffect, useMemo, useRef, useState } from "react";
import { VerdictGlyph } from "../../common/Marks.tsx";
import { markOf, moveOf, moveTone } from "../../common/moves.ts";
import type { Hour, Station, StationHour } from "../../lib/api.ts";
import { setView } from "../../lib/url.ts";
import { usePhone } from "../../lib/usePhone.ts";
import paris from "./paris.json";
import { clutter, type Item, isClear, leader, type Point, place, type Rect } from "./placement.ts";
import { StationCard } from "./StationCard.tsx";
import { WeekTotal } from "./WeekTotal.tsx";

/** Where a latitude and longitude fall on the map drawing (same projection as the shapes). */
function project(station: Station): Point {
  const { west, north, shrink, scale } = paris.projection;
  return {
    x: (station.longitude - west) * shrink * scale,
    y: (north - station.latitude) * scale,
  };
}

/** The whole of Paris fitted inside the stage: `k` turns map units into stage pixels. */
function fitParis(width: number, height: number): { k: number; ox: number; oy: number } {
  const pad = 14;
  const k = Math.max(0, Math.min(width / paris.width, (height - 2 * pad) / paris.height));
  return { k, ox: (width - paris.width * k) / 2, oy: (height - paris.height * k) / 2 };
}

/**
 * An element's size, followed as the window changes. It follows the element now on the
 * page: pass `target` as that element's ref, so a new element is followed in its place.
 */
function useSize(): {
  width: number;
  height: number;
  target: (element: HTMLElement | null) => void;
} {
  const [element, setElement] = useState<HTMLElement | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    if (!element) return;
    const measure = () => setSize({ width: element.clientWidth, height: element.clientHeight });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);
  return { ...size, target: setElement };
}

/**
 * A card's home: one slot per station, kept all day, as wide as a card and as tall as the
 * station's tallest closed card that day. A closed card with no report is 132 pixels tall
 * (its move with the verdict badge after it, two lines of excerpt), and each report's chip
 * row adds about 45. A card taller than its slot while closed makes the others step aside.
 */
const SLOT_WIDTH = 268;
/** A slot's height: `--card-slot` (styles/hour.css: a closed card with no report, plus air),
 * and about 45 for each report's chip row. */
const slotHeight = (base: number, reports: number) => base + 45 * reports;

/** The room an open card keeps from the map's top and bottom edges. */
const EDGE = 10;

/**
 * The cards pressed this hour: each open card with the place it had closed, and each
 * pressed card's place in front (a higher number is nearer the reader). `front` is the
 * highest given so far.
 */
type Pressed = {
  key: string;
  open: Map<number, Rect>;
  z: Map<number, number>;
  front: number;
};
const unpressed = (key: string): Pressed => ({ key, open: new Map(), z: new Map(), front: 10 });

/** Each day's homes, by day and screen size. Homes already given never move. */
const homesByDay = new Map<string, Map<number, Rect>>();

/** Layouts around an open card, by everything they depend on: an opened card seen again places at once. */
const solved = new Map<string, Map<number, Rect>>();

function placeOnce(key: string, work: () => Map<number, Rect>): Map<number, Rect> {
  const known = solved.get(key);
  if (known) return known;
  const result = work();
  if (solved.size > 200) solved.clear();
  solved.set(key, result);
  return result;
}

/** A box around an element, in stage pixels, with room around it. */
function boxOf(element: Element, stage: DOMRect): Rect {
  const box = element.getBoundingClientRect();
  return {
    x: box.left - stage.left - 10,
    y: box.top - stage.top - 8,
    w: box.width + 20,
    h: box.height + 16,
  };
}

/** A short text of a layout's inputs, so the same inputs reuse the same layout. */
function keyOf(width: number, height: number, keep: Rect[], items: Item[]): string {
  const kept = keep.map((r) => [r.x, r.y, r.w, r.h].map(Math.round).join(",")).join(";");
  const cards = items.map((i) => `${i.id}:${i.w}x${i.h}${i.open ? "o" : ""}`).join(",");
  return `${width}x${height}|${kept}|${cards}`;
}

/**
 * What no card may cover: the map key, the day total and the hour's notice as drawn this
 * hour, and room for the day total (top left) whatever its text. An hour with no notice
 * leaves the map's top centre to the cards.
 */
function keepClear(stage: HTMLElement): Rect[] {
  const box = stage.getBoundingClientRect();
  const keep = [...stage.querySelectorAll(".keep-clear, .hour-notice:not(:empty)")].map((kept) =>
    boxOf(kept, box),
  );
  keep.push({ x: 0, y: 0, w: 330, h: 120 });
  return keep;
}

/**
 * The hour view's whole screen: Paris with a dot for each of the ten stations, and a card
 * floating beside each station with something to read, joined to its dot by a thin line.
 * The day's total sits top left, the map key bottom left, the hour's notice top centre.
 *
 * Each station with a card at any hour of the day has one home, placed once for the day
 * and the screen size: as near its dot as it fits, never over another home, a dot or the
 * page's own labels, with no crossing lines. Every hour, a card sits in its home, keeping
 * the edge that faces its dot, so the eye can follow a station through the day. On a day
 * still running, a station's first card gets a home around the homes already given.
 *
 * A card opens where it sits: it grows downward, shifting up only to stay on screen, and
 * may cover its neighbours. No other card moves. The card pressed last is in front.
 *
 * On a phone there's no room for cards on the map: they are a list under it, the most
 * urgent first, and the page scrolls (styles/hour.css).
 */
export function ParisMap({
  stations,
  hour,
  saved,
  day,
  dayCards,
  busy,
  notice,
  hot,
  onHot,
}: {
  stations: Station[];
  hour: Hour;
  /** Riders saved from the week's first day to the end of this hour, or null when unscored. */
  saved: number | null;
  /** The run set and Paris day on screen. */
  day: string;
  /**
   * The stations with a card at any hour of the day, each with the most reports its cards
   * carry, or null while the day loads.
   */
  dayCards: Map<number, number> | null;
  busy: boolean;
  notice: ReactNode;
  hot: number | null;
  onHot: (id: number | null) => void;
}) {
  const stage = useRef<HTMLDivElement>(null);
  const phone = usePhone();
  const { width, height: stageHeight, target } = useSize();
  // On a phone the stage is as tall as its list of cards, so the map takes its height from
  // its width.
  const height = phone ? Math.round((width * paris.height) / paris.width) + 28 : stageHeight;
  const fit = fitParis(width, height);
  const byId = new Map(hour.stations.map((s) => [s.station_id, s]));
  const judged = hour.stations.some(
    (station) => station.decision?.move_verdict || station.decision?.reports_verdict,
  );
  const dots = useMemo(() => {
    const at = new Map<number, Point>();
    for (const station of stations) {
      const { x, y } = project(station);
      at.set(station.station_id, { x: fit.ox + x * fit.k, y: fit.oy + y * fit.k });
    }
    return at;
  }, [stations, fit.ox, fit.oy, fit.k]);
  // North first, so the cards read top to bottom in the page's order. A phone's list goes by
  // rank instead, with the cards that have none, such as "!", after the ranked ones.
  const rankOf = (station: Station) =>
    Number(markOf(byId.get(station.station_id))) || Number.MAX_SAFE_INTEGER;
  const cards = stations
    .filter((s) => byId.get(s.station_id)?.display === "card")
    .sort((a, b) => (phone ? rankOf(a) - rankOf(b) : 0) || b.latitude - a.latitude);

  // The open cards, each with the place it had closed, and the order cards were pressed
  // in (a higher number is in front). An hour change or a new screen size closes them.
  const openKey = `${hour.clock}|${width}x${height}`;
  const [pressed, setPressed] = useState<Pressed>(unpressed(""));
  const current = pressed.key === openKey ? pressed : unpressed(openKey);

  // Each card's place, worked out after the cards are drawn and measured. A card that
  // moves while on screen glides; one placed for the first time fades in.
  const [layout, setLayout] = useState({
    places: new Map<number, Rect>(),
    glides: new Set<number>(),
  });
  useLayoutEffect(() => {
    const element = stage.current;
    if (!element || width === 0 || dayCards === null || phone) return;
    const keep = keepClear(element);
    const ground = { width, height, dots, keep };
    const floats = [...element.querySelectorAll<HTMLElement>(".float")];
    const base =
      Number.parseFloat(getComputedStyle(element).getPropertyValue("--card-slot")) || 140;
    // Every card as it is closed: an open card counts with the size it had closed, so
    // opening or closing it changes no other card's place.
    const items: Item[] = floats.map((float) => {
      const id = Number(float.dataset.station);
      const closed = float.dataset.open === "true" ? current.open.get(id) : undefined;
      return closed
        ? { id, w: closed.w, h: closed.h }
        : { id, w: float.offsetWidth, h: float.offsetHeight };
    });
    // The day's homes: the stations still without one get one, around those given.
    // A judged hour's key is taller, so judged and unjudged hours each get their homes.
    const homesKey = `${day}|${width}x${height}|${judged}|${base}`;
    const given = homesByDay.get(homesKey) ?? new Map<number, Rect>();
    const missing = [...new Set([...dayCards.keys(), ...items.map((item) => item.id)])]
      .filter((id) => !given.has(id))
      .sort((a, b) => a - b);
    const homes = missing.length
      ? place(
          missing.map((id) => ({ id, w: SLOT_WIDTH, h: slotHeight(base, dayCards.get(id) ?? 0) })),
          ground,
          { fixed: given },
        )
      : given;
    homesByDay.set(homesKey, homes);
    // Each card in its home, keeping the edge that faces its dot.
    const atHome = new Map<number, Rect>();
    for (const item of items) {
      const slot = homes.get(item.id);
      const dot = dots.get(item.id);
      if (!slot || !dot) continue;
      const above = slot.y + slot.h <= dot.y;
      atHome.set(item.id, {
        x: slot.x,
        y: above ? slot.y + slot.h - item.h : slot.y,
        w: item.w,
        h: item.h,
      });
    }
    // A closed card taller than its slot, one whose home covers another station's dot or
    // the page's labels this hour, or one whose home overlaps a card already kept home
    // (a short screen can't fit every home of a busy day apart), finds a place among the
    // others left at home. Only when none is clear do the others step aside, each staying
    // near its home, and only when that is not clear either is the hour laid out afresh.
    const kept = new Map<number, Rect>();
    const movers = items.filter((item) => {
      const slot = homes.get(item.id);
      const home = atHome.get(item.id);
      const stays =
        slot !== undefined &&
        home !== undefined &&
        item.h <= slot.h &&
        isClear(new Map([...kept, [item.id, home]]), keep, dots);
      if (stays) kept.set(item.id, home);
      return !stays;
    });
    const closed = movers.length
      ? placeOnce(`${homesKey}|${keyOf(width, height, keep, items)}`, () => {
          const alone = place(movers, ground, { stay: atHome, fixed: kept });
          if (isClear(alone, keep, dots)) return alone;
          const near = place(items, ground, { stay: atHome });
          if (isClear(near, keep, dots)) return near;
          // Nothing clear near home: lay the hour out afresh, if that is clear.
          const fresh = place(items, ground);
          if (isClear(fresh, keep, dots)) return fresh;
          // A crowded hour on a short screen: let cards sit past their dot's corner too.
          const wideNear = place(items, ground, { stay: atHome, wide: true });
          if (isClear(wideNear, keep, dots)) return wideNear;
          const wideFresh = place(items, ground, { wide: true, air: 4 });
          if (isClear(wideFresh, keep, dots)) return wideFresh;
          // Nothing is clear: the least cluttered, which covers a dot before it stacks cards.
          return [alone, near, fresh, wideNear, wideFresh].reduce((best, next) =>
            clutter(next, ground) < clutter(best, ground) ? next : best,
          );
        })
      : atHome;
    // An open card keeps the left and top it had closed and grows downward, shifting up
    // only as far as it must to stay on screen.
    const next = new Map(closed);
    for (const float of floats) {
      const id = Number(float.dataset.station);
      const was = current.open.get(id);
      if (float.dataset.open !== "true" || !was) continue;
      const h = float.offsetHeight;
      const y = Math.max(EDGE, Math.min(was.y, height - EDGE - h));
      next.set(id, { x: was.x, y, w: float.offsetWidth, h });
    }
    const { places } = layout;
    const same =
      next.size === places.size &&
      [...next].every(([id, r]) => {
        const was = places.get(id);
        return was !== undefined && was.x === r.x && was.y === r.y && was.h === r.h;
      });
    if (!same) setLayout({ places: next, glides: new Set(places.keys()) });
  });
  const { places, glides } = layout;

  /**
   * A press on a card. A card covered by one in front of it comes to the front, and opens
   * if it was closed and can. Pressing a card nothing covers opens or closes it; closed,
   * it goes back among the others.
   */
  const press = (id: number, canOpen: boolean) => {
    if (phone) {
      // In the list nothing overlaps: a press only opens or closes the card.
      const open = new Map(current.open);
      if (!open.delete(id) && canOpen) open.set(id, { x: 0, y: 0, w: 0, h: 0 });
      setPressed({ ...current, open });
      return;
    }
    const floats = [...(stage.current?.querySelectorAll<HTMLElement>(".float") ?? [])];
    const mine = floats.find((float) => Number(float.dataset.station) === id);
    if (!mine) return;
    const box = mine.getBoundingClientRect();
    const zOf = (station: number) => current.z.get(station) ?? 0;
    const covered = floats.some((float) => {
      const other = Number(float.dataset.station);
      if (other === id || zOf(other) <= zOf(id)) return false;
      const q = float.getBoundingClientRect();
      return q.left < box.right && q.right > box.left && q.top < box.bottom && q.bottom > box.top;
    });
    const isOpen = current.open.has(id);
    const open = new Map(current.open);
    const z = new Map(current.z);
    let front = current.front;
    if (covered) z.set(id, ++front);
    if (canOpen && !(covered && isOpen)) {
      if (isOpen) {
        open.delete(id);
        z.delete(id);
      } else {
        const was = places.get(id);
        if (!was) return;
        open.set(id, was);
        z.set(id, ++front);
      }
    }
    setPressed({ key: openKey, open, z, front });
  };

  const lines = cards.flatMap((station) => {
    if (phone) return [];
    const at = places.get(station.station_id);
    const dot = dots.get(station.station_id);
    const line = at && dot ? leader(at, dot) : null;
    if (!line) return [];
    const state = byId.get(station.station_id);
    const tone = markOf(state) === "!" ? "" : moveTone(moveOf(state));
    return [{ id: station.station_id, line, tone }];
  });

  return (
    <div
      className="mapstage"
      ref={(element) => {
        stage.current = element;
        target(element);
      }}
      aria-busy={busy}
    >
      {width > 0 && (
        <svg
          className="map"
          style={phone ? { height } : undefined}
          viewBox={`0 0 ${width} ${height}`}
          role="img"
          aria-label="Map of the ten stations in Paris"
        >
          <g transform={`translate(${fit.ox} ${fit.oy}) scale(${fit.k})`}>
            {paris.districts.map((district) => (
              <path key={district.number} className="district" d={district.path} />
            ))}
            {paris.water.map((path, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: the shapes are fixed and never reorder
              <path key={index} className="water" d={path} />
            ))}
          </g>
          {lines.map(({ id, line, tone }) => (
            <line
              key={id}
              className="leader"
              data-tone={tone}
              data-hot={hot === id}
              x1={line.from.x}
              y1={line.from.y}
              x2={line.to.x}
              y2={line.to.y}
            />
          ))}
          {/* Dots keep one order: a dot that moved in the page between press and release would lose the click. */}
          {stations.map((station) => (
            <Dot
              key={station.station_id}
              station={station}
              state={byId.get(station.station_id)}
              at={dots.get(station.station_id) ?? { x: 0, y: 0 }}
              lit={hot === station.station_id}
              onHot={onHot}
            />
          ))}
          {/* A copy of the lit dot sits on top of any neighbour it overlaps; the mouse passes through it. */}
          {hot !== null && (
            <use href={`#dot-${hot}`} className="dot-copy" aria-hidden="true" tabIndex={-1} />
          )}
        </svg>
      )}
      <div className="stage-total keep-clear">
        <WeekTotal saves={saved} />
      </div>
      {notice}
      <MapKey judged={judged} />
      <ul className="floats" aria-label="Stations with something to read">
        {cards.map((placeOf) => {
          const station = byId.get(placeOf.station_id) as StationHour;
          const at = places.get(placeOf.station_id);
          const isOpen = current.open.has(placeOf.station_id);
          return (
            <li
              key={placeOf.station_id}
              className="float"
              data-station={placeOf.station_id}
              data-open={isOpen}
              data-placed={phone || at !== undefined}
              data-glide={glides.has(placeOf.station_id)}
              // An open card taller than the map scrolls inside itself.
              style={
                phone
                  ? undefined
                  : {
                      left: at?.x ?? 0,
                      top: at?.y ?? 0,
                      zIndex: current.z.get(placeOf.station_id),
                      maxHeight: isOpen ? height - 2 * EDGE : undefined,
                    }
              }
            >
              <StationCard
                station={station}
                place={placeOf}
                clock={hour.clock}
                hourState={hour.state}
                hot={hot === placeOf.station_id}
                onHot={onHot}
                open={isOpen}
                onPress={(canOpen) => press(placeOf.station_id, canOpen)}
              />
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/**
 * A station's dot: plain, in its move's colour when it has a card, or a red "!" when
 * abnormal trips alone brought it. A station that ran this hour opens its run from its dot.
 */
function Dot({
  station,
  state,
  at,
  lit,
  onHot,
}: {
  station: Station;
  state: StationHour | undefined;
  at: Point;
  lit: boolean;
  onHot: (id: number | null) => void;
}) {
  const active = state?.display === "card";
  const anomaly = active && markOf(state) === "!";
  const radius = active ? (anomaly ? (lit ? 13 : 11) : lit ? 10 : 8) : lit ? 6 : 4.5;
  const run = state?.decision?.agent_run_id ?? null;
  const open = () => run && setView({ run, step: null, cite: null });
  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: a dot with a run is a button (role set below); one without only lights its card on hover
    <g
      id={`dot-${station.station_id}`}
      className="dot"
      data-active={active}
      data-hot={lit}
      data-tone={active ? moveTone(moveOf(state)) : "still"}
      data-anomaly={anomaly}
      data-station={station.station_id}
      transform={`translate(${at.x.toFixed(1)} ${at.y.toFixed(1)})`}
      onMouseEnter={() => onHot(station.station_id)}
      onMouseLeave={() => onHot(null)}
      {...(run && {
        role: "button",
        tabIndex: 0,
        "aria-label": `${station.name}, open its run`,
        onClick: open,
        onKeyDown: (event: React.KeyboardEvent) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            open();
          }
        },
        onFocus: () => onHot(station.station_id),
        onBlur: () => onHot(null),
      })}
    >
      <title>{station.name}</title>
      <circle className="rim" r={radius} />
      {anomaly && (
        <text className="rank" y="4">
          !
        </text>
      )}
      {lit && !active && (
        <text className="dot-name" x={radius + 6} y="4">
          {station.name}
        </text>
      )}
    </g>
  );
}

/**
 * The key, bottom left: the move's colours, the card's rank, and the red "!"; then, when
 * the hour has a judged card, a picture of each badge and what a click on one shows.
 */
function MapKey({ judged }: { judged: boolean }) {
  // On a short window (styles/hour.css) the key folds into its button, closed at first; the
  // button's box is all the cards keep clear of, and the key opens over the map.
  const [open, setOpen] = useState(false);
  return (
    <div className="legend-wrap keep-clear" data-open={open}>
      <button
        type="button"
        className="key-toggle"
        aria-expanded={open}
        aria-controls="map-key"
        onClick={() => setOpen(!open)}
        onKeyDown={(event) => {
          if (event.key === "Escape") setOpen(false);
        }}
      >
        Legend
      </button>
      <div className="legend-body" id="map-key">
        <ul className="legend" aria-label="Map key">
          <li>
            <span className="sample" aria-hidden="true">
              <span className="key" data-tone="add" />
            </span>
            Add bikes
          </li>
          <li>
            <span className="sample" aria-hidden="true">
              <span className="key" data-tone="remove" />
            </span>
            Remove bikes
          </li>
          <li>
            <span className="sample">
              <span className="key-mark">1</span>
            </span>
            Urgency rank
          </li>
          <li>
            <span className="sample">
              <span className="key-mark" data-anomaly="true">
                !
              </span>
            </span>
            Abnormal trips
          </li>
        </ul>
        {judged && (
          <>
            {/* The judge's marks, drawn as the real badges, in the same column as above. */}
            <ul className="legend legend-judge" aria-label="The judge's marks">
              <li>
                <span className="sample" aria-hidden="true">
                  <span className="sound-mark sound-badge" data-sound="true">
                    <VerdictGlyph sound />
                  </span>
                </span>
                Sound agent reasoning
              </li>
              <li>
                <span className="sample" aria-hidden="true">
                  <span className="sound-mark sound-badge" data-sound="false">
                    <VerdictGlyph sound={false} />
                  </span>
                </span>
                Weak agent reasoning
              </li>
              <li>
                <span className="sample" aria-hidden="true">
                  <span className="cite" data-facts="backed">
                    <span className="cite-part">w1</span>
                  </span>
                </span>
                Agent citation
              </li>
            </ul>
            <p className="legend-click">Hover or tap to see the LLM judge's evaluation</p>
          </>
        )}
      </div>
    </div>
  );
}
