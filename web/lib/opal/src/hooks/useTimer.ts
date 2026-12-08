"use client";

import { useEffect, useEffectEvent } from "react";

/**
 * Calls `callback` every `delayMs` while mounted. `null` stops the interval.
 * A new `delayMs` restarts it; a new `callback` does not.
 */
export function useInterval(callback: () => void, delayMs: number | null) {
  const onTick = useEffectEvent(callback);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- the shared interval timer, cleared on cleanup
  useEffect(() => {
    if (delayMs === null) return;
    const id = setInterval(() => onTick(), delayMs);
    return () => clearInterval(id);
  }, [delayMs]);
}

/**
 * Calls `callback` once, `delayMs` after mount or after `delayMs` or `key`
 * changes. `null` cancels the pending call. Unmount cancels it too.
 */
export function useTimeout(
  callback: () => void,
  delayMs: number | null,
  key?: string | number | null
) {
  const onTimeout = useEffectEvent(callback);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- the shared one-shot timer, cleared on cleanup
  useEffect(() => {
    if (delayMs === null) return;
    const id = setTimeout(() => onTimeout(), delayMs);
    return () => clearTimeout(id);
  }, [delayMs, key]);
}
