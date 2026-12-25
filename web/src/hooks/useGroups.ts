"use client";

import useSWR, { mutate } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { UserGroup } from "@/lib/types";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

/** The admin group list with counts, not the members and resources. */
export function userGroupSummariesUrl(includeDefault: boolean): string {
  return includeDefault
    ? `${SWR_KEYS.adminUserGroupSummaries}?include_default=true`
    : SWR_KEYS.adminUserGroupSummaries;
}

/** One group with its members. */
export function userGroupUrl(groupId: number): string {
  return `${SWR_KEYS.adminUserGroups}/${groupId}`;
}

/**
 * Fetches all user groups in the organization, with the members and resources of
 * each group. This response is large in big orgs: use `useUserGroups` unless the
 * caller reads the members or resources themselves.
 *
 * Note: This hook only returns data if enterprise features are enabled. In non-enterprise
 * environments, it returns an empty array.
 *
 * @returns Object containing:
 *   - data: Array of UserGroup objects, or undefined while loading
 *   - isLoading: Boolean indicating if data is being fetched
 *   - error: Any error that occurred during fetch
 *   - refreshGroups: Function to manually revalidate the data
 *
 * @example
 * // Fetch groups with manual refresh
 * const { data: groupsData, refreshGroups } = useGroups();
 * // Later...
 * await createNewGroup(...);
 * refreshGroups(); // Refresh the group list
 *
 * @param includeDefault Include the seeded Admin and Basic groups, which group
 *   management hides. The service-account forms opt in to grant a key any access.
 */
export default function useGroups(includeDefault = false) {
  const settings = useSettings();
  const isPaidEnterpriseFeaturesEnabled =
    !settings.isLoading && settings.enterprise !== null;

  const url = includeDefault
    ? SWR_KEYS.adminUserGroupsWithDefault
    : SWR_KEYS.adminUserGroups;

  const { data, error, isLoading } = useSWR<UserGroup[]>(
    isPaidEnterpriseFeaturesEnabled ? url : null,
    errorHandlingFetcher
  );

  const refreshGroups = () =>
    mutate(
      (key) =>
        typeof key === "string" && key.startsWith(SWR_KEYS.adminUserGroups)
    );

  if (settings.isLoading) {
    return {
      data: undefined,
      isLoading: true,
      error: undefined,
      refreshGroups,
    };
  }

  if (!isPaidEnterpriseFeaturesEnabled) {
    return {
      data: [],
      isLoading: false,
      error: undefined,
      refreshGroups,
    };
  }

  return {
    data,
    isLoading,
    error,
    refreshGroups,
  };
}
