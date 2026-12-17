/**
 * The parts of the Scores view, built from the approved mock-up. Each metric has its
 * name, question and how it's scored on the left, and its figure and chart on the
 * right. The agent's marks are in the page's cream and the forecast alone's in
 * Timestral's blue; pink marks weak reasoning and a claim that isn't backed, always
 * with words too. Every figure is the run set's.
 */
import { type ReactNode, useId, useState } from "react";
import { moveText } from "../common/moves.ts";
import { wholeRiders } from "../common/scores.ts";
import type { WeekDay } from "../common/week.ts";
import type { DaySaves, Examples, ForecastAccuracy, Grounded, Judged, Saves } from "../lib/api.ts";
import { dateInParis, dayMonthInParis, timeInParis } from "../lib/time.ts";
import { setView, viewHref } from "../lib/url.ts";
import { RangeCharts } from "./RangeCharts.tsx";

type Names = Map<number, string>;

// ---------- Words and numbers ----------

/** Whole riders, with a true minus sign. */
function riders(n: number): string {
  const whole = wholeRiders(n);
  return whole < 0 ? `−${Math.abs(whole).toLocaleString("en-GB")}` : whole.toLocaleString("en-GB");
}

function thousands(n: number): string {
  return n.toLocaleString("en-GB");
}

const weekdayDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  weekday: "short",
  day: "numeric",
});

/** "Dec", the month of a Paris calendar day. */
function monthOf(day: string): string {
  return new Date(`${day}T12:00:00Z`).toLocaleString("en-GB", { timeZone: "UTC", month: "short" });
}

/** A Paris calendar day ("2026-12-12") as "Sat 12". */
function shortDay(day: string): string {
  return weekdayDay.format(new Date(`${day}T12:00:00Z`)).replace(",", "");
}

function stationName(id: number, names: Names): string {
  return names.get(id) ?? `Station ${id}`;
}

/** A run's hour as the hour view names it: "06:00", or "10 Dec, 06:00" over several days. */
function hourText(clock: string, manyDays: boolean): string {
  return manyDays ? `${dayMonthInParis(clock)}, ${timeInParis(clock)}` : timeInParis(clock);
}

function manyDaysIn(clocks: string[]): boolean {
  return new Set(clocks.map(dateInParis)).size > 1;
}

/** A link that opens a run's trace at its decision, and still works opened in a new tab. */
function RunLink({ runId, children }: { runId: string; children: ReactNode }) {
  const to = { run: runId, step: "answer", cite: null };
  return (
    <a
      href={viewHref(to)}
      onClick={(event) => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
        event.preventDefault();
        setView(to);
      }}
    >
      {children}
    </a>
  );
}

/** One metric: its name, question and how it's scored on the left; its result on the right. */
function Metric({
  id,
  name,
  question,
  how,
  children,
}: {
  id: string;
  name: string;
  question: ReactNode;
  how: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="metric" id={id} aria-labelledby={`${id}-h`}>
      <div className="metric-about">
        <h2 id={`${id}-h`}>{name}</h2>
        <p className="question">{question}</p>
        {how}
      </div>
      <div className="metric-result">{children}</div>
    </section>
  );
}

/** The figure set large with its words beside it: "57 of 60  bike move decisions have …". */
function Top({ figure, words }: { figure: string; words: string }) {
  return (
    <p className="top">
      <b>{figure}</b>
      <span>{words}</span>
    </p>
  );
}

/** A bar split in two: the good share in cream, the rest in pink. */
function Split({ good, total }: { good: number; total: number }) {
  return (
    <div className="split" aria-hidden="true">
      <i style={{ width: `${(good / total) * 100}%` }} />
      {good < total && <i data-bad="true" />}
    </div>
  );
}

// ---------- The agent ----------

/** The page's opening: what the agent does, and the live data it checks. */
export function Intro() {
  return (
    <div className="intro">
      <div className="say">
        <p>
          Every hour, Timestral forecasts each station’s bikes, pick-ups and returns for the next 3
          hours. From those, a deterministic calculation proposes how many bikes the operator should
          add or take away, and by when, to save the most riders. For example,{" "}
          <em>add 2 bikes by 11am</em>.
        </p>
        <p>
          But a forecast only learns from history, and some hours bring a one-off event, such as a
          concert ending nearby. So the agent starts from that proposal, checks live data, and
          changes it when it finds something that matters.
        </p>
        <p>
          It also reports anything unusual the operator should act on, such as a broken station.
        </p>
      </div>
      <table className="live">
        <caption>The live data the agent checks</caption>
        <tbody>
          <tr>
            <th scope="row">The web</th>
            <td>
              <ul>
                <li>Concerts and matches</li>
                <li>Strikes and marches</li>
                <li>Metro closures</li>
                <li>Closed streets</li>
              </ul>
            </td>
          </tr>
          <tr>
            <th scope="row">A curated bike-share database, updated every hour</th>
            <td>
              <ul>
                <li>Bikes and free docks</li>
                <li>Recent trips</li>
                <li>Truck moves</li>
                <li>Nearby stations</li>
                <li>Weather</li>
                <li>Holidays</li>
              </ul>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}

// ---------- Riders saved ----------

interface Scale {
  lo: number;
  hi: number;
}

/** A scale from the values, always holding zero, so a bar below zero goes the other way. */
function scaleOf(values: number[]): Scale {
  const lo = Math.min(0, ...values);
  const hi = Math.max(0, ...values);
  return hi === lo ? { lo, hi: lo + 1 } : { lo, hi };
}

function at(value: number, scale: Scale): number {
  return ((value - scale.lo) / (scale.hi - scale.lo)) * 100;
}

/** The sentence over the bars, its percentage set large: "The agent saves | 6% | more …". */
function Lead({ sentence }: { sentence: string }) {
  const words = sentence.replace(/\.$/, "");
  const [before, figure, after] = words.split(/(\d+%)/);
  if (figure === undefined) {
    return (
      <p className="top lead">
        <span>{words}</span>
      </p>
    );
  }
  return (
    <p className="top lead">
      <span>{before?.trim()}</span>
      <b>{figure}</b>
      <span>{after?.trim()}</span>
    </p>
  );
}

/** One long bar from zero, its figure inside at its end, or just after it when too short. */
function LongBar({ value, scale }: { value: number; scale: Scale }) {
  const start = at(Math.min(0, value), scale);
  const end = at(Math.max(0, value), scale);
  // About the room "55 riders" needs inside a bar at 1280.
  const inside = value > 0 && end - start >= 18;
  const figure = (
    <b>
      {riders(value)} {wholeRiders(value) === 1 ? "rider" : "riders"}
    </b>
  );
  return (
    <span className="track">
      {scale.lo < 0 && <span className="zero" style={{ left: `${at(0, scale)}%` }} />}
      <i style={{ left: `${start}%`, width: `${end - start}%` }}>{inside && figure}</i>
      {!inside && (
        <span className="after" style={{ left: `${value < 0 ? 0 : end}%` }}>
          {figure}
        </span>
      )}
    </span>
  );
}

/**
 * Riders saved by Forecast + Agent, one upright bar a day across the week's seven days.
 * Only the days in scope that have a score get a bar and its figure; a scored 0 shows
 * "0", a day below zero goes under the line, and every other day keeps a faint label.
 */
function WeekBars({ days, week }: { days: DaySaves[]; week: WeekDay[] }) {
  const byDay = new Map(days.map((d) => [d.paris_day, d.agent]));
  const scale = scaleOf(days.map((d) => d.agent));
  const below = scale.lo < 0;
  // From the top of the plot: where a value sits, in percent.
  const y = (value: number) => 100 - at(value, scale);
  return (
    <ol
      className="week-bars"
      style={{ gridTemplateColumns: `repeat(${week.length}, minmax(0, 1fr))` }}
    >
      {week.map(({ day }) => {
        const value = byDay.get(day);
        const top = value === undefined ? 0 : y(Math.max(0, value));
        const bottom = value === undefined ? 0 : y(Math.min(0, value));
        return (
          <li
            key={day}
            data-scored={value !== undefined}
            aria-label={value === undefined ? undefined : `${shortDay(day)}: ${riders(value)}`}
            aria-hidden={value === undefined ? true : undefined}
          >
            <span className="plot" data-below={below} aria-hidden="true">
              {below && <span className="zero" style={{ top: `${y(0)}%` }} />}
              {value !== undefined && (
                <>
                  <i style={{ top: `${top}%`, height: `${bottom - top}%` }} />
                  <b
                    data-below={value < 0}
                    style={value < 0 ? { top: `${bottom}%` } : { bottom: `${100 - top}%` }}
                  >
                    {riders(value)}
                  </b>
                </>
              )}
            </span>
            <span className="day" aria-hidden="true">
              {shortDay(day)}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

/**
 * Riders saved in scope: Forecast + Agent's total, its bar a day across the week, then
 * the smaller comparison with the forecast alone. The total is the drawn days' sum,
 * rounded once.
 */
export function RidersPart({ saves, week, day }: { saves: Saves; week: WeekDay[]; day: string }) {
  const drawn = saves.days.filter((d) => d.paris_day === day);
  const total = drawn.reduce((sum, d) => sum + d.agent, 0);
  // "Thu 10 Dec", which never breaks across lines.
  const date = `${shortDay(day)} ${monthOf(day)}`.replaceAll(" ", "\u00a0");
  const scale = scaleOf([saves.agent, saves.code]);
  return (
    <Metric
      id="riders"
      name="Riders saved"
      question={
        <>
          How many more riders get a bike (<span className="nowrap">pick-ups</span>) or a free dock
          (returns) because of the recommended bike moves?
        </>
      }
      how={<p>We replay the real day as if the operator had made the recommended bike moves.</p>}
    >
      <Top figure={riders(total)} words={`riders saved by Forecast + Agent on ${date}`} />
      <WeekBars days={drawn} week={week} />
      <div className="compare">
        {saves.result && <Lead sentence={saves.result} />}
        <dl className="bars">
          <div data-who="code">
            <dt>Forecast alone</dt>
            <dd>
              <LongBar value={saves.code} scale={scale} />
            </dd>
          </div>
          <div data-who="agent">
            <dt>Forecast + Agent</dt>
            <dd>
              <LongBar value={saves.agent} scale={scale} />
            </dd>
          </div>
        </dl>
      </div>
    </Metric>
  );
}

// ---------- Agent judgement ----------

/** "Unusual trips: event found" from "Unusual trips: Event found": a report's title in
 * quotes, capital only at its start. */
function quoted(title: string): string {
  return `“${title.charAt(0)}${title.slice(1).toLowerCase()}”`;
}

/** What the run decided, in the operator's words: "Changed “Add 1 bike now” to “Add 3 bikes
 * now”", or "Reported “Faulty bikes” and “Access blocked”". A colon only ever comes from
 * inside the quotes (a report's title, a move's time), never from the sentence itself. */
function decidedText(run: Judged, part: "move" | "reports"): string | null {
  const decided = run.decided;
  if (decided === null) return null;
  if (part === "reports") {
    const titles = decided.reported.filter((title) => title !== "");
    return titles.length > 0 ? `Reported ${titles.map(quoted).join(" and ")}` : "Reported nothing";
  }
  const final = moveText(decided.move, run.clock);
  // A run that stopped before deciding: code's move was saved for it.
  if (decided.decision === null) return `The proposed move “${final}” stood`;
  if (decided.decision === "keep") return `Kept “${final}”`;
  const proposed = decided.proposed ? moveText(decided.proposed, run.clock) : "No move needed";
  return `Changed “${proposed}” to “${final}”`;
}

function seeText(n: number, open: boolean): string {
  return `${open ? "Hide" : "See"} ${n} ${n === 1 ? "example" : "examples"}`;
}

/** One type of decision: its figure, a split bar, and a link to each verdict's examples. */
function JudgedRow({
  part,
  runs,
  examples,
  names,
}: {
  part: "move" | "reports";
  runs: Judged[];
  examples: { sound: string[]; weak: string[] };
  names: Names;
}) {
  const [open, setOpen] = useState<"sound" | "weak" | null>(null);
  const id = useId();
  const sound = runs.filter((r) => (part === "move" ? r.move.sound : r.reports?.sound)).length;
  const byId = new Map(runs.map((r) => [r.agent_run_id, r]));
  const manyDays = manyDaysIn(runs.map((r) => r.clock));
  const noun = part === "move" ? "bike move" : "report";
  const words =
    runs.length === 1
      ? `${noun} decision has sound reasoning`
      : `${noun} decisions have sound reasoning`;
  const verdicts = [
    { key: "sound", n: sound, said: "sound reasoning", shown: examples.sound },
    { key: "weak", n: runs.length - sound, said: "weak reasoning", shown: examples.weak },
  ] as const;
  return (
    <div className="row">
      <Top figure={`${thousands(sound)} of ${thousands(runs.length)}`} words={words} />
      <Split good={sound} total={runs.length} />
      <div className="opens">
        {verdicts.map((v) => {
          const swatch = <i className="sq" data-bad={v.key === "weak" || undefined} />;
          const label = `${thousands(v.n)} ${v.said}`;
          if (v.shown.length === 0) {
            return (
              <span key={v.key} className="open">
                {swatch}
                {label}
              </span>
            );
          }
          return (
            <button
              key={v.key}
              type="button"
              className="open"
              aria-expanded={open === v.key}
              aria-controls={`${id}-${v.key}`}
              onClick={() => setOpen(open === v.key ? null : v.key)}
            >
              {swatch}
              {label}
              <u>{seeText(v.shown.length, open === v.key)}</u>
            </button>
          );
        })}
      </div>
      {verdicts.map(
        (v) =>
          v.shown.length > 0 && (
            <ul
              key={v.key}
              id={`${id}-${v.key}`}
              className="examples"
              hidden={open !== v.key}
              aria-label={`Examples of ${noun} decisions with ${v.said}`}
            >
              {v.shown.map((runId) => {
                const run = byId.get(runId);
                if (!run) return null;
                const verdict = part === "move" ? run.move : run.reports;
                const said = decidedText(run, part);
                return (
                  <li key={runId}>
                    {said && <p className="fact">{said}</p>}
                    <p className="why">{verdict?.reasons}</p>
                    <RunLink runId={runId}>
                      {stationName(run.station_id, names)}, {hourText(run.clock, manyDays)}
                    </RunLink>
                  </li>
                );
              })}
            </ul>
          ),
      )}
    </div>
  );
}

export function JudgementPart({
  judged,
  examples,
  names,
}: {
  judged: Judged[];
  examples: Examples;
  names: Names;
}) {
  const withReports = judged.filter((j) => j.reports !== null);
  return (
    <Metric
      id="judgement"
      name="Agent judgement"
      question="Does each decision follow from what the agent found?"
      how={
        <>
          <p>The agent makes two types of decisions:</p>
          <dl className="types">
            <dt>Bike move</dt>
            <dd>How many bikes to add or take away, and by when.</dd>
            <dt>Report</dt>
            <dd>Whether to flag a problem at the station, such as faulty bikes.</dd>
          </dl>
          <p>
            Claude Sonnet 5.5 reads the whole agent trace, then judges the agent’s bike move and
            report decisions separately.
          </p>
        </>
      }
    >
      <JudgedRow
        part="move"
        runs={judged}
        examples={{ sound: examples.move_sound, weak: examples.move_weak }}
        names={names}
      />
      {withReports.length > 0 && (
        <JudgedRow
          part="reports"
          runs={withReports}
          examples={{ sound: examples.reports_sound, weak: examples.reports_weak }}
          names={names}
        />
      )}
    </Metric>
  );
}

// ---------- Groundedness ----------

export function GroundedPart({ grounded, names }: { grounded: Grounded; names: Names }) {
  const notBacked = grounded.claims - grounded.supported;
  const manyDays = manyDaysIn(grounded.failed.map((f) => f.clock));
  const headId = useId();
  return (
    <Metric
      id="grounded"
      name="Groundedness"
      question="Is each claim the agent makes backed by the source it cites?"
      how={
        <p>
          Claude Sonnet 5.5 checks one claim at a time against its source. The operator acts on
          these claims, so none can be made up.
        </p>
      }
    >
      <Top
        figure={`${Math.round((grounded.supported / grounded.claims) * 100)}%`}
        words="of claims are backed by their source"
      />
      <Split good={grounded.supported} total={grounded.claims} />
      <p className="split-key">
        <span>
          <i className="sq" />
          {thousands(grounded.supported)} backed
        </span>
        <span>
          <i className="sq" data-bad="true" />
          {thousands(notBacked)} not backed
        </span>
      </p>
      {grounded.failed.length > 0 && (
        <>
          <h3 className="listhead" id={headId}>
            {grounded.failed.length === 1
              ? "The 1 claim that is not backed"
              : `The ${thousands(grounded.failed.length)} claims that are not backed`}
          </h3>
          {/* biome-ignore lint/a11y/noNoninteractiveTabindex: the list scrolls, so the keyboard must reach it */}
          <ul className="failed" tabIndex={0} aria-labelledby={headId}>
            {grounded.failed.map((claim, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: a run may state the same claim twice
              <li key={`${claim.agent_run_id}-${index}`}>
                <p className="fact">“{claim.text}”</p>
                <p className="why">{claim.why ?? "No agent citation."}</p>
                <RunLink runId={claim.agent_run_id}>
                  {stationName(claim.station_id, names)}, {hourText(claim.clock, manyDays)}
                </RunLink>
              </li>
            ))}
          </ul>
        </>
      )}
    </Metric>
  );
}

// ---------- The forecast: accuracy ----------

const SERIES: Record<string, { name: string; what: string }> = {
  bikes: { name: "Bikes", what: "Bikes docked at the hour’s end" },
  pickups: { name: "Pick-ups", what: "Bikes taken out in the hour" },
  returns: { name: "Returns", what: "Bikes brought back in the hour" },
};

function percent(n: number): string {
  const whole = Math.round(n);
  return whole < 0 ? `−${Math.abs(whole)}%` : `+${whole}%`;
}

/** The figure and the words around it, from the lowest and highest of the cells. */
function claimOf(cells: number[]): [string, string, string] {
  const low = Math.round(Math.min(...cells));
  const high = Math.round(Math.max(...cells));
  const lead = "Timestral is";
  if (low < 0 && high > 0) {
    return [
      `${lead} between`,
      `${Math.abs(low)}% less and ${high}% more`,
      "accurate than the baseline",
    ];
  }
  const range = (a: number, b: number) => (a === b ? `${a}%` : `${a}% to ${b}%`);
  if (high <= 0) {
    return [lead, range(Math.abs(high), Math.abs(low)), "less accurate than the baseline"];
  }
  return [lead, range(low, high), "more accurate than the baseline"];
}

export function AccuracyPart({ forecast, names }: { forecast: ForecastAccuracy; names: Names }) {
  const cells = forecast.rows.flatMap((row) =>
    row.more_accurate.filter((v): v is number => v !== null),
  );
  const most = Math.max(0, ...cells);
  const claim = cells.length > 0 ? claimOf(cells) : null;
  return (
    <Metric
      id="accuracy"
      name="Accuracy"
      question="How much closer to the real numbers is Timestral than a simple baseline?"
      how={<p>The baseline is the station’s usual pattern for that hour and kind of day.</p>}
    >
      {claim && (
        <p className="top lead wide">
          <span>{claim[0]}</span>
          <b>{claim[1]}</b>
          <span>{claim[2]}</span>
        </p>
      )}
      <table className="accuracy">
        <thead>
          <tr>
            <td />
            <th scope="col">1 hour ahead</th>
            <th scope="col">2 hours ahead</th>
            <th scope="col">3 hours ahead</th>
          </tr>
        </thead>
        <tbody>
          {forecast.rows.map((row) => (
            <tr key={row.series}>
              <th scope="row">
                {SERIES[row.series]?.name}
                <small>{SERIES[row.series]?.what}</small>
              </th>
              {row.more_accurate.map((value, step) => (
                // biome-ignore lint/suspicious/noArrayIndexKey: the three steps ahead are fixed
                <td key={step}>
                  {value === null ? (
                    <b className="none">–</b>
                  ) : (
                    <>
                      <b>{percent(value)}</b>
                      <i style={{ width: most > 0 ? `${(Math.max(0, value) / most) * 80}%` : 0 }} />
                    </>
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {forecast.ranges?.some((series) => series.hours.length > 0) && (
        <RangeCharts ranges={forecast.ranges} names={names} manyDays={forecast.days > 1} />
      )}
    </Metric>
  );
}
