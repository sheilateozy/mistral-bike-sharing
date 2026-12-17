/**
 * The proposal test: the agent given a calculated bike move to keep or change, against the
 * agent choosing the bike move itself, on the same days and stations. Its figures are in
 * proposal.json, written by the experiment command.
 */
import { FinalDesign } from "./FinalDesign.tsx";
import found from "./proposal.json";
import { TestFigure } from "./TestFigure.tsx";

const WAYS = [
  { key: "choosing_alone", name: "Agent chooses the bike move itself" },
  { key: "with_proposal", name: "Agent given a proposed bike move, asked to keep or change it" },
] as const;

/** A day such as "2026-12-08" as "8 December". */
function longDay(day: string): string {
  return new Date(`${day}T12:00:00Z`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "long",
    timeZone: "UTC",
  });
}

/** The proposal test's result, as a figure in the write-up beside the choice it settled. */
export function ProposalTest() {
  const total = found.turned_away_with_no_moves;
  const given = found.with_proposal;
  const alone = found.choosing_alone;
  const more = Math.round(((alone.saved - given.saved) / given.saved) * 100);
  const days = found.days.map(longDay).join(" and ");
  return (
    <TestFigure name="Agent with or without a proposed bike move">
      <p className="top lead wide breaks">
        <span>The agent saves</span>
        <b>{more}%</b>
        <span>more riders when it chooses the bike move itself</span>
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
      <p className="design-scope">
        {`On ${days}, at ${found.stations} stations, 1 run of each on Mistral Large 4.`}
      </p>
      <FinalDesign>The agent chooses the bike move itself</FinalDesign>
    </TestFigure>
  );
}
