/**
 * The parts of the Scores view. The agent's marks are in ink and code alone's in
 * Timestral's blue on every chart; rose marks a run that wasn't sound, a fact that
 * wasn't backed and a report that was wrong, always with a word or a shape too.
 * More is better everywhere.
 */
import { type ReactNode, useState } from "react";
import type {
  Change,
  Changes,
  DaySaves,
  ForecastAccuracy,
  Grounded,
  Judged,
  ReportCheck,
  Saves,
  StationSaves,
} from "../api.ts";
import { dateInParis, dayMonthInParis, timeInParis } from "../time.ts";
import { setView, viewHref } from "../url.ts";
import { moveText, moveTone } from "./moves.ts";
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

/** "+3", "−2". */
function signed(n: number): string {
  return n < 0 ? `−${Math.abs(n)}` : `+${n}`;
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

/** One bar on a track, from zero to `value`, with an optional tick for code alone. */
function Track({
  value,
  tick,
  scale,
  who,
}: {
  value: number;
  tick?: number;
  scale: Scale;
  who: "agent" | "code";
}) {
  const start = at(Math.min(0, value), scale);
  const end = at(Math.max(0, value), scale);
  return (
    <span className="track" aria-hidden="true">
      {scale.lo < 0 && <i className="zero" style={{ left: `${at(0, scale)}%` }} />}
      <i className="bar" data-who={who} style={{ left: `${start}%`, width: `${end - start}%` }} />
      {tick !== undefined && <i className="tick" style={{ left: `${at(tick, scale)}%` }} />}
    </span>
  );
}

/** What each colour means, for the charts that draw both. */
function Key() {
  return (
    <p className="chart-key">
      <span>
        <i data-who="agent" />
        With the agent
      </span>
      <span>
        <i data-who="code" />
        Code alone
      </span>
    </p>
  );
}

// ---------- Riders saved ----------

/** The view's one big figure: the agent's riders saved, and two long bars against code alone. */
export function RidersPart({ saves }: { saves: Saves }) {
  const days = saves.days.length;
  const total = wholeRiders(saves.agent);
  const noun = Math.abs(total) === 1 ? "rider" : "riders";
  let when = `${noun} in all`;
  const first = saves.days[0];
  if (days === 1 && first) when = `${noun} on ${dayText(first.paris_day)}`;
  if (days > 1) when = `${noun} over ${days} days`;
  const scale = scaleOf([saves.agent, saves.code]);
  return (
    <section className="part riders" aria-label="Riders saved">
      <p className="lede">
        <span className="lede-pre">{total < 0 ? "Costs" : "Saves"}</span>
        <b className="big">{Math.abs(total).toLocaleString("en-GB")}</b>
        <span className="lede-lbl">{when}</span>
      </p>
      <dl className="pair">
        <div>
          <dt>With the agent</dt>
          <dd>
            <Track value={saves.agent} scale={scale} who="agent" />
            <b>{riders(saves.agent)}</b>
          </dd>
        </div>
        <div data-who="code">
          <dt>Code alone</dt>
          <dd>
            <Track value={saves.code} scale={scale} who="code" />
            <b>{riders(saves.code)}</b>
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
        The agent saved more than code alone on {more} of {count(days.length, "day", "days")}
      </h2>
      <Key />
      <ol className="day-bars">
        {days.map((day) => {
          const top = y(Math.max(0, day.agent));
          const bottom = y(Math.min(0, day.agent));
          const said = `${dayText(day.paris_day)}: ${riders(day.agent)} with the agent, ${riders(day.code)} with code alone`;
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
                <b>{riders(day.agent)}</b> with the agent
                <br />
                <b data-who="code">{riders(day.code)}</b> with code alone
              </span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

// ---------- Station by station ----------

export function StationsPart({ stations, names }: { stations: StationSaves[]; names: Names }) {
  const scale = scaleOf(stations.flatMap((s) => [s.agent, s.code]));
  const top = stations[0];
  const best = top ? wholeRiders(top.agent) : 0;
  return (
    <section className="part" aria-label="Station by station">
      <h2>
        {top && best > 0
          ? `The agent saved the most at ${stationName(top.station_id, names, top.name)}: ${count(best, "rider", "riders")}`
          : "Station by station"}
      </h2>
      <Key />
      <table className="plain stations">
        <tbody>
          {stations.map((station) => {
            const gap = wholeRiders(station.agent) - wholeRiders(station.code);
            return (
              <tr key={station.station_id}>
                <th scope="row">{stationName(station.station_id, names, station.name)}</th>
                <td className="chart">
                  <Track value={station.agent} tick={station.code} scale={scale} who="agent" />
                </td>
                <td className="num">{riders(station.agent)}</td>
                <td className="num gap">
                  {gap !== 0 && <span title="Against code alone">{signed(gap)}</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}

// ---------- What the agent changed ----------

function hourText(clock: string, manyDays: boolean): string {
  return manyDays ? `${dayMonthInParis(clock)}, ${timeInParis(clock)}` : timeInParis(clock);
}

function ChangeRow({
  change,
  names,
  manyDays,
}: {
  change: Change;
  names: Names;
  manyDays: boolean;
}) {
  const runId = change.agent_run_id;
  const name = stationName(change.station_id, names);
  return (
    <tr onClick={runId ? () => openRun(runId) : undefined} data-opens={Boolean(runId)}>
      <td className="when">{hourText(change.clock, manyDays)}</td>
      <td className="st">{runId ? <RunLink runId={runId}>{name}</RunLink> : name}</td>
      <td data-tone={change.code_move ? moveTone(change.code_move) : "still"}>
        {change.code_move ? moveText(change.code_move, change.clock) : "Not on code's list"}
      </td>
      <td className="change-arrow" aria-label="changed to">
        →
      </td>
      <td data-tone={moveTone(change.agent_move)}>{moveText(change.agent_move, change.clock)}</td>
    </tr>
  );
}

export function ChangesPart({ changes, names }: { changes: Changes; names: Names }) {
  const n = changes.changed.length;
  const manyDays = new Set(changes.changed.map((c) => dateInParis(c.clock))).size > 1;
  return (
    <section className="part" aria-label="What the agent changed">
      <h2>
        The agent changed {n} of {count(changes.moves, "move", "moves")}
      </h2>
      {n > 0 && (
        <table className="plain changed">
          <thead>
            <tr>
              <th>Hour</th>
              <th>Station</th>
              <th>Code's move</th>
              <th>
                <span className="visually-hidden">Changed to</span>
              </th>
              <th>The agent's move</th>
            </tr>
          </thead>
          <tbody>
            {changes.changed.map((change) => (
              <ChangeRow
                key={`${change.clock}-${change.station_id}`}
                change={change}
                names={names}
                manyDays={manyDays}
              />
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

// ---------- Sound ----------

export function SoundPart({ judged, names }: { judged: Judged[]; names: Names }) {
  const [shown, setShown] = useState<number | null>(null);
  const sound = judged.filter((j) => j.sound).length;
  const manyDays = new Set(judged.map((j) => dateInParis(j.clock))).size > 1;
  const open = shown === null ? undefined : judged[shown];
  return (
    <section className="part" aria-label="Sound">
      <h2>
        {sound} of {count(judged.length, "run", "runs")} {was(sound)} sound
      </h2>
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
      <ol className="judge-dots" onMouseLeave={() => setShown(null)}>
        {judged.map((run, index) => {
          const name = stationName(run.station_id, names);
          return (
            <li key={run.agent_run_id}>
              <button
                type="button"
                className="judge-dot"
                data-sound={run.sound}
                aria-label={`${name}, ${hourText(run.clock, manyDays)}: ${run.sound ? "sound" : "not sound"}`}
                aria-describedby={shown === index ? "sound-note" : undefined}
                onMouseEnter={() => setShown(index)}
                onFocus={() => setShown(index)}
                onBlur={() => setShown(null)}
                onClick={() => openRun(run.agent_run_id)}
              />
            </li>
          );
        })}
      </ol>
      <p className="dot-note" id="sound-note" aria-live="polite">
        {open && (
          <>
            <b>
              {stationName(open.station_id, names)}, {hourText(open.clock, manyDays)}
            </b>
            <span data-sound={open.sound}>{open.sound ? "Sound" : "Not sound"}</span>
            <span className="reasons">{open.reasons}</span>
          </>
        )}
      </p>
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
        <details className="failed">
          <summary>
            {count(grounded.failed.length, "fact that failed", "facts that failed")}
          </summary>
          <ul>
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
        </details>
      )}
    </section>
  );
}

// ---------- Reports ----------

const VERDICTS: Record<ReportCheck["verdict"], { mark: string; word: string }> = {
  right: { mark: "✓", word: "Right" },
  wrong: { mark: "✗", word: "Wrong" },
  unsure: { mark: "?", word: "Unsure" },
  missed: { mark: "○", word: "Missed" },
};

/** A report's time: a Paris "HH:MM" as written, or a full time in Paris. */
function reportTime(time: string): string {
  if (/^\d{1,2}:\d{2}$/.test(time)) return time;
  const ms = Date.parse(time);
  return Number.isNaN(ms) ? time : timeInParis(time);
}

function hoursOf(report: ReportCheck): string {
  if (!report.from) return "";
  const from = reportTime(report.from);
  const until = report.until ? reportTime(report.until) : null;
  if (until === null) return `from ${from}`;
  return until === from ? from : `${from}–${until}`;
}

function kindText(kind: string): string {
  const words = kind.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function ReportsPart({ reports }: { reports: ReportCheck[] }) {
  const sent = reports.filter((r) => r.verdict !== "missed");
  const right = sent.filter((r) => r.verdict === "right").length;
  const missed = reports.length - sent.length;
  const manyDays = new Set(reports.map((r) => r.paris_day)).size > 1;
  return (
    <section className="part" aria-label="Reports">
      <h2>
        {sent.length > 0
          ? `${right} of ${count(sent.length, "report", "reports")} ${was(right)} right`
          : `No reports, and ${count(missed, "problem", "problems")} missed`}
      </h2>
      <table className="plain report-checks">
        <thead>
          <tr>
            <th>Station</th>
            <th>Hours</th>
            <th>Kind</th>
            <th>Verdict</th>
            <th>Why</th>
          </tr>
        </thead>
        <tbody>
          {reports.map((report, index) => {
            const verdict = VERDICTS[report.verdict];
            return (
              // Two reports may share every field, so the index keeps their keys apart.
              // biome-ignore lint/suspicious/noArrayIndexKey: the list is fixed for the view
              <tr key={index}>
                <td>{report.name}</td>
                <td className="when">
                  {manyDays && `${shortDay(report.paris_day)}, `}
                  {hoursOf(report)}
                </td>
                <td>{kindText(report.kind)}</td>
                <td className="verdict" data-verdict={report.verdict}>
                  <span aria-hidden="true">{verdict.mark}</span> {verdict.word}
                </td>
                <td className="why">{report.why}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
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
}: {
  forecast: ForecastAccuracy;
  stations: number;
}) {
  const cells = forecast.rows.flatMap((row) =>
    row.more_accurate.filter((v): v is number => v !== null),
  );
  const most = Math.max(0, ...cells);
  const span =
    forecast.first_day && forecast.last_day
      ? `${dayText(forecast.first_day)} to ${dayText(forecast.last_day)}`
      : count(forecast.days, "day", "days");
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

// ---------- How riders are counted ----------

export function MethodPart() {
  return (
    <section className="part method" aria-label="How riders are counted">
      <h2>How riders are counted</h2>
      <p className="sub">
        Each move is replayed against the real day. A rider is saved when the move gives them a bike
        or a dock that wasn't there. <cite>O'Mahony and Shmoys</cite>, AAAI 2015.
      </p>
      <p className="sum">
        <span>
          <b>12</b>pick-ups an hour, usually
        </span>
        <i>×</i>
        <span>
          <b>20</b>minutes the move keeps it from empty
        </span>
        <i>=</i>
        <span>
          <b>4</b>riders saved
        </span>
      </p>
    </section>
  );
}
