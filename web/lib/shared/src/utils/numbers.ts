/**
 * Pure numeric helpers. No platform APIs (no DOM, Node, or React) — safe to run
 * identically in a browser, Node, and React Native's Hermes engine.
 */

/** Clamp `value` into the inclusive range [`min`, `max`]. */
export function clamp(value: number, min: number, max: number): number {
  if (min > max) {
    throw new Error(`clamp: min (${min}) must be <= max (${max})`);
  }
  return Math.min(Math.max(value, min), max);
}
