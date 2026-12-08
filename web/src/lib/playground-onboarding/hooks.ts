"use client";

import useSWR from "swr";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import {
  checklistProgress,
  type ChecklistProgress,
} from "@/lib/playground-onboarding/checklist";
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

/** How often the checklist asks again while a step is open. */
const CHECKLIST_POLL_MS = 30_000;

export interface GettingStarted extends ChecklistProgress {
  useCase: UseCase;
}

/** The getting-started checklist, for the workspace creator once onboarding is
 * done; null for everyone else and until the status loads. The status comes
 * from what exists, so it asks again on focus and every 30 s while a step is
 * open. */
export function useGettingStarted(): GettingStarted | null {
  const { user } = useUser();
  const { record } = usePlaygroundOnboarding();
  const isCreatorAfterOnboarding =
    !!record && record.owner_user_id === user?.id && record.step === "done";
  const { data } = useSWR<ChecklistStatus>(
    isCreatorAfterOnboarding ? SWR_KEYS.playgroundChecklist : null,
    errorHandlingFetcher,
    {
      refreshInterval: (latest) =>
        latest && checklistProgress(latest).current === null
          ? 0
          : CHECKLIST_POLL_MS,
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  if (!isCreatorAfterOnboarding || !data) return null;
  return {
    useCase: record.use_case ?? "other",
    ...checklistProgress(data),
  };
}
