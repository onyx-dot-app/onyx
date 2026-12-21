"use client";

import { useCallback, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { ErrorState, Section, SettingsLayouts } from "@opal/layouts";
import { SvgFiles, SvgSparkle } from "@opal/icons";
import { useDebouncedValue } from "@opal/hooks";
import { useNavigation } from "@opal/navigation";
import { usePageDocumentTitle } from "@/lib/app/hooks";
import { NoItems, NoResults } from "@/lib/common/components";
import {
  LIBRARY_PAGE_SIZE,
  LIBRARY_SEARCH_DEBOUNCE_MS,
} from "@/lib/library/constants";
import {
  useLibraryDrives,
  useLibraryRecent,
  useLibrarySearch,
} from "@/lib/library/hooks";
import { useLibraryRowPlaces } from "@/lib/library/labelHooks";
import { libraryFileHref, libraryFolderHref } from "@/lib/library/paths";
import { useNewSessionLink } from "@/lib/sidebar/hooks";
import type { LibraryChild } from "@/lib/library/types";
import LibraryHomeSearch from "@/sections/library/LibraryHomeSearch";
import LibraryNewMenu from "@/sections/library/LibraryNewMenu";
import LibrarySuggested from "@/sections/library/LibrarySuggested";
import LibraryTable from "@/sections/library/LibraryTable";
import LibraryViewSwitch from "@/sections/library/LibraryViewSwitch";
import { UploadTraySpacer } from "@/sections/library/useLibraryUploads";
import { useLibraryItemActions } from "@/sections/library/useLibraryItemActions";

/** The folder that holds the row: the last folder of its location. */
function rowSource(row: LibraryChild): string | undefined {
  return row.location?.at(-1)?.id;
}

/**
 * The Library home: Recent, a server-paged list in server order, with a
 * name search, the New menu and Suggested files.
 */
export default function LibraryListPage() {
  const t = useTranslations("library.views");
  const tHome = useTranslations("library.home");
  const tSidebar = useTranslations("library.sidebar");
  const navigation = useNavigation();
  const newSessionLink = useNewSessionLink();

  const [query, setQuery] = useState("");
  const debouncedQuery = useDebouncedValue(query, LIBRARY_SEARCH_DEBOUNCE_MS);
  // Clearing the field returns at once; typing waits for the debounce.
  const searchTerm = query.trim() ? debouncedQuery.trim() : "";
  const searching = searchTerm !== "";

  const [page, setPage] = useState(0);
  // A new search term starts at its first page.
  const [searchPage, setSearchPage] = useState({ term: "", page: 0 });
  const shownSearchPage = searchPage.term === searchTerm ? searchPage.page : 0;
  const list = useLibraryRecent({ page, pageSize: LIBRARY_PAGE_SIZE });
  const search = useLibrarySearch(searchTerm, {
    page: shownSearchPage,
    pageSize: LIBRARY_PAGE_SIZE,
  });
  const shown = searching ? search : list;
  const rows = shown.data?.items ?? [];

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
    moveSourceOf: rowSource,
    myRootId,
  });
  const { locationOf } = useLibraryRowPlaces(myRootId);

  const title = tSidebar("title");
  usePageDocumentTitle(title);
  const tableLabel = searching
    ? tHome("resultsFor", { query: searchTerm })
    : tHome("recent");

  function changePage(next: number) {
    if (searching) setSearchPage({ term: searchTerm, page: next });
    else setPage(next);
  }

  const emptyState = shown.error ? (
    <ErrorState title={t("loadError")} />
  ) : searching ? (
    <NoResults
      title={tHome("noResultsTitle")}
      description={tHome("noResultsDescription")}
      fillPage={false}
      action={
        <Button
          prominence="secondary"
          icon={SvgSparkle}
          {...newSessionLink(
            tHome("askOnyxSearchPrompt", { query: searchTerm })
          )}
        >
          {tHome("askOnyxSearch")}
        </Button>
      }
    />
  ) : (
    <NoItems
      title={t("all.emptyTitle")}
      description={t("all.emptyDescription")}
      fillPage={false}
    />
  );

  const table = (
    <LibraryTable
      key={searching ? `search:${searchTerm}` : "recent"}
      label={tableLabel}
      items={rows}
      totalItems={shown.data?.total_items ?? 0}
      isLoading={shown.isLoading}
      onPageChange={changePage}
      onOpen={openRow}
      rowActions={itemActions.rowActions}
      locationOf={locationOf}
      phoneLayout="modified"
      emptyState={emptyState}
    />
  );

  return (
    <SettingsLayouts.Root width="xl">
      <SettingsLayouts.Header
        icon={SvgFiles}
        title={title}
        actions={[<LibraryNewMenu key="new" folderId={myRootId} />]}
      >
        <LibraryViewSwitch />
        <Section alignItems="stretch" height="auto" className="max-w-[28rem]">
          <LibraryHomeSearch value={query} onChange={setQuery} />
        </Section>
      </SettingsLayouts.Header>
      <SettingsLayouts.Body gap={6}>
        {!searching && <LibrarySuggested myRootId={drives.root?.id ?? null} />}
        <Section height="auto" alignItems="stretch" gap={2}>
          <Text
            as="h2"
            font="main-ui-action"
            color="text-03"
            data-testid={
              searching ? "library-results-heading" : "library-recent-heading"
            }
          >
            {tableLabel}
          </Text>
          {table}
        </Section>
        <UploadTraySpacer />
      </SettingsLayouts.Body>
      {itemActions.modals}
    </SettingsLayouts.Root>
  );
}
