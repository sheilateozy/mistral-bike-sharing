import type { ReactNode } from "react";

/** What a test settled, set apart from its figures: "Final design  Use covariates". */
export function FinalDesign({ children }: { children: ReactNode }) {
  return (
    <p className="final-design">
      <span>Final design</span>
      <b>{children}</b>
    </p>
  );
}
