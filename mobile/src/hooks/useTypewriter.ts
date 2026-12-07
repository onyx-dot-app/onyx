import { useEffect, useMemo, useRef, useState } from "react";
import { AppState } from "react-native";

const CHARS_PER_FRAME = 3;
const CATCHUP_FRAMES = 30;

export interface UseTypewriterResult {
  displayed: string;
  isDraining: boolean;
}

/**
 * Reveals `target` a chunk per animation frame; `enabled=false` snaps to full (historical messages).
 * The loop pauses when caught up and resumes when `target` grows. `streamFinished` drains a bursty
 * backlog faster so callers gating on "fully displayed" don't sit on a long tail.
 */
export function useTypewriter(
  target: string,
  enabled: boolean,
  streamFinished: boolean = false,
): UseTypewriterResult {
  const targetRef = useRef(target);
  const enabledRef = useRef(enabled);
  const streamFinishedRef = useRef(streamFinished);
  useEffect(() => {
    targetRef.current = target;
    enabledRef.current = enabled;
    streamFinishedRef.current = streamFinished;
  });

  const drainStepRef = useRef<number | null>(null);

  const [isDraining, setIsDraining] = useState(false);
  const isDrainingRef = useRef(false);

  const [displayedLength, setDisplayedLength] = useState<number>(
    enabled ? 0 : target.length,
  );
  const displayedLengthRef = useRef(displayedLength);

  const prevTargetLengthRef = useRef(target.length);
  useEffect(() => {
    if (target.length < prevTargetLengthRef.current) {
      const clamped = Math.min(displayedLengthRef.current, target.length);
      displayedLengthRef.current = clamped;
      setDisplayedLength(clamped);
    }
    prevTargetLengthRef.current = target.length;
  }, [target.length]);

  const rafIdRef = useRef<number | null>(null);
  const runningRef = useRef(false);
  const startLoopRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    const tick = () => {
      const targetLen = targetRef.current.length;
      const prev = displayedLengthRef.current;
      if (prev >= targetLen) {
        runningRef.current = false;
        rafIdRef.current = null;
        if (isDrainingRef.current) {
          isDrainingRef.current = false;
          setIsDraining(false);
        }
        return;
      }
      let charsThisFrame: number;
      if (streamFinishedRef.current) {
        if (drainStepRef.current === null) {
          const initialBacklog = targetLen - prev;
          drainStepRef.current = Math.max(
            CHARS_PER_FRAME,
            Math.ceil(initialBacklog / CATCHUP_FRAMES),
          );
          if (!isDrainingRef.current) {
            isDrainingRef.current = true;
            setIsDraining(true);
          }
        }
        charsThisFrame = drainStepRef.current;
      } else {
        charsThisFrame = CHARS_PER_FRAME;
      }
      const next = Math.min(prev + charsThisFrame, targetLen);
      displayedLengthRef.current = next;
      setDisplayedLength(next);
      rafIdRef.current = requestAnimationFrame(tick);
    };

    const start = () => {
      if (runningRef.current) return;
      if (!enabledRef.current) {
        const targetLen = targetRef.current.length;
        if (displayedLengthRef.current !== targetLen) {
          displayedLengthRef.current = targetLen;
          setDisplayedLength(targetLen);
        }
        return;
      }
      runningRef.current = true;
      rafIdRef.current = requestAnimationFrame(tick);
    };

    startLoopRef.current = start;

    if (targetRef.current.length > displayedLengthRef.current) {
      start();
    }

    return () => {
      runningRef.current = false;
      if (rafIdRef.current !== null) {
        cancelAnimationFrame(rafIdRef.current);
        rafIdRef.current = null;
      }
      startLoopRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (target.length > displayedLength && startLoopRef.current) {
      startLoopRef.current();
    }
  }, [target.length, displayedLength]);

  useEffect(() => {
    const sub = AppState.addEventListener("change", (state) => {
      if (state === "active") {
        const targetLen = targetRef.current.length;
        if (displayedLengthRef.current < targetLen) {
          displayedLengthRef.current = targetLen;
          setDisplayedLength(targetLen);
        }
      }
    });
    return () => sub.remove();
  }, []);

  const displayed = useMemo(
    () => target.slice(0, Math.min(displayedLength, target.length)),
    [target, displayedLength],
  );

  return { displayed, isDraining };
}
