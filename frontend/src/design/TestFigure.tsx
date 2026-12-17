import type { ReactNode } from "react";

/** One design test's result, named, as a figure set in the write-up's text. */
export function TestFigure({ name, children }: { name: string; children: ReactNode }) {
  return (
    <figure className="test-figure" aria-label={name}>
      <figcaption>{name}</figcaption>
      <div className="metric-result">{children}</div>
    </figure>
  );
}
