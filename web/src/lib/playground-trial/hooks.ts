"use client";

import { useMemo } from "react";
import { mutate } from "swr";
import { useNowMinute } from "@opal/hooks";
import { useVisibilityGatedInterval } from "@/hooks/useVisibilityGatedInterval";
import { daysLeftOn, trialPhase } from "@/lib/playground-trial/days";
import type { PlaygroundTrial } from "@/lib/playground-trial/types";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

// Settings do not refresh on their own; a sales extension moves the end.
const TRIAL_REFRESH_MS = 15 * 60 * 1000;

/** The trial's end date from the settings, or null off the playground and
 * while it is unknown. */
function useTrialEnd(): Date | null {
  const { is_playground, playground_trial_end } = useSettings();
  return useMemo(() => {
    if (!is_playground || !playground_trial_end) return null;
    const trialEnd = new Date(playground_trial_end);
    return Number.isNaN(trialEnd.getTime()) ? null : trialEnd;
  }, [is_playground, playground_trial_end]);
}

/** Whether the trial can be shown: on the playground, with a known end. */
export function useHasPlaygroundTrial(): boolean {
  return useTrialEnd() !== null;
}

/** The playground trial as every page shows it. Null off the playground and
 * while the end date is unknown. Follows the clock minute by minute. */
export function usePlaygroundTrial(): PlaygroundTrial | null {
  const trialEnd = useTrialEnd();
  const now = useNowMinute();
  return useMemo(() => {
    if (!trialEnd) return null;
    const today = new Date(now);
    return {
      trialEnd,
      daysLeft: daysLeftOn(trialEnd, today),
      phase: trialPhase(trialEnd, today),
    };
  }, [trialEnd, now]);
}

/** Re-reads the settings every 15 minutes while the tab is visible, so a
 * sales extension reaches an open tab. Mount it once, where the trial shows. */
export function useRefreshPlaygroundTrial(): void {
  useVisibilityGatedInterval(
    () => void mutate(SWR_KEYS.settings),
    TRIAL_REFRESH_MS
  );
}
