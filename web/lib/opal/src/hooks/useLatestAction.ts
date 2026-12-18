"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export interface LatestAction<Args extends unknown[]> {
  /**
   * Runs the action. A call made while a run is pending waits for it, and
   * only the latest of those waiting calls runs: the ones in between are
   * dropped. Runs never overlap, so two saves cannot land out of order.
   */
  run: (...args: Args) => void;
  /** True while a run, or a call waiting behind it, is unsettled. */
  isPending: boolean;
}

/**
 * Wraps an async action whose latest call is the only one that matters, such
 * as saving a setting's value. Unlike `usePendingAction`, the control stays
 * usable while a save runs: a newer pick waits for the running save, then
 * replaces any older pick still waiting. The action handles its own errors;
 * a rejection only ends that run.
 */
export default function useLatestAction<Args extends unknown[]>(
  action: (...args: Args) => void | Promise<void>
): LatestAction<Args> {
  const [isPending, setIsPending] = useState(false);
  const runningRef = useRef(false);
  const nextRef = useRef<Args | null>(null);
  const actionRef = useRef(action);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- updates the action the running async queue will call next
  useEffect(() => {
    actionRef.current = action;
  }, [action]);
  const mountedRef = useRef(true);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- stops the running async queue from setting pending state after unmount
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const run = useCallback((...args: Args) => {
    nextRef.current = args;
    if (runningRef.current) return;
    runningRef.current = true;
    if (mountedRef.current) setIsPending(true);
    void (async () => {
      try {
        while (nextRef.current !== null) {
          const nextArgs = nextRef.current;
          nextRef.current = null;
          try {
            await actionRef.current(...nextArgs);
          } catch {
            // The action reports its own errors; the next call still runs.
          }
        }
      } finally {
        runningRef.current = false;
        if (mountedRef.current) setIsPending(false);
      }
    })();
  }, []);

  return { run, isPending };
}
