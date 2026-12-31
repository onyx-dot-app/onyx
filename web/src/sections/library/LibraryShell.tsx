"use client";

import { Section } from "@opal/layouts";
import { usePathname } from "@opal/navigation";
import { LIBRARY_PATH } from "@/lib/library/paths";
import { LibraryTabActionsProvider } from "@/sections/library/LibraryTabActions";
import LibraryTabs from "@/sections/library/LibraryTabs";

/** The Library's tab strip over the page, which fills the height under it. */
export function LibraryShell({ children }: { children: React.ReactNode }) {
  return (
    <LibraryTabActionsProvider>
      {/* The page fills the height under the tabs, so only it scrolls. */}
      <Section gap={0} alignItems="stretch" justifyContent="start">
        <LibraryTabs />
        <Section
          gap={0}
          alignItems="stretch"
          justifyContent="start"
          height="auto"
          grow={1}
          basis={0}
          className="min-h-0"
        >
          {children}
        </Section>
      </Section>
    </LibraryTabActionsProvider>
  );
}

/**
 * What a Library page shows while its route loads: a file page's canvas
 * ground, so a switch between files does not flash white.
 */
export function LibraryPageLoading() {
  const pathname = usePathname();
  if (!pathname.startsWith(`${LIBRARY_PATH}/files/`)) return null;
  return <div className="min-h-0 flex-1 bg-background-neutral-01" />;
}

/** The `PendingRoute` loader of a Library URL: the tabs stay in place. */
export function LibraryRouteLoading() {
  return (
    <LibraryShell>
      <LibraryPageLoading />
    </LibraryShell>
  );
}
