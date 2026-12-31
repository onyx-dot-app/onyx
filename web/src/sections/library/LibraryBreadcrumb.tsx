"use client";

import useScreenSize from "@/hooks/useScreenSize";
import { useLibraryCrumbs } from "@/lib/library/labelHooks";
import type { LibraryCrumb } from "@/lib/library/types";
import Breadcrumb from "@/refresh-components/Breadcrumb";

interface LibraryBreadcrumbProps {
  trail: LibraryCrumb[];
  /** The viewer's My files root, shown as "My files". */
  myRootId: string | null;
  /** Draws the path as the page's title. @default false */
  heading?: boolean;
}

/** A Library path whose folders open on a click. */
export default function LibraryBreadcrumb({
  trail,
  myRootId,
  heading,
}: LibraryBreadcrumbProps) {
  const { isMobile } = useScreenSize();
  const { crumbsOf, navigateCrumbs } = useLibraryCrumbs(myRootId);
  const crumbs = crumbsOf(trail);
  return (
    <Breadcrumb
      items={crumbs}
      heading={heading}
      // On a phone the middle collapses sooner, so the last item stays visible.
      maxVisibleSegments={isMobile ? 2 : undefined}
      onNavigate={navigateCrumbs(crumbs)}
    />
  );
}
