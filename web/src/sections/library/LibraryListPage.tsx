"use client";

import { useCallback, useState } from "react";
import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { ErrorState, Section, SettingsLayouts } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { usePageDocumentTitle } from "@/lib/app/hooks";
import { NoItems } from "@/lib/common/components";
import { LIBRARY_PAGE_SIZE } from "@/lib/library/constants";
import {
  useLibraryDrives,
  useLibraryNameSearch,
  useLibraryRecent,
} from "@/lib/library/hooks";
import {
  libraryFileHref,
  libraryFolderHref,
  libraryRowFolderId,
} from "@/lib/library/paths";
import type { LibraryChild } from "@/lib/library/types";
import LibraryNewMenu from "@/sections/library/LibraryNewMenu";
import LibraryPageHeader from "@/sections/library/LibraryPageHeader";
import LibrarySearchResults from "@/sections/library/LibrarySearchResults";
import LibrarySuggested from "@/sections/library/LibrarySuggested";
import LibraryTable from "@/sections/library/LibraryTable";
import { UploadTraySpacer } from "@/sections/library/useLibraryUploads";
import { useLibraryItemActions } from "@/sections/library/useLibraryItemActions";

/**
 * The Library home: Suggested files and Recent, a server-paged list in
 * server order. A name search takes their place.
 */
export default function LibraryListPage() {
  const t = useTranslations("library.views");
  const tHome = useTranslations("library.home");
  const tSidebar = useTranslations("library.sidebar");
  const navigation = useNavigation();
  const { query, setQuery, term, searching } = useLibraryNameSearch();

  const [page, setPage] = useState(0);
  const recent = useLibraryRecent({ page, pageSize: LIBRARY_PAGE_SIZE });

  const openRow = useCallback(
    (row: LibraryChild) =>
      navigation.go(
        row.kind === "file"
          ? libraryFileHref(row.id)
          : libraryFolderHref(row.id)
      ),
    [navigation]
  );
  const drives = useLibraryDrives();
  const myRootId = drives.root?.id ?? null;
  const itemActions = useLibraryItemActions({
    onOpen: openRow,
    moveSourceOf: libraryRowFolderId,
    myRootId,
  });
  usePageDocumentTitle(tSidebar("title"));

  return (
    <SettingsLayouts.Root width="xl">
      <LibraryPageHeader
        title={searching ? tHome("searchResults") : tSidebar("all")}
        myRootId={myRootId}
        query={query}
        onQueryChange={setQuery}
        newMenu={<LibraryNewMenu folderId={myRootId} />}
      />
      <SettingsLayouts.Body gap={6} paddingTop={5}>
        {searching ? (
          <LibrarySearchResults
            key={term}
            term={term}
            myRootId={myRootId}
            onOpen={openRow}
            rowActions={itemActions.rowActions}
            onAskOnyx={itemActions.askOnyx}
          />
        ) : (
          <>
            <LibrarySuggested myRootId={myRootId} />
            <Section height="auto" alignItems="stretch" gap={1}>
              <Text
                as="h2"
                font="main-ui-action"
                color="text-03"
                data-testid="library-recent-heading"
              >
                {tHome("recent")}
              </Text>
              <LibraryTable
                label={tHome("recent")}
                items={recent.data?.items ?? []}
                totalItems={recent.data?.total_items ?? 0}
                isLoading={recent.isLoading}
                onPageChange={setPage}
                onOpen={openRow}
                rowActions={itemActions.rowActions}
                onAskOnyx={itemActions.askOnyx}
                myRootId={myRootId}
                showFolder
                phoneLayout="modified"
                emptyState={
                  recent.error ? (
                    <ErrorState title={t("loadError")} />
                  ) : (
                    <NoItems
                      title={t("all.emptyTitle")}
                      description={t("all.emptyDescription")}
                      fillPage={false}
                    />
                  )
                }
              />
            </Section>
          </>
        )}
        <UploadTraySpacer />
      </SettingsLayouts.Body>
      {itemActions.modals}
    </SettingsLayouts.Root>
  );
}
