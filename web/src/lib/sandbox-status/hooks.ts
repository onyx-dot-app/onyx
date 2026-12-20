import useSWR from "swr";
import type { SandboxStatus } from "@onyx-ai/shared/api";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

// One node report interval.
const REFRESH_INTERVAL_MS = 20_000;

export function useSandboxStatus() {
  return useSWR<SandboxStatus>(SWR_KEYS.sandboxStatus, errorHandlingFetcher, {
    onErrorRetry: skipRetryOnAuthError,
    refreshInterval: REFRESH_INTERVAL_MS,
    revalidateOnFocus: false,
  });
}
