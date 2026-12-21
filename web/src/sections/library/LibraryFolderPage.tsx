"use client";

import { Fragment, useCallback, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, FilePickerButton } from "@opal/components";
import { ErrorState, Section, SettingsLayouts } from "@opal/layouts";
import {
  SvgFolder,
  SvgFolderPlus,
  SvgSparkle,
  SvgUploadCloud,
} from "@opal/icons";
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
} from "@/lib/library/hooks";
import { useLibraryCrumbs } from "@/lib/library/labelHooks";
import {
  isLibraryId,
  LIBRARY_MY_FILES_PATH,
  folderTrail,
  libraryFileHref,
} from "@/lib/library/paths";
import { useNewSessionLink } from "@/lib/sidebar/hooks";
import type {
  LibraryChild,
  LibraryFolderView,
  LibrarySortState,
} from "@/lib/library/types";
import LibraryBreadcrumb from "@/sections/library/LibraryBreadcrumb";
import LibraryTable from "@/sections/library/LibraryTable";
import { useLibraryNewActions } from "@/sections/library/LibraryNewMenu";
import { UploadTraySpacer } from "@/sections/library/useLibraryUploads";
import { FileDropOverlay } from "@/sections/input/FileDropOverlay";
import LibraryViewSwitch from "@/sections/library/LibraryViewSwitch";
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

/** A Library folder: breadcrumb, New menu and the paged list of children. */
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
  const folderLoading =
    folderId === null ? drives.isLoading : folderQuery.isLoading;
  const folderError = folderId === null ? drives.error : folderQuery.error;

  const [page, setPage] = useState(0);
  const [sort, setSort] = useState<LibrarySortState>(DEFAULT_LIBRARY_SORT);
  const children = useLibraryChildren(folder?.id ?? null, {
    page,
    pageSize: LIBRARY_PAGE_SIZE,
    sort: sort.sort,
    order: sort.order,
  });

  const tUpload = useTranslations("library.upload");
  // The drop target shows over the page while files are dragged anywhere.
  const newActions = useLibraryNewActions(folder?.id ?? null, {
    trackPageDrag: true,
  });
  const { filePicker, uploadFiles } = newActions;

  const isMyRoot = folder !== undefined && folder.id === myRootId;
  const { labelOf, openFolder } = useLibraryCrumbs(myRootId);
  const openRow = useCallback(
    (row: LibraryChild) => {
      if (row.kind === "folder") openFolder(row.id);
      else navigation.go(libraryFileHref(row.id));
    },
    [openFolder, navigation]
  );
  const folderSource = useCallback(() => folder?.id, [folder?.id]);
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

  const newMenu = folder ? (
    <Fragment key="new">{newActions.menu}</Fragment>
  ) : null;

  if (folderNotFound) return <LibraryFolderNotFound />;

  return (
    <SettingsLayouts.Root
      width="xl"
      loading={folderLoading}
      error={folderError || notFoundOrNoRoot ? t("loadError") : false}
      errorAction={
        <Button
          prominence="secondary"
          onClick={() =>
            void (folderId === null ? drives.refresh() : folderQuery.refresh())
          }
        >
          {t("retry")}
        </Button>
      }
    >
      {trail.length > 1 && (
        // The bar lies over the header's top space, so the title stays where
        // My files has it, and it holds the breadcrumb where a file page does.
        <div className="sticky top-0 z-20 -mb-[3.25rem] h-[3.25rem] bg-background-tint-01">
          <Section
            data-testid="library-breadcrumb"
            alignItems="start"
            height="full"
            padding={[0, 4]}
          >
            <LibraryBreadcrumb trail={trail} myRootId={myRootId} />
          </Section>
        </div>
      )}
      <SettingsLayouts.Header
        icon={SvgFolder}
        title={title}
        actions={newMenu ? [newMenu] : undefined}
      >
        <LibraryViewSwitch />
      </SettingsLayouts.Header>
      <SettingsLayouts.Body>
        {folder && (
          <LibraryTable
            key={folder.id}
            label={title}
            items={children.data?.items ?? []}
            totalItems={children.data?.total_items ?? 0}
            isLoading={children.isLoading}
            onPageChange={setPage}
            initialSort={sort}
            onSortChange={(next) => {
              setSort(next);
              setPage(0);
            }}
            onOpen={openRow}
            rowActions={itemActions.rowActions}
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
        )}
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
