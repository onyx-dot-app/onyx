"use client";

import { useEffect, useEffectEvent } from "react";

/**
 * setInterval that goes quiet while the tab is hidden: ticks are skipped when
 * `document.hidden`, and returning to visibility runs one catch-up tick if a
 * full interval has elapsed. Keeps abandoned background tabs from polling the
 * API forever. Pass `null` to disable.
 */
export function useVisibilityGatedInterval(
  callback: () => void,
  intervalMs: number | null
) {
  const onTick = useEffectEvent(callback);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- setInterval and document visibilitychange listener that share the last-run time: ticks while the tab is visible, and once on return
  useEffect(() => {
    if (!intervalMs) return;

    let lastRun = Date.now();
    const run = () => {
      lastRun = Date.now();
      onTick();
    };

    const intervalId = setInterval(() => {
      if (document.hidden) return;
      run();
    }, intervalMs);

    const handleVisibilityChange = () => {
      if (
        document.visibilityState === "visible" &&
        Date.now() - lastRun >= intervalMs
      ) {
        run();
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      clearInterval(intervalId);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [intervalMs]);
}
