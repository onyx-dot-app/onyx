"use client";

import type { UsageExportResponse } from "@onyx-ai/shared/api";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { buildApiPath } from "@/lib/urlBuilder";
import { formatDateForApiParam } from "@/lib/dateUtils";

export function useUsageExport(range?: { from: Date; to: Date } | undefined) {
  const url = buildApiPath(SWR_KEYS.adminUsageExport, {
    start: range?.from ? formatDateForApiParam(range.from) : undefined,
    end: range?.to ? formatDateForApiParam(range.to) : undefined,
  });
  const { data, error, isLoading, mutate } = useSWR<UsageExportResponse, Error>(
    url,
    errorHandlingFetcher,
    // The figures of the last period stay in view while a new period loads.
    { revalidateOnFocus: false, keepPreviousData: true }
  );

  return { usage: data, isLoading, error, refetch: mutate };
}
