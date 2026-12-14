"use client";

import { useCallback, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, InputTypeIn, Text } from "@opal/components";
import {
  CardGrid,
  IllustrationContent,
  Section,
  SettingsLayouts,
} from "@opal/layouts";
import { LineLoader } from "@opal/loaders";
import { SvgFolderPlus, SvgSearch, SvgSort, SvgUploadCloud } from "@opal/icons";
import SvgEmpty from "@opal/illustrations/empty";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  useLibraryFiles,
  useLibraryFolder,
  useLibraryRoot,
} from "@/lib/library/hooks";
import {
  LIBRARY_VIEWS,
  type LibraryFileView,
  type LibrarySort,
} from "@/lib/library/utils";
import { LibraryCard } from "@/sections/library/LibraryCards";
import { LibraryBreadcrumb } from "@/sections/library/LibraryBreadcrumb";
import {
  useLibraryItemActions,
  type LibraryItem,
} from "@/sections/library/LibraryItemActions";
import { LibraryStarters } from "@/sections/library/LibraryStarters";
import { useLibraryUpload } from "@/sections/library/LibraryUpload";

export type LibraryView =
  | { kind: "folder"; folderId: string | null }
  // The whole Library's files of a view, such as Uploads
  | { kind: "files"; view: LibraryFileView };

interface LibraryPageProps {
  view: LibraryView;
}

const GRID_SKELETON = (
  <CardGrid columns="one-to-three" gap={4}>
    {[0, 1, 2].map((index) => (
      <Section key={index} gap={2} alignItems="stretch" height="auto">
        <div className="aspect-[16/10] rounded-12 bg-background-tint-02" />
        <LineLoader lines={2} width="1/2" />
      </Section>
    ))}
  </CardGrid>
);

/** The Library: My Library's folders and files, or the files that a search
 * or a view finds across every folder. */
export default function LibraryPage({ view }: LibraryPageProps) {
  const t = useTranslations("library");
  const actions = useLibraryItemActions();
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<LibrarySort>("recent");
  const root = useLibraryRoot();
  const fileView = view.kind === "files" ? view.view : null;
  // A view's uploads go to the root
  const folderId =
    (view.kind === "folder" ? view.folderId : null) ??
    root.data?.folder.id ??
    null;
  const upload = useLibraryUpload(folderId);
  const focusOnMount = useCallback(
    (input: HTMLInputElement | null) => input?.focus(),
    []
  );
  const search = query.trim();
  const listing = !!(search || fileView);
  const folder = useLibraryFolder(listing ? null : folderId, sort);
  const files = useLibraryFiles(
    search,
    fileView ? LIBRARY_VIEWS[fileView].filters : null,
    sort
  );
  const { error, hasMore, loadingMore, loadMore } = listing ? files : folder;

  // An empty drive has nothing to search or sort
  const hasItems =
    !!root.data && root.data.file_count + root.data.folder_count > 0;
  const headerActions = [
    ...(hasItems
      ? [
          <Button
            key="search"
            icon={SvgSearch}
            prominence="tertiary"
            aria-label={t("toolbar.search.label")}
            tooltip={t("toolbar.search.label")}
            aria-pressed={searchOpen}
            onClick={() => {
              setSearchOpen((open) => !open);
              setQuery("");
            }}
          />,
          <Dropdown key="sort" align="end" width={40}>
            <Dropdown.Trigger asChild>
              <Button
                icon={SvgSort}
                prominence="tertiary"
                aria-label={t("toolbar.sort.label")}
                tooltip={t("toolbar.sort.label")}
              />
            </Dropdown.Trigger>
            <Dropdown.Data
              label={t("toolbar.sort.label")}
              value={sort}
              onSelect={(option) =>
                setSort(option.value === "name" ? "name" : "recent")
              }
              items={(["recent", "name"] as const).map((value) => ({
                kind: "option",
                value,
                title: t(`toolbar.sort.${value}`),
              }))}
            />
          </Dropdown>,
        ]
      : []),
    <Button
      key="upload"
      icon={SvgUploadCloud}
      prominence="tertiary"
      aria-label={t("toolbar.upload")}
      tooltip={t("toolbar.upload")}
      disabled={!folderId}
      onClick={upload.openFilePicker}
    />,
    ...(fileView
      ? []
      : [
          <Button
            key="new-folder"
            icon={SvgFolderPlus}
            prominence="tertiary"
            aria-label={t("toolbar.new.folder")}
            tooltip={t("toolbar.new.folder")}
            disabled={!folderId}
            onClick={() => folderId && actions.newFolder(folderId)}
          />,
        ]),
  ];

  const grid = (items: LibraryItem[], gap: 2 | 4) => (
    <CardGrid columns="one-to-three" gap={gap}>
      {items.map((target) => (
        <LibraryCard
          key={target.item.id}
          target={target}
          menu={actions.menu(target)}
        />
      ))}
    </CardGrid>
  );
  const section = (title: string, items: LibraryItem[], gap: 2 | 4) =>
    items.length > 0 && (
      <Section gap={2} alignItems="stretch" height="auto">
        <Text as="h2" font="secondary-body" color="text-03">
          {title}
        </Text>
        {grid(items, gap)}
      </Section>
    );

  let body: ReactNode;
  if (error)
    body = (
      <IllustrationContent
        illustration={SvgNoResult}
        title={t("errors.load")}
        description={error.message}
      />
    );
  else if (listing)
    body = !files.data ? (
      GRID_SKELETON
    ) : files.data.length === 0 ? (
      <IllustrationContent
        illustration={search ? SvgNoResult : SvgEmpty}
        title={
          search ? t("search.noResults", { query: search }) : t("views.empty")
        }
      />
    ) : (
      grid(
        files.data.map((item) => ({ kind: "file", item })),
        4
      )
    );
  else if (!folder.data)
    body = (
      <Section gap={6} alignItems="stretch" height="auto">
        <LineLoader width="1/4" />
        {GRID_SKELETON}
      </Section>
    );
  else {
    const { folders, files: folderFiles, folder: shown } = folder.data;
    const empty = folders.length === 0 && folderFiles.length === 0;
    body = (
      <>
        {!shown.is_root && (
          <LibraryBreadcrumb
            trail={folder.data.breadcrumb.slice(0, -1)}
            current={shown}
          />
        )}
        {empty && (
          <IllustrationContent
            illustration={SvgEmpty}
            title={t(shown.is_root ? "empty.title" : "folderEmpty.title")}
            description={t(
              shown.is_root ? "empty.description" : "folderEmpty.description"
            )}
          />
        )}
        {/* A folder with files keeps its room for them */}
        {(shown.is_root || empty) && (
          <LibraryStarters
            folder={shown.is_root ? null : shown}
            onUpload={upload.openFilePicker}
          />
        )}
        {section(
          t("sections.folders"),
          folders.map((item) => ({ kind: "folder", item })),
          2
        )}
        {section(
          t("sections.files"),
          folderFiles.map((item) => ({ kind: "file", item })),
          4
        )}
      </>
    );
  }

  return (
    <SettingsLayouts.Root
      width="lg"
      error={root.error ? root.error.message : false}
      data-testid="LibraryPage"
    >
      {actions.dialogs}
      <SettingsLayouts.Header
        title={fileView ? t(`views.${fileView}`) : t("page.title")}
        actions={headerActions}
      >
        {searchOpen && (
          <InputTypeIn
            icon="search"
            clearButton
            value={query}
            placeholder={t("toolbar.search.placeholder")}
            aria-label={t("toolbar.search.label")}
            ref={focusOnMount}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                setSearchOpen(false);
                setQuery("");
              }
            }}
          />
        )}
      </SettingsLayouts.Header>
      {/* Files dropped anywhere on the page upload to the folder shown */}
      <div {...upload.rootProps} className="contents">
        {upload.fileInput}
        <SettingsLayouts.Body gap={6}>
          <Section gap={listing ? 6 : 8} alignItems="stretch" height="auto">
            {body}
            {hasMore && (
              <Section height="auto">
                <Button
                  prominence="secondary"
                  disabled={loadingMore}
                  onClick={loadMore}
                >
                  {t("loadMore")}
                </Button>
              </Section>
            )}
          </Section>
        </SettingsLayouts.Body>
      </div>
      {upload.isDragActive && (
        <div className="pointer-events-none fixed inset-2 z-50 rounded-16 border-2 border-dashed border-border-05 bg-background-tint-01 opacity-80">
          <Section height="full">
            <Text as="p" font="main-ui-action" color="text-04">
              {t("upload.drop")}
            </Text>
          </Section>
        </div>
      )}
    </SettingsLayouts.Root>
  );
}
