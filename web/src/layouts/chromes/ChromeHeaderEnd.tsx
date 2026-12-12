"use client";

import { Section } from "@opal/layouts";
import { useHasPlaygroundTrial } from "@/lib/playground-trial/hooks";
import PlaygroundTrialCountdown from "@/sections/playground-trial/PlaygroundTrialCountdown";

/** Whether the chromes' page header has items at its end, so every page
 * renders the header for them. */
export function useHasChromeHeaderEnd(): boolean {
  return useHasPlaygroundTrial();
}

/** The items at the end of the page header that every page shows, in the app
 * and in the admin: on the playground, the trial's days left. */
export default function ChromeHeaderEnd() {
  if (!useHasChromeHeaderEnd()) return null;
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      gap={0.5}
      width="fit"
      height="fit"
    >
      <PlaygroundTrialCountdown />
    </Section>
  );
}
