/**
 * The proposal test: the agent given a calculated move to keep or change, against the
 * agent choosing the move itself, on the same days and stations. Its figures are in
 * proposal.json, written by the experiment command.
 */
import { Metric } from "../common/Metric.tsx";
import { dayName } from "../lib/time.ts";
import { FinalDesign } from "./FinalDesign.tsx";
import found from "./proposal.json";

const WAYS = [
  { key: "with_proposal", name: "Given a proposed move" },
  { key: "choosing_alone", name: "Choosing the move itself" },
] as const;

const WORDS = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];

/** "two", or the figure itself past ten. */
function inWords(n: number): string {
  return WORDS[n] ?? String(n);
}

export function ProposalTest() {
  const total = found.turned_away_with_no_moves;
  const given = found.with_proposal;
  const alone = found.choosing_alone;
  const more = Math.round(((alone.saved - given.saved) / given.saved) * 100);
  const days = found.days.map((day) => dayName(day).split(" ").slice(1).join(" ")).join(" and ");
  return (
    <Metric
      id="proposal"
      name="Agent with or without a proposed move"
      question="Should the agent start from a calculated move and keep or change it, or choose the move itself?"
      how={<p>We ran the same hours both ways and counted the riders each one saved.</p>}
    >
      <p className="top lead wide breaks">
        <span>Choosing the move itself, the agent saves about</span>
        <b>{more}%</b>
        <span>more riders</span>
      </p>
      <dl className="saved-of">
        {WAYS.map(({ key, name }) => {
          const saved = found[key].saved;
          return (
            <div key={key} data-chosen={key === "choosing_alone"}>
              <dt>{name}</dt>
              <dd>
                <span className="of" aria-hidden="true">
                  <i style={{ width: `${(saved / total) * 100}%` }} />
                </span>
                <b>{Math.round(saved)}</b>
                <span className="visually-hidden"> of {Math.round(total)} riders saved</span>
              </dd>
            </div>
          );
        })}
      </dl>
      <p className="saved-of-key">
        Each bar is the {Math.round(total)} riders turned away when no bikes are moved; the filled
        part is the riders saved.
      </p>
      <p className="design-say">
        Given a proposed move, the agent kept it {given.kept} of {given.runs} times.
      </p>
      <p className="design-scope">
        {`${inWords(found.days.length)} development days (${days}), ${inWords(found.stations)} stations, one run each.`.replace(
          /^./,
          (c) => c.toUpperCase(),
        )}{" "}
        At half our estimate of hidden riders, the proposed move does slightly better:{" "}
        {Math.round(given.saved_at_half)} riders saved against {Math.round(alone.saved_at_half)}.
      </p>
      <FinalDesign>The agent chooses the move</FinalDesign>
    </Metric>
  );
}
