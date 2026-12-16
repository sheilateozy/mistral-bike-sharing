import { type ReactNode, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Hour, Station, StationHour } from "../api.ts";
import paris from "../map/paris.json";
import { setView } from "../url.ts";
import { markOf, moveOf, moveTone } from "./moves.ts";
import { type Item, isClear, leader, type Point, place, type Rect } from "./placement.ts";
import { DayTotal } from "./Score.tsx";
import { StationCard } from "./StationCard.tsx";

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

/** The stage's size, followed as the window changes. */
function useSize(element: React.RefObject<HTMLElement | null>): { width: number; height: number } {
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const target = element.current;
    if (!target) return;
    const measure = () => setSize({ width: target.clientWidth, height: target.clientHeight });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(target);
    return () => observer.disconnect();
  }, [element]);
  return size;
}

/**
 * A card's home: one slot per station, kept all day, as wide as a card and as tall as the
 * station's tallest closed card that day. A closed card measures 131 pixels with no
 * report and 177 to 217 with one or two (a report's chip row is about 45). A card taller
 * than its slot makes the others step aside, as an open card does.
 */
const SLOT_WIDTH = 268;
const slotHeight = (reports: number) => 140 + 45 * reports;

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
 * What no card may cover, the same every hour of a day: the map key and the credit as
 * drawn, and room for the day total (top left) and for the hour's notice (top centre),
 * whatever their text this hour.
 */
function keepClear(stage: HTMLElement, width: number): Rect[] {
  const box = stage.getBoundingClientRect();
  const keep = [...stage.querySelectorAll(".keep-clear")].map((kept) => boxOf(kept, box));
  keep.push({ x: 0, y: 0, w: 330, h: 120 });
  keep.push({ x: width * 0.2, y: 0, w: width * 0.6, h: 56 });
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
 * Only an opened card moves anything: the others step aside and come back when it closes.
 */
export function ParisMap({
  stations,
  hour,
  day,
  dayCards,
  busy,
  notice,
  hot,
  onHot,
}: {
  stations: Station[];
  hour: Hour;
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
  const { width, height } = useSize(stage);
  const fit = fitParis(width, height);
  const byId = new Map(hour.stations.map((s) => [s.station_id, s]));
  const dots = useMemo(() => {
    const at = new Map<number, Point>();
    for (const station of stations) {
      const { x, y } = project(station);
      at.set(station.station_id, { x: fit.ox + x * fit.k, y: fit.oy + y * fit.k });
    }
    return at;
  }, [stations, fit.ox, fit.oy, fit.k]);
  // North first, so the cards read top to bottom in the page's order.
  const cards = stations
    .filter((s) => byId.get(s.station_id)?.display === "card")
    .sort((a, b) => b.latitude - a.latitude);

  // The open card, if any: one at a time. An hour change or a new screen size closes it.
  const openKey = `${hour.clock}|${width}x${height}`;
  const [opened, setOpened] = useState({ key: "", id: null as number | null });
  const openId = opened.key === openKey ? opened.id : null;
  const setOpen = (id: number, isOpen: boolean) =>
    setOpened({ key: openKey, id: isOpen ? id : null });

  // Each card's place, worked out after the cards are drawn and measured. A card that
  // moves while on screen glides; one placed for the first time fades in.
  const [layout, setLayout] = useState({
    places: new Map<number, Rect>(),
    glides: new Set<number>(),
  });
  useLayoutEffect(() => {
    const element = stage.current;
    if (!element || width === 0 || dayCards === null) return;
    const keep = keepClear(element, width);
    const ground = { width, height, dots, keep };
    const items: Item[] = [...element.querySelectorAll<HTMLElement>(".float")].map((float) => ({
      id: Number(float.dataset.station),
      w: float.offsetWidth,
      h: float.offsetHeight,
      open: float.dataset.open === "true",
    }));
    // The day's homes: the stations still without one get one, around those given.
    const homesKey = `${day}|${width}x${height}`;
    const given = homesByDay.get(homesKey) ?? new Map<number, Rect>();
    const missing = [...new Set([...dayCards.keys(), ...items.map((item) => item.id)])]
      .filter((id) => !given.has(id))
      .sort((a, b) => a - b);
    const homes = missing.length
      ? place(
          missing.map((id) => ({ id, w: SLOT_WIDTH, h: slotHeight(dayCards.get(id) ?? 0) })),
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
    // An open card, or one taller than its slot, finds a place among the others left at
    // home. Only when none is clear do the others step aside, each staying as near its
    // home as it can.
    const movers = items.filter((item) => item.open || item.h > (homes.get(item.id)?.h ?? 0));
    const next = movers.length
      ? placeOnce(`${homesKey}|${keyOf(width, height, keep, items)}`, () => {
          const still = new Map([...atHome].filter(([id]) => !movers.some((m) => m.id === id)));
          const alone = place(movers, ground, { stay: atHome, fixed: still });
          return isClear(alone, keep) ? alone : place(items, ground, { stay: atHome });
        })
      : atHome;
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

  const lines = cards.flatMap((station) => {
    const at = places.get(station.station_id);
    const dot = dots.get(station.station_id);
    const line = at && dot ? leader(at, dot) : null;
    if (!line) return [];
    const state = byId.get(station.station_id);
    const tone = markOf(state) === "!" ? "" : moveTone(moveOf(state));
    return [{ id: station.station_id, line, tone }];
  });

  return (
    <div className="mapstage" ref={stage} aria-busy={busy}>
      {width > 0 && (
        <svg
          className="map"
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
      <div className="stage-total">
        <DayTotal saves={hour.day_saves_so_far} />
      </div>
      {notice}
      <MapKey />
      {/* The map data's licence (ODbL) asks for this credit wherever the map is shown. */}
      <small className="credit keep-clear">{paris.credit}</small>
      <ul className="floats" aria-label="Stations with something to read">
        {cards.map((placeOf) => {
          const station = byId.get(placeOf.station_id) as StationHour;
          const at = places.get(placeOf.station_id);
          const isOpen = openId === placeOf.station_id;
          return (
            <li
              key={placeOf.station_id}
              className="float"
              data-station={placeOf.station_id}
              data-open={isOpen}
              data-placed={at !== undefined}
              data-glide={glides.has(placeOf.station_id)}
              // An open card stays well short of the map's height, so it can sit clear of
              // the dots; a longer one scrolls inside itself.
              style={{
                left: at?.x ?? 0,
                top: at?.y ?? 0,
                maxHeight: isOpen ? Math.round(height * 0.66) : undefined,
              }}
            >
              <StationCard
                station={station}
                place={placeOf}
                clock={hour.clock}
                hourState={hour.state}
                hot={hot === placeOf.station_id}
                onHot={onHot}
                open={isOpen}
                onOpen={(value) => setOpen(placeOf.station_id, value)}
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
 * unusual trips alone brought it. A station that ran this hour opens its run from its dot.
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

/** The key, bottom left: the move's colours, the card's rank, and the red "!". */
function MapKey() {
  return (
    <ul className="legend keep-clear" aria-label="Map key">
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
        Unusual trips
      </li>
    </ul>
  );
}
