import useSWR from "swr";
import type { SandboxStatus } from "@onyx-ai/shared/api";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

// One node report interval.
const REFRESH_INTERVAL_MS = 20_000;

export interface SandboxStatusRead {
  status: SandboxStatus;
  /** When the browser got the status, in epoch ms. Node report ages count from here. */
  readAt: number;
}

async function readSandboxStatus(url: string): Promise<SandboxStatusRead> {
  const status = await errorHandlingFetcher<SandboxStatus>(url);
  return { status, readAt: Date.now() };
}

export function useSandboxStatus() {
  return useSWR<SandboxStatusRead>(SWR_KEYS.sandboxStatus, readSandboxStatus, {
    onErrorRetry: skipRetryOnAuthError,
    refreshInterval: REFRESH_INTERVAL_MS,
    revalidateOnFocus: false,
  });
}
