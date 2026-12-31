"use client";

import type { ReactNode } from "react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";
import type { LibraryCrumb } from "@/lib/library/types";
import LibraryBreadcrumb from "@/sections/library/LibraryBreadcrumb";
import LibrarySearch from "@/sections/library/LibrarySearch";
import LibraryViewSwitch from "@/sections/library/LibraryViewSwitch";

interface LibraryPageHeaderProps {
  title: string | RichStr;
  /** The path to a folder below My files; it takes the title's place. */
  trail?: LibraryCrumb[];
  myRootId: string | null;
  query: string;
  onQueryChange: (query: string) => void;
  newMenu: ReactNode;
}

/**
 * The top of the Library's list and folder pages, in one row: the title or
 * the folder's path, the name search and New. On a phone the search goes
 * under the title, and then the view switch.
 */
export default function LibraryPageHeader({
  title,
  trail,
  myRootId,
  query,
  onQueryChange,
  newMenu,
}: LibraryPageHeaderProps) {
  return (
    <div
      data-testid="library-page-header"
      className="w-full px-4 pt-5 @max-[51rem]/settings-page:px-2"
    >
      <Section
        flexDirection="row"
        justifyContent="between"
        gap={3}
        height="auto"
        className="max-md:flex-wrap"
      >
        <div className="min-w-0 flex-1">
          {trail ? (
            <div data-testid="library-breadcrumb">
              <LibraryBreadcrumb trail={trail} myRootId={myRootId} heading />
            </div>
          ) : (
            <Text as="h1" font="heading-section" color="text-05" maxLines={1}>
              {title}
            </Text>
          )}
        </div>
        <div className="shrink-0 max-md:order-last max-md:w-full md:w-80">
          <LibrarySearch value={query} onChange={onQueryChange} />
        </div>
        {newMenu}
      </Section>
      <div className="md:hidden pt-3">
        <LibraryViewSwitch />
      </div>
    </div>
  );
}
