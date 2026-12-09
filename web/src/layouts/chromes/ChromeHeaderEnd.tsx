"use client";

import { Section } from "@opal/layouts";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { useHasPlaygroundTrial } from "@/lib/playground-trial/hooks";
import TalkToSalesButton from "@/sections/playground-sales/TalkToSalesButton";
import PlaygroundTrialCountdown from "@/sections/playground-trial/PlaygroundTrialCountdown";

/** Whether the chromes' page header has items at its end, so every page
 * renders the header for them. */
export function useHasChromeHeaderEnd(): boolean {
  const hasTrial = useHasPlaygroundTrial();
  const handoff = useSalesHandoff("corner");
  return hasTrial || handoff.kind === "panel";
}

/** The items at the end of the page header that every page shows, in the app
 * and in the admin: on the playground, the trial's days left and, for an
 * admin, Talk to sales. */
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
      <TalkToSalesButton />
    </Section>
  );
}
