import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { VoiceProviderView } from "@/lib/voice/types";

export type { VoiceProviderView };

/**
 * Fetches and caches the list of configured voice providers. Pass `false`
 * for a user who cannot read them (the endpoints need full admin access).
 */
export function useVoiceProviders(enabled: boolean = true) {
  const { data, error, isLoading, mutate } = useSWR<VoiceProviderView[]>(
    enabled ? SWR_KEYS.voiceProviders : null,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateIfStale: false,
      dedupingInterval: 60000,
    }
  );

  return {
    providers: data ?? [],
    isLoading,
    error,
    refresh: mutate,
  };
}
