"use client";

import type { InvitedUserSnapshot } from "@onyx-ai/shared/api";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";

import { NEXT_PUBLIC_CLOUD_ENABLED } from "@/lib/constants";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { StatusCountMap } from "@/views/admin/UsersPage/types";

type UserCountsResponse = {
  account_type_counts: Record<string, number>;
  status_counts: Record<string, number>;
};

type UserCounts = {
  activeCount: number | null;
  invitedCount: number | null;
  pendingCount: number | null;
  accountTypeCounts: Record<string, number>;
  statusCounts: StatusCountMap;
  refreshCounts: () => void;
};

export default function useUserCounts(): UserCounts {
  const { data: countsData, mutate: refreshCounts } =
    useSWR<UserCountsResponse>(SWR_KEYS.userCounts, errorHandlingFetcher);

  const { data: invitedUsers } = useSWR<InvitedUserSnapshot[]>(
    SWR_KEYS.invitedUsers,
    errorHandlingFetcher
  );

  const { data: pendingUsers } = useSWR<InvitedUserSnapshot[]>(
    NEXT_PUBLIC_CLOUD_ENABLED ? SWR_KEYS.pendingTenantUsers : null,
    errorHandlingFetcher
  );

  const activeCount = countsData?.status_counts?.active ?? null;
  const inactiveCount = countsData?.status_counts?.inactive ?? null;

  return {
    activeCount,
    invitedCount: invitedUsers?.length ?? null,
    pendingCount: pendingUsers?.length ?? null,
    accountTypeCounts: countsData?.account_type_counts ?? {},
    statusCounts: {
      active: activeCount ?? undefined,
      inactive: inactiveCount ?? undefined,
      invited: invitedUsers?.length,
      requested: pendingUsers?.length,
    } satisfies StatusCountMap,
    refreshCounts,
  };
}
