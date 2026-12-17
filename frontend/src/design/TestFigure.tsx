import type { ReactNode } from "react";

/** One design test's result, as a figure set in the write-up's text; its name is for screen readers. */
export function TestFigure({ name, children }: { name: string; children: ReactNode }) {
  return (
    <figure className="test-figure" aria-label={name}>
      <div className="metric-result">{children}</div>
    </figure>
  );
}
