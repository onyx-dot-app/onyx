import { useSyncExternalStore } from "react";

const MINUTE_MS = 60_000;

const listeners = new Set<() => void>();
let timer: ReturnType<typeof setTimeout> | null = null;

// Ticks on each clock minute, so a reader is never more than a minute behind.
function scheduleTick(): void {
  timer = setTimeout(
    () => {
      listeners.forEach((notify) => notify());
      scheduleTick();
    },
    MINUTE_MS - (Date.now() % MINUTE_MS)
  );
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (timer === null) scheduleTick();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };
}

function currentMinute(): number {
  return Math.floor(Date.now() / MINUTE_MS) * MINUTE_MS;
}

/** The current minute. One shared timer ticks every subscriber on each clock
 *  minute. */
export default function useNowMinute(): number {
  return useSyncExternalStore(subscribe, currentMinute, currentMinute);
}
