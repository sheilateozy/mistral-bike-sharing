import { ApiError } from "../api.ts";
import { Wheel } from "./Wheel.tsx";

/** A wait, with a turning wheel and what the page is doing. */
export function Loading({ what }: { what: string }) {
  return (
    <div className="state-box" role="status" aria-live="polite">
      <Wheel size={34} spinning />
      <p>{what}…</p>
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
