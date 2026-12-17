import type { ReactNode } from "react";

/** One metric: its name, question and how it's scored on the left; its result on the right. */
export function Metric({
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
