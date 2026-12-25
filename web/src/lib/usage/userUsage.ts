"use client";

import type {
  UsageExportResponse,
  UsageSummaryResponse,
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
    { revalidateOnFocus: false }
  );

  return { usage: data, isLoading, error };
}

/** One user's daily records. `start` and `end` are inclusive API dates. */
export function useUserUsageRecords(email: string, start: string, end: string) {
  const { data, error, isLoading } = useSWR<UsageExportResponse, Error>(
    buildApiPath(SWR_KEYS.adminUsageExport, { start, end, email }),
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );

  return { records: data?.users[0]?.records ?? [], isLoading, error };
}
