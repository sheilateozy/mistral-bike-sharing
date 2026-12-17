import type { ReactNode } from "react";

/** What a test settled, set apart from its figures: "Design decision: Use covariates". */
export function FinalDesign({ children }: { children: ReactNode }) {
  return (
    <p className="final-design">
      <span>Design decision:</span>
      <b>{children}</b>
    </p>
  );
}
