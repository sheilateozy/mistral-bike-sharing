import type { ReactNode } from "react";

/** What a test settled, set apart from its figures: "Final design  Use covariates". */
export function FinalDesign({ children }: { children: ReactNode }) {
  return (
    <p className="final-design">
      <svg width="30" height="30" viewBox="0 0 30 30" aria-hidden="true">
        <circle cx="15" cy="15" r="15" />
        <path d="M9 15.5l4.2 4.2L21.2 11" />
      </svg>
      <span>Final design</span>
      <b>{children}</b>
    </p>
  );
}
