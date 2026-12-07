import { useState, useEffect, useRef } from "react";

/**
 * Hook to track elapsed streaming duration with efficient updates.
 *
 * Uses requestAnimationFrame for accurate timing but only triggers re-renders
 * when the elapsed seconds value actually changes (once per second).
 *
 * @param isStreaming - Whether streaming is currently active
 * @param startTime - Timestamp when streaming started (from Date.now())
 * @returns Elapsed seconds since streaming started; once streaming stops, the
 *   time at which it stopped
 */
export function useStreamingDuration(
  isStreaming: boolean,
  startTime: number | undefined
): number {
  const [elapsedSeconds, setElapsedSeconds] = useState(() =>
    startTime ? Math.floor((Date.now() - startTime) / 1000) : 0
  );
  const rafRef = useRef<number | null>(null);
  const lastElapsedRef = useRef<number>(elapsedSeconds);

  useEffect(() => {
    if (!startTime) {
      setElapsedSeconds(0);
      lastElapsedRef.current = 0;
      return;
    }
    if (!isStreaming) {
      const elapsed = Math.floor((Date.now() - startTime) / 1000);
      lastElapsedRef.current = elapsed;
      setElapsedSeconds(elapsed);
      return;
    }

    const updateElapsed = () => {
      const now = Date.now();
      const elapsed = Math.floor((now - startTime) / 1000);

      if (elapsed !== lastElapsedRef.current) {
        lastElapsedRef.current = elapsed;
        setElapsedSeconds(elapsed);
      }

      rafRef.current = requestAnimationFrame(updateElapsed);
    };

    rafRef.current = requestAnimationFrame(updateElapsed);

    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, [isStreaming, startTime]);

  return elapsedSeconds;
}
