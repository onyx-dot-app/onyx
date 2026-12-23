"use client";

import { useCallback } from "react";

export interface UseRovingTabKeysOptions {
  /** The UI direction: in right-to-left, ArrowLeft goes to the next tab. */
  direction: "ltr" | "rtl";
  /** The arrows go around from the last tab to the first. @default false */
  wrap?: boolean;
}

export interface UseRovingTabKeysReturn {
  /** -1 or 1 for an arrow (toward the start or the end), 0 for another key. */
  stepOf: (key: string) => -1 | 0 | 1;
  /**
   * The index of the tab that the key goes to, among `count` tabs, from the
   * tab at `index`: the arrows step, Home and End go to the first and the
   * last. Null for another key or for no tab that way.
   */
  targetOf: (key: string, index: number, count: number) => number | null;
}

/** The keys of a horizontal tab list that moves the focus between its tabs. */
export default function useRovingTabKeys({
  direction,
  wrap = false,
}: UseRovingTabKeysOptions): UseRovingTabKeysReturn {
  const stepOf = useCallback(
    (key: string): -1 | 0 | 1 => {
      const sign = direction === "rtl" ? -1 : 1;
      if (key === "ArrowRight") return sign;
      if (key === "ArrowLeft") return -sign as -1 | 1;
      return 0;
    },
    [direction]
  );
  const targetOf = useCallback(
    (key: string, index: number, count: number): number | null => {
      if (count === 0) return null;
      if (key === "Home") return 0;
      if (key === "End") return count - 1;
      const step = stepOf(key);
      if (step === 0) return null;
      const next = index + step;
      if (wrap) return (next + count) % count;
      return next >= 0 && next < count ? next : null;
    },
    [stepOf, wrap]
  );
  return { stepOf, targetOf };
}
