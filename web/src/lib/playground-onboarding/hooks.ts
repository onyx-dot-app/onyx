"use client";

import useSWR from "swr";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import {
  checklistProgress,
  type ChecklistProgress,
} from "@/lib/playground-onboarding/checklist";
import { updateOnboarding } from "@/lib/playground-onboarding/svc";
import type {
  ChecklistStatus,
  PlaygroundOnboarding,
  UseCase,
} from "@/lib/playground-onboarding/types";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useUser } from "@/providers/UserProvider";

/** The workspace's onboarding. Only admins on the playground ask; null when the
 * workspace has none, such as one made before onboarding existed. */
export function usePlaygroundOnboarding() {
  const { is_playground } = useSettings();
  const { isAdmin } = useUser();
  const { data, mutate } = useSWR<PlaygroundOnboarding | null>(
    is_playground && isAdmin ? SWR_KEYS.playgroundOnboarding : null,
    errorHandlingFetcher,
    {
      // Saves write their response into the cache, so a later visit to /app
      // needs no refetch. Focus refetches, so another tab's answers show up.
      revalidateIfStale: false,
      revalidateOnReconnect: false,
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  return { record: data, mutate };
}

/** How often the checklist asks again. */
const CHECKLIST_POLL_MS = 30_000;

export interface GettingStarted extends ChecklistProgress {
  useCase: UseCase;
  /** Hides the checklist for good. */
  hide: () => Promise<void>;
}

/** The getting-started checklist, for the workspace creator once onboarding is
 * done and until they hide it; null for everyone else and until the status
 * loads. The status comes from what exists, so it asks again on focus and
 * every 30 s: deleted evidence un-ticks a step, even after all were done. */
export function useGettingStarted(): GettingStarted | null {
  const { user } = useUser();
  const { record, mutate } = usePlaygroundOnboarding();
  const showsChecklist =
    !!record &&
    record.owner_user_id === user?.id &&
    record.step === "done" &&
    !record.checklist_hidden;
  const { data, mutate: refreshStatus } = useSWR<ChecklistStatus>(
    showsChecklist ? SWR_KEYS.playgroundChecklist : null,
    errorHandlingFetcher,
    {
      refreshInterval: CHECKLIST_POLL_MS,
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  if (!showsChecklist || !data) return null;
  async function hide(): Promise<void> {
    // A step un-ticked since the last poll keeps the card.
    const latest = await refreshStatus();
    if (!latest || checklistProgress(latest).current !== null) return;
    const saved = await updateOnboarding({ checklist_hidden: true });
    await mutate(saved, { revalidate: false });
  }
  return {
    useCase: record.use_case ?? "other",
    ...checklistProgress(data),
    hide,
  };
}
