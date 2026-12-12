import { differenceInCalendarDays } from "date-fns";

/** The countdown turns urgent this many days before the end. */
export const LAST_DAYS = 3;

/** Where the trial is: plenty of days left, the last few, its last day, or
 * over. */
export type TrialPhase = "early" | "last" | "today" | "ended";

/** Calendar days from today to the end date, in the browser's time zone: 0 on
 * the last day. */
export function daysLeftOn(trialEnd: Date, now: Date): number {
  return differenceInCalendarDays(trialEnd, now);
}

export function trialPhase(trialEnd: Date, now: Date): TrialPhase {
  if (now.getTime() >= trialEnd.getTime()) return "ended";
  const daysLeft = daysLeftOn(trialEnd, now);
  if (daysLeft === 0) return "today";
  return daysLeft <= LAST_DAYS ? "last" : "early";
}
