"use client";

import {
  usePlaygroundTrial,
  useRefreshPlaygroundTrial,
} from "@/lib/playground-trial/hooks";
import TrialCountdown from "@/sections/playground-trial/TrialCountdown";

/** The trial's days left, once the end date is known. Keeps the end date
 * fresh while it shows. */
export default function PlaygroundTrialCountdown() {
  useRefreshPlaygroundTrial();
  const trial = usePlaygroundTrial();
  return trial && <TrialCountdown trial={trial} />;
}
