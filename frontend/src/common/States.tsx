import { type CSSProperties, useState } from "react";
import { ApiError } from "../lib/api.ts";
import { Bike } from "./Bike.tsx";

/**
 * A wait: a bicycle with turning wheels in the middle of the window (or of the trace panel),
 * with no words on screen; a screen reader hears what the page is doing. Every wait's wheels
 * turn on the same clock, so one wait following another looks like one animation.
 */
export function Loading({ what }: { what: string }) {
  // Where the shared turn is now, read once when the wait appears.
  const [delay] = useState(() => -(performance.now() % 1400));
  return (
    <div className="loading-screen" role="status" aria-live="polite">
      <div className="loading-bike" style={{ "--turn-delay": `${delay}ms` } as CSSProperties}>
        <Bike size={120} />
      </div>
      <span className="visually-hidden">{what}…</span>
    </div>
  );
}

/** A read that failed: what went wrong, in the API's own plain words. */
export function Failure({ error }: { error: Error }) {
  const message =
    error instanceof ApiError
      ? error.message
      : "Something went wrong while showing this. Reload the page to try again.";
  return (
    <div className="state-box" role="status">
      <h2>Can't show this</h2>
      <p>{message}</p>
    </div>
  );
}
