import { FetchError } from "@/lib/fetcher";

// Eight tries in about a minute: a restart of the API takes less.
const RETRY_DELAYS_MS = [
  1000, 2000, 4000, 8000, 15_000, 15_000, 15_000,
] as const;
const ONLINE_SPREAD_MS = 3000;

/** 50% to 150% of `ms`: clients that failed together must not ask again
 * together. */
export function spreadDelay(ms: number): number {
  return ms * (0.5 + Math.random());
}

/** Whether the same request can succeed later: the network or the server was
 * away. A refusal, such as a 401 or a 404, stays. */
function isTransientFailure(error: unknown): boolean {
  return (
    !(error instanceof FetchError) ||
    error.status >= 500 ||
    error.status === 408 ||
    error.status === 429
  );
}

/** Waits `ms`, or less when the browser finds the network again. */
function waitForRetry(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.addEventListener("online", onOnline, { once: true });
    let timer = setTimeout(finish, ms);
    function onOnline() {
      clearTimeout(timer);
      timer = setTimeout(finish, Math.random() * ONLINE_SPREAD_MS);
    }
    function finish() {
      window.removeEventListener("online", onOnline);
      resolve();
    }
  });
}

/**
 * Sends a request again while the network or the server is away, for about a
 * minute. The tries are counted, not timed, so a laptop that slept still has
 * them. `wanted` stops the tries when their result no longer matters. Throws
 * the last failure.
 */
export async function retryRequest<T>(
  request: () => Promise<T>,
  wanted: () => boolean = () => true
): Promise<T> {
  for (const delay of RETRY_DELAYS_MS) {
    try {
      return await request();
    } catch (error) {
      if (!isTransientFailure(error) || !wanted()) throw error;
      await waitForRetry(spreadDelay(delay));
      if (!wanted()) throw error;
    }
  }
  return request();
}
