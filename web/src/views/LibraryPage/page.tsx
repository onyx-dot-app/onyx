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
import { SvgFolderPlus, SvgPlus, SvgSearch, SvgSort } from "@opal/icons";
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
import { LibraryStarters } from "@/sections/library/LibraryStarters";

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
  const focusOnMount = useCallback(
    (input: HTMLInputElement | null) => input?.focus(),
    []
  );

  const toolbar =
    view.kind === "trash" ? null : (
      <Section
        flexDirection="row"
        alignItems="center"
        width="auto"
        height="auto"
        gap={0.5}
      >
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
              { kind: "option", value: "name", title: t("toolbar.sort.name") },
            ]}
          />
        </Dropdown>
        <Dropdown align="end" width={40}>
          <Dropdown.Trigger asChild>
            <Button
              icon={SvgPlus}
              prominence="tertiary"
              aria-label={t("toolbar.new.label")}
              tooltip={t("toolbar.new.label")}
              disabled={!folderId}
            />
          </Dropdown.Trigger>
          <Dropdown.Data
            label={t("toolbar.new.label")}
            items={[
              {
                kind: "action",
                id: "folder",
                title: t("toolbar.new.folder"),
                icon: SvgFolderPlus,
                onSelect: () => folderId && actions.newFolder(folderId),
              },
            ]}
          />
        </Dropdown>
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
          {searchOpen && view.kind === "folder" && (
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
        ) : query.trim() ? (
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
          />
        )}
      </SettingsLayouts.Body>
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
}

function LibraryFolderView({
  folderId,
  sort,
  actions,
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
        <LibraryStarters folder={atRoot ? null : data.folder} />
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
  const { data, error } = useLibrarySearch(query, sort);
  if (error)
    return (
      <IllustrationContent
        illustration={SvgNoResult}
        title={t("errors.load")}
        description={error.message}
      />
    );
  if (!data) return <GridSkeleton />;
  if (data.items.length === 0)
    return (
      <IllustrationContent
        illustration={SvgNoResult}
        title={t("search.noResults", { query })}
      />
    );
  return <FileGrid files={data.items} actions={actions} />;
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
