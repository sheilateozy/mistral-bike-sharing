/** Run sets: which hold built examples, and which the page opens when no day has runs. */
import type { RunSet } from "../lib/api.ts";

/**
 * What every label of built examples starts with ("built-examples", "built-examples-2",
 * ...): real past hours with one fault planted in what the agent saw. The page never
 * lets them pass as real runs.
 */
export const BUILT_EXAMPLES = "built-examples";

/** Whether a set holds built examples, whatever its number. */
export function isBuiltExample(set: RunSet): boolean {
  return set.label?.startsWith(BUILT_EXAMPLES) ?? false;
}

/** Whether the job is still working on an hour of the set. */
export function isRunning(set: RunSet): boolean {
  return set.hours.some((hour) => hour.state === "running");
}

/**
 * The set the page opens on: the newest finished set of real runs. A set still running
 * and the built examples are listed, but never opened by default.
 */
export function defaultSet(sets: RunSet[]): RunSet | undefined {
  const withHours = sets.filter((set) => set.hours.length > 0);
  return (
    withHours.find((set) => !isRunning(set) && !isBuiltExample(set)) ??
    withHours.find((set) => !isBuiltExample(set)) ??
    withHours[0] ??
    sets[0]
  );
}
