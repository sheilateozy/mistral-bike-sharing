/**
 * The covariate test: Timestral's forecasts with covariates against the same ones without.
 * Its figures are in covariates.json, written by `python -m velib.evals.forecast.covariates`.
 */
import { Metric } from "../common/Metric.tsx";
import found from "./covariates.json";
import { FinalDesign } from "./FinalDesign.tsx";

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

/**
 * How much smaller a series' average miss is with covariates, in whole percent; null when
 * its 95% range holds zero, so the test can't tell the two apart.
 */
function gainOf(key: (typeof SERIES)[number]["key"]): number | null {
  const { extra_miss_without, extra_miss_range, without } = found.series[key];
  const [low = 0, high = 0] = extra_miss_range;
  if (low <= 0 && high >= 0) return null;
  return Math.round((extra_miss_without / without.average_miss) * 100);
}

export function CovariatesTest() {
  const rows = SERIES.map(({ key, name }) => ({ key, name, gain: gainOf(key) }));
  const gains = rows.flatMap((row) => (row.gain === null ? [] : [row.gain]));
  const typical = Math.round(gains.reduce((sum, gain) => sum + gain, 0) / gains.length);
  return (
    <Metric
      id="covariates"
      name="Timestral with or without covariates"
      question="These are the main covariate types used:"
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
        <span>With covariates, forecasts are about</span>
        <b>{typical}%</b>
        <span>more accurate</span>
      </p>
      <dl className="gains">
        {rows.map((row) => (
          <div key={row.key}>
            <dt>{row.name}</dt>
            <dd data-clear={row.gain !== null}>
              {row.gain === null
                ? "No clear difference"
                : `${row.gain > 0 ? "+" : "−"}${Math.abs(row.gain)}%`}
            </dd>
          </div>
        ))}
      </dl>
      <FinalDesign>Use covariates</FinalDesign>
    </Metric>
  );
}
