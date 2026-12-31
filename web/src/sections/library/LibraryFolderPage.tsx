"use client";

import { useCallback, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, FilePickerButton, Text } from "@opal/components";
import { ErrorState, Section, SettingsLayouts } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import { SvgFolderPlus, SvgSparkle, SvgUploadCloud } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { usePageDocumentTitle } from "@/lib/app/hooks";
import { MissingState, NoItems } from "@/lib/common/components";
import {
  DEFAULT_LIBRARY_SORT,
  isLibraryItemGone,
  LIBRARY_PAGE_SIZE,
} from "@/lib/library/constants";
import {
  useLibraryChildren,
  useLibraryDrives,
  useLibraryFolder,
  useLibraryNameSearch,
  useLibrarySubfolders,
} from "@/lib/library/hooks";
import { useLibraryCrumbs } from "@/lib/library/labelHooks";
import {
  isLibraryId,
  LIBRARY_MY_FILES_PATH,
  folderTrail,
  libraryFileHref,
  libraryRowFolderId,
} from "@/lib/library/paths";
import { useNewSessionLink } from "@/lib/sidebar/hooks";
import type {
  LibraryChild,
  LibraryFolderView,
  LibrarySortState,
} from "@/lib/library/types";
import LibraryFolderTiles from "@/sections/library/LibraryFolderTiles";
import LibraryPageHeader from "@/sections/library/LibraryPageHeader";
import LibrarySearchResults from "@/sections/library/LibrarySearchResults";
import LibraryTable from "@/sections/library/LibraryTable";
import { useLibraryNewActions } from "@/sections/library/LibraryNewMenu";
import { UploadTraySpacer } from "@/sections/library/useLibraryUploads";
import { FileDropOverlay } from "@/sections/input/FileDropOverlay";
import { useLibraryItemActions } from "@/sections/library/useLibraryItemActions";

/** A folder that is gone, or an id that names no folder. */
function LibraryFolderNotFound() {
  const t = useTranslations("library.folder.notFound");
  return (
    <MissingState
      title={t("title")}
      description={t("description")}
      action={{ label: t("back"), href: LIBRARY_MY_FILES_PATH }}
    />
  );
}

interface FolderEmptyStateProps {
  isMyRoot: boolean;
  onFiles: (files: File[]) => void;
  onNewFolder: () => void;
}

/** An empty folder: Upload and New folder; My files also offers Ask Onyx. */
function FolderEmptyState({
  isMyRoot,
  onFiles,
  onNewFolder,
}: FolderEmptyStateProps) {
  const t = useTranslations("library.folder");
  const tUpload = useTranslations("library.upload");
  const newSessionLink = useNewSessionLink();
  return (
    <NoItems
      title={isMyRoot ? t("empty.myFilesTitle") : t("empty.folderTitle")}
      description={
        isMyRoot ? t("empty.editDescription") : t("empty.folderDescription")
      }
      fillPage={false}
      action={
        <Section flexDirection="row" gap={0.5} height="auto" wrap>
          <FilePickerButton
            prominence="secondary"
            icon={SvgUploadCloud}
            inputLabel={tUpload("pickerLabel")}
            onFiles={onFiles}
          >
            {tUpload("upload")}
          </FilePickerButton>
          <Button
            prominence="secondary"
            icon={SvgFolderPlus}
            onClick={onNewFolder}
          >
            {t("newFolder")}
          </Button>
          {isMyRoot && (
            <Button
              prominence="secondary"
              icon={SvgSparkle}
              {...newSessionLink(t("empty.askOnyxPrompt"))}
            >
              {t("empty.askOnyx")}
            </Button>
          )}
        </Section>
      }
    />
  );
}

interface LibraryFolderPageProps {
  /** `null` opens the viewer's My files root. */
  folderId: string | null;
}

/**
 * A Library folder: its folders as tiles over the paged list of its files.
 * A name search of the whole Library takes their place.
 */
export default function LibraryFolderPage({
  folderId,
}: LibraryFolderPageProps) {
  const t = useTranslations("library.folder");
  const navigation = useNavigation();

  const drives = useLibraryDrives();
  const badId = folderId !== null && !isLibraryId(folderId);
  const folderQuery = useLibraryFolder(badId ? null : folderId);
  const myRootId = drives.root?.id ?? null;
  const folder: LibraryFolderView | undefined =
    folderId === null ? drives.root : folderQuery.data;
  const folderError = folderId === null ? drives.error : folderQuery.error;

  const [page, setPage] = useState(0);
  const [sort, setSort] = useState<LibrarySortState>(DEFAULT_LIBRARY_SORT);
  const subfolders = useLibrarySubfolders(folder?.id ?? null);
  // Too many folders for one request, or a failed one: the list has them.
  const tiles = subfolders.complete ? subfolders.folders : [];
  const children = useLibraryChildren(folder?.id ?? null, {
    page,
    pageSize: LIBRARY_PAGE_SIZE,
    sort: sort.sort,
    order: sort.order,
    kind: subfolders.complete ? "file" : undefined,
  });
  const { query, setQuery, term, searching } = useLibraryNameSearch();

  const tUpload = useTranslations("library.upload");
  const tHome = useTranslations("library.home");
  // The drop target shows over the page while files are dragged anywhere.
  const newActions = useLibraryNewActions(folder?.id ?? null, {
    trackPageDrag: true,
  });
  const { filePicker, uploadFiles } = newActions;

  const isMyRoot = folder !== undefined && folder.id === myRootId;
  const { labelOf, openFolder } = useLibraryCrumbs(myRootId);
  const openRow = useCallback(
    (row: LibraryChild) => {
      if (row.kind === "file") {
        navigation.go(libraryFileHref(row.id));
        return;
      }
      // The result can be the open folder, which would leave the results up.
      setQuery("");
      openFolder(row.id);
    },
    [openFolder, navigation, setQuery]
  );
  const folderSource = useCallback(
    (row: LibraryChild) => libraryRowFolderId(row) ?? folder?.id,
    [folder?.id]
  );
  const itemActions = useLibraryItemActions({
    onOpen: openRow,
    moveSourceOf: folderSource,
    myRootId,
  });
  const title = folder ? labelOf(folder.id, folder.name) : t("loading");
  usePageDocumentTitle(folder ? title : null);

  const trail = folder ? folderTrail(folder) : [];

  const folderNotFound =
    badId || (folderId !== null && isLibraryItemGone(folderQuery.error));

  const notFoundOrNoRoot =
    folderId === null && !drives.isLoading && !drives.error && !drives.root;

  if (folderNotFound) return <LibraryFolderNotFound />;

  let content: React.ReactNode;
  if (folderError || notFoundOrNoRoot)
    content = (
      <ErrorState
        title={t("loadError")}
        action={
          <Button
            prominence="secondary"
            onClick={() =>
              void (folderId === null
                ? drives.refresh()
                : folderQuery.refresh())
            }
          >
            {t("retry")}
          </Button>
        }
      />
    );
  else if (!folder) content = <PageLoader />;
  else if (searching)
    content = (
      <LibrarySearchResults
        key={term}
        term={term}
        myRootId={myRootId}
        onOpen={openRow}
        rowActions={itemActions.rowActions}
        onAskOnyx={itemActions.askOnyx}
      />
    );
  else {
    const noFiles = !children.error && children.data?.total_items === 0;
    content = (
      <>
        {tiles.length > 0 && (
          <Section height="auto" alignItems="stretch" gap={2}>
            <Text as="h2" font="main-ui-action" color="text-03">
              {t("folders")}
            </Text>
            <LibraryFolderTiles
              folders={tiles}
              rowActions={itemActions.rowActions}
            />
          </Section>
        )}
        {/* With folders only, an empty list would say that nothing is here. */}
        {!(tiles.length > 0 && noFiles) && (
          <Section height="auto" alignItems="stretch" gap={1}>
            {tiles.length > 0 && (
              <Text as="h2" font="main-ui-action" color="text-03">
                {t("files")}
              </Text>
            )}
            <LibraryTable
              key={folder.id}
              label={title}
              items={children.data?.items ?? []}
              totalItems={children.data?.total_items ?? 0}
              // The folders decide whether this list or the page is empty.
              isLoading={children.isLoading || subfolders.isLoading}
              onPageChange={setPage}
              initialSort={sort}
              onSortChange={(next) => {
                setSort(next);
                setPage(0);
              }}
              onOpen={openRow}
              rowActions={itemActions.rowActions}
              onAskOnyx={itemActions.askOnyx}
              myRootId={myRootId}
              emptyState={
                children.error ? (
                  <ErrorState title={t("childrenError")} />
                ) : (
                  <FolderEmptyState
                    isMyRoot={isMyRoot}
                    onFiles={uploadFiles}
                    onNewFolder={newActions.openNewFolder}
                  />
                )
              }
            />
          </Section>
        )}
      </>
    );
  }

  return (
    <SettingsLayouts.Root width="xl">
      <LibraryPageHeader
        title={searching ? tHome("searchResults") : title}
        trail={!searching && trail.length > 1 ? trail : undefined}
        myRootId={myRootId}
        query={query}
        onQueryChange={setQuery}
        newMenu={folder ? newActions.menu : null}
      />
      <SettingsLayouts.Body gap={6} paddingTop={5}>
        {content}
        <UploadTraySpacer />
      </SettingsLayouts.Body>
      {itemActions.modals}
      {newActions.hidden}
      {folder && filePicker.drag !== null && (
        <div
          data-testid="library-drop-zone"
          {...filePicker.getRootProps({ className: "fixed inset-0 z-40" })}
        >
          <FileDropOverlay label={tUpload("dropLabel", { folder: title })} />
        </div>
      )}
    </SettingsLayouts.Root>
  );
}
