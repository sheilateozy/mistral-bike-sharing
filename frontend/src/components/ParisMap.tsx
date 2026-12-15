import type { Station, StationHour } from "../api.ts";
import paris from "../map/paris.json";
import { setView } from "../url.ts";
import { markOf, moveOf, moveTone } from "./moves.ts";

/** Where a latitude and longitude fall on the map drawing (same projection as the shapes). */
function project(station: Station): { x: number; y: number } {
  const { west, north, shrink, scale } = paris.projection;
  return {
    x: (station.longitude - west) * shrink * scale,
    y: (north - station.latitude) * scale,
  };
}

/**
 * The part of Paris worth drawing: the stations' box with room around it, kept inside
 * the city. The ten stations sit close together, so the full city would leave them tiny.
 */
function frame(stations: Station[]): { x: number; y: number; width: number; height: number } {
  if (stations.length === 0) return { x: 0, y: 0, width: paris.width, height: paris.height };
  const points = stations.map(project);
  const xs = points.map((p) => p.x);
  const ys = points.map((p) => p.y);
  const room = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys)) * 0.3;
  let width = Math.max(...xs) - Math.min(...xs) + 2 * room;
  let height = Math.max(...ys) - Math.min(...ys) + 2 * room;
  // A near-square frame, so the map fills its narrow middle column.
  width = Math.min(paris.width, Math.max(width, height * 1.05));
  height = Math.min(paris.height, Math.max(height, width / 1.05));
  const middleX = (Math.max(...xs) + Math.min(...xs)) / 2;
  const middleY = (Math.max(...ys) + Math.min(...ys)) / 2;
  const x = Math.min(Math.max(middleX - width / 2, 0), paris.width - width);
  const y = Math.min(Math.max(middleY - height / 2, 0), paris.height - height);
  return { x, y, width, height };
}

/**
 * Paris, its river and canals, and a dot for each of the ten stations. A station with
 * something to do wears its card's marker: the move's colour, and its rank on code's
 * list as a number, or "!" in a red circle when an anomaly alone brought it. Hovering a dot or its
 * card lights both and names the station.
 */
export function ParisMap({
  stations,
  hour,
  hot,
  onHot,
}: {
  stations: Station[];
  hour: Map<number, StationHour>;
  hot: number | null;
  onHot: (id: number | null) => void;
}) {
  const view = frame(stations);
  // One unit of a dot is about one screen pixel: the map is drawn about 320 pixels wide.
  const size = view.width / 320;
  return (
    <figure className="map">
      <div className="map-frame">
        <svg
          viewBox={[view.x, view.y, view.width, view.height].map((n) => n.toFixed(1)).join(" ")}
          role="img"
          aria-label="Map of the ten stations in Paris"
        >
          {paris.districts.map((district) => (
            <path key={district.number} className="district" d={district.path} />
          ))}
          {paris.water.map((path, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: the shapes are fixed and never reorder
            <path key={index} className="water" d={path} />
          ))}
          {/* Dots keep one order: a dot that moved in the page between press and release would lose the click. */}
          {stations.map((station) => {
            const { x, y } = project(station);
            const state = hour.get(station.station_id);
            const active = state?.display === "card";
            const mark = markOf(state);
            const lit = hot === station.station_id;
            // A station that ran this hour opens its run from its dot, card or not.
            const run = state?.decision?.agent_run_id ?? null;
            const open = () => run && setView({ run, step: null, cite: null });
            return (
              // biome-ignore lint/a11y/noStaticElementInteractions: a dot with a run is a button (role set below); one without only lights its card on hover
              <g
                key={station.station_id}
                id={`dot-${station.station_id}`}
                className="dot"
                data-active={active}
                data-hot={lit}
                data-tone={active ? moveTone(moveOf(state)) : "still"}
                data-anomaly={active && mark === "!"}
                data-station={station.station_id}
                transform={`translate(${x.toFixed(1)} ${y.toFixed(1)}) scale(${size.toFixed(3)})`}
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
                <circle className="rim" r={active ? (lit ? 12 : 10) : lit ? 5 : 3.5} />
                {active && mark && (
                  <text className="rank" y="4">
                    {mark}
                  </text>
                )}
                {lit && (
                  <text className="dot-name" x={active ? 16 : 9} y="4">
                    {station.name}
                  </text>
                )}
              </g>
            );
          })}
          {/* A copy of the lit dot sits on top of any neighbour it overlaps; the mouse passes through it. */}
          {hot !== null && (
            <use href={`#dot-${hot}`} className="dot-copy" aria-hidden="true" tabIndex={-1} />
          )}
        </svg>
        {/* The map data's licence (ODbL) asks for this credit wherever the map is shown. */}
        <small className="credit">{paris.credit}</small>
      </div>
      <figcaption>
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
            <span className="sample" aria-hidden="true">
              <span className="key" data-tone="still" />
            </span>
            No move needed
          </li>
          <li>
            <span className="sample">
              <span className="key-mark">1</span>
            </span>
            <span className="then">
              Most urgent, then <span className="key-mark">2</span>
              <span className="key-mark">3</span>
            </span>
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
      </figcaption>
    </figure>
  );
}
