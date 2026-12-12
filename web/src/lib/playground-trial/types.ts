import type { TrialPhase } from "@/lib/playground-trial/days";

export interface PlaygroundTrial {
  trialEnd: Date;
  /** Calendar days to the end date; 0 on the last day, negative after it. */
  daysLeft: number;
  phase: TrialPhase;
}
