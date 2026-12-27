import useSWR from "swr";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { CeleryStatus } from "@onyx-ai/shared/api";
import type { ClusterStatus, SearchActivity } from "@/lib/service-status/types";

const REFRESH_INTERVAL_MS = 60_000;

export function useClusterStatus() {
  return useSWR<ClusterStatus>(
    SWR_KEYS.serviceStatusOpenSearch,
    errorHandlingFetcher,
    {
      onErrorRetry: skipRetryOnAuthError,
      refreshInterval: REFRESH_INTERVAL_MS,
      revalidateOnFocus: false,
    }
  );
}

export function useSearchActivity() {
  return useSWR<SearchActivity>(
    SWR_KEYS.serviceStatusSearches,
    errorHandlingFetcher,
    {
      onErrorRetry: skipRetryOnAuthError,
      refreshInterval: REFRESH_INTERVAL_MS,
      revalidateOnFocus: false,
    }
  );
}

/** Reads the cluster again, skipping the backend's shared result. */
export async function refreshClusterStatus(): Promise<ClusterStatus> {
  return errorHandlingFetcher<ClusterStatus>(
    `${SWR_KEYS.serviceStatusOpenSearch}?refresh=true`
  );
}

/** `onSuccess` runs after each request that succeeds, not when cached data shows. */
export function useWorkerStatus(onSuccess?: (status: CeleryStatus) => void) {
  return useSWR<CeleryStatus>(
    SWR_KEYS.serviceStatusWorkers,
    errorHandlingFetcher,
    {
      onErrorRetry: skipRetryOnAuthError,
      refreshInterval: REFRESH_INTERVAL_MS,
      revalidateOnFocus: false,
      onSuccess,
    }
  );
}

/** Reads the workers again, skipping the backend's shared result. */
export async function refreshWorkerStatus(): Promise<CeleryStatus> {
  return errorHandlingFetcher<CeleryStatus>(
    `${SWR_KEYS.serviceStatusWorkers}?refresh=true`
  );
}
