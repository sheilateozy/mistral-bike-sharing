import { ViewLinks } from "../common/TopBar.tsx";
import { CovariatesTest } from "./CovariatesTest.tsx";
import { ProposalTest } from "./ProposalTest.tsx";

/**
 * The tests behind the design, one section each. They belong to no day or run set, so
 * this view has no day strip and no switch.
 */
export function DesignView() {
  return (
    <main className="scores-main">
      <div className="topline">
        <ViewLinks page="design" />
      </div>
      <div className="scores-page">
        <h1>Why this design</h1>
        <p className="second-say">The options I tested before settling on the final design.</p>
        <div className="metrics">
          <CovariatesTest />
          <ProposalTest />
        </div>
      </div>
    </main>
  );
}
