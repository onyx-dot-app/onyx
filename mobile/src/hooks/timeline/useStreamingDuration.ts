import { useEffect, useState } from "react";

const DURATION_TICK_MS = 250;

export function useStreamingDuration(
  isStreaming: boolean,
  startTime: number | undefined,
  backendDuration?: number,
): number {
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [trackedStart, setTrackedStart] = useState(startTime);

  const shouldRunTimer = isStreaming && backendDuration === undefined;

  if (startTime !== trackedStart) {
    setTrackedStart(startTime);
    setElapsedSeconds(0);
  }

  useEffect(() => {
    if (!shouldRunTimer || !startTime) {
      return;
    }

    const updateElapsed = () => {
      const elapsed = Math.floor((Date.now() - startTime) / 1000);
      setElapsedSeconds((prev) => (prev === elapsed ? prev : elapsed));
    };

    updateElapsed();
    const intervalId = setInterval(updateElapsed, DURATION_TICK_MS);
    return () => clearInterval(intervalId);
  }, [shouldRunTimer, startTime]);

  if (backendDuration !== undefined) {
    return backendDuration;
  }
  if (!startTime) {
    return 0;
  }
  return elapsedSeconds;
}
