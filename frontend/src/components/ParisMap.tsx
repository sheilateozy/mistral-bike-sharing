import { type ReactNode, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Hour, Station, StationHour } from "../api.ts";
import paris from "../map/paris.json";
import { setView } from "../url.ts";
import { markOf, moveOf, moveTone } from "./moves.ts";
import { type Item, leader, type Point, place, type Rect } from "./placement.ts";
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

/** Layouts already worked out, by everything they depend on: an hour seen again places at once. */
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
 * The hour view's whole screen: Paris with a dot for each of the ten stations, and a card
 * floating beside each station with something to read, joined to its dot by a thin line.
 * The day's total sits top left, the map key bottom left, the hour's notice top centre.
 *
 * Cards are placed as near their dots as they fit, never over another card, a dot or the
 * page's own labels, with no crossing lines. An opened card grows, and the others move
 * aside, each as little as it can. The same hour on the same screen always lays out the same.
 */
export function ParisMap({
  stations,
  hour,
  busy,
  notice,
  hot,
  onHot,
}: {
  stations: Station[];
  hour: Hour;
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

  // Which cards are open. An hour change or a new screen size closes them all.
  const openKey = `${hour.clock}|${width}x${height}`;
  const [opened, setOpened] = useState({ key: "", ids: new Set<number>() });
  const open = opened.key === openKey ? opened.ids : new Set<number>();
  const setOpen = (id: number, isOpen: boolean) => {
    const ids = new Set(open);
    if (isOpen) ids.add(id);
    else ids.delete(id);
    setOpened({ key: openKey, ids });
  };

  // Each card's place, worked out after the cards are drawn and measured. A card already
  // on screen glides to its new place; one placed for the first time fades in there.
  const [layout, setLayout] = useState({
    places: new Map<number, Rect>(),
    glides: new Set<number>(),
  });
  const closedPlaces = useRef(new Map<number, Rect>());
  useLayoutEffect(() => {
    const element = stage.current;
    if (!element || width === 0) return;
    const box = element.getBoundingClientRect();
    const keep = [...element.querySelectorAll(".keep-clear")]
      .filter((kept) => kept.getBoundingClientRect().width > 0)
      .map((kept) => boxOf(kept, box));
    // The day total's corner stays free even in an hour with no total, so cards don't jump.
    keep.push({ x: 0, y: 0, w: 330, h: 120 });
    const items: Item[] = [...element.querySelectorAll<HTMLElement>(".float")].map((float) => ({
      id: Number(float.dataset.station),
      w: float.offsetWidth,
      h: float.offsetHeight,
      open: float.dataset.open === "true",
    }));
    const ground = { width, height, dots, keep };
    let next: Map<number, Rect>;
    if (items.some((item) => item.open)) {
      // Around an open card: the others stay as near their closed places as they can.
      const stay = closedPlaces.current;
      next = placeOnce(`open|${keyOf(width, height, keep, items)}`, () =>
        place(items, ground, stay),
      );
    } else {
      next = placeOnce(keyOf(width, height, keep, items), () => place(items, ground));
      closedPlaces.current = next;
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
      <div className="stage-total keep-clear">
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
          const isOpen = open.has(placeOf.station_id);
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
