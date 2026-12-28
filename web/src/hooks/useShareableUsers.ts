"use client";

import type { MinimalUserSnapshot } from "@onyx-ai/shared/api";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { Permission } from "@/lib/types";

export interface UseShareableUsersParams {
  includeApiKeys: boolean;
  /** False skips the fetch, for a dialog that is closed. */
  enabled?: boolean;
  /** Only the users the caller can give a resource to with that
   * permission. */
  manageableFor?: Permission;
}

export default function useShareableUsers({
  includeApiKeys,
  enabled = true,
  manageableFor,
}: UseShareableUsersParams) {
  const { data, error, mutate, isLoading } = useSWR<MinimalUserSnapshot[]>(
    enabled ? SWR_KEYS.shareableUsers(includeApiKeys, manageableFor) : null,
    errorHandlingFetcher
  );

  return {
    data,
    isLoading,
    error,
    refreshShareableUsers: mutate,
  };
}
