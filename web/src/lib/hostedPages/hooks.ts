import useSWR from "swr";
import type { HostedPageState } from "@onyx-ai/shared/api";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

/**
 * Whether the user's own chat artifact `artifactId` is a hosted page. False
 * for no artifact, while the state loads, and when the read fails.
 */
export function useIsHostedPage(artifactId: string | null): boolean {
  const { data } = useSWR<HostedPageState>(
    artifactId === null ? null : SWR_KEYS.hostedPageState(artifactId),
    errorHandlingFetcher,
    { shouldRetryOnError: false }
  );
  return data?.hosted ?? false;
}
