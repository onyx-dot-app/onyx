"use client";

import { useEffect, useEffectEvent, type RefObject } from "react";

/**
 * Calls `onResize` with the element's entry each time its size changes, and
 * once when observing starts. `null` stops observing.
 *
 * Pass the element itself (from a state callback ref) when it can mount
 * after this component; a ref object is read once per effect run.
 */
export default function useResizeObserver<T extends Element>(
  target: T | RefObject<T | null> | null | undefined,
  onResize: (entry: ResizeObserverEntry) => void,
  options?: ResizeObserverOptions
): void {
  const onEntry = useEffectEvent(onResize);
  const box = options?.box;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- the shared ResizeObserver, disconnected on cleanup
  useEffect(() => {
    const node = target && "current" in target ? target.current : target;
    if (!node) return;
    const observer = new ResizeObserver((entries) => {
      const entry = entries[entries.length - 1];
      if (entry) onEntry(entry);
    });
    observer.observe(node, box ? { box } : undefined);
    return () => observer.disconnect();
  }, [target, box]);
}
