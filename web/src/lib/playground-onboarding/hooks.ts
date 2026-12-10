"use client";

import useSWR from "swr";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import type { PlaygroundOnboarding } from "@/lib/playground-onboarding/types";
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
