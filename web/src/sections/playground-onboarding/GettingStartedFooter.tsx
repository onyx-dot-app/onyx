"use client";

import { SidebarLayouts } from "@opal/layouts";
import { useGettingStarted } from "@/lib/playground-onboarding/hooks";
import GettingStartedCard from "@/sections/playground-onboarding/GettingStartedCard";

/** The Chats panel's footer while the playground creator has the
 * getting-started card; nothing for everyone else. */
export default function GettingStartedFooter() {
  const progress = useGettingStarted();
  if (!progress) return null;
  return (
    <SidebarLayouts.Footer>
      <GettingStartedCard progress={progress} />
    </SidebarLayouts.Footer>
  );
}
