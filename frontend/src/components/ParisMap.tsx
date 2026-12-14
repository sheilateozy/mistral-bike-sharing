import type { Station, StationHour } from "../api.ts";
import paris from "../map/paris.json";
import { stationTone } from "./moves.ts";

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
  // A landscape frame, about 4 by 3, so the map fills the middle column.
  width = Math.min(paris.width, Math.max(width, height * 1.3));
  height = Math.min(paris.height, Math.max(height, width / 1.3));
  const middleX = (Math.max(...xs) + Math.min(...xs)) / 2;
  const middleY = (Math.max(...ys) + Math.min(...ys)) / 2;
  const x = Math.min(Math.max(middleX - width / 2, 0), paris.width - width);
  const y = Math.min(Math.max(middleY - height / 2, 0), paris.height - height);
  return { x, y, width, height };
}

/** Paris, its river and canals, and a wheel for each of the ten stations. */
export function ParisMap({
  stations,
  hour,
  letters,
}: {
  stations: Station[];
  hour: Map<number, StationHour>;
  letters: Map<number, string>;
}) {
  const view = frame(stations);
  // Dots and letters keep the same size on screen however far the map is zoomed in.
  const size = (view.width / paris.width) * 1.6;
  return (
    <figure className="map" aria-label="Map of the ten stations in Paris">
      <svg
        viewBox={[view.x, view.y, view.width, view.height].map((n) => n.toFixed(1)).join(" ")}
        role="img"
      >
        <title>Map of Paris with the ten stations</title>
        {paris.districts.map((district) => (
          <path key={district.number} className="district" d={district.path} />
        ))}
        {paris.water.map((path, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: the shapes are fixed and never reorder
          <path key={index} className="water" d={path} />
        ))}
        {stations.map((station) => {
          const { x, y } = project(station);
          const state = hour.get(station.station_id);
          const tone = state ? stationTone(state) : "none";
          const active = state?.display === "card";
          const radius = active ? 9 : 5;
          return (
            <g
              key={station.station_id}
              className="dot"
              data-tone={tone}
              data-station={station.station_id}
              transform={`translate(${x.toFixed(1)} ${y.toFixed(1)}) scale(${size.toFixed(3)})`}
            >
              <circle className="rim" r={radius} />
              {active &&
                [0, 45, 90, 135].map((angle) => (
                  <line
                    key={angle}
                    className="spoke"
                    x1="0"
                    y1={-radius}
                    x2="0"
                    y2={radius}
                    transform={`rotate(${angle})`}
                  />
                ))}
              <circle className="hub" r={active ? 2.4 : 1.6} />
              <text className="dot-letter" x={radius + 4} y="5">
                {letters.get(station.station_id)}
              </text>
            </g>
          );
        })}
      </svg>
      <figcaption className="credit">{paris.credit}</figcaption>
    </figure>
  );
}
