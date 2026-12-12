"use client";

import { useMemo } from "react";
import { mutate } from "swr";
import { useNowMinute } from "@opal/hooks";
import { useVisibilityGatedInterval } from "@/hooks/useVisibilityGatedInterval";
import { daysLeftOn, trialPhase } from "@/lib/playground-trial/days";
import type {
  PlaygroundDeletion,
  PlaygroundTrial,
} from "@/lib/playground-trial/types";
import { useSettings } from "@/lib/settings/hooks";
import { ApplicationStatus } from "@/lib/settings/types";
import { SWR_KEYS } from "@/lib/swr-keys";

// Settings do not refresh on their own; a sales extension moves the end.
const TRIAL_REFRESH_MS = 15 * 60 * 1000;

/** The trial's end date from the settings, or null off the playground and
 * while it is unknown. */
function useTrialEnd(): Date | null {
  const { is_playground, playground_trial_end } = useSettings();
  return useMemo(
    () => (is_playground ? parseDate(playground_trial_end) : null),
    [is_playground, playground_trial_end]
  );
}

/** A date from the settings, or null when it is missing or not a date. */
function parseDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** Whether the playground is in the read-only week after its trial: reads
 * work, and the server refuses every change. */
export function usePlaygroundReadOnly(): boolean {
  const { is_playground, application_status } = useSettings();
  return (
    Boolean(is_playground) && application_status === ApplicationStatus.READ_ONLY
  );
}

/** When a read-only workspace is deleted, following the clock. Null unless
 * the playground is read-only with a known delete date. */
export function usePlaygroundDeletion(): PlaygroundDeletion | null {
  const readOnly = usePlaygroundReadOnly();
  const { playground_delete_at } = useSettings();
  const trialEnd = useTrialEnd();
  const now = useNowMinute();
  return useMemo(() => {
    const deleteAt = parseDate(playground_delete_at);
    if (!readOnly || !deleteAt) return null;
    return {
      deleteAt,
      daysLeft: daysLeftOn(deleteAt, new Date(now)),
      weekDays: trialEnd ? daysLeftOn(deleteAt, trialEnd) : null,
    };
  }, [readOnly, playground_delete_at, trialEnd, now]);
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

/** On the playground, re-reads the settings every 15 minutes while the tab is
 * visible, so a sales extension, or the end date after an outage, reaches an
 * open tab. The chromes run it, so it keeps going while the pill is hidden. */
export function useRefreshPlaygroundTrial(): void {
  const { is_playground } = useSettings();
  useVisibilityGatedInterval(
    () => void mutate(SWR_KEYS.settings),
    is_playground ? TRIAL_REFRESH_MS : null
  );
}
