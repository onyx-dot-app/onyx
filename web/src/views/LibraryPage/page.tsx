"use client";

import { useCallback, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, InputTypeIn, Tabs, Text } from "@opal/components";
import {
  CardGrid,
  IllustrationContent,
  Section,
  SettingsLayouts,
} from "@opal/layouts";
import { LineLoader } from "@opal/loaders";
import {
  SvgFolderPlus,
  SvgRevert,
  SvgSearch,
  SvgSort,
  SvgUploadCloud,
} from "@opal/icons";
import SvgEmpty from "@opal/illustrations/empty";
import SvgNoResult from "@opal/illustrations/no-result";
import { useNavigation } from "@opal/navigation";
import {
  useLibraryFolder,
  useLibraryRoot,
  useLibrarySearch,
  useLibraryTrash,
} from "@/lib/library/hooks";
import {
  LIBRARY_PATH,
  LIBRARY_TRASH_PATH,
  libraryFileHref,
  libraryFolderHref,
} from "@/lib/library/paths";
import type {
  LibraryFile,
  LibraryFolder,
  LibrarySort,
} from "@/lib/library/types";
import {
  LibraryFileCard,
  LibraryFolderCard,
  useLibraryCardMeta,
  useLibraryTimeAgo,
} from "@/sections/library/LibraryCards";
import { LibraryBreadcrumb } from "@/sections/library/LibraryBreadcrumb";
import { libraryFileKind } from "@/lib/library/fileKind";
import { useLibraryItemActions } from "@/sections/library/LibraryItemActions";
import { LibraryNotice } from "@/sections/library/LibraryNotice";
import { LibraryStarters } from "@/sections/library/LibraryStarters";
import { useLibraryUpload } from "@/sections/library/LibraryUpload";

export type LibraryView =
  | { kind: "folder"; folderId: string | null }
  | { kind: "trash" };

interface LibraryPageProps {
  view: LibraryView;
}

/** The Library: My Library's folders and files, or the Trash. */
export default function LibraryPage({ view }: LibraryPageProps) {
  const t = useTranslations("library");
  const navigation = useNavigation();
  const actions = useLibraryItemActions();
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<LibrarySort>("recent");
  const root = useLibraryRoot();
  const folderId =
    view.kind === "folder"
      ? (view.folderId ?? root.data?.folder.id ?? null)
      : null;
  const tab = view.kind === "trash" ? "trash" : "files";
  // SWR shares this with LibraryFolderView: a trashed folder is read-only.
  const shownFolder = useLibraryFolder(folderId, sort).data?.folder;
  const readOnly = view.kind === "trash" || !!shownFolder?.trashed_at;
  const upload = useLibraryUpload(folderId, readOnly || !folderId);
  const focusOnMount = useCallback(
    (input: HTMLInputElement | null) => input?.focus(),
    []
  );

  // An empty drive has nothing to search or sort
  const hasItems =
    !!root.data && root.data.file_count + root.data.folder_count > 0;

  const toolbar = readOnly ? null : (
    <Section
      flexDirection="row"
      alignItems="center"
      width="auto"
      height="auto"
      gap={0.5}
    >
      {hasItems && (
        <>
          <Button
            icon={SvgSearch}
            prominence="tertiary"
            aria-label={t("toolbar.search.label")}
            tooltip={t("toolbar.search.label")}
            aria-pressed={searchOpen}
            onClick={() => {
              setSearchOpen((open) => !open);
              setQuery("");
            }}
          />
          <Dropdown align="end" width={40}>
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
              items={[
                {
                  kind: "option",
                  value: "recent",
                  title: t("toolbar.sort.recent"),
                },
                {
                  kind: "option",
                  value: "name",
                  title: t("toolbar.sort.name"),
                },
              ]}
            />
          </Dropdown>
        </>
      )}
      <Button
        icon={SvgUploadCloud}
        prominence="tertiary"
        aria-label={t("toolbar.upload")}
        tooltip={t("toolbar.upload")}
        disabled={!folderId}
        onClick={upload.open}
      />
      <Button
        icon={SvgFolderPlus}
        prominence="tertiary"
        aria-label={t("toolbar.new.folder")}
        tooltip={t("toolbar.new.folder")}
        disabled={!folderId}
        onClick={() => folderId && actions.newFolder(folderId)}
      />
    </Section>
  );

  return (
    <SettingsLayouts.Root
      width="lg"
      error={root.error ? root.error.message : false}
      data-testid="LibraryPage"
    >
      {actions.dialogs}
      <SettingsLayouts.Header title={t("page.title")} />
      {/* Files dropped anywhere on the page upload to the folder shown */}
      <div {...upload.rootProps} className="contents">
        {upload.input}
        <SettingsLayouts.Body gap={6}>
          <Section gap={3} alignItems="stretch" height="auto">
            <Tabs
              value={tab}
              variant="underline"
              onValueChange={(value) =>
                navigation.go(
                  value === "trash" ? LIBRARY_TRASH_PATH : LIBRARY_PATH
                )
              }
            >
              <Tabs.List rightChildren={toolbar}>
                <Tabs.Trigger value="files">{t("tabs.files")}</Tabs.Trigger>
                <Tabs.Trigger value="trash">{t("tabs.trash")}</Tabs.Trigger>
              </Tabs.List>
            </Tabs>
            {searchOpen && !readOnly && (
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
          </Section>
          {view.kind === "trash" ? (
            <LibraryTrashView actions={actions} />
          ) : query.trim() && !readOnly ? (
            <LibrarySearchResults
              query={query.trim()}
              sort={sort}
              actions={actions}
            />
          ) : (
            <LibraryFolderView
              folderId={folderId}
              sort={sort}
              actions={actions}
              onUpload={upload.open}
            />
          )}
        </SettingsLayouts.Body>
      </div>
      {upload.dragging && (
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

type Actions = ReturnType<typeof useLibraryItemActions>;

function GridSkeleton() {
  return (
    <CardGrid columns="one-to-three" gap={4}>
      {[0, 1, 2].map((index) => (
        <Section key={index} gap={2} alignItems="stretch" height="auto">
          <div className="aspect-[16/10] rounded-12 bg-background-tint-02" />
          <LineLoader lines={2} width="1/2" />
        </Section>
      ))}
    </CardGrid>
  );
}

interface SectionTitleProps {
  children: string;
}

function SectionTitle({ children }: SectionTitleProps) {
  return (
    <Text as="h2" font="secondary-body" color="text-03">
      {children}
    </Text>
  );
}

interface FileGridProps {
  files: LibraryFile[];
  actions: Actions;
}

function FileGrid({ files, actions }: FileGridProps) {
  const navigation = useNavigation();
  const meta = useLibraryCardMeta();
  return (
    <CardGrid columns="one-to-three" gap={4}>
      {files.map((file) => (
        <LibraryFileCard
          key={file.id}
          file={file}
          meta={meta(libraryFileKind(file.name), file.updated_at)}
          onOpen={() => navigation.go(libraryFileHref(file.id))}
          menu={actions.fileMenu(file)}
        />
      ))}
    </CardGrid>
  );
}

interface FolderGridProps {
  folders: LibraryFolder[];
  actions: Actions;
}

function FolderGrid({ folders, actions }: FolderGridProps) {
  const navigation = useNavigation();
  return (
    <CardGrid columns="one-to-three" gap={2}>
      {folders.map((folder) => (
        <LibraryFolderCard
          key={folder.id}
          folder={folder}
          onOpen={() => navigation.go(libraryFolderHref(folder.id))}
          menu={actions.folderMenu(folder)}
        />
      ))}
    </CardGrid>
  );
}

interface LoadMoreProps {
  loading: boolean;
  onLoad: () => void;
}

function LoadMore({ loading, onLoad }: LoadMoreProps) {
  const t = useTranslations("library");
  return (
    <Section height="auto">
      <Button prominence="secondary" disabled={loading} onClick={onLoad}>
        {t("loadMore")}
      </Button>
    </Section>
  );
}

interface LibraryFolderViewProps {
  folderId: string | null;
  sort: LibrarySort;
  actions: Actions;
  // Opens the upload's file picker
  onUpload: () => void;
}

function LibraryFolderView({
  folderId,
  sort,
  actions,
  onUpload,
}: LibraryFolderViewProps) {
  const t = useTranslations("library");
  const { data, error, hasMore, loadingMore, loadMore } = useLibraryFolder(
    folderId,
    sort
  );

  if (error)
    return (
      <IllustrationContent
        illustration={SvgNoResult}
        title={t("errors.load")}
        description={error.message}
      />
    );
  if (!data)
    return (
      <Section gap={6} alignItems="stretch" height="auto">
        <LineLoader width="1/4" />
        <GridSkeleton />
      </Section>
    );

  if (data.folder.trashed_at)
    return (
      <Section gap={4} alignItems="stretch" height="auto">
        <LibraryBreadcrumb
          trail={data.breadcrumb.slice(0, -1)}
          current={data.folder}
        />
        <LibraryNotice
          text={t("folderTrashed.notice")}
          action={
            <Button
              size="sm"
              prominence="secondary"
              icon={SvgRevert}
              onClick={() =>
                void actions.restore({ kind: "folder", item: data.folder })
              }
            >
              {t("actions.restore")}
            </Button>
          }
        />
      </Section>
    );

  const { folders, files } = data;
  const atRoot = data.folder.is_root;
  const empty = folders.length === 0 && files.length === 0;
  return (
    <Section gap={8} alignItems="stretch" height="auto">
      {!atRoot && (
        <LibraryBreadcrumb
          trail={data.breadcrumb.slice(0, -1)}
          current={data.folder}
        />
      )}
      {empty && (
        <IllustrationContent
          illustration={SvgEmpty}
          title={atRoot ? t("empty.title") : t("folderEmpty.title")}
          description={
            atRoot ? t("empty.description") : t("folderEmpty.description")
          }
        />
      )}
      {/* A folder with files keeps its room for them */}
      {(atRoot || empty) && (
        <LibraryStarters
          folder={atRoot ? null : data.folder}
          onUpload={onUpload}
        />
      )}
      {folders.length > 0 && (
        <Section gap={2} alignItems="stretch" height="auto">
          <SectionTitle>{t("sections.folders")}</SectionTitle>
          <FolderGrid folders={folders} actions={actions} />
        </Section>
      )}
      {files.length > 0 && (
        <Section gap={2} alignItems="stretch" height="auto">
          <SectionTitle>{t("sections.files")}</SectionTitle>
          <FileGrid files={files} actions={actions} />
        </Section>
      )}
      {hasMore && <LoadMore loading={loadingMore} onLoad={loadMore} />}
    </Section>
  );
}

interface LibrarySearchResultsProps {
  query: string;
  sort: LibrarySort;
  actions: Actions;
}

function LibrarySearchResults({
  query,
  sort,
  actions,
}: LibrarySearchResultsProps) {
  const t = useTranslations("library");
  const { data, error, hasMore, loadingMore, loadMore } = useLibrarySearch(
    query,
    sort
  );
  if (error)
    return (
      <IllustrationContent
        illustration={SvgNoResult}
        title={t("errors.load")}
        description={error.message}
      />
    );
  if (!data) return <GridSkeleton />;
  if (data.length === 0)
    return (
      <IllustrationContent
        illustration={SvgNoResult}
        title={t("search.noResults", { query })}
      />
    );
  return (
    <Section gap={6} alignItems="stretch" height="auto">
      <FileGrid files={data} actions={actions} />
      {hasMore && <LoadMore loading={loadingMore} onLoad={loadMore} />}
    </Section>
  );
}

interface LibraryTrashViewProps {
  actions: Actions;
}

function LibraryTrashView({ actions }: LibraryTrashViewProps) {
  const t = useTranslations("library");
  const navigation = useNavigation();
  const ago = useLibraryTimeAgo();
  const { data, error, hasMore, loadingMore, loadMore } = useLibraryTrash();
  const trashedAgo = (time: string) =>
    t("trash.trashedAgo", { time: ago(time) });

  if (error)
    return (
      <IllustrationContent
        illustration={SvgNoResult}
        title={t("errors.load")}
        description={error.message}
      />
    );
  if (!data) return <GridSkeleton />;
  if (data.folders.length === 0 && data.files.length === 0)
    return (
      <IllustrationContent
        illustration={SvgEmpty}
        title={t("trash.empty.title")}
        description={t("trash.empty.description")}
      />
    );
  return (
    <Section gap={6} alignItems="stretch" height="auto">
      <Text as="p" font="secondary-body" color="text-03">
        {t("trash.note")}
      </Text>
      {data.folders.length > 0 && (
        <CardGrid columns="one-to-three" gap={2}>
          {data.folders.map((folder) => (
            <LibraryFolderCard
              key={folder.id}
              folder={folder}
              meta={trashedAgo(folder.trashed_at ?? folder.updated_at)}
              onOpen={() => navigation.go(libraryFolderHref(folder.id))}
              menu={actions.trashMenu({ kind: "folder", item: folder })}
            />
          ))}
        </CardGrid>
      )}
      {data.files.length > 0 && (
        <CardGrid columns="one-to-three" gap={4}>
          {data.files.map((file) => (
            <LibraryFileCard
              key={file.id}
              file={file}
              meta={trashedAgo(file.trashed_at ?? file.updated_at)}
              onOpen={() => navigation.go(libraryFileHref(file.id))}
              menu={actions.trashMenu({ kind: "file", item: file })}
            />
          ))}
        </CardGrid>
      )}
      {hasMore && <LoadMore loading={loadingMore} onLoad={loadMore} />}
    </Section>
  );
}
