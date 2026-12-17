/**
 * The proposal test: the agent given a calculated bike move to keep or change, against the
 * agent choosing the bike move itself, on the same days and stations. Its figures are in
 * proposal.json, written by the experiment command.
 */
import { dayName } from "../lib/time.ts";
import { FinalDesign } from "./FinalDesign.tsx";
import found from "./proposal.json";
import { TestFigure } from "./TestFigure.tsx";

const WAYS = [
  { key: "with_proposal", name: "Given a proposed bike move" },
  { key: "choosing_alone", name: "Choosing the bike move itself" },
] as const;

/** The proposal test's result, as a figure in the write-up beside the choice it settled. */
export function ProposalTest() {
  const total = found.turned_away_with_no_moves;
  const given = found.with_proposal;
  const alone = found.choosing_alone;
  const more = Math.round(((alone.saved - given.saved) / given.saved) * 100);
  const days = found.days.map((day) => dayName(day).split(" ").slice(1).join(" ")).join(" and ");
  return (
    <TestFigure name="Agent with or without a proposed bike move">
      <p className="top lead wide breaks">
        <span>Choosing the bike move itself, the agent saves about</span>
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
        Given a proposed bike move, the agent kept it {given.kept} of {given.runs} times.
      </p>
      <p className="design-scope">
        {`Run on ${found.days.length} development days (${days}), at ${found.stations} stations, 1 run each.`}{" "}
        At half the estimate of hidden riders, the proposed bike move does slightly better:{" "}
        {Math.round(given.saved_at_half)} riders saved against {Math.round(alone.saved_at_half)}.
      </p>
      <p className="design-scope">{found.verdict}</p>
      <FinalDesign>The agent chooses the bike move</FinalDesign>
    </TestFigure>
  );
}
