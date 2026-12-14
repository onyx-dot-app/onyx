"use client";

import { SidebarLayouts } from "@opal/layouts";
import { useGettingStarted } from "@/lib/playground-onboarding/hooks";
import { usePlaygroundReadOnly } from "@/lib/playground-trial/hooks";
import GettingStartedCard from "@/sections/playground-onboarding/GettingStartedCard";

/** The Chats panel's footer while the playground creator has the
 * getting-started card; nothing for everyone else, and nothing in the
 * read-only week, whose steps cannot be done. */
export default function GettingStartedFooter() {
  const progress = useGettingStarted();
  const readOnly = usePlaygroundReadOnly();
  if (!progress || readOnly) return null;
  return (
    <SidebarLayouts.Footer>
      <GettingStartedCard progress={progress} />
    </SidebarLayouts.Footer>
  );
}
