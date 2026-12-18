"use client";

import { useEffect, useRef } from "react";

// A longer setTimeout delay overflows and fires at once.
const MAX_TIMER_MS = 2_147_483_647;

/** Calls `onDue` one time at `deadline` (epoch ms), or soon after mount when
 * it has passed. A wait longer than the browser's timer limit runs in steps,
 * each one checking the time that remains. A new deadline, null or unmount
 * cancels the wait. */
export default function useDeadline(
  deadline: number | null,
  onDue: () => void
): void {
  const due = useRef(onDue);
  useEffect(() => {
    due.current = onDue;
  });
  useEffect(() => {
    if (deadline === null) return;
    const step = (): ReturnType<typeof setTimeout> | null => {
      const left = deadline - Date.now();
      if (left > 0) return setTimeout(wake, Math.min(left, MAX_TIMER_MS));
      due.current();
      return null;
    };
    function wake() {
      timer = step();
    }
    let timer: ReturnType<typeof setTimeout> | null = setTimeout(wake, 0);
    return () => {
      if (timer !== null) clearTimeout(timer);
    };
  }, [deadline]);
}
