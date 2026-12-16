/**
 * Riders as the page shows them: whole, rounded half away from zero, so -2.5 and 2.5
 * show as the same 3. The scores themselves may hold fractions.
 */
export function wholeRiders(saves: number): number {
  return Math.sign(saves) * Math.round(Math.abs(saves)) || 0;
}
