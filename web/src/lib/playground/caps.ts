import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { useSettings } from "@/lib/settings/hooks";

/** One playground cap as it applies to the tenant, with what is used. */
export interface CapUsage {
  used: number;
  limit: number;
}

/** The playground's caps, shown on the admin pages before they are hit.
 * Every field is absent off the playground. */
export interface PlaygroundCaps {
  connectors?: CapUsage | null;
}

export const PLAYGROUND_CAPS_URL = "/api/manage/admin/playground-caps";

/** The playground's caps for this tenant. Fetched on the playground only; off
 * it, `caps` is empty and nothing is capped. */
export function usePlaygroundCaps(): {
  caps: PlaygroundCaps;
  isLoading: boolean;
} {
  const { is_playground } = useSettings();
  const { data, isLoading } = useSWR<PlaygroundCaps>(
    is_playground ? PLAYGROUND_CAPS_URL : null,
    errorHandlingFetcher
  );
  return { caps: data ?? {}, isLoading: Boolean(is_playground) && isLoading };
}

/** Whether a cap is reached: nothing more of that kind can be added. */
export function capReached(cap: CapUsage | null | undefined): boolean {
  return cap != null && cap.used >= cap.limit;
}
