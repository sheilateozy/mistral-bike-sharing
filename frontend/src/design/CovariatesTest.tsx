/**
 * The covariate test: Timestral's forecasts with covariates against the same ones without.
 * Its figures are in covariates.json, written by `python -m velib.evals.forecast.covariates`.
 */
import { Metric } from "../common/Metric.tsx";
import found from "./covariates.json";

const SERIES = [
  { key: "pickups", name: "Pick-ups" },
  { key: "returns", name: "Returns" },
  { key: "bikes", name: "Bikes docked" },
] as const;

const COVARIATES = [
  { name: "Calendar", what: "Weekends, public and school holidays" },
  { name: "Weather", what: "Rain, temperature, wind" },
  { name: "Closures", what: "This station or its neighbours shut" },
  {
    name: "Recent activity",
    what: "Trips across Paris; how long nearby stations were empty or full",
  },
];

/** The chart's two ends, in percent more accurate, and the marks between them. */
const LOW = -2;
const HIGH = 5;
const MARKS = [-2, 0, 2, 4];

function left(percent: number): string {
  return `${((percent - LOW) / (HIGH - LOW)) * 100}%`;
}

function signed(percent: number, digits = 0): string {
  const size = Math.abs(percent).toFixed(digits);
  if (Number(size) === 0) return "0%";
  return percent < 0 ? `−${size}%` : `+${size}%`;
}

/** One series: how much smaller its average miss is with covariates, in percent, with its 95% range. */
function rowOf({ key, name }: (typeof SERIES)[number]) {
  const series = found.series[key];
  const without = series.without.average_miss;
  const percent = (miss: number) => (miss / without) * 100;
  const [low = 0, high = 0] = series.extra_miss_range.map(percent);
  return {
    key,
    name,
    misses: { with: series.with.average_miss, without },
    gain: percent(series.extra_miss_without),
    low,
    high,
    clear: low > 0 || high < 0,
  };
}

/** Each series' gain as a dot on one scale, its 95% range as a line through it. */
function GainChart({ rows }: { rows: ReturnType<typeof rowOf>[] }) {
  return (
    <div className="gain-chart">
      <div className="gain-ends" aria-hidden="true">
        <span style={{ right: `calc(100% - ${left(0)} + 12px)` }}>Less accurate</span>
        <span style={{ left: `calc(${left(0)} + 12px)` }}>More accurate with covariates</span>
      </div>
      <ul>
        {rows.map((row) => (
          <li key={row.key} data-clear={row.clear}>
            <p>
              {row.name}
              <small>
                Off by {row.misses.with.toFixed(2)} with, {row.misses.without.toFixed(2)} without
              </small>
            </p>
            <div className="gain-track" aria-hidden="true">
              {MARKS.map((mark) => (
                <span key={mark} data-zero={mark === 0} style={{ left: left(mark) }} />
              ))}
              <i
                style={{
                  left: left(row.low),
                  width: `${((row.high - row.low) / (HIGH - LOW)) * 100}%`,
                }}
              />
              <b style={{ left: left(row.gain) }} />
            </div>
            <p className="gain-figure">
              {row.clear ? signed(row.gain) : "No clear difference"}
              <span className="visually-hidden">
                , 95% range {signed(row.low, 1)} to {signed(row.high, 1)}
              </span>
            </p>
          </li>
        ))}
      </ul>
      <div className="gain-marks" aria-hidden="true">
        {MARKS.map((mark) => (
          <span key={mark} style={{ left: left(mark) }}>
            {signed(mark)}
          </span>
        ))}
      </div>
    </div>
  );
}

export function CovariatesTest() {
  const rows = SERIES.map(rowOf);
  const trips = rows.filter((row) => row.key !== "bikes");
  const gain = trips.reduce((sum, row) => sum + row.gain, 0) / trips.length;
  return (
    <Metric
      id="covariates"
      name="Timestral with or without covariates"
      question="Are the forecasts closer to the real numbers when Timestral also gets covariates?"
      how={
        <dl className="types">
          {COVARIATES.map((each) => (
            <div key={each.name}>
              <dt>{each.name}</dt>
              <dd>{each.what}</dd>
            </div>
          ))}
        </dl>
      }
    >
      <p className="top lead wide">
        <span>With covariates, trip forecasts are</span>
        <b>{Math.round(gain)}%</b>
        <span>more accurate</span>
      </p>
      <p className="split-key">
        <span>
          <i className="gain-key" data-dot="true" />
          Average gain
        </span>
        <span>
          <i className="gain-key" />
          95% range
        </span>
      </p>
      <GainChart rows={rows} />
      <p className="chosen">
        <b>My choice</b> With covariates.
      </p>
      <p className="tested">
        {found.clocks} past hours at 10 stations, 20 November to 11 December, forecast 1 to 3 hours
        ahead.
      </p>
    </Metric>
  );
}
