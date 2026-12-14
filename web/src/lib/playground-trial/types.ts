import type { TrialPhase } from "@/lib/playground-trial/days";

export interface PlaygroundTrial {
  trialEnd: Date;
  /** Calendar days to the end date; 0 on the last day, negative after it. */
  daysLeft: number;
  phase: TrialPhase;
}

/** The read-only week after the trial, until the workspace is deleted. */
export interface PlaygroundDeletion {
  deleteAt: Date;
  /** Calendar days to the delete date; 0 on the day itself. */
  daysLeft: number;
  /** Calendar days from the trial end to the delete date, when the end is
   * known. */
  weekDays: number | null;
}
