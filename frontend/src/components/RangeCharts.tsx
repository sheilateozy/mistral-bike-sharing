/**
 * Whether Timestral knows how sure it can be: how often the real number lands inside the
 * range it gives. One chart a series holds every station and hour of the run set, from
 * the lowest forecast to the highest. The headline counts exactly the forecasts drawn.
 */
import { type PointerEvent, useState } from "react";
import type { RangedForecast, SeriesRanges } from "../api.ts";
import { dayMonthInParis, timeInParis } from "../time.ts";

/** How sure Timestral is, in percent, with where that range's two ends sit in `levels`. */
const SURE = [
  { percent: 10, low: 2, high: 3 },
  { percent: 50, low: 1, high: 4 },
  { percent: 90, low: 0, high: 5 },
] as const;

type Sure = (typeof SURE)[number];

const TITLES: Record<SeriesRanges["series"], string> = {
  bikes: "Bikes docked at the hour’s end",
  pickups: "Pick-ups in the hour",
  returns: "Returns in the hour",
};

const HOUR_MS = 60 * 60 * 1000;
const HEIGHT = 210;
const WIDTH = 1000;

function isInside(hour: RangedForecast, sure: Sure): boolean {
  return hour.real >= hour.levels[sure.low] && hour.real <= hour.levels[sure.high];
}

function share(part: number, whole: number): string {
  return `${Math.round((part / whole) * 100)}%`;
}

/** The hour forecast, as "Place des Abbesses, 09:00 to 10:00", with its day over several days. */
function hourForecast(hour: RangedForecast, names: Map<number, string>, manyDays: boolean): string {
  const end = new Date(new Date(hour.clock).getTime() + HOUR_MS).toISOString();
  const name = names.get(hour.station_id) ?? `Station ${hour.station_id}`;
  const day = manyDays ? `${dayMonthInParis(hour.clock)}, ` : "";
  return `${name}, ${day}${timeInParis(hour.clock)} to ${timeInParis(end)}`;
}

/**
 * One series: a thin line for each forecast's range and a dot for its real number. The
 * drawing stretches to the column's width; strokes and dots keep their size in pixels.
 */
function SeriesChart({
  series,
  sure,
  names,
  manyDays,
}: {
  series: SeriesRanges;
  sure: Sure;
  names: Map<number, string>;
  manyDays: boolean;
}) {
  const [over, setOver] = useState<{ index: number; left: number } | null>(null);
  const { hours } = series;
  const inside = hours.filter((hour) => isInside(hour, sure)).length;
  // One scale at every level of sureness, so the ranges are seen to narrow.
  const most = Math.max(5, ...hours.map((hour) => Math.max(hour.real, hour.levels[5]))) * 1.03;
  const every = most > 25 ? 10 : 5;
  const marks = Array.from({ length: Math.floor(most / every) + 1 }, (_, i) => i * every);
  const y = (value: number) => HEIGHT * (1 - Math.max(0, value) / most);
  const step = WIDTH / hours.length;
  const dots = (wanted: boolean) =>
    hours
      .map((hour, i) =>
        isInside(hour, sure) === wanted ? `M${step * (i + 0.5)} ${y(hour.real)}h0` : "",
      )
      .join("");
  const lines = hours
    .map((hour, i) => {
      const top = y(hour.levels[sure.high]);
      const tall = Math.max(1.5, y(hour.levels[sure.low]) - top);
      return `M${step * (i + 0.14)} ${top}h${step * 0.72}v${tall}h${-step * 0.72}z`;
    })
    .join("");
  const hovered = over === null ? undefined : hours[over.index];

  function onMove(event: PointerEvent<HTMLDivElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const along = (event.clientX - box.left) / box.width;
    const index = Math.min(hours.length - 1, Math.max(0, Math.floor(along * hours.length)));
    setOver({ index, left: along * 100 });
  }

  return (
    <figure>
      <figcaption>
        {TITLES[series.series]}
        <span>
          {inside} of {hours.length} inside ({share(inside, hours.length)})
        </span>
      </figcaption>
      <div className="range-plot" onPointerMove={onMove} onPointerLeave={() => setOver(null)}>
        {marks.map((mark) => (
          <span key={mark} className="range-mark" style={{ top: y(mark) }} aria-hidden="true">
            {mark}
          </span>
        ))}
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" aria-hidden="true">
          <path className="range-lines" d={lines} />
          <path className="range-dots" d={dots(true)} />
          <path className="range-dots" data-outside="true" d={dots(false)} />
        </svg>
        {over && hovered && (
          <p className="range-tip" data-left={over.left > 50} style={{ left: `${over.left}%` }}>
            {hourForecast(hovered, names, manyDays)}
            <br />
            Range: {hovered.levels[sure.low].toFixed(1)} to {hovered.levels[sure.high].toFixed(1)}
            <br />
            Real: {hovered.real}
          </p>
        )}
      </div>
    </figure>
  );
}

/** The headline, what it should be, and the three charts, at the level of sureness picked. */
export function RangeCharts({
  ranges,
  names,
  manyDays,
}: {
  ranges: SeriesRanges[];
  names: Map<number, string>;
  manyDays: boolean;
}) {
  const [sure, setSure] = useState<Sure>(SURE[2]);
  const hours = ranges.flatMap((series) => series.hours);
  const inside = hours.filter((hour) => isInside(hour, sure)).length;
  return (
    <div className="ranges">
      <p className="top wide">
        <span>When Timestral is {sure.percent}% sure, it’s right</span>
        <b>{share(inside, hours.length)}</b>
        <span>of the time</span>
      </p>
      <p className="ranges-say">
        We want these two numbers to be as close as possible. A forecast that’s {sure.percent}% sure
        should be right about {sure.percent}% of the time.
      </p>
      {/* biome-ignore lint/a11y/useSemanticElements: a fieldset brings a border and legend this row doesn't want */}
      <div className="ranges-pick" role="group" aria-label="How sure Timestral is">
        <span>How sure</span>
        {SURE.map((each) => (
          <button
            key={each.percent}
            type="button"
            aria-pressed={each === sure}
            onClick={() => setSure(each)}
          >
            {each.percent}%
          </button>
        ))}
      </div>
      <p className="split-key">
        <span>
          <i className="range-key" />
          Forecast range
        </span>
        <span>
          <i className="range-key" data-dot="inside" />
          Real number, inside
        </span>
        <span>
          <i className="range-key" data-dot="outside" />
          Real number, outside
        </span>
      </p>
      <p className="ranges-note">
        Each line is one station in one hour, forecast 1 hour ahead. They run from the lowest
        forecast to the highest.
      </p>
      {ranges
        .filter((series) => series.hours.length > 0)
        .map((series) => (
          <SeriesChart
            key={series.series}
            series={series}
            sure={sure}
            names={names}
            manyDays={manyDays}
          />
        ))}
    </div>
  );
}
