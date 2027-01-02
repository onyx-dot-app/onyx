"use client";

import type {
  UsageExportResponse,
  UsageSummaryResponse,
  UsageSummaryUser,
} from "@onyx-ai/shared/api";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { buildApiPath } from "@/lib/urlBuilder";
import { formatDateForApiParam } from "@/lib/dateUtils";

export function useUsageSummary(range?: { from: Date; to: Date } | undefined) {
  const url = buildApiPath(SWR_KEYS.adminUsageSummary, {
    start: range?.from ? formatDateForApiParam(range.from) : undefined,
    end: range?.to ? formatDateForApiParam(range.to) : undefined,
  });
  const { data, error, isLoading } = useSWR<UsageSummaryResponse, Error>(
    url,
    errorHandlingFetcher,
    // The figures of the last period stay in view while a new period loads.
    { revalidateOnFocus: false, keepPreviousData: true }
  );

  return { usage: data, isLoading, error };
}

/** One user's daily usage. `start` and `end` are inclusive API dates. */
export function useUserUsageDetail(
  user: UsageSummaryUser,
  start: string,
  end: string
) {
  const { data, error, isLoading } = useSWR<UsageExportResponse, Error>(
    buildApiPath(SWR_KEYS.adminUsageExport, {
      start,
      end,
      user_id: user.user?.id ?? "deleted",
    }),
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );

  return {
    // An older API server ignores `user_id` and returns every user.
    detail: data?.users.find((exported) => exported.email === user.email),
    isLoading,
    error,
  };
}
