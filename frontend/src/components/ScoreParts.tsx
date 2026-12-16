/**
 * The parts of the Scores view. The agent's marks are in its cream and the forecast
 * alone's in Timestral's blue on every chart; rose marks a run that wasn't sound or a
 * fact that wasn't backed, always with a word or a shape too. More is better everywhere.
 * The comparison is always named "Forecast alone" and "Forecast + agent".
 */
import { type ReactNode, useState } from "react";
import type { DaySaves, ForecastAccuracy, Grounded, Judged, Saves } from "../api.ts";
import { dateInParis, dayMonthInParis, timeInParis } from "../time.ts";
import { setView, viewHref } from "../url.ts";
import { wholeRiders } from "./scores.ts";

type Names = Map<number, string>;

// ---------- Words and numbers ----------

/** "1 run" or "3 runs". */
function count(n: number, one: string, many: string): string {
  return `${n.toLocaleString("en-GB")} ${n === 1 ? one : many}`;
}

/** "was" for one, "were" for any other number. */
function was(n: number): string {
  return n === 1 ? "was" : "were";
}

/** Whole riders, with a true minus sign. */
function riders(n: number): string {
  const whole = wholeRiders(n);
  return whole < 0 ? `−${Math.abs(whole).toLocaleString("en-GB")}` : whole.toLocaleString("en-GB");
}

const dayMonth = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "numeric",
  month: "long",
});
const weekdayDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  weekday: "short",
  day: "numeric",
});

/** A Paris calendar day ("2026-12-10") as "10 December". */
function dayText(day: string): string {
  return dayMonth.format(new Date(`${day}T12:00:00Z`));
}

/** A Paris calendar day as "Thu 10". */
function shortDay(day: string): string {
  return weekdayDay.format(new Date(`${day}T12:00:00Z`)).replace(",", "");
}

function stationName(id: number, names: Names, own?: string | null): string {
  return names.get(id) ?? own ?? `Station ${id}`;
}

/** Number words for the few small counts the view writes out. */
const WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];

/** Open a run's trace, at its decision. */
function openRun(runId: string): void {
  setView({ run: runId, step: "answer", cite: null });
}

/** A link that opens a run's trace, and still works opened in a new tab. */
function RunLink({ runId, children }: { runId: string; children: ReactNode }) {
  return (
    <a
      href={viewHref({ run: runId, step: "answer", cite: null })}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
        event.preventDefault();
        event.stopPropagation();
        openRun(runId);
      }}
    >
      {children}
    </a>
  );
}

// ---------- Bars ----------

interface Scale {
  lo: number;
  hi: number;
}

/** A scale from the values, always holding zero, so a bar below zero goes left. */
function scaleOf(values: number[]): Scale {
  const lo = Math.min(0, ...values);
  const hi = Math.max(0, ...values);
  return hi === lo ? { lo, hi: lo + 1 } : { lo, hi };
}

function at(value: number, scale: Scale): number {
  return ((value - scale.lo) / (scale.hi - scale.lo)) * 100;
}

/** What each colour means, for the charts that draw both. */
function Key() {
  return (
    <p className="chart-key">
      <span>
        <i data-who="agent" />
        Forecast + agent
      </span>
      <span>
        <i data-who="code" />
        Forecast alone
      </span>
    </p>
  );
}

// ---------- What the agent adds ----------

/** The box's sentence, its percentage set large. */
function Result({ sentence }: { sentence: string }) {
  const parts = sentence.split(/(\d+%)/);
  return (
    <p className="result-box">
      {parts.map((part, index) =>
        /^\d+%$/.test(part) ? (
          // biome-ignore lint/suspicious/noArrayIndexKey: the parts of one fixed sentence
          <b key={index}>{part}</b>
        ) : (
          part
        ),
      )}
    </p>
  );
}

/** One long bar from zero, its figure inside at its end, or just after it when too short. */
function LongBar({ value, scale, who }: { value: number; scale: Scale; who: "agent" | "code" }) {
  const start = at(Math.min(0, value), scale);
  const end = at(Math.max(0, value), scale);
  // About the room "55 riders" needs inside a bar on the narrowest column.
  const inside = value > 0 && end - start >= 16;
  const figure = (
    <b className="long-figure">
      {riders(value)} {wholeRiders(value) === 1 ? "rider" : "riders"}
    </b>
  );
  return (
    <span className="long-track">
      {scale.lo < 0 && <i className="zero" style={{ left: `${at(0, scale)}%` }} />}
      <span
        className="long-bar"
        data-who={who}
        style={{ left: `${start}%`, width: `${end - start}%` }}
      >
        {inside && figure}
      </span>
      {!inside && (
        <span className="long-after" style={{ left: `${value < 0 ? 0 : end}%` }}>
          {figure}
        </span>
      )}
    </span>
  );
}

/**
 * The view's opening: what the agent adds to the forecast's own proposal, what it can
 * look at, then the result in a small cream box and two bars, forecast alone against
 * forecast and agent, on one scale.
 */
export function AddsPart({ saves }: { saves: Saves }) {
  const days = saves.days.length;
  const scale = scaleOf([saves.agent, saves.code]);
  return (
    <section className="part adds" aria-label="What the agent adds">
      <h2>What the agent adds</h2>
      <div className="adds-text">
        <p>
          Every hour, Timestral forecasts each station's bikes, pick-ups and returns for the next 3
          hours.
        </p>
        <p>
          From those, we propose how many bikes the operator should add or take away, and by when,
          to save the most riders. For example, <em>add 2 bikes now</em>.
        </p>
        <p>
          But a forecast only learns from history, and some hours bring a one-off event, such as a
          concert ending next door. So the agent starts from that proposal, checks fresh data, and
          changes it when it finds something that matters.
        </p>
      </div>
      <div className="sources">
        <div>
          <h3>The web, live</h3>
          <ul>
            <li>Concerts and matches</li>
            <li>Strikes and marches</li>
            <li>Metro closures</li>
            <li>Closed streets</li>
          </ul>
        </div>
        <div>
          <h3>A bike-share database, updated every hour</h3>
          <ul>
            <li>Bikes and free docks</li>
            <li>Recent trips</li>
            <li>Truck moves</li>
            <li>Nearby stations</li>
            <li>Weather</li>
            <li>Holidays</li>
          </ul>
        </div>
      </div>
      {saves.result && <Result sentence={saves.result} />}
      <dl className="long-pair">
        <div data-who="code">
          <dt>Forecast alone</dt>
          <dd>
            <LongBar value={saves.code} scale={scale} who="code" />
          </dd>
        </div>
        <div>
          <dt>Forecast + agent</dt>
          <dd>
            <LongBar value={saves.agent} scale={scale} who="agent" />
          </dd>
        </div>
      </dl>
      {days > 0 && days < 5 && (
        <p className="too-few">
          {days === 1
            ? "One day is too few to say which is better."
            : `${days} days are too few to say which is better.`}
        </p>
      )}
    </section>
  );
}

// ---------- Day by day ----------

export function DaysPart({ days }: { days: DaySaves[] }) {
  const more = days.filter((d) => wholeRiders(d.agent) > wholeRiders(d.code)).length;
  const scale = scaleOf(days.flatMap((d) => [d.agent, d.code]));
  const y = (value: number) => 100 - at(value, scale);
  return (
    <section className="part" aria-label="Day by day">
      <h2>
        The agent saved more than the forecast alone on {more} of{" "}
        {count(days.length, "day", "days")}
      </h2>
      <Key />
      <ol className="day-bars">
        {days.map((day) => {
          const top = y(Math.max(0, day.agent));
          const bottom = y(Math.min(0, day.agent));
          const said = `${dayText(day.paris_day)}: forecast + agent ${riders(day.agent)}, forecast alone ${riders(day.code)}`;
          return (
            // biome-ignore lint/a11y/noNoninteractiveTabindex: focus shows the day's two figures, as hover does
            <li key={day.paris_day} tabIndex={0} aria-label={said}>
              <span className="column" aria-hidden="true">
                {scale.lo < 0 && <i className="zero" style={{ top: `${y(0)}%` }} />}
                <i className="bar" style={{ top: `${top}%`, height: `${bottom - top}%` }} />
                <i className="tick" style={{ top: `${y(day.code)}%` }} />
              </span>
              <span className="day-name" aria-hidden="true">
                {shortDay(day.paris_day)}
              </span>
              <span className="tip" aria-hidden="true">
                Forecast + agent <b>{riders(day.agent)}</b>
                <br />
                Forecast alone <b data-who="code">{riders(day.code)}</b>
              </span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

// ---------- Sound ----------

/** A run's hour as the hour view names it: "06:00", or "10 Dec, 06:00" over several days. */
function hourText(clock: string, manyDays: boolean): string {
  return manyDays ? `${dayMonthInParis(clock)}, ${timeInParis(clock)}` : timeInParis(clock);
}

/** One row of dots, in hour order: a filled dot for sound, a pink ring for not sound. */
function Dots({
  runs,
  sound,
  names,
  manyDays,
  label,
}: {
  runs: Judged[];
  sound: (run: Judged) => boolean;
  names: Names;
  manyDays: boolean;
  label: string;
}) {
  const [shown, setShown] = useState<Judged | null>(null);
  return (
    <>
      <ol className="judge-dots" aria-label={label} onMouseLeave={() => setShown(null)}>
        {runs.map((run) => {
          const name = stationName(run.station_id, names);
          const ok = sound(run);
          return (
            <li key={run.agent_run_id}>
              <button
                type="button"
                className="judge-dot"
                data-sound={ok}
                aria-label={`${name}, ${hourText(run.clock, manyDays)}: ${ok ? "sound" : "not sound"}`}
                onMouseEnter={() => setShown(run)}
                onFocus={() => setShown(run)}
                onBlur={() => setShown(null)}
                onClick={() => openRun(run.agent_run_id)}
              />
            </li>
          );
        })}
      </ol>
      <p className="dot-note" aria-hidden="true">
        {shown && (
          <>
            {stationName(shown.station_id, names)}, {hourText(shown.clock, manyDays)}
          </>
        )}
      </p>
    </>
  );
}

function DotKey() {
  return (
    <p className="chart-key">
      <span>
        <i className="judge-dot" data-sound="true" />
        Sound
      </span>
      <span>
        <i className="judge-dot" data-sound="false" />
        Not sound
      </span>
    </p>
  );
}

/**
 * The trace judge's verdicts: one row for the moves and one for the report decisions.
 * Older rows judged the whole run at once, so a set with only those has one row of runs.
 */
export function SoundPart({ judged, names }: { judged: Judged[]; names: Names }) {
  const manyDays = new Set(judged.map((j) => dateInParis(j.clock))).size > 1;
  const withReports = judged.filter((j) => j.reports !== null);
  const moves = judged.filter((j) => j.move.sound).length;
  if (withReports.length === 0) {
    return (
      <section className="part" aria-label="Sound">
        <h2>
          {moves} of {count(judged.length, "run", "runs")} {was(moves)} sound
        </h2>
        <DotKey />
        <Dots
          runs={judged}
          sound={(r) => r.move.sound}
          names={names}
          manyDays={manyDays}
          label="Runs"
        />
      </section>
    );
  }
  const reports = withReports.filter((j) => j.reports?.sound).length;
  return (
    <section className="part" aria-label="Sound">
      <h2>Sound</h2>
      <DotKey />
      <h3 className="dots-heading">
        {moves} of {count(judged.length, "bike move", "bike moves")} {was(moves)} sound
      </h3>
      <Dots
        runs={judged}
        sound={(r) => r.move.sound}
        names={names}
        manyDays={manyDays}
        label="Moves"
      />
      <h3 className="dots-heading">
        {reports} of {count(withReports.length, "report decision", "report decisions")}{" "}
        {was(reports)} sound
      </h3>
      <Dots
        runs={withReports}
        sound={(r) => r.reports?.sound === true}
        names={names}
        manyDays={manyDays}
        label="Report decisions"
      />
    </section>
  );
}

// ---------- Grounded ----------

export function GroundedPart({ grounded, names }: { grounded: Grounded; names: Names }) {
  const share = Math.round((grounded.supported / grounded.claims) * 100);
  const failed = grounded.claims - grounded.supported;
  const manyDays = new Set(grounded.failed.map((f) => dateInParis(f.clock))).size > 1;
  return (
    <section className="part" aria-label="Grounded">
      <h2>{share}% of the facts the agent stated were backed by their source</h2>
      <div className="split" aria-hidden="true">
        <i style={{ width: `${(grounded.supported / grounded.claims) * 100}%` }} />
        <i data-bad="true" style={{ width: `${(failed / grounded.claims) * 100}%` }} />
      </div>
      <p className="split-key">
        <span>{grounded.supported.toLocaleString("en-GB")} backed</span>
        {failed > 0 && <span data-bad="true">{failed.toLocaleString("en-GB")} not backed</span>}
      </p>
      {grounded.failed.length > 0 && (
        // biome-ignore lint/a11y/noNoninteractiveTabindex: the box scrolls, so the keyboard must reach it
        <ul className="failed" tabIndex={0} aria-label="Facts not backed by their source">
          {grounded.failed.map((fact) => (
            <li key={`${fact.agent_run_id}-${fact.text}`}>
              <p className="fact">{fact.text}</p>
              {fact.why && <p className="why">{fact.why}</p>}
              <RunLink runId={fact.agent_run_id}>
                {stationName(fact.station_id, names)}, {hourText(fact.clock, manyDays)}
              </RunLink>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// ---------- Timestral's forecast accuracy ----------

const SERIES: Record<string, { name: string; what: string }> = {
  bikes: { name: "Bikes", what: "docked at the hour's end" },
  pickups: { name: "Pick-ups", what: "taken out in the hour" },
  returns: { name: "Returns", what: "brought back in the hour" },
};

function percent(n: number): string {
  const whole = Math.round(n);
  return whole < 0 ? `−${Math.abs(whole)}%` : `+${whole}%`;
}

/** The takeaway's figure and the words around it, from the lowest and highest cells. */
function claimOf(cells: number[]): [string, string, string] {
  const low = Math.round(Math.min(...cells));
  const high = Math.round(Math.max(...cells));
  const lead = "Timestral's forecasts are";
  if (low < 0 && high > 0) {
    return [
      `${lead} between`,
      `${Math.abs(low)}% less and ${high}% more`,
      "accurate than the baseline.",
    ];
  }
  const range = (a: number, b: number) => (a === b ? `${a}%` : `${a}% to ${b}%`);
  if (high <= 0) {
    return [lead, range(Math.abs(high), Math.abs(low)), "less accurate than the baseline."];
  }
  return [lead, range(low, high), "more accurate than the baseline."];
}

export function ForecastPart({
  forecast,
  stations,
  setDay,
}: {
  forecast: ForecastAccuracy;
  stations: number;
  /** The run set's first Paris day, for a row that doesn't name its own. */
  setDay: string | null;
}) {
  const cells = forecast.rows.flatMap((row) =>
    row.more_accurate.filter((v): v is number => v !== null),
  );
  const most = Math.max(0, ...cells);
  const first = forecast.first_day ?? setDay;
  const last = forecast.last_day ?? first;
  let span = count(forecast.days, "day", "days");
  if (first && last) {
    span = first === last ? dayText(first) : `${dayText(first)} to ${dayText(last)}`;
  }
  const claim = cells.length > 0 ? claimOf(cells) : null;
  return (
    <section className="part" aria-label="Timestral's forecast accuracy">
      <h2>Timestral's forecast accuracy</h2>
      <p className="sub">
        {span}, {WORDS[stations] ?? stations} {stations === 1 ? "station" : "stations"}
      </p>
      {claim && (
        <div className="takeaway">
          <p className="claim">
            <span>{claim[0]}</span>
            <b>{claim[1]}</b>
            <span>{claim[2]}</span>
          </p>
          <p className="base">
            The baseline is the station's usual pattern for that hour and kind of day.
          </p>
        </div>
      )}
      <table className="plain gains">
        <caption>How much more accurate Timestral is than the baseline</caption>
        <thead>
          <tr>
            <th />
            <th>1 hour ahead</th>
            <th>2 hours ahead</th>
            <th>3 hours ahead</th>
          </tr>
        </thead>
        <tbody>
          {forecast.rows.map((row) => (
            <tr key={row.series}>
              <td className="what">
                {SERIES[row.series]?.name}
                <small>{SERIES[row.series]?.what}</small>
              </td>
              {row.more_accurate.map((value, step) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: the three steps ahead are fixed
                <td key={step} className="gain">
                  {value === null ? (
                    <b className="none">–</b>
                  ) : (
                    <>
                      <b>{percent(value)}</b>
                      <i style={{ width: most > 0 ? `${(Math.max(0, value) / most) * 70}%` : 0 }} />
                    </>
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="footnote">
        More accurate means a smaller average miss. A miss is how far a forecast lands from the real
        number.
      </p>
    </section>
  );
}
