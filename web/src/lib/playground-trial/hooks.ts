"use client";

import { useMemo } from "react";
import { useNowMinute } from "@opal/hooks";
import { useSettings } from "@/lib/settings/hooks";
import {
  daysLeftOn,
  trialPhase,
  type TrialPhase,
} from "@/lib/playground-trial/days";

export interface PlaygroundTrial {
  trialEnd: Date;
  /** Calendar days to the end date; 0 on the last day, negative after it. */
  daysLeft: number;
  phase: TrialPhase;
}

/** The playground trial as every page shows it. Null off the playground and
 * while the end date is unknown. Follows the clock minute by minute. */
export function usePlaygroundTrial(): PlaygroundTrial | null {
  const { is_playground, playground_trial_end } = useSettings();
  const now = useNowMinute();
  return useMemo(() => {
    if (!is_playground || !playground_trial_end) return null;
    const trialEnd = new Date(playground_trial_end);
    if (Number.isNaN(trialEnd.getTime())) return null;
    const today = new Date(now);
    return {
      trialEnd,
      daysLeft: daysLeftOn(trialEnd, today),
      phase: trialPhase(trialEnd, today),
    };
  }, [is_playground, playground_trial_end, now]);
}
